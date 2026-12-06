"""1-minute universe feed (Data Agent extension, used by Strategy 11 only).

What
  closed 1m klines (close, quote volume) of the VERIFIED top-100 USDⓈ-M perpetual list (memobot.market), kept
  in memory (strategy_agent.leadlag.MinuteStore) for the S11 model window.  Runs only while S11 is active.
How
  * history: GET /fapi/v1/klines interval=1m (paged, <= 1500 bars, weight by limit) through the SAME RestClient
    and RateGate as every other REST call (shared weight budget, no second rate limiter);
  * live: one market WebSocket connection with `<symbol>@kline_1m` streams (combined /stream), only bars with
    x = true (closed) are stored; reconnect with back-off; the subscription follows the verified list;
  * gaps: missing minutes inside the model window are fetched again by REST (repair); a minute Binance never
    reports stays missing - nothing is interpolated or synthesised; such a symbol is simply not eligible.
Separate from the 15m Data Agent engine on purpose: its packets, quality machine and storage stay unchanged.
"""
from __future__ import annotations

import asyncio
import json
import random
import time

from strategy_agent.leadlag import MIN, MinuteStore

KLINE_PATH = "/fapi/v1/klines"


def now_ms() -> int:
    return int(time.time() * 1000)


def kline_weight(limit: int) -> int:
    """Binance USDⓈ-M /fapi/v1/klines request weight by LIMIT."""
    return 1 if limit < 100 else 2 if limit < 500 else 5 if limit <= 1000 else 10


def parse_rest_rows(rows, now):
    """REST kline rows -> [(close_ms, close, quote_volume)] of CLOSED bars only."""
    out = []
    if not isinstance(rows, list):
        return out
    for r in rows:
        try:
            o, close_time = int(r[0]), int(r[6])
            if close_time >= now or close_time != o + MIN - 1:
                continue
            out.append((o + MIN, float(r[4]), float(r[7])))
        except (TypeError, ValueError, IndexError):
            continue
    return out


def parse_ws(text):
    """Combined-stream kline message -> (symbol, close_ms, close, quote_volume) for a CLOSED bar, else None."""
    try:
        m = json.loads(text)
    except ValueError:
        return None
    d = m.get("data") if isinstance(m, dict) else None
    k = (d or {}).get("k") if isinstance(d, dict) else None
    if not isinstance(k, dict) or k.get("i") != "1m" or k.get("x") is not True:
        return None
    try:
        return str(k["s"]), int(k["t"]) + MIN, float(k["c"]), float(k["q"])
    except (KeyError, TypeError, ValueError):
        return None


class MinuteFeed:
    def __init__(self, cfg, rest, universe_fn, keep_minutes=4400, clock=now_ms, ws_factory=None):
        self.cfg, self.rest, self.universe_fn, self.clock = cfg, rest, universe_fn, clock
        self.store = MinuteStore(keep_minutes)
        self.keep = keep_minutes
        self.enabled = False
        self.symbols: list[str] = []
        self.sym_state: dict[str, dict] = {}
        self.ws_task = None
        self.ws_factory = ws_factory
        self.ws = {"state": "STOPPED", "connects": 0, "since_ms": None, "last_msg_ms": None, "error": None, "streams": 0}
        self.stats = {"bars_ws": 0, "bars_rest": 0, "repaired": 0, "duplicates": 0, "invalid": 0, "gaps_seen": 0,
                      "rest_errors": 0, "rest_calls": 0}
        self.last_error = None
        self.universe_state = "UNKNOWN"

    # ------------------------------------------------------------------ store
    def put(self, sym, close_ms, c, q, src):
        r = self.store.add(sym, close_ms, c, q)
        if r == "OK" or r.startswith("GAP"):
            self.stats["bars_ws" if src == "ws" else "bars_rest"] += 1
            if r.startswith("GAP"):
                self.stats["gaps_seen"] += 1
        elif r == "REPAIRED":
            self.stats["repaired"] += 1
        elif r == "DUPLICATE":
            self.stats["duplicates"] += 1
        else:
            self.stats["invalid"] += 1
        return r

    # ------------------------------------------------------------------ REST
    async def fetch(self, sym, first_close, last_close) -> int:
        """Closed bars with close time in [first_close, last_close] (paged)."""
        n, start = 0, first_close - MIN
        while start + MIN <= last_close:
            limit = int(min(1500, (last_close - start) // MIN))
            if limit <= 0:
                break
            self.stats["rest_calls"] += 1
            try:
                data, _, _, _ = await self.rest.get(KLINE_PATH, {"symbol": sym, "interval": "1m", "startTime": start,
                                                                 "limit": limit}, kline_weight(limit))
            except Exception as e:                       # noqa: BLE001 - recorded, the minute stays missing
                self.stats["rest_errors"] += 1
                self.last_error = f"{sym}: {getattr(e, 'kind', type(e).__name__)}"
                self.sym_state.setdefault(sym, {})["error"] = self.last_error
                return n
            rows = parse_rest_rows(data, self.clock())
            for close_ms, c, q in rows:
                if first_close <= close_ms <= last_close:
                    self.put(sym, close_ms, c, q, "rest")
                    n += 1
            if not rows:
                break
            start = rows[-1][0]                           # next page starts at the last bar's close (= next open)
            await asyncio.sleep(0)
        return n

    async def backfill(self, sym, minutes):
        now = self.clock()
        last = now - now % MIN                            # bars closing at or before this minute are closed
        st = self.sym_state.setdefault(sym, {})
        st.update(backfill="RUNNING", since_ms=now)
        n = await self.fetch(sym, last - minutes * MIN, last)
        st.update(backfill="OK" if n else "ERROR", bars_loaded=n, done_ms=self.clock())

    async def repair(self, sym, minutes, max_ranges=3):
        now = self.clock()
        last = now - now % MIN - MIN                      # leave the newest minute to the stream
        miss = self.store.missing(sym, last - minutes * MIN, last)
        if not miss:
            return 0
        ranges, a = [], miss[0]
        for x, y in zip(miss, miss[1:] + [None]):
            if y is None or y != x + MIN:
                ranges.append((a, x))
                a = y
        n = 0
        for lo, hi in ranges[:max_ranges]:
            n += await self.fetch(sym, lo, hi)
        return n

    # ------------------------------------------------------------------ WebSocket
    async def _ws_loop(self, syms, stop):
        from .ws import WSClient, WSError
        w = self.cfg.ws
        backoff = w.backoff_initial_s
        streams = [f"{s.lower()}@kline_1m" for s in syms]
        while not stop.is_set() and self.enabled:
            url = f"{w.market_url}/stream?streams={'/'.join(streams)}"
            ws = (self.ws_factory or WSClient)(url, w.max_message_bytes)
            try:
                await ws.connect()
                self.ws.update(state="UP", since_ms=self.clock(), error=None, streams=len(streams))
                self.ws["connects"] += 1
                backoff = w.backoff_initial_s
                last_yield = time.monotonic()
                while not stop.is_set() and self.enabled:
                    text = await asyncio.wait_for(ws.recv(), timeout=w.stall_timeout_s)
                    self.ws["last_msg_ms"] = self.clock()
                    k = parse_ws(text)
                    if k is not None and k[0] in self.sym_state:
                        self.put(k[0], k[1], k[2], k[3], "ws")
                    if time.monotonic() - last_yield > 0.02:
                        await asyncio.sleep(0)
                        last_yield = time.monotonic()
            except asyncio.CancelledError:
                raise
            except (asyncio.TimeoutError, WSError, OSError) as e:
                self.ws.update(state="DOWN", error=f"{type(e).__name__}: {str(e)[:160]}")
            finally:
                try:
                    await ws.close()
                except Exception:                        # noqa: BLE001
                    pass
            if stop.is_set() or not self.enabled:
                break
            await asyncio.sleep(backoff + random.uniform(0, backoff * 0.3))
            backoff = min(backoff * 2, w.backoff_max_s)
        self.ws["state"] = "STOPPED"

    async def _restart_ws(self, stop):
        if self.ws_task is not None:
            self.ws_task.cancel()
            try:
                await self.ws_task
            except (asyncio.CancelledError, Exception):     # noqa: BLE001
                pass
            self.ws_task = None
        if self.symbols and self.enabled:
            self.ws_task = asyncio.create_task(self._ws_loop(list(self.symbols), stop))

    # ------------------------------------------------------------------ supervisor
    async def run(self, stop, history_minutes_fn, period_s=20.0):
        while not stop.is_set():
            try:
                await self.step(stop, history_minutes_fn())
            except Exception as e:                       # noqa: BLE001 - visible in the status, retried
                self.last_error = f"{type(e).__name__}: {str(e)[:200]}"
            try:
                await asyncio.wait_for(stop.wait(), period_s)
            except asyncio.TimeoutError:
                pass
        await self._stop_ws()

    async def _stop_ws(self):
        if self.ws_task is not None:
            self.ws_task.cancel()
            try:
                await self.ws_task
            except (asyncio.CancelledError, Exception):     # noqa: BLE001
                pass
            self.ws_task = None
        self.ws["state"] = "STOPPED"

    async def step(self, stop, minutes):
        if not self.enabled:
            if self.ws_task is not None:
                await self._stop_ws()
            return
        u = self.universe_fn()
        if not u:
            self.universe_state = "NOT_VERIFIED"
            return
        self.universe_state = "VERIFIED"
        want = sorted(u)[:100]
        if want != self.symbols:
            for s in want:
                self.sym_state.setdefault(s, {"backfill": "PENDING"})
            for s in list(self.sym_state):
                if s not in want:
                    self.sym_state.pop(s, None)
            self.symbols = want
            await self._restart_ws(stop)                   # stream first: no minute is lost while backfilling
        elif self.ws_task is None or self.ws_task.done():
            await self._restart_ws(stop)
        for s in self.symbols:
            if stop.is_set() or not self.enabled:
                return
            st = self.sym_state.get(s) or {}
            if st.get("backfill") in ("PENDING", "ERROR"):
                await self.backfill(s, minutes + 2)
            else:
                n = await self.repair(s, minutes)
                if n:
                    st["repairs"] = st.get("repairs", 0) + n

    def view(self, T=None):
        now = self.clock()
        last_minute = now - now % MIN
        have = sum(1 for s in self.symbols if self.store.get(s, last_minute - MIN) is not None)
        return {"enabled": self.enabled, "universe_state": self.universe_state, "symbols": len(self.symbols),
                "ws": dict(self.ws), "stats": dict(self.stats), "last_error": self.last_error,
                "backfill": {k: sum(1 for v in self.sym_state.values() if v.get("backfill") == k)
                             for k in ("PENDING", "RUNNING", "OK", "ERROR")},
                "symbols_with_previous_minute": have, "previous_minute_close_ms": last_minute - MIN,
                "source": "Binance USDⓈ-M public: GET /fapi/v1/klines (1m) + <symbol>@kline_1m (yalnızca kapanmış mumlar)"}
