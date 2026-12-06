"""OPT-003.1 Bölüm D - S17 Cointegration Pairs: discovery, EG p-value + FDR, half-life, z cutoff, entries, hedge,
risk sizing, exits, group trailing, score and the group signal executed on the MOCK exchange (nothing is sent)."""
import math

import numpy as np
import pytest

from execution_agent import group_engine as GE
from statlib.core2 import mackinnon_pvalue
from strategy_agent.suite import pairs_s17 as S

H = 3_600_000
P = {**S.DEFAULTS}


def _series(n=900, seed=0, phi=0.85, beta=1.3, kind="coint"):
    rng = np.random.default_rng(seed)
    lb = np.cumsum(rng.normal(0, 0.01, n)) + math.log(50)
    e = np.zeros(n)
    for t in range(1, n):
        e[t] = phi * e[t - 1] + rng.normal(0, 0.004)
    la = 0.2 + beta * lb + e if kind == "coint" else np.cumsum(rng.normal(0, 0.01, n)) + 0.6 * lb
    return np.exp(la), np.exp(lb)


def _dict(px):
    return {i * H: float(v) for i, v in enumerate(px)}


META = {s: {"tradable": True, "quote_volume": 1e8, "spread_bps": 2.0, "liquidity_rank": i} for i, s in
        enumerate(["AUSDT", "BUSDT", "CUSDT", "DUSDT"], 1)}


def test_mackinnon_pvalue_matches_critical_values():
    assert mackinnon_pvalue(-3.34, 2) == pytest.approx(0.05, abs=0.002)     # EG 5 % asymptotic cv -3.34
    assert mackinnon_pvalue(-3.90, 2) == pytest.approx(0.01, abs=0.001)
    assert mackinnon_pvalue(-2.86, 1) == pytest.approx(0.05, abs=0.002)     # ADF 5 % cv -2.86
    assert mackinnon_pvalue(-2.86, 2) > 0.1                                 # EG p != ADF p for the same tau


def test_discovery_finds_cointegrated_pair_and_rejects_others():
    a, b = _series(seed=1)
    c, d = _series(seed=2, kind="rw")
    rng = np.random.default_rng(9)
    series = {"AUSDT": _dict(a), "BUSDT": _dict(b), "CUSDT": _dict(c), "DUSDT": _dict(np.exp(np.cumsum(rng.normal(0, .01, 900)) + 3))}
    r = S.discover_pairs(series, META, P)
    assert r["n_candidates"] == 6 and r["fdr"]
    got = {(x["a"], x["b"]) for x in r["pairs"]}
    assert ("AUSDT", "BUSDT") in got
    pr = [x for x in r["pairs"] if (x["a"], x["b"]) == ("AUSDT", "BUSDT")][0]
    assert pr["beta"] == pytest.approx(1.3, abs=0.1) and 2 <= pr["half_life_bars"] <= 72
    assert pr["eg_pvalue"] < 0.05 and pr["settings"]["deterministic_term"] == "c" and pr["model"]["model_version"]
    assert all(("DUSDT" not in (x["a"], x["b"])) for x in r["pairs"])        # independent walk never passes
    reasons = " ".join(" ".join(x["reasons"]) for x in r["rejected"])
    assert "LOW_CORRELATION" in reasons


def test_no_forward_fill_and_prefilters():
    a, b = _series(seed=3)
    da, db = _dict(a), _dict(b)
    for k in list(db)[100:400]:                     # B has a 300-bar hole: common history shrinks, never filled
        del db[k]
    ts, pa, pb, cov = S.align(da, db)
    assert len(ts) == 600 and cov < 0.7
    r = S.discover_pairs({"AUSDT": da, "BUSDT": db}, META, P)
    assert not r["pairs"] and "INSUFFICIENT_COMMON_HISTORY" in r["rejected"][0]["reasons"][0]
    meta = {**META, "BUSDT": {**META["BUSDT"], "tradable": False}}
    r = S.discover_pairs({"AUSDT": _dict(a), "BUSDT": _dict(b)}, meta, P)
    assert r["rejected"][0]["reasons"] == ["NOT_TRADABLE:BUSDT"]


def test_negative_beta_and_half_life_bounds_rejected():
    a, b = _series(seed=4, beta=-0.8)
    a = np.exp(np.log(a))
    r = S.discover_pairs({"AUSDT": _dict(a), "BUSDT": _dict(b)}, META, {**P, "min_correlation": -1})
    assert not r["pairs"] and any("NEGATIVE_BETA" in x for x in r["rejected"][0]["reasons"])
    a, b = _series(seed=5, phi=0.85)                                       # true half-life ~4.3 bars
    ok = S.discover_pairs({"AUSDT": _dict(a), "BUSDT": _dict(b)}, META, P)
    assert ok["pairs"]
    r = S.discover_pairs({"AUSDT": _dict(a), "BUSDT": _dict(b)}, META, {**P, "max_half_life": 3.0})
    assert not r["pairs"] and any(x.startswith("HALF_LIFE") for x in r["rejected"][0]["reasons"])


def test_fdr_controls_many_random_pairs():
    rng = np.random.default_rng(11)
    syms = [f"X{i}USDT" for i in range(12)]
    common = np.cumsum(rng.normal(0, .01, 900))
    series = {s: _dict(np.exp(3 + common + np.cumsum(rng.normal(0, .006, 900)))) for s in syms}
    meta = {s: {"tradable": True, "quote_volume": 1e8, "spread_bps": 1, "liquidity_rank": i} for i, s in enumerate(syms)}
    r = S.discover_pairs(series, meta, {**P, "min_correlation": 0.0})
    assert r["n_tested"] >= 50 and len(r["pairs"]) <= 2                     # FDR: (almost) no false discoveries


def test_zscore_uses_only_previous_bars():
    s = np.r_[np.zeros(119) + np.random.default_rng(1).normal(0, 1, 119), [0.0, 100.0]]
    z = S.zscore_now(s, 120)
    ref = s[-121:-1]
    assert z["z"] == pytest.approx((100 - ref.mean()) / ref.std(ddof=1))
    assert S.zscore_now(s[:50], 120)["status"] == "INSUFFICIENT_DATA"


def test_entry_modes_and_stop_zone_guard():
    p = {**P}
    assert S.entry_decision(-1.9, -2.1, p)["side"] == "LONG_SPREAD"
    assert S.entry_decision(1.9, 2.2, p)["side"] == "SHORT_SPREAD"
    assert S.entry_decision(-2.1, -2.3, p)["side"] is None                  # already beyond: no cross
    assert S.entry_decision(-1.9, -3.4, p)["reason"].startswith("TOO_CLOSE_TO_STOP")
    p["entry_mode"] = "REENTRY_CONFIRMATION"
    d = S.entry_decision(-1.9, -2.6, p)
    assert d["side"] is None and d["armed"]["LONG_SPREAD"]
    d = S.entry_decision(-2.6, -1.8, p, d["armed"])
    assert d["side"] == "LONG_SPREAD"


def test_hedge_weights_rounding_and_error():
    h = S.hedge_legs(1000, 1.5, 10.0, 20.0, 0.1, 0.1)
    assert h["weight_a"] == pytest.approx(0.4) and h["qty_a"] == pytest.approx(40) and h["qty_b"] == pytest.approx(30)
    assert h["hedge_error_pct"] == pytest.approx(0.0) and h["status"] == "OK"
    h = S.hedge_legs(100, 1.5, 10.0, 200.0, 0.1, 1.0)                        # coarse step on B -> hedge error
    assert h["status"] in ("HEDGE_ERROR_TOO_HIGH", "BELOW_MIN_QTY")


def test_risk_sizing_shrinks_notional_when_stop_widens():
    p = {**P}
    near = S.size_to_budget(10.0, "LONG_SPREAD", 1.2, 0.01, 2.0, 3.5, 10, 20, 0.001, 0.001, p)
    far = S.size_to_budget(10.0, "LONG_SPREAD", 1.2, 0.01, 2.0, 5.0, 10, 20, 0.001, 0.001, p)
    assert near["within_budget"] and far["within_budget"]
    assert far["gross_notional"] < near["gross_notional"]
    r = near["risk"]
    assert r["costs"] > 0 and r["scenario_a_moves"] < 0 and r["scenario_b_moves"] < 0 and r["risk_usdt"] <= 10.0 + 1e-9


def test_exits_including_zero_cross_stop_holding_and_breaks():
    p, m = {**P}, {"beta": 1.2, "half_life_bars": 5}
    assert S.exit_decision("LONG_SPREAD", -2.2, -0.4, 3, p, m)["reason"] == "EXIT_Z"
    assert S.exit_decision("LONG_SPREAD", -2.2, 1.0, 3, p, m)["reason"] == "EXIT_Z_CROSSED_ZERO"   # jump through 0
    assert S.exit_decision("SHORT_SPREAD", 2.2, -0.3, 3, p, m)["reason"] == "EXIT_Z_CROSSED_ZERO"
    assert S.exit_decision("LONG_SPREAD", -2.2, -3.6, 3, p, m)["reason"] == "STOP_Z"
    assert S.exit_decision("LONG_SPREAD", -2.2, -2.0, 48, p, m)["reason"] == "MAX_HOLDING"
    assert S.exit_decision("LONG_SPREAD", -2.2, -2.0, 15, {**p, "holding_mode": "HALF_LIFE"}, m)["reason"] == "MAX_HOLDING"
    assert S.exit_decision("LONG_SPREAD", -2.2, -2.0, 3, p, m, refit={"status": "OK", "eg_pvalue": 0.4, "beta": 1.2})["reason"] == "COINTEGRATION_BROKEN"
    assert S.exit_decision("LONG_SPREAD", -2.2, -2.0, 3, p, m, refit={"status": "OK", "eg_pvalue": 0.01, "beta": 2.0})["reason"] == "BETA_UNSTABLE"
    assert S.exit_decision("LONG_SPREAD", -2.2, -2.0, 3, p, m, hedge_error_pct=9)["reason"] == "HEDGE_DRIFT"
    assert S.exit_decision("LONG_SPREAD", -2.2, -2.0, 3, p, m, funding_cost_r=0.5)["reason"] == "FUNDING_COST_LIMIT"
    assert S.exit_decision("LONG_SPREAD", -2.2, -2.0, 3, p, m, leg_closed=True)["reason"] == "LEG_CLOSED"
    assert not S.exit_decision("LONG_SPREAD", -2.2, -2.0, 3, p, m)["exit"]


def test_group_trailing_is_on_group_pnl_and_only_tightens():
    t = S.GroupTrail(10.0, {"breakeven_at_r": 1.0, "profit_lock": {"at_r": 2.0, "lock_r": 1.0},
                            "r_trail": {"start_r": 2.5, "gap_r": 1.0}})
    assert t.update(5)["floor_usdt"] is None
    assert t.update(12)["floor_usdt"] == 0.0
    assert t.update(21)["floor_usdt"] == pytest.approx(10.0)
    assert t.update(30)["floor_usdt"] == pytest.approx(20.0)
    out = t.update(19)
    assert out["exit"] and out["floor_usdt"] == pytest.approx(20.0)


def test_score_weights_sum_to_100():
    assert sum(S.SCORE_WEIGHTS.values()) == 100
    sc = S.score({"eg_pvalue": 0.001, "half_life_bars": 12}, -2.4, P, 0.5, 1, 30, 0.05)
    assert 70 < sc["score"] <= 100 and set(sc["points"]) == set(S.SCORE_WEIGHTS)


def test_group_signal_runs_on_mock_group_engine():
    from tests.test_opt0031_group_engine import LIM, MemBook, Mock
    model = {"a": "AUSDT", "b": "BUSDT", "beta": 2.0, "model_version": "m1", "half_life_bars": 8}
    h = S.hedge_legs(300, 2.0, 10.0, 20.0, 0.1, 0.1)
    stops = S.catastrophic_stops("LONG_SPREAD", 10.0, 20.0, 0.01, 3.5, 2.0)
    assert stops[0] < 10.0 < 20.0 < stops[1]
    sig = S.group_signal(model, "LONG_SPREAD", h, (10.0, 20.0), stops, 20.0, 0.2, "s17-g1", "c1", z=-2.1)
    assert GE.validate_signal(sig) == []
    m = Mock()
    ex = GE.GroupExecutor(m, MemBook(LIM), clock=lambda: 0)
    g = ex.submit_group(sig)
    assert g.state == "ACTIVE" and [s[1] for s in m.sent] == ["BUY", "SELL"] and len(m.stops) == 2
    assert ex.exit_group("s17-g1").state == "CLOSED"


def test_s17_strategy_defaults_and_cannot_be_enabled():
    from strategy_agent.suite.s17_19 import S17CointPairs as C
    d = {k: v["default"] if isinstance(v, dict) else v.default for k, v in C.PARAMS.items()} if hasattr(
        next(iter(C.PARAMS.values())), "default") else {k: v["default"] for k, v in C.PARAMS.items()}
    assert d["entry_z"] == 2.0 and d["max_entry_z"] == 3.25 and d["exit_z"] == 0.5 and d["stop_z"] == 3.5
    assert d["z_lookback"] == 120 and d["max_holding_bars"] == 48 and d["max_hedge_error_pct"] == 5.0
    assert d["min_half_life"] == 2.0 and d["max_half_life"] == 72.0 and d["max_active_pairs"] == 2
    assert C.available is False and "NOT_CONNECTED" in C.unavailable_reason
