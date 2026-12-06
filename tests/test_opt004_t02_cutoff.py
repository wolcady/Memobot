"""OPT-004 T02 - CUTOFF_IN_FUTURE regression tests on the tick path (real Engine + Pipeline) and the S11 live clock
(real Orchestrator).  All prices / candles / clocks are SYNTHETIC TEST FIXTURE data (no network, no bot, no orders).
S11 tests keep data_quality empty on purpose: the run stops with DATA_UNKNOWN and never creates an order."""
from types import SimpleNamespace

import pytest

from data_agent.pipeline import Pipeline

from .helpers import BASE, IV, SYM, Feed, candle, prepared_engine, ws_kline

CLOSE_RECV = BASE + IV + 100            # the closed 15m bar BASE arrives 100 ms after its close
CUTOFF = CLOSE_RECV + 2_000             # + close_grace_ms (2000) = frozen cutoff of the pending packet


class RecOrch:
    """Orchestrator stand-in that only records the times the Pipeline hands to the agents."""

    def __init__(self):
        self.seen, self.on_data_calls = [], []

    def data_tick(self, fn, t):
        return fn(t)

    def data_process(self, fn, rec):
        return fn(rec)

    def before(self, t):
        return []

    def after(self, t, light=False):
        self.seen.append(("after", t))
        return []

    def on_data(self, pkts, ctxs, now):
        self.seen.append(("on_data", now))
        self.on_data_calls.append((list(pkts), now))
        return []


def _real_engine_with_pending_bar():
    """Real engine, closed bar BASE received (pending, cutoff CUTOFF); a second symbol exists to move the clock."""
    f = Feed()
    eng = prepared_engine(f, BASE - IV, symbols=[SYM, "ETHUSDT"])
    assert _bar_closed(eng.process(f.rec("ws.kline", ws_kline(candle(BASE)), CLOSE_RECV))) == []   # frozen later
    assert eng.syms[SYM].pending and eng.now_ms == CLOSE_RECV
    return eng


def _bar_closed(pkts):
    return [p for p in pkts if p.get("event_type") == "bar_closed"]


# ---------------------------------------------------------------- 1
def test_tick_real_engine_never_hands_a_cutoff_past_the_decision_time():
    from orchestrator.orchestrator import Orchestrator
    eng = _real_engine_with_pending_bar()
    # another symbol's own step moves the ENGINE clock on without freezing the BTC bar (only=...)
    eng.advance_time(CUTOFF + 3_000, only=eng.syms["ETHUSDT"])
    assert eng.now_ms == CUTOFF + 3_000 and eng.syms[SYM].pending
    p = Pipeline(SimpleNamespace(), eng)
    p.orchestrator = RecOrch()
    old_tick = CUTOFF - 1_000                                    # timer time older than the engine clock AND the cutoff
    out = p.tick(old_tick)
    frozen = _bar_closed(out)
    assert len(frozen) == 1
    assert frozen[0]["decision_cutoff_at_ms"] <= eng.now_ms
    calls = [c for c in p.orchestrator.on_data_calls if _bar_closed(c[0])]
    assert calls, "bar_closed packet never reached on_data"
    o = Orchestrator.__new__(Orchestrator)                       # the REAL validation of the real packet
    for pkts, now in calls:
        for pkt in _bar_closed(pkts):
            assert pkt["decision_cutoff_at_ms"] <= now
            assert "CUTOFF_IN_FUTURE" not in o.validate_packet(pkt, now)
    assert calls[0][1] == eng.now_ms > old_tick


# ---------------------------------------------------------------- 2
class TickEngine:
    storage_failed = False
    syms = {}

    def __init__(self, now_ms, pkts):
        self.now_ms, self.pkts = now_ms, pkts

    def tick(self, now_ms):
        self.now_ms = max(self.now_ms, now_ms)                  # same rule as data_agent.engine.advance_time
        out, self.pkts = self.pkts, []
        return out


def test_tick_after_hook_gets_same_time_and_never_exceeds_engine_clock():
    pkt = {"event_type": "bar_closed", "symbol": SYM, "decision_cutoff_at_ms": 10_500}
    eng = TickEngine(11_000, [pkt])
    p = Pipeline(SimpleNamespace(), eng)
    p.orchestrator = RecOrch()
    p.tick(9_000)                                               # engine clock ahead of the tick time
    assert ("after", 11_000) in p.orchestrator.seen and ("on_data", 11_000) in p.orchestrator.seen
    assert all(t <= eng.now_ms for _, t in p.orchestrator.seen)
    # engine clock BEHIND the tick time (never really the case: tick moves it) -> t_pk is the tick time
    eng2 = TickEngine(5_000, [dict(pkt, decision_cutoff_at_ms=4_000)])
    p2 = Pipeline(SimpleNamespace(), eng2)
    p2.orchestrator = RecOrch()
    p2.tick(9_000)
    assert ("after", 9_000) in p2.orchestrator.seen and ("on_data", 9_000) in p2.orchestrator.seen
    assert eng2.now_ms == 9_000 and all(t <= eng2.now_ms for _, t in p2.orchestrator.seen)


# ---------------------------------------------------------------- 3
def test_tick_engine_clock_monotonic_across_out_of_order_ticks():
    eng = _real_engine_with_pending_bar()
    hi, lo = CUTOFF - 500, CUTOFF - 1_100                       # both before the cutoff: nothing is due
    assert eng.tick(hi) == [] and eng.now_ms == hi
    assert eng.tick(lo) == []                                   # an older tick must not move the clock back ...
    assert eng.now_ms == hi
    assert eng.syms[SYM].pending                                # ... nor freeze the bar early
    out = eng.tick(CUTOFF)                                      # the cutoff is reached: now it freezes, once
    assert len(_bar_closed(out)) == 1 and eng.now_ms == CUTOFF
    assert eng.tick(lo) == [] and eng.now_ms == CUTOFF


# ---------------------------------------------------------------- S11 helpers
T_END = 1_760_000_400_000 - 1_760_000_400_000 % (3_600_000 * 4)           # fixture clock, a minute boundary


def _s11_orch(offset=None, synced=True, now0=0):
    from execution_agent.agent import ExecutionAgent
    from execution_agent.candle import CandleMarket
    from orchestrator.orchestrator import Orchestrator
    from risk_agent.manager import RiskManager

    from .fixtures_market import FILTERS
    from .test_execution import C
    cfg = C()
    cfg.symbols = ["BTCUSDT"]
    mk = CandleMarket(cfg.symbols, FILTERS)
    mk.set_close("BTCUSDT", 100.0, T_END)
    risk = RiskManager(cfg, "REPLAY", run_id="r", data=mk, price_basis="CANDLE_CLOSE_APPROX")
    ex = ExecutionAgent(cfg, "CANDLE_APPROXIMATION", run_id="x", data=mk, risk=risk)
    orch = Orchestrator(cfg, "BACKTEST", data=mk, strategy=None, risk=risk, execution=ex, run_id="o",
                        clock=lambda: 0.0)
    orch.mode = "BINANCE_DEMO"
    orch.engine_ref = SimpleNamespace(clock_synced=synced, clock_offset_ms=offset, processing_backlog_ms=None)
    orch.now = now0
    return orch


def _run_s11(orch, now):
    dec = {"decision_ms": T_END, "status": "DECIDED", "decision_id": f"s11:{T_END}", "universe": ["BTCUSDT"],
           "candidates": []}
    it = {"symbol": "BTCUSDT", "direction": "LONG", "close": 100.0, "available_ms": T_END}
    out = orch.on_s11(dec, [it], {}, now)
    run = [x for x in out if x["record_kind"] == "run"][0]
    assert run["outcome"] != "SIMULATED_ORDER_SUBMITTED"       # data_quality empty -> never an order
    assert "DATA_UNKNOWN" in run["data"]["validation_reasons"]
    assert not [x for x in out if "ORDER_SUBMITTED" in str(x.get("outcome"))]
    return run


# ---------------------------------------------------------------- 4
def test_s11_live_accepts_minute_closed_on_exchange_clock_within_offset():
    run = _run_s11(_s11_orch(offset=40), T_END - 30)            # exchange clock = T+10 -> the minute has closed
    assert "CUTOFF_IN_FUTURE" not in run["data"]["validation_reasons"]
    assert run["data"]["decision_clock_basis"].startswith("exchange_clock")
    assert "cutoff_diagnostic" not in run["data"]
    run = _run_s11(_s11_orch(offset=40), T_END - 50)            # exchange clock = T-10 -> not closed yet
    assert "CUTOFF_IN_FUTURE" in run["data"]["validation_reasons"]
    diag = run["data"]["cutoff_diagnostic"]
    assert diag and diag["error_reason"] == "CUTOFF_IN_FUTURE" and diag["timeframe"] == "1m"
    assert diag["expected_cutoff"] == T_END and diag["clock_offset_ms"] == 40
    assert diag["strategy_id"] == "S11" and diag["ahead_ms"] == 50


# ---------------------------------------------------------------- 5
def test_s11_offset_boundary_1000_accepted_1001_local_clock():
    run = _run_s11(_s11_orch(offset=1000), T_END - 1000)        # |offset| == bound: clock is shifted
    assert run["data"]["decision_clock_basis"].startswith("exchange_clock")
    assert "CUTOFF_IN_FUTURE" not in run["data"]["validation_reasons"]
    run = _run_s11(_s11_orch(offset=1001), T_END - 1)           # over the bound: local clock only, T = local + 1
    assert run["data"]["decision_clock_basis"].startswith("local_clock")
    assert "CUTOFF_IN_FUTURE" in run["data"]["validation_reasons"]
    run = _run_s11(_s11_orch(offset=1001), T_END)               # local clock reached T: fine, but still local basis
    assert run["data"]["decision_clock_basis"].startswith("local_clock")
    assert "CUTOFF_IN_FUTURE" not in run["data"]["validation_reasons"]


# ---------------------------------------------------------------- 6
@pytest.mark.parametrize("offset", [-5_000, -40, 0, 40, 999, 1000, 1001, 5_000, None])
def test_s11_cutoff_never_ahead_of_recorded_decision_by_more_than_skew(offset):
    from orchestrator.orchestrator import Orchestrator
    for ahead in (0, 1, 30, 999, 1000, 1001, 3_000):
        run = _run_s11(_s11_orch(offset=offset, synced=offset is not None), T_END - ahead)
        if "CUTOFF_IN_FUTURE" not in run["data"]["validation_reasons"]:
            assert run["decision_cutoff_at_ms"] - run["started_at_ms"] <= Orchestrator.MAX_CLOCK_SKEW_MS, \
                (offset, ahead)


# ---------------------------------------------------------------- 7
def test_s11_deferred_uses_orchestrator_clock():
    run = _run_s11(_s11_orch(offset=None, synced=False, now0=T_END + 5_000), T_END - 2_000)   # older `now` than orch.now
    assert "CUTOFF_IN_FUTURE" not in run["data"]["validation_reasons"]
    run = _run_s11(_s11_orch(offset=None, synced=False, now0=0), T_END - 2_000)               # a real future cutoff
    assert "CUTOFF_IN_FUTURE" in run["data"]["validation_reasons"]
