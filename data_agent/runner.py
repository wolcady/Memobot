"""Live runner: Binance connections, pollers, backfill and action execution.

Only this module talks to the network.  Everything it receives is wrapped in a
raw record, written to disk first and then handed to the Pipeline, so a later
REPLAY sees exactly the same inputs.
"""
from __future__ import annotations

import asyncio
import json
import random
import time
import zlib

from . import common as C
from .engine import Engine
from .ingest import IngestQueue
from .loadmeter import LoadMeter, conn_kind
from .normalize import Rec, ws_to_rec
from .pipeline import Pipeline
from .rawstore import RawRecorder
from .metrics import METRICS
from .netdiag import backoff_s
from .rest import RateGate, RestClient, RestError, WEIGHTS, depth_weight, klines_weight
from .storage import Storage
from .ws import WSClient, WSClosed, WSError, WSHandshakeError

DAY_MS = 86_400_000
OI_HIST_DAYS = 29                                 # openInterestHist backfill depth (API keeps 30 days)


def now_ms() -> int:
    return int(time.time() * 1000)


KLINE_RETRIES = 4                                 # gap-repair kline fetch attempts (then re-requested later)


class _LocalSink:
    """run_ws_session target inside this process: records go to the ingest queue (or straight to the pipeline
    when there is no consumer - tests / tools)."""

    def __init__(self, runner, name):
        self.r, self.name = runner, name

    async def sys(self, channel, payload):
        await self.r.emit_sys(channel, payload)

    def sys_now(self, channel, payload):
        self.r.sys_rec(channel, payload)

    async def msg(self, text, t):
        r, name = self.r, self.name
        k = r.msg_count[name] = r.msg_count.get(name, 0) + 1
        r.conn_last_msg[name] = t
        if r.ingest is not None:
            await r.ingest.put(("ws", text, t, r._seq(), name))
        else:                                                     # no consumer (tests / tools)
            rec = ws_to_rec(text, t, r._seq(), name)
            if rec is not None:
                r.pipeline.handle(rec)
        return k

    def inc(self, metric, n=1):
        METRICS.inc(metric, n)

    def gauge(self, metric, value):
        METRICS.gauge(metric, value)

    def source_env(self):
        return self.r.source_env()

    def last_msg_ms(self):
        return self.r.conn_last_msg.get(self.name)

    def diag(self):
        """DATA-008: kopma anında bu sürecin durumu (yavaş okuyan istemci hipotezi için)."""
        t = METRICS.view("loop.")["timings"].get("loop.lag") or {}
        g = METRICS.view("gc.")["timings"].get("gc.gen2_pause") or {}
        return {"loop_lag_last_ms": t.get("last_ms"), "loop_lag_p95_ms": t.get("p95_recent_ms"),
                "gc_gen2_last_ms": g.get("last_ms")}


def apply_stream_update(streams: list[str], add, remove) -> tuple[list[str], list[str]]:
    """MQTP DATA-003: change a connection's stream list IN PLACE (the next reconnect URL uses it).  Returns the
    (added, removed) streams that were really new / present, in a stable order."""
    rm = [x for x in dict.fromkeys(remove or ()) if x in streams]
    for x in rm:
        streams.remove(x)
    have = set(streams)
    ad = [x for x in dict.fromkeys(add or ()) if x not in have]
    streams.extend(ad)
    return ad, rm


class ConnectBudget:
    """DATA-008: bu süreçteki WS bağlantı DENEMELERİ için kayan pencere sınırı.  Binance: IP başına 5 dk'da 300
    deneme; aşılırsa bağlantılar kesilir ve IP yasaklanabilir.  Varsayılan 100 / 5 dk / süreç (ana + ağ süreci = 200).
    Dolarsa en eski deneme pencereden çıkana kadar beklenir - bekleme kaydedilir, deneme atlanmaz."""

    def __init__(self, limit: int = 100, window_s: float = 300.0, clock=time.monotonic):
        self.limit, self.window, self.clock = max(1, int(limit)), float(window_s), clock
        self.times: list[float] = []
        self.waits = 0

    def wait_s(self) -> float:
        now = self.clock()
        self.times = [t for t in self.times if now - t < self.window]
        if len(self.times) < self.limit:
            return 0.0
        return self.window - (now - self.times[0]) + 0.01

    def take(self) -> None:
        self.times.append(self.clock())


CONNECT_BUDGET = ConnectBudget()


def next_backoff(prev: float, up_for_s: float | None, w) -> float:
    """DATA-008: geri çekilme yalnız bağlantı `stable_after_s` kadar AYAKTA kaldıysa başa döner.  DATA-001'de kopmalar
    saniyeler içinde art arda geliyordu (1-10 sn ayakta): eskiden her başarılı bağlanışta 1 sn'ye dönüyordu ->
    hızlı döngü.  Şimdi kısa ömürlü bağlantıda bekleme katlanarak büyür (üst sınır backoff_max_s)."""
    stable = float(getattr(w, "stable_after_s", 60.0) or 60.0)
    if up_for_s is not None and up_for_s >= stable:
        return float(w.backoff_initial_s)
    return min(max(prev, float(w.backoff_initial_s)) * 2, float(getattr(w, "backoff_max_s", 60.0)))


SUB_CHUNK = 100            # streams per SUBSCRIBE / UNSUBSCRIBE message
SUB_MIN_GAP_S = 0.25       # <= 4 control messages / s (Binance: <= 10 incoming messages / s per connection)


async def _control_sender(ws, control: asyncio.Queue, sink, name: str) -> None:
    """Send SUBSCRIBE / UNSUBSCRIBE for streams changed while connected (DATA-003).  The stream list itself was
    already changed in place, so after a reconnect the URL carries the full current set and nothing is lost."""
    mid = 0
    while True:
        method, params = await control.get()
        for i in range(0, len(params), SUB_CHUNK):
            mid += 1
            part = params[i:i + SUB_CHUNK]
            await ws.send_text(json.dumps({"method": method, "params": part, "id": mid}))
            sink.inc(f"ws.control.{method.lower()}")
            await sink.sys("sys.ws_subscription", {"conn": name, "method": method, "streams": part, "id": mid})
            await asyncio.sleep(SUB_MIN_GAP_S)


async def run_ws_session(name: str, base: str, streams: list[str], w, sink, stop,
                         control: asyncio.Queue | None = None) -> None:
    """One combined-stream connection, reconnecting until ``stop`` is set (or the task is cancelled).  The stream
    list is in the URL.  DATA-003: ``streams`` is owned by the caller and may be changed IN PLACE while the
    connection is up (apply_stream_update); the matching SUBSCRIBE / UNSUBSCRIBE messages arrive on ``control`` and
    are sent rate-limited on the live connection - a coin change no longer restarts the connection (all its other
    coins kept their streams and order books).  While disconnected the queue is emptied at the next connect: the
    URL already has the current set.  Ping frames are
    answered in WSClient.recv; the connection is renewed before Binance's 24 h limit at a per-connection random time
    (jitter: connections are not all renewed together); reconnects use capped exponential back-off with jitter.
    ``sink`` receives the frames and the state records (this process: _LocalSink; network process: feedproc)."""
    backoff = w.backoff_initial_s
    budget = CONNECT_BUDGET
    budget.limit = int(getattr(w, "max_connects_per_5m", budget.limit) or budget.limit)
    while not stop.is_set():
        wait = budget.wait_s()
        if wait > 0:                               # DATA-008: IP bağlantı sınırına yaklaşma
            budget.waits += 1
            sink.inc("ws.connect_budget_waits")
            await sink.sys("sys.error", {"kind": "ws_connect_budget_wait", "conn": name, "wait_s": round(wait, 1)})
            await asyncio.sleep(wait)
            continue
        budget.take()
        url = f"{base}/stream?streams={'/'.join(streams)}"
        ws = WSClient(url, w.max_message_bytes)
        detail, diag, connected, sender, started = None, None, False, None, None
        life = float(w.proactive_reconnect_s) - random.uniform(0, float(getattr(w, "proactive_reconnect_jitter_s", 0)))
        try:
            await ws.connect()
            connected = True
            await sink.sys("sys.ws_state", {"conn": name, "state": "up", "url": base,
                                            "streams": len(streams), "source_env": sink.source_env()})
            started = last_yield = time.monotonic()
            sink.inc(f"ws.connects.{'scan' if name.startswith('scan') else name}")
            sink.inc(f"ws.conn.{name}.connects")
            if control is not None:
                while not control.empty():          # the URL already holds every change made while disconnected
                    control.get_nowait()
                sender = asyncio.ensure_future(_control_sender(ws, control, sink, name))
            while not stop.is_set():
                if time.monotonic() - started > life:
                    detail = "proactive reconnect before the 24h connection limit"
                    break
                text = await asyncio.wait_for(ws.recv(), timeout=w.stall_timeout_s)
                if text.startswith('{"error"'):             # DATA-003: control message refused -> visible, not silent
                    await sink.sys("sys.error", {"kind": "ws_subscription_error", "conn": name, "detail": text[:300]})
                k = await sink.msg(text, now_ms())
                # recv() returns without suspending while the socket buffer holds data: under a
                # burst one connection could keep the event loop for itself (UI requests, other
                # streams and timers would wait).  Yield at least every 20 ms.
                if time.monotonic() - last_yield > 0.02:
                    if k % 50 == 0:
                        sink.gauge(f"ws.buffer_bytes.{name}", len(getattr(ws.reader, "_buffer", b"") or b""))
                    await asyncio.sleep(0)
                    last_yield = time.monotonic()
        except asyncio.CancelledError:             # DATA-001: planned stop/restart (e.g. scan coin set changed)
            detail = "cancelled (planned restart: stream set changed or shutdown)"
            diag = {"stage": "cancelled", "detail": detail}
            raise
        except asyncio.TimeoutError:
            detail = f"no data for {w.stall_timeout_s}s (stalled)"
            diag = {"stage": "timeout", "detail": detail, "proxy_status": None, "http_status": None}
        except WSError as e:                       # includes handshake and close errors
            detail = str(e)
            diag = {**e.to_payload(), "close_code": getattr(e, "close_code", None)}
            if not connected:
                await sink.sys("sys.error", {"kind": "source_unavailable", "endpoint": base,
                                             "conn": name, "source_env": sink.source_env(), **diag})
        except Exception as e:                     # noqa: BLE001 - anything NOT anticipated above (a parsing edge
            # case, a bug in the sink's own message handling, ...) must never be allowed to silently end this
            # function: with no caller supervising these tasks, an uncaught exception here kills the connection's
            # task for good - it is never retried, the connection just stays down (production: scan1/scan3/scan4
            # stuck down for a full day, 22-23.12.2026, while scan2 reconnected normally after its own drops).
            # Treat it exactly like any other connection failure: log it (visibly, with the real exception so it's
            # diagnosable - unlike a network drop this is never expected to repeat identically forever) and let the
            # normal backoff+retry loop below continue, instead of letting the task die.
            detail = f"{type(e).__name__}: {e}"
            diag = {"stage": "internal_error", "detail": detail, "proxy_status": None, "http_status": None}
            await sink.sys("sys.error", {"kind": "internal_error", "endpoint": base, "conn": name,
                                         "source_env": sink.source_env(), **diag})
        finally:
            if sender is not None:
                sender.cancel()
            await ws.close()
            if connected:
                sink.inc(f"ws.disconnects.{'scan' if name.startswith('scan') else name}")
                sink.inc(f"ws.conn.{name}.disconnects")
            up_for = time.monotonic() - started if started is not None else None
            if detail and detail.startswith("proactive"):
                up_for = None                       # planned renewal: reconnect at the initial back-off
                backoff = w.backoff_initial_s
            else:
                backoff = next_backoff(backoff, up_for, w)
            host = getattr(sink, "diag", None)
            try:
                await sink.sys("sys.ws_state", {"conn": name, "state": "down", "detail": detail,
                                                "diag": diag, "was_connected": connected,
                                                "close_code": (diag or {}).get("close_code"),
                                                "last_msg_ms": sink.last_msg_ms(), "next_backoff_s": backoff,
                                                "host": host() if callable(host) else None})
            except asyncio.CancelledError:
                sink.sys_now("sys.ws_state", {"conn": name, "state": "down", "detail": detail or "cancelled",
                                              "diag": diag, "was_connected": connected})
                raise
        if stop.is_set():
            return
        await asyncio.sleep(backoff * random.uniform(0.5, 1.0) + random.uniform(0, backoff * 0.3))


GC_GEN2_OFF = 10 ** 9          # otomatik tam toplama fiilen kapalı (zamanlanmış olan çalışır)
INTERVAL_S = 900


def gc_scheduled(cfg) -> bool:
    return str(getattr(getattr(cfg, "performance", None), "gc_mode", "scheduled")) == "scheduled"


class LiveRunner:
    def __init__(self, cfg):
        import os
        self.cfg = cfg
        root = cfg.storage.dir
        os.makedirs(root, exist_ok=True)
        perf = getattr(cfg, "performance", None)
        from . import sqlite_tune
        sqlite_tune.configure(perf)                   # before any store is opened
        win = int(getattr(perf, "agent_record_window", 5000) or 5000)
        from coordinator.agent import StrategyCoordinator
        from execution_agent.agent import ExecutionAgent
        from orchestrator.orchestrator import Orchestrator
        from risk_agent.manager import RiskManager
        from strategy_agent.agent import StrategyAgent
        for cls in (Orchestrator, RiskManager, ExecutionAgent, StrategyAgent, StrategyCoordinator):
            cls.records_max = max(1000, win)
        self.storage = Storage(os.path.join(root, "agent.db"))
        base_seq = int(self.storage.get_checkpoint("ingest_seq", 0)) + 10_000   # skip any lost tail
        from .sharded import make_engine
        # DATA-011: performance.data_workers (0 = tek motor); process taşımasında işçiler kendi ham kayıt dosyalarına yazar
        self.engine = make_engine(cfg, "LIVE", seq_base=base_seq, source_env=self.source_env_static(cfg),
                                  raw_root=os.path.join(root, "raw"))
        # compression + file writes on the recorder's own thread (the line itself is built here, at write time)
        self.recorder = RawRecorder(os.path.join(root, "raw"), cfg.storage.raw_rotate_s,
                                    cfg.storage.raw_rotate_bytes, start_seq=base_seq + 1,
                                    background=bool(getattr(perf, "raw_writer_thread", True)))
        self.load = LoadMeter()                      # live CPU measurement of the data flow (observability only)
        self.feed = None                             # network process (feedproc.FeedProcess), started in run()
        self.feed_error = None
        self.pipeline = Pipeline(cfg, self.engine, self.storage, self.recorder)
        if hasattr(self.engine, "check_workers"):
            self.engine.on_worker_restart = self._on_worker_restart
        self.news_runner = None
        self.sentiment, self.sentiment_error = None, None
        if getattr(cfg, "news", None) is not None and cfg.news.enabled:
            from news_agent.engine import NewsEngine
            from news_agent.store import NewsStore
            self.news_store = NewsStore(os.path.join(root, "news.db"))
            self.pipeline.news = NewsEngine(cfg, "LIVE", self.news_store)
            self.news_restore_info = self.pipeline.news.restore()
        rc = cfg.rest
        self.gate = RateGate(rc.default_weight_limit_1m, rc.weight_budget_ratio,
                             source="config rest.default_weight_limit_1m (exchangeInfo rateLimits henüz alınmadı)")
        self.rest = RestClient(rc.base_url, rc.timeout_s, self.gate, int(getattr(rc, "max_concurrent_requests", 8)))
        self.ingest: IngestQueue | None = None       # WS reader -> processing hand-off (created in run())
        self.err_by: dict = {}                       # (endpoint, symbol) -> last RestError (never secrets)
        self.sl_cache: dict = {}                     # symbol-less endpoint -> monotonic time of last success
        self.conn_last_msg: dict = {}                # connection -> receive time of its last message (ms)
        self.snap_fail: dict = {}                    # symbol -> consecutive snapshot failures (back-off)
        self.agg_skipped: dict = {}                  # symbol -> aggTrade repairs NOT requested (config)
        self.backfill_fail: dict = {}                # symbol -> last failed history load (shown per symbol)
        self.envcov = None
        if getattr(cfg, "binance_link", None) is not None and getattr(cfg, "market_data", None) is not None:
            from .envcov import OrderEnvCoverage                 # Demo exchangeInfo: per-symbol order env coverage
            self.envcov = OrderEnvCoverage(self)
        self.stop = asyncio.Event()
        self.tasks: list[asyncio.Task] = []
        self.deferred: list[dict] = []
        self.inflight: set = set()
        self.snapshot_cooldown: dict[str, float] = {}
        self.started_ms = now_ms()
        self.msg_count: dict[str, int] = {}
        self.core_ready = asyncio.Event()
        self.scan = None
        self.s11 = None
        self.restore_info = self.pipeline.restore()
        self.settings = None
        self.link = None
        self.coordinator = None
        from memobot.market import MarketService          # chart list (top-100) + chart candles, public REST
        self.market = MarketService(self.rest, root, cfg.symbols)
        self.backtest = None
        self.optimizer = None
        self.cloud = None
        self.tuner = None
        self.paper_archive = None
        if getattr(cfg, "strategy", None) is not None and cfg.strategy.enabled:
            from strategy_agent.agent import StrategyAgent
            from strategy_agent.store import StrategyStore
            self.strategy_store = StrategyStore(os.path.join(root, "strategy.db"))
            self.risk = None
            if getattr(cfg, "risk", None) is not None and cfg.risk.enabled:
                from risk_agent.manager import RiskManager
                self.risk_store = StrategyStore(os.path.join(root, "risk.db"))
                # BINANCE DEMO ledger: its own run id, so old PAPER risk state stays as history and is never active;
                # user-edited limits (Risk Paneli → Risk Ayarları) in data/risk_limits.json (new entries only)
                self.risk = RiskManager(cfg, "LIVE", run_id="binance-demo-risk", data=self.engine, store=self.risk_store,
                                        limits_path=os.path.join(root, "risk_limits.json"), exec_mode="BINANCE_DEMO")
            self.execution = None
            self.orchestrator = None
            if getattr(getattr(cfg, "orchestrator", None), "enabled", False) and self.risk is not None \
                    and getattr(getattr(cfg, "execution", None), "enabled", False):
                from execution_agent.store import ExecutionStore
                from orchestrator.build import build_stack
                self.execution_store = ExecutionStore(os.path.join(root, "exec.db"))
                stores = {"risk": self.risk_store, "strategy": self.strategy_store,
                          "exec": self.execution_store,
                          "orchestrator": StrategyStore(os.path.join(root, "orchestrator.db")),
                          "coordinator": StrategyStore(os.path.join(root, "coordinator.db"))}
                # BINANCE_DEMO: live public data for decisions; orders, fills and stops on the Binance Demo account only
                # (PAPER execution is off; the backtest keeps its own isolated simulator).  Config must say so.
                if getattr(cfg.strategy, "engine", "LEGACY") == "SUITE10":
                    from strategy_agent.suite.settings import SettingsStore
                    self.settings = SettingsStore(os.path.join(root, cfg.strategy.settings_file), cfg.symbols,
                                                  universe=self.market.universe_set)
                self.orchestrator = build_stack(cfg, "BINANCE_DEMO", self.engine, self.pipeline.news, stores,
                                                restore_ms=now_ms(), risk=self.risk, settings=self.settings,
                                                data_dir=root)
                self.coordinator = self.orchestrator.coordinator
                self.risk, self.execution = self.orchestrator.risk, self.orchestrator.execution
                from memobot.paper_archive import load_archive
                self.paper_archive = load_archive(cfg, self.execution_store)      # read-only history (old PAPER)
                # common trailing stop: settings persisted next to the other UI settings; ATR history from the
                # local verified candle store after a restart (the open position's trail state is in exec.db)
                from risk_agent.trailing import TrailingSettings
                tcfg = getattr(cfg, "trailing_stop", None)
                tsd = {k: getattr(tcfg, k) for k in ("enabled", "activation_r", "atr_mult", "atr_period",
                                                     "management_interval") if tcfg is not None and hasattr(tcfg, k)}
                self.trailing_settings = TrailingSettings(tsd, os.path.join(
                    root, getattr(tcfg, "settings_file", None) or "trailing_stop.json"))
                self.risk.trailing.settings = self.trailing_settings
                self.risk.trailing.loader = self.storage.load_candles
                if self.settings is not None:
                    from memobot.backtest_service import BacktestService
                    self.backtest = BacktestService(cfg, self.rest, self.storage, self.engine, self.settings, root,
                                                    universe=self.market.universe_set, trailing=self.trailing_settings)
                    if self.coordinator is not None:
                        self.backtest.on_done = lambda: self.coordinator.refresh_scores(now_ms())
                    # OPT-OTO: Otomatik Backtest / Parametre Optimizasyonu - tamamen katkısal, backtest servisinin
                    # etrafına sarılır; canlı/demo akışını veya normal Backtest Laboratuvarı'nı etkilemez
                    from memobot.optimizer_service import OptimizerService
                    self.optimizer = OptimizerService(self.backtest, root)
                    from memobot.cloud_sync import CloudSync
                    self.cloud = CloudSync(root, self.optimizer.dir)
                    from memobot.tuner import Tuner
                    self.tuner = Tuner(root, self.backtest, self.settings, self.cloud)
                    self.cloud.on_import = self.tuner.process          # adım 2: kapılar -> Backtest ayarı -> onay
                    self.cloud.baseline_fn = self.tuner.baseline_params
                self.pipeline.orchestrator = self.orchestrator
                self.pipeline.strategy = self.orchestrator.strategy
                for sym in cfg.symbols:
                    self.pipeline.strategy.warm(sym, self.storage.load_candles(sym, self.warm_bars()))
                if self.settings is not None:
                    from memobot.s11_service import S11Service       # Strategy 11: own 1m feed + 10-minute clock
                    self.s11 = S11Service(self)
                    from memobot.scan import ScanManager
                    self.scan = ScanManager(self)
                    self.settings.listeners.append(self.scan.mark_dirty)
                    self.market.listeners.append(self.scan.mark_dirty)
            elif getattr(cfg, "execution", None) is not None and cfg.execution.enabled:
                # PAPER execution is off.  Binance Demo execution runs only under the Orchestrator (Risk approval,
                # trailing, reconciliation); without it no order is produced.
                self.execution = None
            if self.orchestrator is None:
                self.pipeline.strategy = StrategyAgent(cfg, "LIVE", news=self.pipeline.news, data=self.engine,
                                                       store=self.strategy_store, fill_model="quotes", risk=self.risk,
                                                       execution=self.execution)
                if self.execution is None:
                    self.pipeline.strategy.restore_positions()
                for sym in cfg.symbols:             # warm indicators from stored closed candles (no signals)
                    self.pipeline.strategy.warm(sym, self.storage.load_candles(sym, cfg.strategy.warmup_bars + 100))

    async def _score_loop(self):
        """Strategy quality scores: recomputed periodically (and after each backtest) - persisted."""
        period = max(60, int(getattr(self.cfg.coordinator.scoring, "refresh_minutes", 10)) * 60)
        while not self.stop.is_set():
            try:
                if hasattr(self.coordinator, "preload_backtests"):
                    await asyncio.to_thread(self.coordinator.preload_backtests)   # big JSON parsing off the loop
                self.coordinator.refresh_scores(now_ms())
            except Exception as e:                     # noqa: BLE001 - visible as DEGRADED, entries fail closed
                self.coordinator.score_meta = {"computed_at_ms": now_ms(), "source": None, "files": 0,
                                               "problems": [f"SCORE_REFRESH_ERROR:{type(e).__name__}"]}
                self.coordinator.scores = {}
            try:
                await asyncio.wait_for(self.stop.wait(), period)
            except asyncio.TimeoutError:
                pass

    def attach_link(self):
        """Binance Bağlantısı (salt okunur testler, şifreli anahtar). Always starts in PAPER."""
        from binance_link.service import LinkService
        self.link = LinkService(self.cfg, self.cfg.storage.dir, risk=getattr(self, "risk", None),
                                execution=getattr(self, "execution", None))
        ex = getattr(self, "execution", None)
        if ex is not None and getattr(ex, "mode", None) == "BINANCE_DEMO":
            self.link.testnet.primary = True                            # the only executor (PAPER is off)
            ex.exchange = self.link.testnet                             # exchange adapter boundary
            # per-symbol commission rates of the demo account: read for the followed symbols, used by estimates
            self.link.testnet.fee_symbols = lambda: list(self.engine.syms)
            rk = getattr(self, "risk", None)
            if rk is not None:
                rk.fee_rate_fn = self.link.testnet.taker_rate
        return self.link

    # ------------------------------------------------------------- helpers
    def warm_bars(self) -> int:
        st = self.pipeline.strategy
        need = st.warm_need() if st is not None and hasattr(st, "warm_need") else 0
        return max(self.cfg.strategy.warmup_bars + 100, need)

    def _seq(self) -> int:
        return self.recorder.next_seq()

    def sys_rec(self, channel: str, payload: dict, symbol: str | None = None) -> None:
        rec = Rec(self._seq(), "local", channel, symbol, now_ms(), payload=payload,
                  payload_text=json.dumps(payload))
        self.pipeline.handle(rec)

    def ingest_rest(self, channel: str, symbol, data, text, send_ms, recv_ms, meta=None) -> None:
        ev = data.get("E") if isinstance(data, dict) else None
        tr = data.get("T") if isinstance(data, dict) else None
        sid = data.get("lastUpdateId") if isinstance(data, dict) else None
        rec = Rec(self._seq(), "binance_usdm_rest", channel, symbol, recv_ms, ev, tr, sid, data, text,
                  {**(meta or {}), "send_ms": send_ms, "recv_ms": recv_ms})
        self.pipeline.handle(rec)

    def on_error(self, e: RestError, endpoint: str, symbol=None) -> None:
        self.err_by[(endpoint, symbol)] = e
        METRICS.inc(f"rest.errors.{e.error_class}")
        self.sys_rec("sys.error", {**e.to_payload(), "endpoint": endpoint, "source_env": self.source_env()}, symbol)

    def _on_worker_restart(self, w: int, symbols: list) -> None:
        """DATA-011: veri işçisi yeniden başladı -> geçmişi tohumla, o işçinin bağlantılarını yeniden aç, kaydet."""
        for s in symbols:
            try:
                self.pipeline.restore_symbol(s)
            except Exception:                         # noqa: BLE001 - bir sembolün geçmişi okunamadı: motor onarır
                pass
        reg = self.__dict__.get("_ws_worker", {})
        wp = self.engine.engines[w]
        for name, (tok, p, streams) in list(reg.items()):
            if p is wp:
                base = self.cfg.ws.market_url if "market" in name else self.cfg.ws.public_url
                wp.ws("start", name, base, list(streams))
        METRICS.inc("data_worker.restarts")
        self.sys_rec("sys.error", {"kind": "data_worker_restart", "worker": w, "symbols": len(symbols)})

    @staticmethod
    def source_env_static(cfg) -> str:
        return str(getattr(getattr(cfg, "market_data", None), "source_environment", "UNSPECIFIED"))

    def source_env(self) -> str:
        return str(getattr(getattr(self.cfg, "market_data", None), "source_environment", "UNSPECIFIED"))

    def group(self, name: str):
        """(name, requests, window_s) of a per-endpoint request window from config rest.endpoint_limits."""
        g = getattr(getattr(self.cfg.rest, "endpoint_limits", None), name, None)
        if g is None:
            return None
        return (name, int(g.requests), float(g.window_s))

    def retry_delay(self, attempt: int) -> float:
        rc = self.cfg.rest
        return backoff_s(attempt, float(getattr(rc, "retry_base_s", 1.0)), float(getattr(rc, "retry_cap_s", 60.0))) \
            * random.uniform(0.75, 1.25)                                             # capped exponential + jitter

    def last_err(self, endpoint: str, symbol=None):
        return getattr(self, "err_by", {}).get((endpoint, symbol))

    async def call_cached(self, channel, path, params=None, symbol=None, weight=1, group=None, meta=None) -> bool:
        """Symbol-less endpoints (fundingInfo, exchangeInfo) are requested once per TTL (config
        rest.symbolless_cache_s), not once per symbol: the same answer is not fetched again."""
        ttl = ((self.cfg.raw.get("rest") or {}).get("symbolless_cache_s") or {}).get(path) \
            if hasattr(self.cfg, "raw") else None
        t = time.monotonic()
        last = self.sl_cache.get(path)
        if ttl and last is not None and t - last < float(ttl):
            METRICS.inc("rest.dedup_skipped")
            return True
        ok = await self.call(channel, path, params, symbol, weight, group, meta)
        if ok:
            self.sl_cache[path] = time.monotonic()
        return ok

    def ingest_chunk(self) -> int:
        return max(10, int(getattr(getattr(self.cfg, "performance", None), "ingest_chunk_bars", 100) or 100))

    async def call(self, channel, path, params=None, symbol=None, weight=1, group=None, meta=None) -> bool:
        try:
            data, text, send_ms, recv_ms = await self.rest.get(path, params, weight, group)
        except RestError as e:
            self.on_error(e, path, symbol)
            return False
        n = self.ingest_chunk()
        if channel == "rest.klines" and isinstance(data, list) and len(data) > n:
            # a 1500-bar page runs every bar through features + all strategies: split it so the
            # event loop (live streams, UI requests) is never blocked for the whole page
            for i in range(0, len(data), n):
                part = data[i:i + n]
                self.ingest_rest(channel, symbol, part, json.dumps(part), send_ms, recv_ms,
                                 {**(meta or {}), "page_part": [i, len(data)]})
                await asyncio.sleep(0)
            return True
        self.ingest_rest(channel, symbol, data, text, send_ms, recv_ms, meta)
        return True

    # ----------------------------------------------------------- websocket
    def streams(self):
        c = self.cfg
        market, public = [], []
        for s in c.symbols:
            l = s.lower()
            market += [f"{l}@kline_{C.INTERVAL}", f"{l}@aggTrade", f"{l}@markPrice@1s"]
            public += [f"{l}@bookTicker", f"{l}@depth@100ms"]
        if getattr(getattr(c, "market_data", None), "liquidations", True):
            market.append("!forceOrder@arr")         # DATA-010: tüm piyasa likidasyonları tek akışta (/market)
        return {"market": (c.ws.market_url, market), "public": (c.ws.public_url, public)}

    async def emit_sys(self, channel: str, payload: dict, symbol: str | None = None) -> None:
        """A system record that must stay in arrival order with the queued WS messages (connection up/down)."""
        if self.ingest is None:
            self.sys_rec(channel, payload, symbol)
            return
        t = now_ms()
        rec = Rec(self._seq(), "local", channel, symbol, t, payload=payload, payload_text=json.dumps(payload))
        await self.ingest.put(("rec", rec, t, rec.seq, None))

    def _consume(self, item) -> None:
        """Process one queued record (arrival order) and account its processing time to its source / stream."""
        kind, payload, recv_ms, seq, conn = item
        t0 = time.perf_counter_ns()
        ch = "?"
        try:
            if kind == "ws":
                rec = ws_to_rec(payload, recv_ms, seq, conn)
            else:
                rec = payload
            if rec is not None:
                ch = rec.channel
                self.pipeline.handle(rec)
                if seq % 50 == 0 and rec.event_ms and ch.startswith("ws."):     # sampled source -> processed delay
                    METRICS.timing("ws.delay_event_to_processed", now_ms() - rec.event_ms)
        except Exception as e:                    # noqa: BLE001 - one bad record never stops the consumer
            METRICS.inc("ingest.errors")
            self.sys_rec("sys.error", {"kind": "ingest_exception", "detail": repr(e)[:300], "conn": conn})
        self.load.add(conn_kind(conn), ch, time.perf_counter_ns() - t0)
        self.ingest.done(recv_ms)
        if seq % 200 == 0:
            METRICS.timing("ingest.processing_delay", max(0, now_ms() - recv_ms))

    async def ingest_loop(self) -> None:
        """The single consumer: parse + pipeline (engine, features, strategies at bar close) in arrival order.
        Records already waiting are taken in one pass (no await per record); the loop is still handed back to
        the other tasks at least every 20 ms."""
        q = self.ingest
        raw = q.q
        while not self.stop.is_set():
            self._consume(await q.get())
            t_end = time.monotonic() + 0.02
            while raw.qsize() and time.monotonic() < t_end:
                self._consume(raw.get_nowait())
            if raw.qsize():
                METRICS.inc("ingest.yield_with_backlog")
                await asyncio.sleep(0)

    async def ws_loop(self, name: str, base: str, streams: list[str]) -> None:
        """One combined-stream connection.  With the network process on (performance.feed_process) the connection
        is read there (TLS, frames, JSON) and its records arrive here in order; otherwise it is read in this
        process.  The connection logic is the same function in both places (run_ws_session)."""
        wp = getattr(self.engine, "worker_for_conn", None)
        wp = wp(name) if wp is not None else None
        if wp is not None:
            # DATA-011: bu bağlantıyı veri işçisi okur ve uygular; ana süreç yalnız başlatır / durdurur
            tok = object()
            reg = self.__dict__.setdefault("_ws_worker", {})
            reg[name] = (tok, wp, list(streams))
            wp.ws("start", name, base, list(streams))
            try:
                await self.stop.wait()
            finally:
                if reg.get(name, (None,))[0] is tok:
                    reg.pop(name, None)
                    try:
                        wp.ws("stop", name)
                    except (OSError, EOFError, ValueError):
                        pass
            return
        feed = getattr(self, "feed", None)
        if feed is not None and feed.handles(name):
            await feed.run_conn(name, base, streams)
            return
        lst, ctl = list(streams), asyncio.Queue()
        reg = self.__dict__.setdefault("_ws_live", {})
        tok = object()
        reg[name] = (tok, lst, ctl)
        try:
            await run_ws_session(name, base, lst, self.cfg.ws, _LocalSink(self, name), self.stop, ctl)
        finally:
            if reg.get(name, (None,))[0] is tok:
                reg.pop(name, None)

    def ws_update(self, name: str, add, remove) -> bool:
        """DATA-003: change the streams of a running connection without reconnecting.  False when the connection
        is not running here (the caller then starts / restarts it)."""
        wk = self.__dict__.get("_ws_worker", {}).get(name)
        if wk is not None:                              # DATA-011: bağlantı veri işçisinde
            _tok, wp, lst = wk
            ad, rm = apply_stream_update(lst, add, remove)
            if ad or rm:
                wp.ws("update", name, ad, rm)
            return True
        feed = getattr(self, "feed", None)
        if feed is not None and feed.handles(name):
            return feed.update(name, add, remove)
        cur = self.__dict__.get("_ws_live", {}).get(name)
        if cur is None:
            return False
        _tok, lst, ctl = cur
        ad, rm = apply_stream_update(lst, add, remove)
        if rm:
            ctl.put_nowait(("UNSUBSCRIBE", rm))
        if ad:
            ctl.put_nowait(("SUBSCRIBE", ad))
        return True

    # ------------------------------------------------------------- startup
    async def startup(self) -> None:
        await self.sync_time()
        await self.call("rest.exchangeInfo", "/fapi/v1/exchangeInfo", weight=1)
        self.apply_weight_limit()
        fails = await asyncio.gather(*[self.backfill(s) for s in self.cfg.symbols])
        self.core_ready.set()
        for s, f in zip(self.cfg.symbols, fails):          # a failed core history load is retried slowly, visibly
            if f is not None and f.get("retryable"):
                self.tasks.append(asyncio.create_task(self._backfill_later(s)))

    def apply_weight_limit(self) -> None:
        wl = self.engine.weight_limit
        if wl and wl[1] == "MINUTE":
            self.gate.set_limit(wl[0] // max(1, wl[2] or 1), self.cfg.rest.weight_budget_ratio,
                                source=f"exchangeInfo rateLimits REQUEST_WEIGHT {wl[0]}/{wl[2] or 1} {wl[1]}")

    async def _backfill_later(self, sym: str) -> None:
        while not self.stop.is_set():
            await asyncio.sleep(float(getattr(self.cfg.rest, "backfill_pass_delay_s", 300)))
            f = await self.backfill(sym)
            if f is None or not f.get("retryable"):
                return

    async def sync_time(self) -> None:
        probe = getattr(self.rest, "time_probe", None)
        if probe is not None:
            try:
                data, text, send_ms, recv_ms = await probe()
                self.ingest_rest("rest.time", None, data, text, send_ms, recv_ms, {"probe": "keepalive"})
                return
            except Exception:                         # noqa: BLE001 - ölçüm olmadı: eski yönteme dön (hata orada sayılır)
                pass
        await self.call("rest.time", "/fapi/v1/time", weight=1)

    async def backfill(self, sym: str, days=None, archive=None) -> None:
        """History: Binance Public Data archive first (if enabled), REST klines for the
        periods the archive does not have (yet).  Nothing is synthesised for gaps.
        days / archive: scanned coins use their own (smaller) history and REST only."""
        last = self.storage.last_closed_bar(sym)
        now = now_ms()
        days = self.cfg.history_days if days is None else days
        archive = self.cfg.archive.enabled if archive is None else archive
        floor = C.align_bar_open(now - days * DAY_MS)
        start = max(floor, (last + C.INTERVAL_MS) if last is not None else floor)
        end = C.align_bar_open(now)                         # bars before this one are closed
        if last is not None:
            # holes inside the stored window (e.g. written by an older version) are fetched again;
            # already known bars are idempotent, nothing is synthesised for real exchange gaps
            have = self.storage.count_candles_between(sym, floor, last + C.INTERVAL_MS)
            if have < (last + C.INTERVAL_MS - floor) // C.INTERVAL_MS:
                start = floor
        ranges = [(start, end)]
        if archive and end > start:
            ranges = await self.load_archive(sym, start, end)
        for lo, hi in ranges:
            fail = await self.rest_fill(sym, lo, hi)
            if fail is not None:
                # history incomplete: NOT marked done (the symbol stays INSUFFICIENT_HISTORY / its own error),
                # the other symbols are not affected; nothing is synthesised for the missing range
                fail = {**fail, "range": [lo, hi], "at_ms": now_ms()}
                self.backfill_fail[sym] = fail
                self.sys_rec("sys.backfill_state", {"state": "FAILED", **fail}, sym)
                return fail
        if self.stop.is_set():
            return None
        self.backfill_fail.pop(sym, None)
        self.sys_rec("sys.backfill_state", {"state": "DONE", "source": "binance_usdm_rest /fapi/v1/klines"
                                            + (" + binance_public_data" if archive else ""),
                                            "range": [floor, end]}, sym)
        rec = Rec(self._seq(), "local", "rest.klines", sym, now_ms(), payload=[], payload_text="[]",
                  meta={"final": True, "backfill": True, "send_ms": now_ms()})
        self.pipeline.handle(rec)
        strat = self.pipeline.strategy
        if strat is not None and hasattr(strat, "rewarm_if_cold"):
            strat.rewarm_if_cold(sym, self.storage.load_candles(sym, self.warm_bars()))
        await self.initial_derivatives(sym, days)
        return None

    async def load_archive(self, sym: str, start: int, end: int) -> list:
        from functools import partial
        from .archive import candle_row, http_fetch, load_range
        fetch = partial(http_fetch, timeout=self.cfg.archive.timeout_s)
        res = await asyncio.to_thread(load_range, self.cfg, sym, start, end, now_ms(), fetch)
        rows = [candle_row(c) for c in res["candles"]]
        t = now_ms()
        n = self.ingest_chunk()
        for i in range(0, len(rows), n):
            chunk = rows[i:i + n]
            self.pipeline.handle(Rec(self._seq(), "binance_public_data", "archive.klines", sym, t,
                                     payload=chunk, payload_text=json.dumps(chunk),
                                     meta={"backfill": True, "archive": True}))
            await asyncio.sleep(0)                   # let live streams / UI requests run in between
        man = {"manifest": res["manifest"], "rest_ranges": res["rest_ranges"]}
        self.pipeline.handle(Rec(self._seq(), "binance_public_data", "archive.manifest", sym, t,
                                 payload=man, payload_text=json.dumps(man)))
        st = self.engine.syms[sym]
        # anything after the newest archive bar is also requested from REST
        newest = max((c.open_time_ms for c in res["candles"]), default=None)
        ranges = list(res["rest_ranges"])
        if newest is None:
            return [(start, end)]
        if newest + C.INTERVAL_MS < end:
            ranges.append((newest + C.INTERVAL_MS, end))
        _ = st
        from .archive import _merge
        return _merge(ranges)

    async def rest_fill(self, sym: str, lo: int, hi: int):
        """Paged klines [lo, hi).  The page LIMIT is sized to the bars still missing (a 3-bar gap costs weight 1,
        not the weight 10 of a 1500-bar page).  Transient errors: at most rest.max_retries attempts with capped
        exponential back-off + jitter (429/418 also wait for the RateGate ban / Retry-After).  401/403, invalid
        symbol and other 4XX are not retried.  Returns None when done, else a dict describing the failure."""
        start, attempt = lo, 0
        mr = int(getattr(self.cfg.rest, "max_retries", 5))
        while start < hi and not self.stop.is_set():
            limit = max(1, min(1500, -(-(hi - start) // C.INTERVAL_MS)))
            ok = await self.call("rest.klines", "/fapi/v1/klines",
                                 {"symbol": sym, "interval": C.INTERVAL, "startTime": start,
                                  "endTime": hi - 1, "limit": limit},
                                 sym, klines_weight(limit), meta={"backfill": True, "attempt": attempt + 1})
            if not ok:
                e = self.last_err("/fapi/v1/klines", sym)
                if e is not None and not e.retryable:
                    return {**e.to_payload(), "endpoint": "/fapi/v1/klines", "attempts": attempt + 1}
                if attempt >= mr:
                    return {**(e.to_payload() if e is not None else {"error_class": "UNKNOWN", "retryable": True}),
                            "endpoint": "/fapi/v1/klines", "attempts": attempt + 1, "retryable": True,
                            "detail_tr": "deneme hakkı bitti; daha sonra yeniden denenecek"}
                METRICS.inc("rest.retries")
                await asyncio.sleep(self.retry_delay(attempt))
                attempt += 1
                continue
            attempt = 0
            st = self.engine.syms[sym]
            got = [k for k in st.candles if start <= k < hi]
            nxt = (max(got) + C.INTERVAL_MS) if got else hi       # empty answer: nothing more to get
            if nxt <= start:
                break
            start = nxt
        return None

    async def initial_derivatives(self, sym: str, days=None) -> None:
        start = now_ms() - (self.cfg.history_days if days is None else days) * DAY_MS
        # Binance: fundingRate with limit <= 200 shares the 500/5min/IP window with fundingInfo; limit > 200 has
        # its own 100/5min/IP window.  The old limit=1000 put every symbol's first page into the 100/5min window:
        # with ~100 symbols starting together that window alone was exhausted (HTTP 429 -> IP-wide ban).
        lim = int(getattr(self.cfg.rest, "funding_page_limit", 200))
        grp = self.group("funding" if lim <= 200 else "funding_large")
        attempt, mr = 0, int(getattr(self.cfg.rest, "max_retries", 5))
        while not self.stop.is_set():                # funding history, paged
            try:
                data, text, s_ms, r_ms = await self.rest.get(
                    "/fapi/v1/fundingRate", {"symbol": sym, "startTime": start, "limit": lim}, 1, grp)
            except RestError as e:
                self.on_error(e, "/fapi/v1/fundingRate", sym)
                if not e.retryable or attempt >= mr:
                    break                            # visible as FUNDING_HISTORY_PENDING + the symbol's error
                METRICS.inc("rest.retries")
                await asyncio.sleep(self.retry_delay(attempt))
                attempt += 1
                continue
            attempt = 0
            final = len(data) < lim
            self.ingest_rest("rest.fundingRate", sym, data, text, s_ms, r_ms, {"initial": final})
            if final:
                break
            start = data[-1]["fundingTime"] + 1
        await self.call_cached("rest.fundingInfo", "/fapi/v1/fundingInfo", symbol=None, weight=0,
                               group=self.group("funding"))
        await self.call("rest.premiumIndex", "/fapi/v1/premiumIndex", {"symbol": sym}, sym, WEIGHTS["premiumIndex_symbol"])
        await self.poll_oi(sym)
        # Binance keeps only the latest month; exactly now-30d is rejected (-1130 "startTime is invalid", seen
        # on every symbol at start-up, MQTP AUD-005) -> start one day inside the window.
        s = now_ms() - OI_HIST_DAYS * DAY_MS
        while True:
            try:
                data, text, s_ms, r_ms = await self.rest.get(
                    "/futures/data/openInterestHist",
                    {"symbol": sym, "period": C.INTERVAL, "limit": 500, "startTime": s}, 0, self.group("oihist"))
            except RestError as e:
                self.on_error(e, "/futures/data/openInterestHist", sym)
                break
            self.ingest_rest("rest.openInterestHist", sym, data, text, s_ms, r_ms, {"initial": True})
            if len(data) < 500:
                break
            s = max(r["timestamp"] for r in data) + 1

    async def poll_oi(self, sym: str) -> None:
        await self.call("rest.openInterest", "/fapi/v1/openInterest", {"symbol": sym}, sym, WEIGHTS["openInterest"])

    async def each_symbol(self, syms, fn) -> None:
        """Per-symbol polling with bounded parallelism (config poll.concurrency): one round for 100 symbols no
        longer takes 100 sequential round trips, and never opens an unbounded number of requests."""
        sem = asyncio.Semaphore(max(1, int(getattr(self.cfg.poll, "concurrency", 4) or 4)))

        async def one(s):
            async with sem:
                await fn(s)
        await asyncio.gather(*(one(s) for s in syms))

    # ------------------------------------------------------------- pollers
    async def poller(self, period_s: float, fn) -> None:
        while not self.stop.is_set():
            try:
                await fn()
            except Exception as e:  # keep pollers alive; the error is visible in quality state
                self.sys_rec("sys.error", {"kind": "poller_exception", "detail": repr(e)})
            await asyncio.sleep(period_s)

    def live_symbols(self) -> list:
        """Core + currently scanned coins (pollers, never a symbol without streams)."""
        return list(self.cfg.symbols) + [s for s, st in self.engine.syms.items()
                                         if st.scan and st.scan_active and s not in self.cfg.symbols]

    async def oi_all(self):
        await self.each_symbol(self.live_symbols(), self.poll_oi)

    async def oihist_all(self):
        async def one(s):
            await self.call("rest.openInterestHist", "/futures/data/openInterestHist",
                            {"symbol": s, "period": C.INTERVAL, "limit": 8}, s, 0, self.group("oihist"))
        await self.each_symbol(self.live_symbols(), one)

    async def info_all(self):
        if await self.call_cached("rest.exchangeInfo", "/fapi/v1/exchangeInfo", weight=WEIGHTS["exchangeInfo"]):
            self.apply_weight_limit()

    def premium_bulk(self, n: int) -> bool:
        mode = str(getattr(self.cfg.rest, "premium_bulk", "auto"))
        return mode == "always" or (mode == "auto" and n * WEIGHTS["premiumIndex_symbol"] > WEIGHTS["premiumIndex_all"])

    async def premium_all(self):
        await self.premium_for(self.live_symbols())

    def mark_fallback_symbols(self, now: int) -> list:
        """DATA-008 REST yedeği: piyasa (market) bağlantısı ayakta OLMAYAN ve mark fiyatı `rest.mark_fallback_after_ms`
        den eski semboller.  Yerel gecikmede (bağlantı ayakta) REST'e gidilmez: o durumda REST de aynı kuyruğa düşer."""
        after = int(getattr(self.cfg.rest, "mark_fallback_after_ms", 3000) or 3000)
        out = []
        for s in self.live_symbols():
            st = self.engine.syms.get(s)
            if st is None:
                continue
            conn = (self.engine.conn_state.get(getattr(st, "conn_market", None) or "market") or {}).get("state")
            m = st.mark
            if conn != "up" and (m is None or now - int(m.get("recv_ms") or 0) > after):
                out.append(s)
        return out

    async def _mark_fallback_loop(self):
        every = float(getattr(self.cfg.rest, "mark_fallback_s", 5.0) or 5.0)
        while not self.stop.is_set():
            try:
                await asyncio.wait_for(self.stop.wait(), every)
                return
            except asyncio.TimeoutError:
                pass
            syms = self.mark_fallback_symbols(now_ms())
            if syms:
                METRICS.inc("rest.mark_fallback_polls")
                METRICS.inc("rest.mark_fallback_symbols", len(syms))
                await self.premium_for(syms)

    async def premium_for(self, syms):
        if not syms:
            return
        if not self.premium_bulk(len(syms)):
            await self.each_symbol(syms, lambda s: self.call("rest.premiumIndex", "/fapi/v1/premiumIndex",
                                                             {"symbol": s}, s, WEIGHTS["premiumIndex_symbol"]))
            return
        # one symbol-less request (weight 10) instead of N requests (weight N); split per symbol so every
        # symbol's record looks exactly like a single-symbol answer (same handler, same REPLAY)
        try:
            data, _text, s_ms, r_ms = await self.rest.get("/fapi/v1/premiumIndex", None, WEIGHTS["premiumIndex_all"])
        except RestError as e:
            self.on_error(e, "/fapi/v1/premiumIndex", None)
            return
        want = set(syms)
        for item in data if isinstance(data, list) else []:
            s = item.get("symbol") if isinstance(item, dict) else None
            if s in want:
                self.ingest_rest("rest.premiumIndex", s, item, json.dumps(item), s_ms, r_ms, {"bulk": True})

    # ------------------------------------------------------ action executor
    @staticmethod
    def action_key(a: dict) -> str:
        """Coalescing key: ONE pending/in-flight repair per (kind, symbol) for gap klines, snapshots and
        aggTrades (their ranges are merged); close verifications stay per bar."""
        k = a["kind"]
        if k in ("fetch_snapshot", "fetch_aggtrades") or (k == "fetch_klines" and not a.get("verify")):
            return f"{k}|{a.get('symbol')}"
        return json.dumps({x: v for x, v in a.items() if not x.startswith("_") and x != "not_before_ms"},
                          sort_keys=True)

    def coalesce(self, todo: list[dict], now: int) -> dict:
        merged: dict[str, dict] = {}
        spread_ms = int(float(getattr(self.cfg.rest, "verify_spread_s", 0) or 0) * 1000)
        repair_agg = bool(getattr(self.cfg.rest, "agg_trade_repair", False))
        for a in todo:
            sym = a.get("symbol")
            if a["kind"] == "fetch_aggtrades" and not repair_agg:
                # the repaired trades feed no feature (only a counter): the gap stays counted (agg_missing)
                METRICS.inc("rest.agg_repair_skipped")
                self.agg_skipped[sym] = self.agg_skipped.get(sym, 0) + 1
                continue
            a = dict(a)
            a.setdefault("_queued_ms", now)
            if a.get("verify") and spread_ms and not a.get("_spread"):
                # the close of a 15m bar is verified for every symbol: spread over verify_spread_s (stable
                # per symbol) instead of N requests in the same second
                a["_spread"] = True
                a["not_before_ms"] = (a.get("not_before_ms") or now) + zlib.crc32(str(sym).encode()) % spread_ms
            key = self.action_key(a)
            m = merged.get(key)
            if m is None:
                merged[key] = a
                continue
            METRICS.inc("actions.coalesced")
            if a["kind"] == "fetch_klines":
                m["start"], m["end"] = min(m["start"], a["start"]), max(m["end"], a["end"])
            elif a["kind"] == "fetch_aggtrades":
                m["from_id"], m["upto"] = min(m["from_id"], a["from_id"]), max(m["upto"], a["upto"])
            nb = [x for x in (m.get("not_before_ms"), a.get("not_before_ms")) if x]
            m["not_before_ms"] = min(nb) if nb else None
            m["_queued_ms"] = min(m["_queued_ms"], a["_queued_ms"])
        return merged

    async def actions_loop(self) -> None:
        while not self.stop.is_set():
            t = now_ms()
            merged = self.coalesce(self.engine.drain_actions() + self.deferred, t)
            self.deferred = []
            for key, a in merged.items():
                nb = a.get("not_before_ms")
                if (nb and nb > t) or key in self.inflight:      # due later / same repair already running
                    self.deferred.append(a)
                    continue
                self.inflight.add(key)
                METRICS.timing("actions.queue_wait", max(0, t - a.get("_queued_ms", t)))
                # DATA-001: planlı erteleme (not_before, doğrulama yayması) hariç, vadeden sonraki gerçek bekleme
                METRICS.timing("actions.overdue_wait", max(0, t - max(a.get("_queued_ms", t), nb or 0)))
                self.tasks.append(asyncio.create_task(self._run_action(a, key)))
            self.tasks = [x for x in self.tasks if not x.done()]
            METRICS.gauge("actions.deferred", len(self.deferred))
            METRICS.gauge("actions.inflight", len(self.inflight))
            METRICS.gauge("actions.oldest_deferred_age_ms",
                          max((t - a.get("_queued_ms", t) for a in self.deferred), default=0))
            await asyncio.sleep(0.2)

    async def _run_action(self, a: dict, key: str) -> None:
        try:
            k, sym = a["kind"], a.get("symbol")
            if k == "fetch_snapshot":
                wait = self.snapshot_cooldown.get(sym, 0) - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                self.snapshot_cooldown[sym] = time.monotonic() + 1.0
                st = self.engine.syms.get(sym)
                lim = self.cfg.book.snapshot_limit
                if st is not None and st.scan:
                    lim = int(getattr(self.cfg.scanner, "snapshot_limit", lim) or lim)
                ok = await self.call("rest.depth", "/fapi/v1/depth", {"symbol": sym, "limit": lim}, sym,
                                     depth_weight(lim))
                if not ok:
                    # per-symbol back-off: a failing snapshot is not re-requested every second
                    n = self.snap_fail[sym] = self.snap_fail.get(sym, 0) + 1
                    e = self.last_err("/fapi/v1/depth", sym)
                    cap = float(getattr(self.cfg.rest, "retry_cap_s", 60.0))
                    self.snapshot_cooldown[sym] = time.monotonic() + (cap if e is not None and not e.retryable
                                                                      else self.retry_delay(n - 1))
                    await asyncio.sleep(2)
                    self.engine.snapshot_failed(sym)
                else:
                    self.snap_fail.pop(sym, None)
            elif k == "fetch_klines":
                # gap repair / close verification: bounded retries with growing back-off (+ jitter); an HTTP 429 /
                # 418 Retry-After is honoured by the RateGate ban; a non-retryable error (4XX, invalid symbol)
                # stops at once.  Only the bars still missing are requested, with a LIMIT sized to them.
                verify = bool(a.get("verify"))
                start, end = a["start"], a["end"]
                st = self.engine.syms.get(sym)
                if not verify and st is not None:
                    while start <= end and start in st.candles:
                        start += C.INTERVAL_MS
                    while end >= start and end in st.candles:
                        end -= C.INTERVAL_MS
                    if start > end:
                        METRICS.inc("rest.dedup_skipped")
                        return                           # already filled (WS or an earlier repair)
                nbars = (end - start) // C.INTERVAL_MS + 1
                ok = False
                if not verify and nbars > 1500:
                    ok = await self.rest_fill(sym, start, end + C.INTERVAL_MS) is None
                else:
                    lim = 3 if verify else max(1, nbars)
                    for attempt in range(KLINE_RETRIES):
                        ok = await self.call("rest.klines", "/fapi/v1/klines",
                                             {"symbol": sym, "interval": C.INTERVAL, "startTime": start,
                                              "endTime": end + C.INTERVAL_MS - 1, "limit": lim},
                                             sym, klines_weight(lim), meta={"verify": verify, "attempt": attempt + 1,
                                                                             "repair_range": [start, end]})
                        if ok or self.stop.is_set():
                            break
                        e = self.last_err("/fapi/v1/klines", sym)
                        if e is not None and not e.retryable:
                            break
                        METRICS.inc("rest.retries")
                        await asyncio.sleep(self.retry_delay(attempt))
                if not ok and st is not None and not verify:
                    self.engine.release_gap(sym, a["start"], a["end"])   # bu barlar sonra yeniden istenebilsin
            elif k == "fetch_aggtrades":
                await self.call("rest.aggTrades", "/fapi/v1/aggTrades",
                                {"symbol": sym, "fromId": a["from_id"], "limit": 1000}, sym, WEIGHTS["aggTrades"],
                                meta={"from_id": a["from_id"], "upto": a["upto"]})
            elif k == "fetch_funding":
                await self.call("rest.fundingRate", "/fapi/v1/fundingRate",
                                {"symbol": sym, "startTime": a["start"], "limit": 10}, sym, 1,
                                self.group("funding"), {"initial": False})
        finally:
            self.inflight.discard(key)

    # ------------------------------------------------------------- lifecycle
    TICK_STALL_MS = 1000

    STALL_EXPLAINS_MS = 3000        # after a loop stall, stale codes seen this long are attributed to it

    def engine_clock(self, wall: int) -> int:
        """Engine time for timers / health / freezes: never past the oldest message that was RECEIVED but is still
        waiting in the ingest queue.  Otherwise a busy moment (bar close: strategies, orchestrator, storage) makes
        every symbol look stale (BOOK / MARK / QUOTE) although the data is sitting in our own queue, and a packet
        could freeze before records received before its cutoff were applied."""
        q = getattr(self, "ingest", None)
        oldest = q.oldest_recv_ms() if q is not None else None
        feed = getattr(self, "feed", None)
        fo = feed.oldest_pending_ms() if feed is not None else None   # received by the network process, not here yet
        if fo is not None and (oldest is None or fo < oldest):
            oldest = fo
        t = wall if oldest is None else min(wall, oldest)
        backlog = wall - t
        stall = getattr(self, "_last_stall", None)
        recent = stall[1] if stall is not None and wall - stall[0] <= self.STALL_EXPLAINS_MS else 0
        eng = getattr(self.pipeline, "engine", None)
        # never backwards: a message read while the queue was full is enqueued later with an OLDER receive time
        # than the clock already reached; passing that older time on made packets look 'from the future' to the
        # Orchestrator (CUTOFF_IN_FUTURE, 29.11)
        floor = getattr(eng, "now_ms", 0) or 0
        if t < floor:
            t = floor
        if eng is not None:
            eng.processing_backlog_ms = backlog
            eng.processing_lag_ms = max(backlog, recent)
        if backlog > 0:
            METRICS.timing("engine.clock_behind_wall", backlog)
        return t

    async def ticker(self) -> None:
        n = 0
        last = time.monotonic()
        while not self.stop.is_set():
            gap = (time.monotonic() - last) * 1000
            last = time.monotonic()
            if gap > self.TICK_STALL_MS + 200:
                # the event loop was blocked: socket data received meanwhile is not read into the queue yet.
                # Give the readers one turn before judging freshness (counted; nothing is dropped).
                METRICS.inc("ticker.stall_skips")
                METRICS.timing("ticker.stall_ms", gap)
                self._last_stall = (now_ms(), int(gap))
                if not hasattr(self, "stalls"):
                    from collections import deque
                    self.stalls = deque(maxlen=500)
                end = self._last_stall[0]
                from .metrics import GC_PAUSES
                gcs = [g for g in list(GC_PAUSES) if end - gap - 500 <= g["at_ms"] <= end + 200]
                wd = getattr(self, "watchdog", None)
                cap = wd.capture_near(end - gap / 2, window_ms=gap / 2 + 1500) if wd is not None else None
                self.stalls.append({"at_ms": end, "ms": int(gap),
                                    "ingest_backlog": self.ingest.q.qsize() if getattr(self, "ingest", None) else None,
                                    "gc_ms": round(sum(g["ms"] for g in gcs), 1) if gcs else 0,
                                    "loop_stack": (cap or {}).get("loop_stack"),
                                    "busy_threads": (cap or {}).get("busy_threads")})
                await asyncio.sleep(0.05)
                continue
            t0 = time.perf_counter_ns()
            self.pipeline.tick(self.engine_clock(now_ms()))
            t1 = time.perf_counter_ns()
            lm = getattr(self, "load", None)
            if lm is not None:
                lm.add_timer(t1 - t0)
                lm.roll(t1)
            n += 1
            if n % 5 == 0:
                self.recorder.flush()
            if n % 25 == 0:
                self.pipeline.checkpoint()
            await asyncio.sleep(0.2)

    async def run(self) -> None:
        c = self.cfg
        self.ingest = IngestQueue(int(getattr(c.ws, "ingest_queue_max", 20000) or 20000))
        self.load.install_loop_probe(asyncio.get_running_loop())
        mode = str(getattr(getattr(c, "performance", None), "feed_process", "off") or "off")
        if hasattr(self.engine, "worker_for_conn") and self.engine.worker_for_conn("market") is not None:
            mode = "off"                                # DATA-011: bağlantıları veri işçileri okur
            from .feedproc import FeedProcess
            try:
                self.feed = FeedProcess(self, mode)
                self.feed.start()
            except Exception as e:                    # noqa: BLE001 - shown; connections stay in this process
                self.feed = None
                self.feed_error = {"at_ms": now_ms(), "detail": f"{type(e).__name__}: {e}"[:300]}
                self.sys_rec("sys.error", {"kind": "feed_process_unavailable", "detail": self.feed_error["detail"],
                                           "note": "ağ süreci başlatılamadı; WebSocket bağlantıları ana süreçte okunuyor"})
        from .watchdog import LoopWatchdog
        self.watchdog = LoopWatchdog()
        self.tasks += [asyncio.create_task(self.ticker()), asyncio.create_task(self.actions_loop()),
                       asyncio.create_task(self.loop_lag_monitor()), asyncio.create_task(self.ingest_loop()),
                       asyncio.create_task(self.watchdog.heartbeat(self.stop))]
        if self.envcov is not None:
            self.tasks.append(asyncio.create_task(self.envcov.loop(self.stop)))
        for name, (base, streams) in self.streams().items():
            self.tasks.append(asyncio.create_task(self.ws_loop(name, base, streams)))
        self.tasks.append(asyncio.create_task(self.startup()))
        self.tasks.append(asyncio.create_task(self.market.loop(self.stop)))
        if self.coordinator is not None:
            self.tasks.append(asyncio.create_task(self._score_loop()))
        if self.scan is not None:
            self.tasks.append(asyncio.create_task(self.scan.run(self.core_ready)))
        if self.s11 is not None:
            self.tasks.append(asyncio.create_task(self.s11.run(self.stop)))
        if self.optimizer is not None:
            self.tasks.append(asyncio.create_task(self.optimizer.loop(self.stop)))
        if self.cloud is not None:
            self.tasks.append(asyncio.create_task(self.cloud.loop(self.stop)))
        self.tasks.append(asyncio.create_task(self._rewarm_loop()))
        if getattr(c.rest, "mark_fallback", True):
            self.tasks.append(asyncio.create_task(self._mark_fallback_loop()))
        st = c.storage
        if getattr(st, "raw_cold_dir", None) or getattr(st, "backup_dir", None):
            self.tasks.append(asyncio.create_task(self._tiering_loop()))
        if self.pipeline.news is not None:
            from news_agent.runner import NewsRunner
            self.news_runner = NewsRunner(c, self.pipeline, self._seq, self.stop)
            self.tasks += self.news_runner.start()
            try:
                self._start_sentiment(c)
            except Exception as e:                                # noqa: BLE001 - gölge mod isteğe bağlı
                self.sentiment_error = f"{type(e).__name__}: {e}"
        p = c.poll
        for period, fn in ((p.open_interest_s, self.oi_all), (p.oi_hist_s, self.oihist_all),
                           (p.time_sync_s, self.sync_time), (p.exchange_info_s, self.info_all),
                           (p.funding_check_s, self.premium_all)):
            self.tasks.append(asyncio.create_task(self._delayed_poller(period, fn)))
        await self.stop.wait()

    async def loop_lag_monitor(self):
        """How late the event loop wakes a 250 ms timer = how long something blocked it."""
        import gc
        from .metrics import install_gc_metrics
        install_gc_metrics()
        # the state restored at start (agent records, settings, stores) lives for the whole session:
        # move it out of the collector's scans so every later full collection is shorter
        gc.collect()
        gc.freeze()
        METRICS.gauge("gc.frozen_objects_at_start", gc.get_freeze_count())
        # Measured on Windows / Python 3.15 (29.11 report): ~2400 full collections, avg 180 ms (max 800 ms),
        # each one stopping the single consumer.  Nearly every object made per stream message is freed by
        # reference counting, so young collections can run 10x less often; fewer promotions -> fewer full ones.
        t0, t1, t2 = gc.get_threshold()
        GC_YOUNG = 20_000
        if t0 < GC_YOUNG:
            gc.set_threshold(GC_YOUNG, t1, t2)
        METRICS.gauge("gc.threshold0", gc.get_threshold()[0])
        if gc_scheduled(self.cfg):
            # DATA-001 hedef PC ölçümü: tam toplama ort ~1 sn duraklatıyor ve rastgele anda (çoğu kez bar kapanışında,
            # en yoğun anda) geliyordu.  Otomatik tam toplama kapatılır, aynı iş her barın SAKİN ortasında yapılır.
            # Veri düşmez: duraklama sırasında gelenler kuyrukta bekler.  Bellek: her bar bir tam toplama (önceki
            # ölçümde ~16 dakikada bir oluyordu - aynı sıklık).
            t0, t1, _t2 = gc.get_threshold()
            gc.set_threshold(t0, t1, GC_GEN2_OFF)
            self.tasks.append(asyncio.create_task(self._gc_full_scheduler()))
        while not self.stop.is_set():
            a = time.perf_counter()
            await asyncio.sleep(0.25)
            lag = (time.perf_counter() - a - 0.25) * 1000
            METRICS.timing("loop.lag", max(0.0, lag))
            if lag > 500:
                METRICS.inc("loop.lag_over_500ms")

    async def _gc_full_scheduler(self):
        """Her 15 dakikalık barın ortasında (bar açılışı + performance.gc_full_offset_s) bir tam toplama."""
        import gc
        off = float(getattr(self.cfg.performance, "gc_full_offset_s", 450))
        while not self.stop.is_set():
            now = time.time()
            iv = INTERVAL_S
            nxt = now - now % iv + off
            if nxt <= now + 1:
                nxt += iv
            try:
                await asyncio.wait_for(self.stop.wait(), timeout=nxt - now)
                return
            except asyncio.TimeoutError:
                pass
            a = time.perf_counter()
            n = gc.collect(2)
            METRICS.timing("gc.scheduled_full", (time.perf_counter() - a) * 1000)
            METRICS.gauge("gc.scheduled_full_collected", n)

    REWARM_EVERY_S = 300

    def cold_symbols(self) -> list[str]:
        """Strategy symbols whose indicators are not warm (no signal can come from them) and hold no pending plan."""
        st = self.pipeline.strategy
        if st is None or not hasattr(st, "rewarm_if_cold"):
            return []
        return [s for s, x in list(st.syms.items()) if not (x.last_snap or {}).get("warm") and not x.pending]

    def _start_sentiment(self, c):
        """Haber duygu analizi (gölge mod): yalnız ölçer, karar yoluna girmez."""
        import os
        import urllib.request
        from news_agent.sentiment import SentimentShadow
        base = c.rest.base_url.rstrip("/")

        def price(sym, _e=self.engine):
            st = _e.syms.get(sym) if _e is not None else None
            m = getattr(st, "mark", None) if st is not None else None
            if m and int(time.time() * 1000) - int(m.get("recv_ms") or 0) < 60_000:
                return float(m["mark"])
            with urllib.request.urlopen(f"{base}/fapi/v1/ticker/price?symbol={sym}", timeout=5) as r:
                return float(json.loads(r.read().decode())["price"])

        def universe():
            u = self.market.universe_set() if getattr(self, "market", None) is not None else None
            return set(u or ()) | set(c.symbols)

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.sentiment = SentimentShadow(c.storage.dir, price, universe, root=root)
        self.pipeline.news.on_new_item = self.sentiment.observe
        self.sentiment.start()

    async def _tiering_loop(self):
        """DATA-006: sıcak SSD -> soğuk disk taşıma ve USB yedek.  Dosya işleri ayrı iş parçacığında (canlı döngü
        beklemez); hata / disk yok durumu tiering_state'te görünür, canlı yol etkilenmez."""
        from . import tiering
        every = float(getattr(self.cfg.storage, "tiering_interval_s", 3600) or 3600)
        await asyncio.sleep(min(600.0, every))                 # açılışın ilk dakikalarında disk işi yok
        while not self.stop.is_set():
            try:
                self.tiering_state = await asyncio.to_thread(tiering.run_once, self.cfg)
            except Exception as e:                             # noqa: BLE001 - görünür kalsın, döngü sürsün
                self.tiering_state = {"error": f"{type(e).__name__}: {e}"[:300]}
            METRICS.inc("storage.tiering_runs")
            try:
                await asyncio.wait_for(self.stop.wait(), every)
            except asyncio.TimeoutError:
                pass

    async def _rewarm_loop(self):
        """A missing 15m bar in the LIVE feed resets that symbol's strategies (no synthetic bars).  The gap is then
        repaired into the candle store by REST, but the repaired bars are older than the next live bar and never reach
        the strategies again - a 4h strategy needs ~35 days of 15m bars, so the coin stayed WARMUP for days (07.12:
        8 scan coins stuck for hours).  Every few minutes: a cold symbol is re-warmed from the (now complete) store.
        No signals are produced by warming; a symbol whose store still has a hole simply stays cold until next time."""
        await asyncio.sleep(self.REWARM_EVERY_S)
        while not self.stop.is_set():
            st = self.pipeline.strategy
            for s in self.cold_symbols():
                try:
                    if st.rewarm_if_cold(s, self.storage.load_candles(s, self.warm_bars())):
                        METRICS.inc("strategy.rewarm")
                except Exception as e:                     # noqa: BLE001 - never stops the loop
                    METRICS.inc("strategy.rewarm_error")
                    self.sys_rec("sys.rewarm_error", {"error": f"{type(e).__name__}: {str(e)[:200]}"}, s)
                await asyncio.sleep(0)                      # ~0.1 s per coin: yield between coins
            try:
                await asyncio.wait_for(self.stop.wait(), self.REWARM_EVERY_S)
            except asyncio.TimeoutError:
                pass

    async def _delayed_poller(self, period, fn):
        await asyncio.sleep(period)
        await self.poller(period, fn)

    async def shutdown(self) -> None:
        self.stop.set()
        if self.feed is not None:
            await self.feed.stop()
        sd = getattr(self.engine, "shutdown", None)
        if sd is not None:
            await asyncio.to_thread(sd)                 # DATA-011: veri işçisi süreçleri
        if self.scan is not None:
            self.scan.stop()
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.link is not None:
            for env in list(self.link.sync_tasks):
                self.link.stop_sync(env)
        if self.backtest is not None and self.backtest.pool is not None:
            self.backtest.pool.shutdown(wait=False, cancel_futures=True)
        self.pipeline.checkpoint()
        self.recorder.close()
