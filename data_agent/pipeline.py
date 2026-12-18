"""Pipeline = raw recording + Engine + persistence.

Used unchanged by LIVE (recorder + SQLite) and REPLAY (no recorder, in-memory
storage).  Storage failures are made visible to the engine (STORAGE_FAILURE)
instead of being swallowed.
"""
from __future__ import annotations

from . import common as C
from .engine import Engine
from .normalize import Rec
from .rawstore import RawRecorder
from .storage import Storage, StorageError

DURABLE = ("bar_closed", "historical_backfill", "data_correction")
HF = ("ws.depth", "ws.aggTrade", "ws.bookTicker", "ws.markPrice")   # high-frequency stream channels
# channels whose packet-less messages of a SCANNED coin take the light agent path.  The open 15m kline is pushed
# every 250 ms per coin; on the full path every one of them rebuilt the orchestrator's state of ALL symbols
# (measured: 0.13 ms/message at 10 coins -> 0.68 ms at 100, ~40% of one core at 100 coins).  A message that
# produced a packet still takes the full path; bar packets are frozen in tick() which always runs it.
LIGHT = HF + ("ws.kline",)


class Pipeline:
    def __init__(self, cfg, engine: Engine, storage: Storage | None = None,
                 recorder: RawRecorder | None = None, listener=None, news=None):
        self.cfg, self.engine, self.storage, self.recorder = cfg, engine, storage, recorder
        self.news = news                               # optional news_agent.engine.NewsEngine
        self.strategy = None                           # optional strategy_agent.agent.StrategyAgent
        self.execution = None                          # optional execution_agent.agent.ExecutionAgent
        self.orchestrator = None                       # optional orchestrator.Orchestrator (owns agent calls)
        from .eventbus import EventBus                 # DATA-011: every record -> all subscribers (UI, notify, ...)
        self.bus = EventBus()
        self._listener = None
        self.listener = listener                       # geriye uyum: tek dinleyici = "listener" adlı sync abone
        self.last_seq = 0
        self.persist_errors = 0

    # ------------------------------------------------------------- restore
    def restore(self) -> dict:
        """Recover from checkpoints: load candles, mark already persisted packets."""
        info = {}
        if self.storage is None:
            return info
        for sym, st in self.engine.syms.items():
            cs = self.storage.load_candles(sym, self.cfg.storage.memory_klines)
            self.engine.seed_closed_candles(sym, cs)
            for ev, bo in self.storage.known_bars(sym):
                self.engine.mark_known(sym, ev, bo)
            info[sym] = {"candles_loaded": len(cs), "last_closed_bar": self.storage.last_closed_bar(sym)}
        ck = self.storage.get_checkpoint("ingest_seq", 0)
        info["ingest_seq"] = ck
        return info

    def restore_symbol(self, sym) -> dict:
        """Same as restore() for one symbol added later (top-100 scanner)."""
        if self.storage is None or sym not in self.engine.syms:
            return {}
        cs = self.storage.load_candles(sym, self.cfg.storage.memory_klines)
        self.engine.seed_closed_candles(sym, cs)
        for ev, bo in self.storage.known_bars(sym):
            self.engine.mark_known(sym, ev, bo)
        return {"candles_loaded": len(cs)}

    # --------------------------------------------------------------- ingest
    def _scan_hf(self, rec) -> bool:
        if rec.channel not in HF or rec.symbol is None:
            return False
        st = self.engine.syms.get(rec.symbol)
        return st is not None and st.scan

    def _light(self, rec) -> bool:
        # with the orchestrator (the live bot) every coin; without it (tools / strategy-only replays) only
        # scanned coins, as before - there the strategy's own quote-based simulation steps on every message
        if self.orchestrator is None:
            return self._scan_light(rec)
        return rec.channel in LIGHT and rec.symbol is not None and rec.symbol in self.engine.syms

    def _scan_light(self, rec) -> bool:
        if rec.channel not in LIGHT or rec.symbol is None:
            return False
        st = self.engine.syms.get(rec.symbol)
        return st is not None and st.scan

    def handle(self, rec: Rec) -> list[dict]:
        self.last_seq = max(self.last_seq, rec.seq)
        scan_hf = self._scan_hf(rec)
        sc = getattr(self.cfg, "scanner", None)
        record = not scan_hf or bool(getattr(sc, "record_raw_streams", False))
        if self.recorder is not None and rec.seq > 0 and record:
            try:
                self.recorder.write(rec)
            except OSError as e:
                self._storage_state(rec.recv_ms, False, str(e))
        pre = self._exec("before", rec.recv_ms)        # due simulated orders: state as of their due time
        if rec.channel.startswith("news."):
            if self.news is None:
                return pre
            orch = self.orchestrator
            pkts = orch.news_process(self.news.process, rec) if orch else self.news.process(rec)
            self._notify(pkts)
            if orch is not None:
                srec = orch.on_news(pkts, rec.recv_ms)
                self._notify(srec)
                pkts = pkts + srec
            elif self.strategy is not None:
                srec = []
                for p in pkts:
                    srec += self.strategy.on_news(p, rec.recv_ms)
                srec += self.strategy.on_time(rec.recv_ms)
                self._notify(srec)
                pkts = pkts + srec
            return pre + pkts + self._exec("after", rec.recv_ms)
        orch = self.orchestrator
        pkts = orch.data_process(self.engine.process, rec) if orch else self.engine.process(rec)
        self._persist(pkts, rec.recv_ms)
        self._persist_history(rec.recv_ms)
        ctx = self._news_contexts(pkts)
        if not pkts and self._light(rec):
            # a stream message (core or scanned coin) that produced no packet: time-based agent work
            # (risk / ranking / trailing marks / strategy on_time / state snapshot) is done at most every
            # 200 ms - by the ticker and by the first message after 200 ms; the execution agent still
            # steps on every message (stops / due fills on real prices).  Running all of it for every
            # bookTicker / aggTrade / depth message made the single consumer fall behind the streams
            # (measured: full queue, every feed STALE together).
            return pre + self._exec("after", rec.recv_ms, light=True)
        # OPT-003 A2: a record received slightly EARLIER than the engine clock (two receive queues, a tick already
        # moved the clock on) freezes packets due at the ENGINE time, not at its own receive time.  The agents get
        # that same time - with rec.recv_ms the packet's cutoff looked up to ~2 s 'in the future' (129 runs
        # 28.11-02.12, all 15m bars).  Never later than a time a record was actually received; the check stays.
        t_pk = max(rec.recv_ms, int(getattr(self.engine, "now_ms", 0) or 0)) if pkts else rec.recv_ms
        return pre + pkts + ctx + self._strategy(pkts, ctx, t_pk) + self._exec("after", t_pk)

    def tick(self, now_ms: int) -> list[dict]:
        pre = self._exec("before", now_ms)
        orch = self.orchestrator
        pkts = orch.data_tick(self.engine.tick, now_ms) if orch else self.engine.tick(now_ms)
        self._persist(pkts, now_ms)
        ctx = self._news_contexts(pkts)
        # ADIM4: the same A2 rule on the timer path - a record already moved the engine clock past this tick's time,
        # so packets frozen by engine.tick() carry the ENGINE time as cutoff; the agents get that time, not the older
        # tick time (else every such bar was CUTOFF_IN_FUTURE).  Never later than the engine clock; the check stays.
        t_pk = max(now_ms, int(getattr(self.engine, "now_ms", 0) or 0)) if pkts else now_ms
        return pre + pkts + ctx + self._strategy(pkts, ctx, t_pk) + self._exec("after", t_pk)

    def _exec(self, hook, t, light=False) -> list[dict]:
        if self.orchestrator is not None:
            out = self.orchestrator.after(t, light=True) if light and hook == "after" else \
                getattr(self.orchestrator, hook)(t)
            self._notify(out)
            return out
        if self.execution is None:
            return []
        out = getattr(self.execution, hook)(t)
        self._notify(out)
        return out

    def _strategy(self, pkts, ctxs, now_ms) -> list[dict]:
        """Strategy hook: history warms indicators only; bar_closed packets are evaluated with
        the news context of the same cutoff.  Data packets are not modified."""
        if self.orchestrator is not None:
            out = self.orchestrator.on_data(pkts, ctxs, now_ms)
            self._notify(out)
            return out
        if self.strategy is None:
            return []
        out = []
        by_snap = {c["data_snapshot_id"]: c for c in ctxs}
        for p in pkts:
            if p.get("event_type") not in ("bar_closed", "historical_backfill") or not p.get("candle"):
                continue
            live = p["event_type"] == "bar_closed"
            meta = {"data_snapshot_id": p["snapshot_id"], "decision_cutoff_ms": p.get("decision_cutoff_at_ms") or
                    p.get("available_at_ms"), "available_ms": p.get("available_at_ms"),
                    "news_snapshot_id": (by_snap.get(p["snapshot_id"]) or {}).get("news_snapshot_id"),
                    "live": live, "quality_state": (p.get("quality") or {}).get("state"),
                    "ohlc_invalid": "OHLC_INVALID" in ((p.get("quality") or {}).get("reason_codes") or [])}
            out += self.strategy.on_bar(p["symbol"], p["candle"], meta)
        out += self.strategy.on_time(now_ms)
        self._notify(out)
        return out

    def _news_contexts(self, pkts: list[dict]) -> list[dict]:
        """One immutable news context per bar_closed packet (same symbol and cutoff).
        The data packet itself is not modified."""
        if self.news is None:
            return []
        out = [self.news.context_for_bar(p) for p in pkts if p.get("event_type") == "bar_closed"]
        self._notify(out)
        return out

    @property
    def listener(self):
        return self._listener

    @listener.setter
    def listener(self, fn):
        """Eski arayüz: pipeline.listener = f  ->  veri yolunda "listener" adlı tek sync abone (değiştirilebilir)."""
        self.bus.unsubscribe("listener")
        self._listener = fn
        if fn is not None:
            self.bus.subscribe("listener", fn)

    def _notify(self, pkts):
        self.bus.publish(pkts)

    def _storage_state(self, now_ms: int, ok: bool, detail: str = "") -> None:
        if ok == (not self.engine.storage_failed):
            return
        self.engine.process(Rec(-1, "local", "sys.storage", None, now_ms,
                                payload={"state": "ok" if ok else "failed", "detail": detail}))

    def _persist(self, pkts: list[dict], now_ms: int) -> None:
        if not pkts:
            return
        batch = self.storage is not None and len(pkts) > 50
        if batch:
            try:
                self.storage.begin()
            except StorageError as e:
                batch = False
                self._storage_state(now_ms, False, str(e))
        try:
            self._persist_each(pkts, now_ms)
        finally:
            if batch:
                try:
                    self.storage.commit()
                except StorageError as e:
                    self.storage.rollback()
                    self._storage_state(now_ms, False, str(e))

    def _persist_each(self, pkts: list[dict], now_ms: int) -> None:
        for p in pkts:
            try:
                if self.storage is not None:
                    if p["event_type"] == "source_inconsistency":
                        self.storage.save_packet(p)
                    elif p["event_type"] in DURABLE:
                        st = self.engine.syms[p["symbol"]]
                        c = st.candles.get(p["bar_open_time_ms"]) or st.evicted.get(p["bar_open_time_ms"])
                        if c is not None:
                            self.storage.save_candle(p["symbol"], c, replace=p["event_type"] == "data_correction")
                        self.storage.save_packet(p)
                    if p["event_type"] in ("health_update", "bar_closed"):
                        self.storage.save_quality_event(p)
                    if p["event_type"] == "bar_closed":
                        self.storage.set_checkpoint(f"last_bar:{p['symbol']}", p["bar_open_time_ms"])
                        self.storage.set_checkpoint("ingest_seq", self.last_seq)
                self._storage_state(now_ms, True)
            except StorageError as e:
                self.persist_errors += 1
                self._storage_state(now_ms, False, str(e))
            if self.listener is not None:
                try:
                    self.listener(p)
                except Exception:
                    pass

    def _persist_history(self, now_ms: int) -> None:
        """Every closed history candle added in this step is stored, even when its packet already
        exists (repairs stores written by older versions).  INSERT OR IGNORE: never duplicated."""
        if self.storage is None:
            return
        touched = getattr(self.engine, "touched", None)
        for sym, st in (self.engine.syms.items() if touched is None else
                        [(x, self.engine.syms[x]) for x in sorted(touched) if x in self.engine.syms]):
            if not st.ingested:
                continue
            try:
                self.storage.begin()
                for bo in st.ingested:
                    c = st.candles.get(bo) or st.evicted.get(bo)
                    if c is not None:
                        self.storage.save_candle(sym, c)
                self.storage.commit()
            except StorageError as e:
                try:
                    self.storage.rollback()
                except StorageError:
                    pass
                self._storage_state(now_ms, False, str(e))

    def checkpoint(self) -> None:
        if self.storage is not None:
            try:
                self.storage.set_checkpoint("ingest_seq", self.last_seq)
            except StorageError as e:
                self._storage_state(self.engine.now_ms, False, str(e))
