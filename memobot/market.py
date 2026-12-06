"""Chart universe and chart candles (public Binance USDⓈ-M REST only).

Top-100 list:
  GET /fapi/v1/exchangeInfo   -> contractType == PERPETUAL, status == TRADING, quoteAsset == USDT
  GET /fapi/v1/ticker/24hr    -> sorted by quoteVolume (24h, USDT) descending, first 100
Refreshed every 5 minutes.  The last VERIFIED list is persisted with its timestamp; after a failed
refresh it is still shown, explicitly marked as not current (STALE).  No symbol or price is ever
invented: without a verified list the state is ERROR and the list is empty.

The list is used for charts AND (since the top-100 scanner) as the allow-list of coins a strategy
may select for paper trading / backtests.  Nothing outside a verified list is ever accepted.
"""
from __future__ import annotations

import asyncio
import json
import os
import time

UNIVERSE_SIZE = 100
REFRESH_S = 300
STALE_AFTER_MS = 2 * REFRESH_S * 1000 + 60_000     # two missed refreshes
CHART_INTERVALS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000, "4h": 14_400_000,
                   "1d": 86_400_000}
KLINES_CACHE_S = {"1m": 10, "5m": 20, "15m": 30, "1h": 60, "4h": 120, "1d": 300}
TICKER_ALL_WEIGHT = 40                            # docs: 40 when the symbol parameter is omitted


def now_ms() -> int:
    return int(time.time() * 1000)


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v and v not in (float("inf"), float("-inf")) else None


def build_universe(exchange_info: dict, tickers: list, size: int = UNIVERSE_SIZE):
    """Pure function (tested).  Returns (rows, problems).  A ticker row without a parseable
    quoteVolume is left out and counted - never treated as zero."""
    problems = []
    if not isinstance(exchange_info, dict) or not isinstance(exchange_info.get("symbols"), list):
        return [], ["EXCHANGE_INFO_SCHEMA"]
    if not isinstance(tickers, list):
        return [], ["TICKER_24HR_SCHEMA"]
    eligible = {}
    for s in exchange_info["symbols"]:
        if not isinstance(s, dict):
            continue
        if s.get("contractType") == "PERPETUAL" and s.get("status") == "TRADING" and s.get("quoteAsset") == "USDT":
            eligible[s.get("symbol")] = s
    rows, bad = [], 0
    for t in tickers:
        if not isinstance(t, dict) or t.get("symbol") not in eligible:
            continue
        qv = _f(t.get("quoteVolume"))
        if qv is None:
            bad += 1
            continue
        rows.append({"symbol": t["symbol"], "base_asset": eligible[t["symbol"]].get("baseAsset"),
                     "quote_volume_24h_usdt": qv, "last_price": _f(t.get("lastPrice")),
                     "price_change_pct_24h": _f(t.get("priceChangePercent")),
                     "ticker_close_time_ms": t.get("closeTime")})
    if bad:
        problems.append(f"QUOTE_VOLUME_UNPARSEABLE:{bad}")
    if not eligible:
        problems.append("NO_ELIGIBLE_SYMBOLS")
    rows.sort(key=lambda r: (-r["quote_volume_24h_usdt"], r["symbol"]))
    rows = rows[:size]
    for i, r in enumerate(rows):
        r["rank"] = i + 1
    return rows, problems


ARCHIVE_DIR = "universe_archive"


def archive_universe(data_dir, fetched_ms, rows) -> str | None:
    """OPT-003 survivorship: the verified top-100 list is archived (data/universe_archive/YYYY-MM-DD.jsonl, UTC).
    A snapshot is appended only when the MEMBERSHIP changed since the last archived one (not every 5 minutes), so a
    backtest can later ask which coins were in the list on a given day instead of using today's survivors.
    Returns the file written, or None when nothing changed."""
    if not data_dir or not rows or not fetched_ms:
        return None
    from datetime import datetime, timezone
    d = os.path.join(data_dir, ARCHIVE_DIR)
    os.makedirs(d, exist_ok=True)
    members = sorted(r["symbol"] for r in rows)
    last = os.path.join(d, "last_members.json")
    prev = None
    if os.path.exists(last):
        try:
            with open(last, encoding="utf-8") as fh:
                prev = json.load(fh).get("members")
        except (OSError, ValueError):
            prev = None
    if prev == members:
        return None
    day = datetime.fromtimestamp(fetched_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
    path = os.path.join(d, f"{day}.jsonl")
    added = sorted(set(members) - set(prev or []))
    removed = sorted(set(prev or []) - set(members))
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"fetched_at_ms": fetched_ms, "members": members, "added": added, "removed": removed,
                             "ranks": {r["symbol"]: r.get("rank") for r in rows},
                             "quote_volume_24h_usdt": {r["symbol"]: r.get("quote_volume_24h_usdt") for r in rows}}) + "\n")
    tmp = last + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"fetched_at_ms": fetched_ms, "members": members}, fh)
    os.replace(tmp, last)
    return path


def universe_on(data_dir, t_ms) -> dict | None:
    """Membership valid at t_ms (the last archived snapshot at or before it); None when the archive does not reach
    back that far - never today's list as a stand-in."""
    d = os.path.join(data_dir or "", ARCHIVE_DIR)
    if not data_dir or not os.path.isdir(d):
        return None
    best = None
    for f in sorted(x for x in os.listdir(d) if x.endswith(".jsonl")):
        with open(os.path.join(d, f), encoding="utf-8") as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("fetched_at_ms", 0) <= t_ms and (best is None or r["fetched_at_ms"] >= best["fetched_at_ms"]):
                    best = r
    return best


class MarketService:
    def __init__(self, rest, data_dir: str | None, trading_symbols=("BTCUSDT", "ETHUSDT"), clock=now_ms):
        self.rest, self.clock = rest, clock
        self.path = os.path.join(data_dir, "universe.json") if data_dir else None
        self.trading = tuple(trading_symbols)
        self.rows, self.fetched_at_ms, self.problems = [], None, []
        self.last_attempt_ms, self.last_error, self.loaded_from_disk = None, None, False
        self.cache: dict = {}
        self.listeners = []
        self._lock = asyncio.Lock()
        if self.path and os.path.exists(self.path):
            try:
                with open(self.path, encoding="utf-8") as fh:
                    d = json.load(fh)
                if isinstance(d.get("rows"), list) and d.get("fetched_at_ms"):
                    self.rows, self.fetched_at_ms = d["rows"], int(d["fetched_at_ms"])
                    self.problems = d.get("problems") or []
                    self.loaded_from_disk = True
            except (OSError, ValueError):
                self.last_error = {"at_ms": self.clock(), "detail": "kayıtlı liste okunamadı"}

    # ---------------------------------------------------------------- refresh
    async def refresh(self) -> bool:
        async with self._lock:
            self.last_attempt_ms = self.clock()
            try:
                info, _, _, _ = await self.rest.get("/fapi/v1/exchangeInfo", None, 1)
                tick, _, _, recv = await self.rest.get("/fapi/v1/ticker/24hr", None, TICKER_ALL_WEIGHT)
            except Exception as e:                       # RestError or network: keep the last verified list
                self.last_error = {"at_ms": self.clock(), "detail": _err(e)}
                return False
            rows, probs = build_universe(info, tick)
            if not rows:
                self.last_error = {"at_ms": self.clock(), "detail": "doğrulanmış sembol yok: " + ",".join(probs)}
                return False
            self.rows, self.fetched_at_ms, self.problems = rows, recv, probs
            self.last_error, self.loaded_from_disk = None, False
            for fn in list(getattr(self, "listeners", [])):
                fn()
            if self.path:
                tmp = self.path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump({"fetched_at_ms": recv, "rows": rows, "problems": probs,
                               "source": ["GET /fapi/v1/exchangeInfo", "GET /fapi/v1/ticker/24hr"]}, fh)
                os.replace(tmp, self.path)
                try:
                    archive_universe(os.path.dirname(self.path), recv, rows)
                except OSError:                          # the archive never breaks the live list
                    pass
            return True

    async def loop(self, stop: asyncio.Event):
        while not stop.is_set():
            await self.refresh()
            try:
                await asyncio.wait_for(stop.wait(), REFRESH_S)
            except asyncio.TimeoutError:
                pass

    # ------------------------------------------------------------------- view
    def state(self):
        t = self.clock()
        if not self.rows:
            return "ERROR"
        if self.loaded_from_disk or self.last_error or self.fetched_at_ms is None or t - self.fetched_at_ms > STALE_AFTER_MS:
            return "STALE"
        return "OK"

    def view(self):
        t = self.clock()
        st = self.state()
        return {"state": st, "current": st == "OK", "rows": self.rows, "count": len(self.rows),
                "fetched_at_ms": self.fetched_at_ms, "age_ms": None if self.fetched_at_ms is None else t - self.fetched_at_ms,
                "last_attempt_ms": self.last_attempt_ms, "last_error": self.last_error, "problems": self.problems,
                "refresh_s": REFRESH_S, "from_disk": self.loaded_from_disk,
                "source": "Binance USDⓈ-M public REST: /fapi/v1/exchangeInfo + /fapi/v1/ticker/24hr",
                "filter": "PERPETUAL · TRADING · quoteAsset USDT · 24s quoteVolume sıralı",
                "trading_symbols": list(self.trading),
                "note": "Stratejiler bu doğrulanmış listeden coin seçebilir (yalnızca PAPER). Liste alınamazsa "
                        "yalnızca BTCUSDT / ETHUSDT kullanılabilir; sembol uydurulmaz."}

    def universe_set(self):
        """Verified top-100 symbols (last verified list, also when STALE) or None (never fetched)."""
        return {r["symbol"] for r in self.rows} if self.rows else None

    def ranks(self):
        return {r["symbol"]: r for r in self.rows}

    def allowed(self, sym):
        return sym in self.trading or any(r["symbol"] == sym for r in self.rows)

    # ---------------------------------------------------------------- klines
    async def klines(self, sym: str, interval: str, limit: int):
        """(status, body).  Real candles only; the last (still open) candle is marked."""
        sym = (sym or "").upper()
        if interval not in CHART_INTERVALS:
            return 400, {"error": f"mum aralığı {list(CHART_INTERVALS)} içinden olmalı"}
        if not self.allowed(sym):
            return 404, {"error": f"{sym} doğrulanmış grafik listesinde değil"}
        limit = max(20, min(1000, int(limit)))
        key = (sym, interval, limit)
        t = self.clock()
        c = self.cache.get(key)
        if c and t - c["fetched_ms"] < KLINES_CACHE_S[interval] * 1000:
            return 200, {**c["body"], "cached": True}
        from data_agent.rest import klines_weight
        try:
            data, _, _, recv = await self.rest.get("/fapi/v1/klines", {"symbol": sym, "interval": interval, "limit": limit},
                                                   klines_weight(limit))
        except Exception as e:
            if c:                                       # older real answer, explicitly marked
                return 200, {**c["body"], "cached": True, "stale": True, "error": _err(e)}
            return 502, {"error": "mum verisi alınamadı: " + _err(e), "symbol": sym, "interval": interval}
        rows = []
        for r in data if isinstance(data, list) else []:
            try:
                o, h, l, cl, v = (float(r[i]) for i in (1, 2, 3, 4, 5))
                rows.append({"t": int(r[0]), "close_time_ms": int(r[6]), "o": o, "h": h, "l": l, "c": cl, "v": v,
                             "closed": int(r[6]) < recv})
            except (TypeError, ValueError, IndexError):
                return 502, {"error": "mum verisi şeması beklenen gibi değil", "symbol": sym}
        body = {"symbol": sym, "interval": interval, "candles": rows, "fetched_at_ms": recv,
                "source": "GET /fapi/v1/klines (Binance USDⓈ-M)",
                "note": "Son mum kapanmamış olabilir (closed=false)."}
        self.cache[key] = {"fetched_ms": t, "body": body}
        if len(self.cache) > 300:
            for k in sorted(self.cache, key=lambda k: self.cache[k]["fetched_ms"])[:100]:
                self.cache.pop(k, None)
        return 200, {**body, "cached": False}


def _err(e):
    p = getattr(e, "to_payload", None)
    if p:
        d = p()
        return f"{d.get('kind')} ({d.get('stage')}, http={d.get('http_status')}, proxy={d.get('proxy_status')})"
    return repr(e)[:200]
