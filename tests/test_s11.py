"""Strategy 11 (lead-lag): 1m store, feed parsing, model, 10-minute clock, Orchestrator path and backtest.
Every 1-minute series here is a SYNTHETIC TEST FIXTURE (seeded random walks with a known 5-minute lead),
never market data.  No network is used (fake REST / WebSocket objects)."""
import asyncio
import json
import math
import random
from array import array
from decimal import Decimal
from types import SimpleNamespace

import pytest

np = pytest.importorskip("numpy")

from data_agent import minute as MF  # noqa: E402
from data_agent.features import Candle  # noqa: E402
from strategy_agent import leadlag as LL  # noqa: E402
from strategy_agent.suite.settings import SettingsStore  # noqa: E402

M = LL.MIN
SID = "S11_CROSS_CRYPTO_LEAD_LAG"
T_END = 1_760_000_400_000 - 1_760_000_400_000 % (3_600_000 * 4)          # 4h aligned (fixture clock)
P_TEST = {"train_minutes": 600, "volume_window_minutes": 60, "min_symbols": 5, "refit_minutes": 60, "n_lambda": 8,
          "universe_size": 10}


def ll_data(syms=None, minutes=900, seed=3, end=T_END, lead=5, beta=0.8):
    """Leader AUSDT drives every follower with a `lead`-minute delay (TEST FIXTURE)."""
    rnd = random.Random(seed)
    syms = syms or ["AUSDT"] + [f"F{k}USDT" for k in range(7)]
    start = end - minutes * M
    a = [rnd.gauss(0, 0.002) for _ in range(minutes + 1)]
    data = {}
    for si, s in enumerate(syms):
        p, ser = 100.0, {}
        for k in range(minutes + 1):
            r = a[k] if si == 0 else beta * (a[k - lead] if k >= lead else 0) + rnd.gauss(0, 0.0004)
            p *= math.exp(r)
            ser[start + k * M] = {"c": p, "q": 1e6 * (len(syms) - si)}
        data[s] = ser
    return data


# ============================================================== minute store / feed parsing
def test_minute_store_gap_repair_duplicate_invalid_and_trim():
    st = LL.MinuteStore(keep_minutes=10)
    t = T_END
    assert st.add("X", t, 1, 5) == "OK" and st.add("X", t + M, 2, 5) == "OK"
    assert st.add("X", t + 3 * M, 4, 5) == "GAP:1" and st.get("X", t + 2 * M) is None       # missing stays missing
    assert st.missing("X", t, t + 3 * M) == [t + 2 * M]
    assert st.add("X", t + 2 * M, 3, 5) == "REPAIRED" and st.get("X", t + 2 * M) == (3.0, 5.0)
    assert st.add("X", t + 2 * M, 9, 5) == "DUPLICATE" and st.get("X", t + 2 * M)[0] == 3.0   # never overwritten
    assert st.add("X", t + 5 * M, -1, 5) == "INVALID" and st.add("X", t + 5 * M + 1, 1, 5) == "NOT_ON_MINUTE"
    for k in range(4, 700):
        st.add("X", t + k * M, 10 + k, 5)
    assert len(st.s["X"]["c"]) < 700 and st.last("X") == t + 699 * M


def test_feed_parsers_take_closed_bars_only_and_weights():
    k = {"t": T_END, "T": T_END + M - 1, "s": "BTCUSDT", "i": "1m", "c": "101.5", "q": "12345.6", "x": True}
    assert MF.parse_ws(json.dumps({"stream": "btcusdt@kline_1m", "data": {"e": "kline", "k": k}})) == \
        ("BTCUSDT", T_END + M, 101.5, 12345.6)
    assert MF.parse_ws(json.dumps({"data": {"k": {**k, "x": False}}})) is None               # still open
    rows = [[T_END, "1", "1", "1", "100", "1", T_END + M - 1, "500"], [T_END + M, "1", "1", "1", "101", "1", T_END + 2 * M - 1, "5"]]
    assert MF.parse_rest_rows(rows, T_END + 2 * M - 1) == [(T_END + M, 100.0, 500.0)]        # the open bar is dropped
    assert [MF.kline_weight(x) for x in (99, 100, 500, 1000, 1500)] == [1, 2, 5, 5, 10]


class FakeRest:
    """Answers /fapi/v1/klines from a fixture dict (TEST FIXTURE); counts calls and weights."""

    def __init__(self, data, now):
        self.data, self.now, self.calls = data, now, []

    async def get(self, path, params, weight, group=None):
        self.calls.append((path, dict(params), weight))
        ser = self.data[params["symbol"]]
        rows = []
        for tau in sorted(ser):
            o = tau - M
            if o >= params["startTime"] and len(rows) < params["limit"]:
                rows.append([o, "0", "0", "0", str(ser[tau]["c"]), "0", tau - 1, str(ser[tau]["q"])])
        return rows, json.dumps(rows), 0, 0


def test_feed_backfill_paging_repair_and_websocket_closed_only():
    data = ll_data(minutes=2000)
    now = T_END + 5_000
    rest = FakeRest(data, now)
    cfg = SimpleNamespace(ws=SimpleNamespace(market_url="wss://x/market", max_message_bytes=1 << 20, backoff_initial_s=0.01,
                                             backoff_max_s=0.02, stall_timeout_s=1))
    f = MF.MinuteFeed(cfg, rest, lambda: {"AUSDT"}, keep_minutes=5000, clock=lambda: now)
    asyncio.run(f.backfill("AUSDT", 1802))                                 # the service backfills history + 2 minutes
    assert f.sym_state["AUSDT"]["backfill"] == "OK" and len(rest.calls) == 2 and rest.calls[0][2] == 10
    assert f.store.get("AUSDT", T_END) is not None and not f.store.missing("AUSDT", T_END - 1800 * M, T_END)
    # a hole is repaired from REST (the same verified source), nothing is interpolated
    e = f.store.s["AUSDT"]
    e["c"][len(e["c"]) - 50] = float("nan")
    n = asyncio.run(f.repair("AUSDT", 1800))
    assert n == 1 and not f.store.missing("AUSDT", T_END - 1800 * M, T_END - M)

    class FakeWS:
        msgs = [json.dumps({"data": {"k": {"t": T_END, "s": "AUSDT", "i": "1m", "c": "1", "q": "1", "x": False}}}),
                json.dumps({"data": {"k": {"t": T_END, "s": "AUSDT", "i": "1m", "c": "123", "q": "7", "x": True}}})]

        def __init__(self, url, mb):
            self.url = url

        async def connect(self):
            pass

        async def recv(self):
            if self.msgs:
                return self.msgs.pop(0)
            f.enabled = False
            await asyncio.sleep(0)
            raise asyncio.TimeoutError()

        async def close(self):
            pass
    f.ws_factory = FakeWS
    f.enabled = True
    asyncio.run(f._ws_loop(["AUSDT"], asyncio.Event()))
    assert f.store.get("AUSDT", T_END + M) == (123.0, 7.0) and f.stats["bars_ws"] == 1


# ============================================================== model
def test_rows_purge_and_embargo():
    p = {**LL.DEFAULTS, **P_TEST}
    rows = LL.training_rows(T_END, p)
    assert rows[-1] + LL.HORIZON_MIN * M <= T_END
    tr, val = LL.split_rows(rows, p)
    assert tr[-1] + LL.HORIZON_MIN * M <= val[0] and len(rows) - len(tr) - len(val) == 9


def test_fit_learns_leader_from_history_only_no_future_leak_and_process_path_equal():
    data = ll_data()
    p = {**LL.DEFAULTS, **P_TEST}
    st = LL.as_store(data)
    uni, _ = LL.universe_at(st, T_END, p)
    fit = LL.fit_models(st, uni, T_END, p)
    m = fit["models"]["F0USDT"]
    assert m["label_end_max_ms"] <= T_END and m["train_cutoff_ms"] == T_END
    top = max(m["nonzero_weights"], key=lambda k: abs(m["nonzero_weights"][k]))
    assert top == "AUSDT:r5m" and m["nonzero_weights"][top] > 0
    pred = LL.predict(m, st, T_END)
    fut = {s: {**ser, **{T_END + k * M: {"c": 1e9, "q": 1e12} for k in range(1, 30)}} for s, ser in data.items()}
    st2 = LL.as_store(fut)
    m2 = LL.fit_models(st2, uni, T_END, p)["models"]["F0USDT"]
    assert np.allclose(m2["beta_std"], m["beta_std"]) and LL.predict(m2, st2, T_END) == pred
    arr = LL.export_arrays(st, uni, T_END - LL.history_minutes(p) * M, T_END)
    via = LL.fit_job(arr, uni, T_END, p)["models"]["F0USDT"]                # what the worker process computes
    assert np.allclose(via["beta_std"], m["beta_std"])


def test_universe_as_of_t_stale_gap_and_insufficient_symbols():
    data = ll_data()
    p = {**LL.DEFAULTS, **P_TEST}
    data["F6USDT"][T_END + M] = {"c": 100, "q": 1e15}                       # huge volume only after T
    uni, why = LL.universe_at(LL.as_store(data), T_END, {**p, "universe_size": 6})
    assert "F6USDT" not in uni and why["F6USDT"] == "OUTSIDE_UNIVERSE_SIZE"
    del data["F5USDT"][T_END]
    del data["F4USDT"][T_END - 300 * M]
    st = LL.as_store(data)
    uni, why = LL.universe_at(st, T_END, p)
    assert why["F5USDT"] == "STALE_OR_MISSING_LAST_BAR" and why["F4USDT"] == "INCOMPLETE_1M_HISTORY"
    eng = LL.LeadLagEngine({**P_TEST, "min_symbols": 7}, cost_round_trip=0.0012)
    eng.fit = {"fit_cutoff_ms": T_END - 5 * M, "models": {}, "skipped": {}, "universe": []}
    rec = eng.rebalance(st, T_END)
    assert rec["status"] == "NO_TRADE" and rec["reason"] == "INSUFFICIENT_SYMBOLS" and not rec["candidates"]


def test_rebalance_clock_model_state_ranking_sign_cost_and_positions(monkeypatch):
    st = LL.as_store(ll_data())
    eng = LL.LeadLagEngine(P_TEST, cost_round_trip=0.0012)
    assert eng.rebalance(st, T_END + M)["status"] == "NOT_A_REBALANCE_TIME"
    assert eng.rebalance(st, T_END)["reason"] == "MODEL_NOT_READY"                 # no model -> no trade
    assert eng.rebalance(st, T_END)["status"] == "DUPLICATE_REBALANCE"
    syms = ["AUSDT"] + [f"F{k}USDT" for k in range(7)]
    fake = {s: {"target": s, "cols": [], "mu": [], "sd": [], "beta_std": [], "intercept": 0, "sigma10": 0.004,
                "nonzero_weights": {}, "train_cutoff_ms": T_END - 5 * M, "lambda": 0, "lambda_ratio": 0,
                "validation_mse": 0, "train_rows": 1, "purged_rows": 9} for s in syms}
    preds = {"AUSDT": 0.004, "F0USDT": 0.0005, "F1USDT": -0.003, "F2USDT": 0.0, "F3USDT": 0.001, "F4USDT": -0.0001,
             "F5USDT": 0.002, "F6USDT": -0.0005}
    monkeypatch.setattr(LL, "predict", lambda m, s, T: preds[m["target"]])
    T2 = T_END - 600_000
    eng.fit = {"fit_cutoff_ms": T2 - 5 * M, "models": fake, "skipped": {}, "universe": syms}
    rec = eng.rebalance(LL.as_store(ll_data(end=T2)), T2, positions={"F5USDT": True})
    assert rec["status"] == "DECIDED" and rec["quantile_k"] == 1
    assert [(c["symbol"], c["direction"]) for c in rec["candidates"]] == [("AUSDT", "LONG"), ("F1USDT", "SHORT")]
    T3 = T2 - 600_000
    eng.fit["fit_cutoff_ms"] = T3 - 5 * M
    preds.update({"AUSDT": 0.001, "F0USDT": 0.0005, "F1USDT": 0.0004, "F2USDT": 0.0003, "F3USDT": 0.0002,
                  "F4USDT": 0.0001, "F5USDT": 0.00005, "F6USDT": 0.00002})
    eng.p["quantile"] = 0.125
    rec = eng.rebalance(LL.as_store(ll_data(end=T3)), T3)
    assert rec["candidates"] == [] and rec["skipped"]["AUSDT"] == "EXPECTED_MOVE_BELOW_COST"
    assert rec["skipped"]["F6USDT"] == "SHORT_PREDICTION_NOT_NEGATIVE"
    T4 = T_END + 600_000 * 30                                                         # model far older than allowed
    eng.fit["fit_cutoff_ms"] = T4 - 200 * 60 * 1000
    assert eng.rebalance(st, T4)["reason"] == "MODEL_STALE"


# ============================================================== live service clock
def test_service_fits_before_boundary_decides_once_and_never_backfills_a_missed_boundary(monkeypatch):
    from memobot import s11_service as SV
    st = SettingsStore(None)
    st.update(SID, {"active": True, "params": {"train_minutes": 600, "min_symbols": 5}})
    clock = {"t": T_END - 4 * M + 3000}                                     # started 4 minutes before a boundary
    runner = SimpleNamespace(settings=st, cfg=__import__("tests.test_execution", fromlist=["C"]).C(),
                             rest=None, market=SimpleNamespace(universe_set=lambda: None), orchestrator=None,
                             execution=None, pipeline=SimpleNamespace(news=None, _notify=lambda x: None))
    sv = SV.S11Service(runner, clock=lambda: clock["t"])
    fits, decides = [], []
    monkeypatch.setattr(sv, "_start_fit", lambda T: fits.append(T))
    monkeypatch.setattr(sv, "decide", lambda T, now: decides.append(T))
    stop = asyncio.Event()
    for k in range(0, 25):                                                    # 25 minutes of ticks
        clock["t"] = T_END - 4 * M + 3000 + k * M + 16_000
        asyncio.run(sv.tick(stop))
        asyncio.run(sv.tick(stop))                                            # same minute twice: no repeat
    assert decides == [T_END, T_END + 600_000, T_END + 1_200_000]
    assert fits == [T_END + 5 * M, T_END + 15 * M]                            # 5 minutes before the next boundaries
    assert sv.feed.enabled is True
    st.update(SID, {"active": False})
    asyncio.run(sv.tick(stop))
    assert sv.feed.enabled is False                                           # inactive: feed off, nothing decided


# ============================================================== Orchestrator path + common backtest engine
def _universe_and_candles(days=3, seed=5):
    syms = ["AUSDT", "BTCUSDT"] + [f"F{k}USDT" for k in range(6)]
    minutes = days * 1440
    data = ll_data(syms, minutes=minutes, seed=seed, end=T_END)
    start = T_END - minutes * M
    D = lambda x: Decimal(f"{x:.6f}")                                         # noqa: E731
    bt = data["BTCUSDT"]
    cs = []
    for o in range(start, T_END - 15 * M + 1, 15 * M):                         # 15m candles = the same 1m path
        cl = [bt[o + k * M]["c"] for k in range(0, 16)]
        prev = cl[0]
        h, l = max(cl), min(cl)
        cs.append(Candle(o, o + 15 * M - 1, D(prev), D(h), D(l), D(cl[-1]), D(10), D(10 * cl[-1]), 10, D(5),
                         D(5 * cl[-1]), source="test_fixture"))
    arrays = {}
    for s in syms:
        t0 = start
        c = array("d", [data[s][t0 + k * M]["c"] for k in range(minutes + 1)])
        q = array("d", [data[s][t0 + k * M]["q"] for k in range(minutes + 1)])
        arrays[s] = (t0, c.tobytes(), q.tobytes())
    return data, cs, arrays


def test_s11_through_orchestrator_coordinator_risk_and_execution_in_the_backtest_engine():
    from backtest.engine import run_one

    from .fixtures_market import FILTERS
    from .test_execution import C
    data, cs, arrays = _universe_and_candles()
    st = SettingsStore(None, ["BTCUSDT"])
    st.update(SID, {"active": True, "symbols": ["BTCUSDT"],
                    "params": {"train_minutes": 600, "min_symbols": 5, "universe_size": 10, "refit_minutes": 60}})
    entries = {SID: st.get(SID)}
    start = T_END - 1440 * M
    p = {"run_id": "bt-s11", "symbols": ["BTCUSDT"], "start_ms": start, "end_ms": T_END - 15 * M, "capital": 100000,
         "fee_bps": 5, "slippage_bps": 2, "include_fees": True, "include_slippage": True, "include_funding": False,
         "strategies": [SID]}
    r = run_one(C(), p, {"BTCUSDT": cs}, {"__s11__": arrays}, FILTERS, None, [SID], entries, "S11")
    s11 = r["s11"]
    assert s11["decisions"] == (p["end_ms"] - start) // 600_000 + 1 or s11["decisions"] > 100
    assert s11["fits"] >= 20 and not s11["fit_errors"]
    trades = r["trades"]
    assert trades and all(t["strategy_id"] == SID for t in trades)
    opens = {c.open_time_ms: float(c.o) for c in cs}
    for t in trades:
        bo = t["entry_ms"] - t["entry_ms"] % (15 * M)                             # simulated arrival inside the bar
        assert bo in opens and t["entry_ms"] - bo < 1000                         # next 15m open (common fill model)
        slip = 2 / 10000
        exp = opens[bo] * (1 + slip if t["direction"] == "LONG" else 1 - slip)
        assert math.isclose(t["entry_price"], exp, rel_tol=1e-9)
        assert t["initial_stop"] is not None and t["risk_usdt"] > 0                 # sized by the Risk Manager
    r2 = run_one(C(), {**p, "run_id": "bt-s11b"}, {"BTCUSDT": cs}, {"__s11__": arrays}, FILTERS, None, [SID], entries, "S11")
    assert [(t["entry_ms"], t["direction"]) for t in r2["trades"]] == [(t["entry_ms"], t["direction"]) for t in trades]


def test_on_s11_is_idempotent_and_unselected_symbols_are_never_forwarded():
    from execution_agent.agent import ExecutionAgent
    from execution_agent.candle import CandleMarket
    from orchestrator.build import build_coordinator
    from orchestrator.orchestrator import Orchestrator
    from risk_agent.manager import RiskManager
    from strategy_agent.suite.agent import SuiteStrategyAgent

    from .fixtures_market import FILTERS
    from .test_execution import C
    cfg = C()
    cfg.symbols = ["BTCUSDT"]
    cfg.strategy.engine = "SUITE10"                                            # production stack: with the coordinator
    mk = CandleMarket(cfg.symbols, FILTERS)
    mk.set_close("BTCUSDT", 100.0, T_END)
    risk = RiskManager(cfg, "REPLAY", run_id="r", data=mk, price_basis="CANDLE_CLOSE_APPROX")
    ex = ExecutionAgent(cfg, "CANDLE_APPROXIMATION", run_id="x", data=mk, risk=risk)
    st = SettingsStore(None, ["BTCUSDT", "ETHUSDT"])
    st.update(SID, {"active": True, "symbols": ["BTCUSDT"]})
    ag = SuiteStrategyAgent(cfg, "REPLAY", run_id="s", data=mk, scenario="TECHNICAL_ONLY", settings=st, risk=risk,
                            execution=ex, orchestrated=True)
    co = build_coordinator(cfg, "BACKTEST", ag, ex, risk, run_id="c")
    assert co is not None
    orch = Orchestrator(cfg, "BACKTEST", data=mk, strategy=ag, risk=risk, execution=ex, run_id="o", clock=lambda: 0.0,
                        coordinator=co)
    dec = {"decision_ms": T_END, "status": "DECIDED", "decision_id": f"s11:{T_END}", "universe": ["BTCUSDT"],
           "quantile_k": 1, "cost_round_trip": 0.0014, "candidates": []}
    it = {"symbol": "BTCUSDT", "direction": "LONG", "prediction": 0.004, "rank": 8, "of": 8, "sigma10": 0.004,
          "model": {"train_cutoff_ms": T_END - 5 * M}, "close": 100.0, "available_ms": T_END}
    out = orch.on_s11(dec, [it], {}, T_END + 1)
    runs = [x for x in out if x["record_kind"] == "run"]
    assert runs and runs[0]["outcome"] == "SIMULATED_ORDER_SUBMITTED"
    ev = [x for x in ag.records if x.get("record_kind") == "evaluation" and x.get("event") == "S11_REBALANCE"][0]
    plan = ev["raw_technical_results"][SID]["plan"]
    assert plan["stop"] < 100 and plan["frozen"]["prediction_10m_logret"] == 0.004 and plan["target_r"] is None
    again = orch.on_s11(dec, [it], {}, T_END + 2)
    assert any(x.get("event") == "DUPLICATE_RUN_IGNORED" for x in again)
    assert sum(1 for o in ex.orders.values() if o.get("kind") == "ENTRY") == 1
    # a symbol not selected in S11's coins: recorded, not traded
    assert st.update(SID, {"symbols": ["ETHUSDT"]})[0]
    dec2 = {**dec, "decision_ms": T_END + 600_000, "decision_id": "s11:x"}
    out = orch.on_s11(dec2, [{**it}], {}, T_END + 600_001)
    r2 = [x for x in out if x["record_kind"] == "run"][0]
    assert r2["outcome"] == "NO_TRADE"


def test_backtest_validation_allows_s11_with_verified_universe_and_limits_range():
    from memobot.backtest_service import validate_params

    from .test_execution import C
    st = SettingsStore(None)
    raw = {"symbols": ["BTCUSDT"], "start": "2025-01-01", "end": "2025-01-10", "strategies": [SID], "capital": 10000,
           "fee_bps": 5, "slippage_bps": 2, "include_fees": True, "include_slippage": True, "include_funding": False}
    v, err = validate_params(raw, C(), st, 1_790_000_000_000, extra={"BTCUSDT", "SOLUSDT"})
    assert v is not None and not err
    v, err = validate_params(raw, C(), st, 1_790_000_000_000, extra=None)
    assert v is None and any("ilk 100" in e for e in err)
    v, err = validate_params({**raw, "end": "2025-01-30"}, C(), st, 1_790_000_000_000, extra={"BTCUSDT"})
    assert v is None and any("14 gün" in e for e in err)


def test_service_decide_forwards_only_selected_live_symbols_and_fits_in_a_separate_process():
    """S11Service.decide with a real Orchestrator stack; the fit runs in the process pool (real worker)."""
    from execution_agent.agent import ExecutionAgent
    from execution_agent.candle import CandleMarket
    from memobot import s11_service as SV
    from orchestrator.build import build_coordinator
    from orchestrator.orchestrator import Orchestrator
    from risk_agent.manager import RiskManager
    from strategy_agent.suite.agent import SuiteStrategyAgent

    from .fixtures_market import FILTERS
    from .test_execution import C
    syms = ["AUSDT", "BTCUSDT"] + [f"F{k}USDT" for k in range(6)]
    data = ll_data(syms, minutes=1500, end=T_END)
    cfg = C()
    cfg.symbols = ["BTCUSDT"]
    cfg.strategy.engine = "SUITE10"
    mk = CandleMarket(cfg.symbols, FILTERS)
    mk.set_close("BTCUSDT", data["BTCUSDT"][T_END]["c"], T_END)
    risk = RiskManager(cfg, "REPLAY", run_id="r", data=mk, price_basis="CANDLE_CLOSE_APPROX")
    ex = ExecutionAgent(cfg, "CANDLE_APPROXIMATION", run_id="x", data=mk, risk=risk)
    st = SettingsStore(None, ["BTCUSDT"])
    st.update(SID, {"active": True, "symbols": ["BTCUSDT"],
                    "params": {"train_minutes": 600, "min_symbols": 5, "universe_size": 10}})
    ag = SuiteStrategyAgent(cfg, "REPLAY", run_id="s", data=mk, scenario="TECHNICAL_ONLY", settings=st, risk=risk,
                            execution=ex, orchestrated=True)
    co = build_coordinator(cfg, "BACKTEST", ag, ex, risk, run_id="c")
    orch = Orchestrator(cfg, "BACKTEST", data=mk, strategy=ag, risk=risk, execution=ex, run_id="o", clock=lambda: 0.0,
                        coordinator=co)
    notified = []
    runner = SimpleNamespace(settings=st, cfg=cfg, rest=None, market=SimpleNamespace(universe_set=lambda: set(syms)),
                             orchestrator=orch, execution=ex, pipeline=SimpleNamespace(news=None, _notify=notified.extend))
    sv = SV.S11Service(runner, clock=lambda: T_END + 1)
    sv.feed.store = LL.as_store(data)
    sv.feed.symbols = syms

    async def fit():
        sv._start_fit(T_END - 5 * M)
        await sv.fit_future                                                  # asyncio future of the worker process
        await asyncio.sleep(0)
    asyncio.run(fit())
    sv.pool.shutdown(wait=True)
    assert sv.fit_state["state"] == "READY" and sv.engine.fit["fit_cutoff_ms"] == T_END - 5 * M
    assert sv.fit_state["models"] == len(syms)
    dec, out = sv.decide(T_END, T_END + 1)
    assert dec["status"] == "DECIDED"
    assert set(sv.decisions[0]["forwarded"]) <= {"BTCUSDT"}                                           # only S11-selected symbols with live data
    assert all(v in ("NOT_SELECTED_IN_S11_COINS", "NO_LIVE_DATA_FOR_EXECUTION") for v in dec["not_forwarded"].values())
    assert any(r.get("record_kind") == "s11_rebalance" for r in notified)
    assert sv.decide(T_END, T_END + 2)[0]["status"] == "DUPLICATE_REBALANCE"
    v = sv.view()
    assert v["model"]["models"] == len(syms) and v["decisions"][0]["decision_ms"] == T_END
