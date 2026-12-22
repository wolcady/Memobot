"""Top-100 scanner and per-strategy coin selection.  Every candle / ticker / book / news item here
is a SYNTHETIC TEST FIXTURE; the production code never generates market data."""
import asyncio
from types import SimpleNamespace

from data_agent.engine import Engine
from memobot import api as A
from memobot.backtest_service import validate_params
from memobot.scan import ScanManager
from news_agent import constants as NK
from orchestrator.orchestrator import Orchestrator
from risk_agent.manager import RiskManager
from strategy_agent.policy import NewsPolicy
from strategy_agent.suite.agent import SuiteStrategyAgent
from strategy_agent.suite.settings import SettingsStore

from .fixtures_market import IV, series
from .helpers import Feed
from .test_execution import C

T0 = 1_760_000_000_000 - 1_760_000_000_000 % IV
UNI = {"BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT"}


def _scan_payload(*syms, gid=1):
    return {"symbols": {s: {"market": f"scan{gid}-market", "public": f"scan{gid}-public"} for s in syms}}


# ------------------------------------------------------------------ settings
def test_settings_accept_only_verified_top100(tmp_path):
    u = {"v": None}
    st = SettingsStore(str(tmp_path / "s.json"), ("BTCUSDT", "ETHUSDT"), universe=lambda: u["v"])
    ok, err, _ = st.update("S04_DONCHIAN", {"symbols": ["BTCUSDT", "SOLUSDT"]})
    assert not ok and "doğrulanamadı" in err[0]                  # list not verified: only the core
    u["v"] = UNI
    ok, err, e = st.update("S04_DONCHIAN", {"symbols": ["BTCUSDT", "SOLUSDT"]})
    assert ok and e["symbols"] == ["BTCUSDT", "SOLUSDT"]
    ok, err, _ = st.update("S04_DONCHIAN", {"symbols": ["FAKEUSDT"]})
    assert not ok and "FAKEUSDT" in err[0]                        # never an invented symbol
    ok, err, _ = st.update("S04_DONCHIAN", {"symbols": ["sol"]})
    assert not ok
    # a coin that later leaves the top-100 stays saved (flagged in the UI) and loads again
    u["v"] = {"BTCUSDT", "ETHUSDT"}
    ok, _, _ = st.update("S04_DONCHIAN", {"timeframe": "1h"})
    assert ok
    st2 = SettingsStore(str(tmp_path / "s.json"), ("BTCUSDT", "ETHUSDT"), universe=lambda: None)
    assert st2.get("S04_DONCHIAN")["symbols"] == ["BTCUSDT", "SOLUSDT"] and st2.load_error is None
    calls = []
    st.listeners.append(lambda: calls.append(1))
    st.update("S04_DONCHIAN", {"active": False})
    assert calls == [1]
    assert "SOLUSDT" not in st.selected(active_only=True) and "SOLUSDT" in st.selected(active_only=False)


# -------------------------------------------------------------------- engine
def test_engine_scan_set_adds_symbol_with_own_connections():
    cfg = C()
    eng = Engine(cfg, "LIVE")
    f = Feed()
    eng.process(f.rec("sys.scan_set", _scan_payload("SOLUSDT"), 1000, symbol=None))
    st = eng.syms["SOLUSDT"]
    assert st.scan and st.scan_active and st.conn_public == "scan1-public"
    assert set(eng.syms) == {"BTCUSDT", "ETHUSDT", "SOLUSDT"}
    # a scanned connection going down affects only the scanned coin
    eng.process(f.rec("sys.ws_state", {"conn": "scan1-public", "state": "down"}, 2000, symbol=None))
    from data_agent.assemble import make_ctx
    assert make_ctx(eng, st, 2000)["source_unavailable"]
    assert not make_ctx(eng, eng.syms["BTCUSDT"], 2000)["source_unavailable"]
    # removed from the set: frozen (kept), no health packets, connection state dropped
    eng.process(f.rec("sys.scan_set", {"symbols": {}}, 3000, symbol=None))
    assert not st.scan_active and "scan1-public" not in eng.conn_state
    out = eng.tick(10_000)
    assert not [p for p in out if p.get("symbol") == "SOLUSDT"]
    # core symbols are never touched by the scanner payload
    eng.process(f.rec("sys.scan_set", _scan_payload("BTCUSDT"), 4000, symbol=None))
    assert not eng.syms["BTCUSDT"].scan and eng.syms["BTCUSDT"].conn_public == "public"


# --------------------------------------------------------- scan eviction (22.12 kabul: GC süresi uptime ile büyüyordu
# çünkü taranmış her sembol sonsuza kadar hafızada kalıyordu - artık TTL + üst sınırla siliniyor)
def test_frozen_symbol_evicted_after_ttl():
    cfg = C()
    eng = Engine(cfg, "LIVE")
    f = Feed()
    eng.process(f.rec("sys.scan_set", _scan_payload("SOLUSDT"), 1000, symbol=None))
    eng.process(f.rec("sys.scan_set", {"symbols": {}}, 2000, symbol=None))   # SOLUSDT taramadan çıktı: donduruldu
    assert "SOLUSDT" in eng.syms and not eng.syms["SOLUSDT"].scan_active
    just_before = 2000 + eng.SCAN_EVICT_TTL_MS - 1
    eng.process(f.rec("sys.scan_set", {"symbols": {}}, just_before, symbol=None))
    assert "SOLUSDT" in eng.syms                                            # süre daha dolmadı
    at_ttl = 2000 + eng.SCAN_EVICT_TTL_MS
    eng.process(f.rec("sys.scan_set", {"symbols": {}}, at_ttl, symbol=None))
    assert "SOLUSDT" not in eng.syms and eng.pop_dropped() == ["SOLUSDT"]
    assert eng.pop_dropped() == []                                          # tüketilince boşalır


def test_reactivation_before_ttl_cancels_eviction():
    cfg = C()
    eng = Engine(cfg, "LIVE")
    f = Feed()
    eng.process(f.rec("sys.scan_set", _scan_payload("SOLUSDT"), 1000, symbol=None))
    eng.process(f.rec("sys.scan_set", {"symbols": {}}, 2000, symbol=None))
    eng.process(f.rec("sys.scan_set", _scan_payload("SOLUSDT"), 5000, symbol=None))  # kısa süre sonra geri döndü
    assert eng.syms["SOLUSDT"].scan_active and eng.syms["SOLUSDT"].scan_inactive_since is None
    eng.process(f.rec("sys.scan_set", {"symbols": {}}, 2000 + eng.SCAN_EVICT_TTL_MS, symbol=None))
    assert "SOLUSDT" in eng.syms                                            # eski süre sıfırlanmıştı, silinmedi


def test_frozen_over_cap_evicts_oldest_first():
    cfg = C()
    eng = Engine(cfg, "LIVE")
    f = Feed()
    n = eng.SCAN_EVICT_MAX_FROZEN + 5
    syms = [f"X{i}USDT" for i in range(n)]
    for i, s in enumerate(syms):
        eng.process(f.rec("sys.scan_set", _scan_payload(s), 1000 + i, symbol=None))
        eng.process(f.rec("sys.scan_set", {"symbols": {}}, 1000 + i + 1, symbol=None))  # girer girmez donar
    frozen = [s for s in syms if s in eng.syms]
    assert len(frozen) == eng.SCAN_EVICT_MAX_FROZEN                         # üst sınırın üstüne çıkmaz
    assert syms[0] not in eng.syms and syms[-1] in eng.syms                 # en eskiler önce gider
    assert set(eng.pop_dropped()) == set(syms) - set(frozen)


def test_held_symbol_always_resent_never_evicted():
    """ScanManager.desired() açık pozisyonu olan sembolü her zaman payload'a dahil eder (held); böyle bir sembol
    hiç scan_active=False olmaz, bu yüzden süre dolsa da silinmez."""
    cfg = C()
    eng = Engine(cfg, "LIVE")
    f = Feed()
    for t in range(1000, 2000 + eng.SCAN_EVICT_TTL_MS, 500_000):
        eng.process(f.rec("sys.scan_set", _scan_payload("SOLUSDT"), t, symbol=None))
    assert "SOLUSDT" in eng.syms and eng.syms["SOLUSDT"].scan_active


# --------------------------------------------------------------------- suite
def _meta(c):
    t = c.open_time_ms + IV + 1
    return {"decision_cutoff_ms": t, "available_ms": t, "live": True, "data_snapshot_id": f"x:{c.open_time_ms}",
            "quality_state": "READY"}


def test_suite_scanned_coin_only_selected_strategies_evaluate():
    cfg = C()
    st = SettingsStore(None, cfg.symbols, universe=lambda: UNI)
    assert st.update("S04_DONCHIAN", {"symbols": ["BTCUSDT", "SOLUSDT"], "timeframe": "15m"})[0]
    ag = SuiteStrategyAgent(cfg, "LIVE", run_id="t", scenario="TECHNICAL_ONLY", settings=st)
    assert ag.add_symbol("SOLUSDT") and not ag.add_symbol("SOLUSDT")
    assert set(ag.ss["SOLUSDT"].inst) == {"S04_DONCHIAN"}             # sparse: only the selecting strategy
    assert len(ag.ss["BTCUSDT"].inst) == 18                           # 21 listed; S11 own clock, S17/S19 not bar driven
    cs = series(5, 500, 20.0, T0)
    ag.warm("SOLUSDT", cs[:400])
    seen = set()
    for c in cs[400:]:
        for r in ag.on_bar("SOLUSDT", {**c.to_dict(), "closed": True}, _meta(c)):
            if r["record_kind"] == "evaluation":
                d = r["raw_technical_results"]
                assert d["S01_ALPHATREND"]["status"] == "SYMBOL_DISABLED"
                seen.add(d["S04_DONCHIAN"]["status"])
    assert "EVALUATED" in seen
    # another strategy selects the coin later: its instance is built from the stored history (no signal)
    assert st.update("S02_EMA_TREND", {"symbols": ["SOLUSDT"]})[0]
    c = series(5, 501, 20.0, T0)[-1]
    ag.on_bar("SOLUSDT", {**c.to_dict(), "closed": True}, _meta(c))
    assert "S02_EMA_TREND" in ag.ss["SOLUSDT"].inst
    v = {x["strategy_id"]: x for x in ag.strategy_view()}
    assert "SOLUSDT" in v["S04_DONCHIAN"]["ready"] and "SOLUSDT" not in v["S01_ALPHATREND"]["ready"]


# ---------------------------------------------------------------------- risk
def test_risk_scanned_coin_tradable_only_when_scanned_and_conservative_brackets():
    cfg = C()
    cfg.scanner.default_liquidation_brackets = [{"notional_cap": 5000, "mmr": 0.05, "maint_amount": 0}]
    data = SimpleNamespace(syms={"BTCUSDT": SimpleNamespace(scan=False), "SOLUSDT": SimpleNamespace(scan=True),
                                 "XRPUSDT": SimpleNamespace(scan=False)})
    r = RiskManager(cfg, "LIVE", data=data)
    assert r.tradable("BTCUSDT") and r.tradable("SOLUSDT")
    assert not r.tradable("XRPUSDT") and not r.tradable("DOGEUSDT")
    brk, src = r.brackets("SOLUSDT")
    assert brk[0]["mmr"] == 0.05 and "VARSAYIM" in src.upper() or "assumption" in src.lower()
    assert r.brackets("BTCUSDT")[1] == "TEST FIXTURE"
    cfg.scanner.default_liquidation_brackets = []
    assert r.brackets("SOLUSDT")[0] is None                          # no assumption configured: no entry


# ---------------------------------------------------------------------- news
def _ev(syms, etype, calendar=None):
    return {"symbols": {s: "x" for s in syms}, "news_event_type": etype, "calendar": calendar}


def test_news_market_wide_items_apply_to_scanned_coins_only():
    assert NK.affects(_ev(["BTCUSDT", "ETHUSDT"], "MONETARY_POLICY"), "SOLUSDT")
    assert NK.affects(_ev(["BTCUSDT", "ETHUSDT"], "OTHER", calendar={"x": 1}), "SOLUSDT")
    assert not NK.affects(_ev(["BTCUSDT"], "ETF_EVENT"), "SOLUSDT")            # BTC-specific
    assert not NK.affects(_ev(["BTCUSDT", "ETHUSDT"], "PROTOCOL_UPGRADE"), "SOLUSDT")
    assert not NK.affects(_ev(["BTCUSDT"], "MONETARY_POLICY"), "ETHUSDT")      # core: as analysed
    cfg = C()
    cfg.strategy.news_policy = "EVENT_GATED_V1"
    pol = NewsPolicy(cfg)
    news = SimpleNamespace(events={}, coverage=lambda s, t: {
        sid: {"source_id": sid, "required": True, "health": "HEALTHY"} for sid in cfg.scanner.news_required_sources})
    out = pol.evaluate("SOLUSDT", T0, news, None, [])
    assert NK.SCOPE_MACRO_ONLY in out["reason_codes"] and out["coverage"]["scope"] == "MACRO_AND_MARKET_WIDE_ONLY"
    assert out["mode"] == "NORMAL"
    assert NK.SCOPE_MACRO_ONLY not in pol.evaluate("BTCUSDT", T0, news, None, [])["reason_codes"]


def test_news_engine_coverage_profile_for_scanned_coin():
    from news_agent.engine import NewsEngine
    cfg = C()
    ne = NewsEngine(cfg, "LIVE", None)
    cov = ne.coverage("SOLUSDT", T0)
    req = sorted(k for k, v in cov.items() if v["required"])
    assert req == sorted(cfg.scanner.news_required_sources)
    ctx = ne.context("SOLUSDT", T0)
    assert NK.SCOPE_MACRO_ONLY in ctx["quality"]["reason_codes"]


# ------------------------------------------------------------- orchestrator
def test_orchestrator_core_restricted_but_add_symbol_and_backtest_allow_coins():
    cfg = C()
    cfg.orchestrator.mode = "PAPER_REALTIME"
    st = SettingsStore(None, cfg.symbols, universe=lambda: UNI)
    ag = SuiteStrategyAgent(cfg, "LIVE", run_id="t", scenario="TECHNICAL_ONLY", settings=st)
    o = Orchestrator(cfg, "PAPER_REALTIME", strategy=ag, clock=lambda: 0.0)
    assert not o.problems
    assert o.add_symbol("SOLUSDT") and "SOLUSDT" in ag.ss and o.syms["SOLUSDT"]["scan"]
    assert not o.add_symbol("not-a-symbol")
    bad = C()
    bad.symbols = ["BTCUSDT", "SOLUSDT"]
    bad.orchestrator.mode = "PAPER_REALTIME"
    assert Orchestrator(bad, "PAPER_REALTIME", clock=lambda: 0.0).problems          # core config stays BTC/ETH
    assert not [p for p in Orchestrator(bad, "BACKTEST", clock=lambda: 0.0).problems if "symbols" in p]


def test_backtest_params_accept_verified_coins_only():
    cfg = C()
    st = SettingsStore(None, cfg.symbols, universe=lambda: UNI)
    st.update("S04_DONCHIAN", {"symbols": ["SOLUSDT"]})
    raw = {"symbols": ["SOLUSDT"], "start": "2026-01-01", "end": "2026-01-20", "strategies": ["S04_DONCHIAN"],
           "capital": 10000, "fee_bps": 5, "slippage_bps": 2, "include_fees": True, "include_slippage": True,
           "include_funding": False}
    t = 1_790_000_000_000
    assert validate_params(raw, cfg, st, t)[1]                       # no verified list -> only BTC/ETH
    v, err = validate_params(raw, cfg, st, t, extra=UNI)
    assert not err and v["per_strategy"]["S04_DONCHIAN"]["symbols"] == ["SOLUSDT"]
    assert validate_params({**raw, "symbols": ["FAKEUSDT"]}, cfg, st, t, extra=UNI)[1]


# --------------------------------------------------------------- scan manager
class _Market:
    def __init__(self, uni):
        self.uni = uni
        self.fetched_at_ms = 1

    def universe_set(self):
        return self.uni

    def ranks(self):
        return {s: {"rank": i + 1, "quote_volume_24h_usdt": 1e9 / (i + 1)}
                for i, s in enumerate(sorted(self.uni or ()))}

    def state(self):
        return "OK" if self.uni else "ERROR"


class _Runner:
    def __init__(self, settings, uni, max_symbols=100):
        self.cfg = C()
        self.cfg.scanner.max_symbols = max_symbols
        self.cfg.scanner.symbols_per_connection = 2
        self.settings = settings
        self.market = _Market(uni)
        self.engine = Engine(self.cfg, "LIVE")
        self.recs, self.ws, self.bf, self.info = [], [], [], 0
        self.msg_count = {}
        self.stop = asyncio.Event()
        self.execution = SimpleNamespace(positions={}, orders={}, exposure=lambda s: s in self.held)
        self.held = set()
        ag = SuiteStrategyAgent(self.cfg, "LIVE", run_id="t", scenario="TECHNICAL_ONLY", settings=settings)
        self.orchestrator = SimpleNamespace(add_symbol=ag.add_symbol)
        self.pipeline = SimpleNamespace(strategy=ag, restore_symbol=lambda s: {})
        self.storage = SimpleNamespace(load_candles=lambda s, n: [])
        self.feed = Feed()

    def sys_rec(self, ch, payload, symbol=None):
        self.recs.append(payload)
        self.engine.process(self.feed.rec(ch, payload, 1000 + len(self.recs), symbol=None))

    async def ws_loop(self, name, base, streams):
        self.ws.append((name, tuple(streams)))
        await asyncio.sleep(3600)

    async def info_all(self):
        self.info += 1

    async def backfill(self, s, days=None, archive=None):
        self.bf.append((s, days, archive))

    def warm_bars(self):
        return 600


def test_scan_manager_desired_set_groups_and_reasons():
    async def go():
        st = SettingsStore(None, ("BTCUSDT", "ETHUSDT"), universe=lambda: UNI)
        st.update("S04_DONCHIAN", {"symbols": ["BTCUSDT", "SOLUSDT", "XRPUSDT"]})
        st.update("S02_EMA_TREND", {"symbols": ["DOGEUSDT"], "active": False})        # paused: not scanned
        r = _Runner(st, UNI)
        m = ScanManager(r)
        assert await m.apply()
        assert m.active == ["SOLUSDT", "XRPUSDT"] and r.recs[-1]["added"] == ["SOLUSDT", "XRPUSDT"]
        assert r.engine.syms["SOLUSDT"].scan and r.info == 1
        await asyncio.sleep(0)
        names = sorted(n for n, _ in r.ws)
        assert names == ["scan1-market", "scan1-public"]
        mk = dict(r.ws)["scan1-market"]
        assert "solusdt@kline_15m" in mk and "xrpusdt@markPrice@1s" in mk
        assert "solusdt@depth@500ms" in dict(r.ws)["scan1-public"]
        assert [b[0] for b in r.bf] == ["SOLUSDT", "XRPUSDT"] and r.bf[0][2] is False     # REST only
        assert not await m.apply()                                     # nothing changed: nothing restarted
        # selection grows beyond a group: a NEW group, the first one keeps running
        st.update("S02_EMA_TREND", {"active": True})
        assert await m.apply()
        await asyncio.sleep(0)
        assert m.groups == {1: ["SOLUSDT", "XRPUSDT"], 2: ["DOGEUSDT"]}
        assert sorted(n for n, _ in r.ws).count("scan1-market") == 1
        # deselected while a paper position is open: kept (exit needs real prices)
        r.held = {"XRPUSDT"}
        r.execution.positions = {"p1": {"symbol": "XRPUSDT", "state": "OPEN"}}
        st.update("S04_DONCHIAN", {"symbols": ["BTCUSDT"]})
        await m.apply()
        assert "XRPUSDT" in m.active and "SOLUSDT" not in m.active
        assert not r.engine.syms["SOLUSDT"].scan_active
        v = m.view()
        assert {x["symbol"] for x in v["scanned"]} == {"XRPUSDT", "DOGEUSDT"}
        assert next(x for x in v["scanned"] if x["symbol"] == "XRPUSDT")["kept_for_position"]
        m.stop()
        await asyncio.gather(*m.tasks.values(), return_exceptions=True)
    asyncio.new_event_loop().run_until_complete(go())


def test_scan_manager_unverified_list_and_cap_are_reported():
    async def go():
        st = SettingsStore(None, ("BTCUSDT", "ETHUSDT"), universe=lambda: UNI)
        st.update("S04_DONCHIAN", {"symbols": ["SOLUSDT", "XRPUSDT", "DOGEUSDT"]})
        r = _Runner(st, UNI, max_symbols=2)
        m = ScanManager(r)
        await m.apply()
        assert len(m.active) == 2 and list(m.excluded.values()) == ["OVER_MAX_SYMBOLS_2"]
        r.market.uni = None
        want, ex = m.desired()
        assert want == [] and set(ex.values()) == {"TOP100_LIST_NOT_VERIFIED"}
        m.stop()
        await asyncio.gather(*m.tasks.values(), return_exceptions=True)
    asyncio.new_event_loop().run_until_complete(go())


# ----------------------------------------------------------------------- api
def test_api_symbol_choices_come_from_the_verified_list():
    class Mk:
        def view(self):
            return {"state": "OK", "fetched_at_ms": 5, "last_error": None,
                    "rows": [{"symbol": "BTCUSDT", "rank": 1, "quote_volume_24h_usdt": 9e9},
                             {"symbol": "SOLUSDT", "rank": 2, "quote_volume_24h_usdt": 1e9}]}
    cfg = C()
    ctx = SimpleNamespace(cfg=cfg, market=Mk(), scan=None)
    c = A.symbol_choices(ctx, ["BTCUSDT", "OLDUSDT"], 0)
    assert [r["symbol"] for r in c["universe"]] == ["BTCUSDT", "SOLUSDT"]
    assert c["saved_not_in_universe"] == ["OLDUSDT"] and c["status"]["BTCUSDT"]["state"] == "CORE"


# ------------------------------------------------- full chain on a scanned coin
def test_full_chain_on_a_scanned_coin_uses_its_real_book_and_conservative_brackets():
    """Engine (sys.scan_set) -> Pipeline -> Orchestrator -> Strategy -> News -> Risk -> Execution, for a
    coin that is NOT in the configured core.  Market records are synthetic TEST FIXTURES."""
    import pytest
    from data_agent.pipeline import Pipeline
    from news_agent.engine import NewsEngine
    from orchestrator.build import build_stack
    from strategy_agent.agent import Sym
    from .helpers import BASE, Feed, book_ticker, depth_ev, mark, prepared_engine, ws_kline
    from .helpers import candle as dcandle
    from .news_fixtures import Clock, ok_all
    S = "SOLUSDT"
    closes = [100 - 0.05 * i for i in range(80)] + [96.0] * 15
    hist = [dcandle(BASE - (len(closes) - i) * IV, close=f"{c_:.2f}", o=f"{c_:.2f}", h=f"{c_ + 0.3:.2f}",
                    l=f"{c_ - 0.3:.2f}") for i, c_ in enumerate(closes)]
    f = Feed()
    eng = prepared_engine(f, BASE - IV, n_hist=0, mode="REPLAY")
    c = C()
    c.symbols = ["BTCUSDT"]
    c.strategy.warmup_bars = 60
    c.scanner.default_liquidation_brackets = [{"notional_cap": 1_000_000, "mmr": 0.05, "maint_amount": 0}]
    c.scanner.default_liquidation_bracket_source = "TEST FIXTURE ASSUMPTION"
    eng.cfg = c
    eng.core = ("BTCUSDT",)
    eng.process(f.rec("sys.scan_set", {"symbols": {S: {"market": "scan1-market", "public": "scan1-public"}}},
                      BASE - 10, symbol=None))
    st = eng.syms[S]
    for cnd in hist:
        st.candles[cnd.open_time_ms] = cnd
    st.backfill_done = True
    st.info = {"status": "TRADING", "step_size": "0.001", "min_qty": "0.001", "min_notional": "5"}
    eng.process(f.rec("rest.fundingRate", [{"symbol": S, "fundingRate": "0.0001", "fundingTime": BASE - 3600_000,
                                            "markPrice": "100"}], BASE + 3, symbol=S, meta={"initial": True}))
    news = NewsEngine(c, "REPLAY")
    ok_all(news, Clock(start_seq=20_000), BASE + IV - 120_000)
    orc = build_stack(c, "HISTORICAL_REPLAY", eng, news, run_prefix="sc")
    ag = orc.strategy
    assert orc.add_symbol(S) is True or S in orc.syms
    if S not in ag.syms:                                      # legacy 3-strategy agent: same per-symbol state
        ag.syms[S] = Sym(S, c, ag.strategies, c.strategy.warmup_bars)
        ag.syms[S].scan = True
    ag.warm(S, [c_.to_dict() for c_ in hist])
    pipe = Pipeline(c, eng, news=news)
    pipe.orchestrator, pipe.strategy = orc, ag
    t = BASE + IV - 3000
    pipe.handle(f.rec("ws.depth", depth_ev(99, 101, 98, t=t), t, symbol=S))
    pipe.handle(f.rec("rest.depth", {"lastUpdateId": 100, "bids": [["98.48", "50"]], "asks": [["98.52", "50"]]},
                      t + 1, symbol=S, meta={}))
    for k, tt in enumerate(range(BASE + IV - 2000, BASE + IV + 2300, 500)):
        pipe.handle(f.rec("ws.bookTicker", book_ticker(bid="98.48", ask="98.52", t=tt), tt, symbol=S))
        pipe.handle(f.rec("ws.markPrice", mark(p="98.50", t=tt), tt, symbol=S))
        pipe.handle(f.rec("ws.depth", depth_ev(102 + k, 102 + k, 101 + k, t=tt), tt, symbol=S))
        if tt == BASE + IV:
            k_ = ws_kline(dcandle(BASE, close="98.50", o="96.00", h="98.60", l="95.90"), sym=S)
            pipe.handle(f.rec("ws.kline", k_, BASE + IV + 100, symbol=S))
    pipe.tick(BASE + IV + 2400)
    rs = [r for r in orc.records if r["record_kind"] == "run" and r["symbol"] == S]
    assert rs, [r.get("event") for r in orc.records][-10:]
    r = rs[0]
    assert r["news"]["news_snapshot_id"]
    dec = [d for d in orc.risk.records if d["record_kind"] == "decision" and d.get("symbol") == S]
    assert dec and dec[0]["decision"] == "APPROVE", dec and dec[0].get("reasons")
    assert dec[0]["liquidation"]["source"] == "TEST FIXTURE ASSUMPTION"
    assert r["outcome"] == "SIMULATED_ORDER_SUBMITTED"
    o = orc.execution.orders[r["execution"]["order_id"]]
    tt = BASE + IV + 2700
    pipe.handle(f.rec("ws.bookTicker", book_ticker(bid="98.48", ask="98.52", t=tt), tt, symbol=S))
    assert o["state"] == "FILLED" and o["avg_fill_price"] == pytest.approx(98.52)
    assert orc.risk.positions[S]["qty"] == pytest.approx(o["filled_qty"])
    # the core data agent status is not degraded by the scanned coin
    assert not [x for x in orc.agent_status(BASE + IV + 3000)["data"]["reasons"] if x.startswith("CONNECTION_SCAN")]


def test_backtest_runs_on_a_top100_coin_with_the_conservative_bracket():
    from backtest.engine import run_lab
    from .fixtures_market import FILTERS
    cfg = C()
    S = "XRPUSDT"
    filters = {S: dict(FILTERS["ETHUSDT"], tick_size="0.0001", step_size="0.1", min_qty="0.1")}
    cand = {S: series(7, 4300, 0.6, T0)}
    p = {"symbols": [S], "start_ms": T0 + 3500 * IV, "end_ms": T0 + 4300 * IV, "capital": 10000, "fee_bps": 5,
         "slippage_bps": 2, "include_fees": True, "include_slippage": True, "include_funding": False,
         "strategies": ["S02_EMA_TREND", "S04_DONCHIAN"]}
    st = SettingsStore(None, ("BTCUSDT", "ETHUSDT"), universe=lambda: {S})
    for sid in p["strategies"]:
        assert st.update(sid, {"symbols": [S]})[0]
    res = run_lab(cfg, p, cand, None, filters, None, {k: v for k, v in st.all().items() if k in p["strategies"]})
    port = res["portfolio"]
    assert port["metrics"]["trades"] >= 1, port["metrics"]
    assert {t["symbol"] for t in port["trades"]} == {S}
