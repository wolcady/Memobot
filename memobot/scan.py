"""Top-100 scanner: real Binance public data for the coins the strategies selected.

Which coins are scanned
  union of the symbols selected by ACTIVE strategies (Strategy detail page), minus the core
  (BTCUSDT / ETHUSDT, always running), restricted to the VERIFIED top-100 USDⓈ-M perpetual list
  (memobot.market), capped at ``scanner.max_symbols`` (by 24h volume rank).  A coin with an open
  or pending paper position stays scanned until it is flat, so exits always see real prices.

How
  The SAME Data Agent engine handles them (closed 15m klines, diff-depth local book, bookTicker,
  aggTrade, mark price, funding, OI) - only on separate WebSocket connections (groups of
  ``symbols_per_connection``), with ``depth_speed`` and a smaller REST snapshot.  The set is fed to
  the engine as a recorded ``sys.scan_set`` input.  Nothing is synthesised: a coin without data
  stays WARMING_UP / STALE and produces no entry.

News
  Only macro / market-wide sources apply to scanned coins (labelled NEWS_SCOPE_MACRO_ONLY); there
  is no coin-specific news coverage and no direction hint for them.
"""
from __future__ import annotations

import asyncio
import math
import time

from data_agent import common as C


async def _after(delay_s: float, make):
    """Start make() after delay_s.  The coroutine is created only AFTER the wait: if the task is cancelled during the
    wait (group restarted, shutdown) no coroutine object is left un-awaited."""
    await asyncio.sleep(delay_s)
    return await make()


def now_ms() -> int:
    return int(time.time() * 1000)


class ScanManager:
    def __init__(self, runner):
        self.r = runner
        self.cfg = runner.cfg
        self.sc = getattr(runner.cfg, "scanner", None)
        self.core = tuple(runner.cfg.symbols)
        self.active: list[str] = []
        self.groups: dict[int, list[str]] = {}       # group id -> symbols (stable assignment)
        self.next_gid = 1
        self.tasks: dict[str, asyncio.Task] = {}     # connection name -> ws task
        self.streams: dict[str, tuple] = {}
        self.backfill: dict[str, dict] = {}          # symbol -> {"state", "since_ms", "error"}
        self.bf_tasks: dict[str, asyncio.Task] = {}
        self.bf_queue: dict[str, dict] = {}          # symbol -> {"priority", "queued_ms"} (not started yet)
        self.bf_waits: list[int] = []
        self.dirty = asyncio.Event()
        self.excluded: dict[str, str] = {}           # selected but not scanned -> reason
        self.last_apply_ms = None
        self.last_error = None
        self.loop = None
        self.waiting_core = True
        self.live_updates = 0                        # DATA-003: group changes applied without reconnecting
        self.missing_since: dict[str, int] = {}      # DATA-003 hysteresis: symbol -> first time it left the top list

    # ----------------------------------------------------------------- config
    @property
    def enabled(self) -> bool:
        return bool(self.sc is not None and getattr(self.sc, "enabled", False))

    def max_symbols(self) -> int:
        return int(getattr(self.sc, "max_symbols", 0) or 0)

    def order_env_state(self, sym: str) -> str:
        """Order-environment (Binance Demo) coverage of a selected coin: SUPPORTED / NOT_LISTED / NOT_TRADING /
        MARKET_TYPE_MISMATCH, or UNKNOWN (not read yet, or `scanner.skip_order_env_unsupported` off) - UNKNOWN is
        never excluded.  MQTP AUD-005: coins the Demo account cannot trade were streamed and evaluated for nothing."""
        if not getattr(self.sc, "skip_order_env_unsupported", True):
            return "UNKNOWN"
        from data_agent.quality import order_env_coverage
        eng = getattr(self.r, "engine", None)
        return order_env_coverage(getattr(eng, "order_env", None), sym)["state"]

    def per_conn(self) -> int:
        return max(1, int(getattr(self.sc, "symbols_per_connection", 20) or 20))

    def mark_dirty(self):
        if self.loop is not None:
            self.loop.call_soon_threadsafe(self.dirty.set)
        else:
            self.dirty.set()

    # ---------------------------------------------------------------- desired
    def held(self) -> set:
        """Coins with an open / pending simulated position or entry order (must keep real prices)."""
        ex = getattr(self.r, "execution", None)
        if ex is None:
            return set()
        syms = {p["symbol"] for p in ex.positions.values()} | {o.get("symbol") for o in ex.orders.values()}
        return {s for s in syms if s and s not in self.core and ex.exposure(s)}

    def desired(self):
        """(symbols to scan, excluded {symbol: reason})."""
        excluded = {}
        st = getattr(self.r, "settings", None)
        sel = (st.selected(active_only=True) if st is not None else set()) - set(self.core)
        held = self.held()
        if not self.enabled:
            return sorted(held), {s: "SCANNER_DISABLED" for s in sel - held}
        uni = self.r.market.universe_set()
        ranks = self.r.market.ranks()
        cov = self.order_env_state
        ok = []
        for s in sel:
            if uni is None:
                excluded[s] = "TOP100_LIST_NOT_VERIFIED"
            elif s not in uni:
                excluded[s] = "NOT_IN_CURRENT_TOP100"
            elif (st := cov(s)) not in ("SUPPORTED", "UNKNOWN"):
                excluded[s] = f"ORDER_ENV_{st}"          # Demo cannot trade it: no stream, CPU or REST spent on it
            else:
                ok.append(s)
        ok.sort(key=lambda s: ((ranks.get(s) or {}).get("rank", 10**6), s))
        cap = self.max_symbols()
        for s in ok[cap:]:
            excluded[s] = f"OVER_MAX_SYMBOLS_{cap}"
        want = set(ok[:cap]) | held
        for s in held:
            excluded.pop(s, None)
        # DATA-003 hysteresis: a coin that is being scanned and only dropped out of the top list / over the cap (volume
        # rank near the edge) is kept for scanner.remove_grace_s before it is removed; a strategy de-selection or an
        # order-environment change removes it at once.  Avoids add/remove churn every refresh.
        grace_ms = float(getattr(self.sc, "remove_grace_s", 900) or 0) * 1000
        t = now_ms()
        for s in list(self.missing_since):
            if s in want or s not in self.active:
                self.missing_since.pop(s, None)
        for s in self.active:
            why = excluded.get(s)
            if why is None or not (why == "NOT_IN_CURRENT_TOP100" or why.startswith("OVER_MAX_SYMBOLS")):
                continue
            first = self.missing_since.setdefault(s, t)
            if t - first < grace_ms:
                want.add(s)
                excluded.pop(s, None)
        return sorted(want), excluded

    # ------------------------------------------------------------------ apply
    def _assign(self, want: list[str]) -> set[int]:
        """Stable groups: removing / adding a coin restarts only its own connections."""
        changed = set()
        wset = set(want)
        for gid, syms in list(self.groups.items()):
            keep = [s for s in syms if s in wset]
            if keep != syms:
                changed.add(gid)
                if keep:
                    self.groups[gid] = keep
                else:
                    del self.groups[gid]
        placed = {s for syms in self.groups.values() for s in syms}
        n = self.per_conn()
        for s in want:
            if s in placed:
                continue
            gid = next((g for g, syms in sorted(self.groups.items()) if len(syms) < n), None)
            if gid is None:
                gid = self.next_gid
                self.next_gid += 1
                self.groups[gid] = []
            self.groups[gid].append(s)
            changed.add(gid)
        return changed

    def conns(self, gid):
        return f"scan{gid}-market", f"scan{gid}-public"

    def group_streams(self, gid):
        depth = getattr(self.sc, "depth_speed", "500ms") or "500ms"
        market, public = [], []
        for s in self.groups.get(gid, []):
            low = s.lower()
            market += [f"{low}@kline_{C.INTERVAL}", f"{low}@aggTrade", f"{low}@markPrice@1s"]
            public += [f"{low}@bookTicker", f"{low}@depth@{depth}"]
        return market, public

    async def apply(self):
        want, self.excluded = self.desired()
        added = [s for s in want if s not in self.active]
        removed = [s for s in self.active if s not in want]
        if not added and not removed:
            return False
        changed = self._assign(want)
        payload = {}
        for gid, syms in self.groups.items():
            m, p = self.conns(gid)
            for s in syms:
                payload[s] = {"market": m, "public": p}
        orch, strat = self.r.orchestrator, self.r.pipeline.strategy
        for s in added:                              # agents know the coin before any packet arrives
            if orch is not None:
                orch.add_symbol(s)
            elif strat is not None and hasattr(strat, "add_symbol"):
                strat.add_symbol(s)
        self.r.sys_rec("sys.scan_set", {"symbols": payload, "added": added, "removed": removed})
        # Warm-up from the local candle store: measured ~0.1 s per coin (3400+ bars through the indicators).
        # Done in ONE loop it blocked the event loop for ~10 s at 100 coins (every stream, the UI and the
        # 5 s freshness checks waited -> all symbols, core included, went STALE).  Yield after each coin.
        for s in added:
            self.r.pipeline.restore_symbol(s)
            if strat is not None:
                strat.warm(s, self.r.storage.load_candles(s, self.r.warm_bars()))
            await asyncio.sleep(0)
        self.active = want
        # connections: a changed group is UPDATED on its live connections (SUBSCRIBE / UNSUBSCRIBE, DATA-003) - its
        # other coins keep their streams and order books; only new groups (or a connection that is not running) start
        live = set()
        stagger = float(getattr(self.cfg.ws, "connect_stagger_s", 0) or 0)
        upd = getattr(self.r, "ws_update", None)
        live_sub = bool(getattr(self.cfg.ws, "live_subscribe", True)) and upd is not None
        k = 0
        for gid in self.groups:
            m, p = self.conns(gid)
            live |= {m, p}
            if gid in changed or m not in self.tasks:
                ms, ps = self.group_streams(gid)
                started = False
                for name, base, streams in ((m, self.cfg.ws.market_url, ms), (p, self.cfg.ws.public_url, ps)):
                    t = self.tasks.get(name)
                    if live_sub and t is not None and not t.done() and name in self.streams:
                        old_s = self.streams[name][1]
                        add = [x for x in streams if x not in old_s]
                        rem = [x for x in old_s if x not in streams]
                        if upd(name, add, rem):
                            self.streams[name] = (base, list(streams))
                            self.live_updates += 1
                            continue
                    started = True
                    old = self.tasks.pop(name, None)
                    if old is not None:
                        old.cancel()
                    streams = list(streams)
                    self.streams[name] = (base, list(streams))
                    # groups are opened one after another (connect_stagger_s apart), not all at once
                    if k == 0 or not stagger:
                        self.tasks[name] = asyncio.create_task(self.r.ws_loop(name, base, streams))
                    else:
                        self.tasks[name] = asyncio.create_task(_after(
                            k * stagger, lambda n=name, b=base, st=streams: self.r.ws_loop(n, b, st)))
                k += 1 if started else 0                 # per group: its market + public connections together
        for name in [n for n in self.tasks if n not in live]:
            self.tasks.pop(name).cancel()
            self.streams.pop(name, None)
        if added:
            await self.r.info_all()                 # contract filters for the new coins
        held = self.held()
        ranks = self.r.market.ranks()
        for s in added:
            t = self.bf_tasks.get(s)
            if (t is None or t.done()) and s not in self.bf_queue:
                # queued, not started: at most backfill_concurrency coins load history at once;
                # coins with an open paper position first, then by 24h volume rank
                pri = (0 if s in held else 1, (ranks.get(s) or {}).get("rank") or 10**6)
                self.bf_queue[s] = {"priority": pri, "queued_ms": now_ms()}
                self.backfill[s] = {"state": "QUEUED", "since_ms": now_ms(), "error": None}
        for s in removed:
            self.bf_queue.pop(s, None)
            t = self.bf_tasks.pop(s, None)
            if t is not None and not t.done():
                t.cancel()
            self.backfill.pop(s, None)
        self._pump()
        self.last_apply_ms = now_ms()
        return True

    def history_days(self) -> float:
        bars = self.r.warm_bars()
        return math.ceil(bars * C.INTERVAL_MS / 86_400_000) + 1

    def concurrency(self) -> int:
        return max(1, int(getattr(self.sc, "backfill_concurrency", 2) or 2))

    def _pump(self):
        """Start queued backfills while fewer than `concurrency` are running."""
        running = [t for t in self.bf_tasks.values() if not t.done()]
        free = self.concurrency() - len(running)
        for s in sorted(self.bf_queue, key=lambda k: (self.bf_queue[k]["priority"], self.bf_queue[k]["queued_ms"])):
            if free <= 0:
                break
            q = self.bf_queue.pop(s)
            self.bf_waits.append(now_ms() - q["queued_ms"])
            del self.bf_waits[:-200]
            self.bf_tasks[s] = asyncio.create_task(self._backfill(s))
            free -= 1

    def queue_view(self):
        t = now_ms()
        return {"queued": len(self.bf_queue), "running": sum(1 for x in self.bf_tasks.values() if not x.done()),
                "concurrency": self.concurrency(),
                "oldest_wait_ms": max((t - q["queued_ms"] for q in self.bf_queue.values()), default=0),
                "max_wait_ms": max(self.bf_waits, default=0)}

    async def _backfill(self, s):
        try:
            await self._backfill_one(s)
        finally:
            asyncio.get_running_loop().call_soon(self._pump)

    async def _backfill_one(self, s):
        self.backfill[s] = {"state": "RUNNING", "since_ms": now_ms(), "error": None}
        try:
            fail = await self.r.backfill(s, days=self.history_days(),
                                         archive=bool(getattr(self.sc, "use_archive", False)))
            if fail:
                # visible per coin (HTTP status / Binance code / class); a transient failure is queued again
                # after rest.backfill_pass_delay_s, a permanent one (4XX, invalid symbol) is not retried
                delay = float(getattr(self.cfg.rest, "backfill_pass_delay_s", 300))
                self.backfill[s] = {"state": "ERROR", "since_ms": now_ms(), "error": {
                    k: fail.get(k) for k in ("error_class", "http_status", "binance_code", "binance_msg", "stage",
                                             "proxy_status", "endpoint", "attempts", "retryable", "detail")},
                    "retry_at_ms": now_ms() + int(delay * 1000) if fail.get("retryable") else None}
                if fail.get("retryable") and self.loop is not None:
                    self.loop.call_later(delay, self._requeue, s)
                return
            self.backfill[s] = {"state": "DONE", "since_ms": now_ms(), "error": None}
        except asyncio.CancelledError:
            raise
        except Exception as e:                        # noqa: BLE001 - visible in the scan panel
            self.backfill[s] = {"state": "ERROR", "since_ms": now_ms(), "error": repr(e)[:200]}

    def _requeue(self, s):
        if s in self.active and (self.backfill.get(s) or {}).get("state") == "ERROR" and s not in self.bf_queue:
            self.bf_queue[s] = {"priority": (1, 10**6), "queued_ms": now_ms()}
            self.backfill[s] = {**self.backfill[s], "state": "QUEUED"}
            self._pump()

    async def run(self, ready: asyncio.Event):
        self.loop = asyncio.get_running_loop()
        if self.held():                               # restart with open paper positions on scanned coins:
            try:                                      # their prices are needed now, not after the core backfill
                await self.apply()
            except Exception as e:                    # noqa: BLE001
                self.last_error = {"at_ms": now_ms(), "detail": repr(e)[:300]}
        await ready.wait()                            # core startup (exchangeInfo, BTC/ETH backfill) first
        self.waiting_core = False
        while not self.r.stop.is_set():
            try:
                await self.apply()
                self.last_error = None
            except Exception as e:                    # noqa: BLE001 - shown, retried
                self.last_error = {"at_ms": now_ms(), "detail": repr(e)[:300]}
            self.dirty.clear()
            try:
                await asyncio.wait_for(self.dirty.wait(), 60)
                await asyncio.sleep(float(getattr(self.sc, "change_debounce_s", 5) or 0))
            except asyncio.TimeoutError:
                pass

    def stop(self):
        for t in list(self.tasks.values()) + list(self.bf_tasks.values()):
            t.cancel()

    # ------------------------------------------------------------------- view
    def view(self, t=None):
        t = t or now_ms()
        eng = self.r.engine
        ranks = self.r.market.ranks()
        st = getattr(self.r, "settings", None)
        settings = st.all() if st is not None else {}
        by_sym = {}
        for sid, e in settings.items():
            for s in e["symbols"]:
                by_sym.setdefault(s, []).append({"strategy_id": sid, "active": e["active"]})
        held = self.held()
        rows = []
        for s in self.active:
            ss = eng.syms.get(s)
            lh = getattr(ss, "last_health", None) if ss is not None else None
            book = ss.book.status() if ss is not None else {}
            m, p = (ss.conn_market, ss.conn_public) if ss is not None else (None, None)
            rows.append({"symbol": s, "rank": (ranks.get(s) or {}).get("rank"),
                         "quote_volume_24h_usdt": (ranks.get(s) or {}).get("quote_volume_24h_usdt"),
                         "quality": lh[0] if lh else "NOT_YET_OBSERVED", "reasons": list(lh[1]) if lh else [],
                         "data_status": lh[2] if lh and len(lh) > 2 else None,
                         "book_state": book.get("state"), "last_close_bar_ms": max(ss.candles) if ss and ss.candles else None,
                         "connections": {c: (eng.conn_state.get(c) or {}).get("state", "unknown") for c in (m, p) if c},
                         "messages": {c: self.r.msg_count.get(c, 0) for c in (m, p) if c},
                         "backfill": self.backfill.get(s), "strategies": by_sym.get(s, []),
                         "kept_for_position": s in held})
        cnt = {}
        for r in rows:
            cnt[r["quality"]] = cnt.get(r["quality"], 0) + 1
        return {"now_ms": t, "enabled": self.enabled, "max_symbols": self.max_symbols(),
                "symbols_per_connection": self.per_conn(), "depth_speed": getattr(self.sc, "depth_speed", None),
                "core": list(self.core), "scanned": rows, "count": len(rows), "by_quality": cnt,
                "excluded": [{"symbol": s, "reason": r, "strategies": by_sym.get(s, [])}
                             for s, r in sorted(self.excluded.items())],
                "connections": len(self.tasks), "last_apply_ms": self.last_apply_ms, "last_error": self.last_error,
                "backfill_queue": self.queue_view(),
                "waiting_for_core": self.waiting_core and self.loop is not None,
                "universe": {"state": self.r.market.state(), "count": len(ranks),
                             "fetched_at_ms": self.r.market.fetched_at_ms},
                "raw_recording": bool(getattr(self.sc, "record_raw_streams", False)),
                "notes": ["Taranan coinler aynı Veri Ajanı kodunu kullanır (gerçek Binance public verisi); "
                          "veri yoksa sinyal/emir yok.",
                          "Haber kapsamı: yalnızca makro / piyasa geneli kaynaklar (NEWS_SCOPE_MACRO_ONLY); "
                          "coin'e özel haber taranmaz.",
                          "Bakım marjı kademeleri: KONSERVATİF VARSAYIM (scanner.default_liquidation_brackets).",
                          "Yüksek frekanslı ham akışlar diske yazılmaz -> bu coinler REPLAY ile yeniden oynatılamaz."
                          if not getattr(self.sc, "record_raw_streams", False) else
                          "Ham akışlar diske yazılıyor (çok yer kaplar)."]}
