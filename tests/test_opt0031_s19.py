"""OPT-003.1 Bölüm F - S19 cross-sectional momentum: universe alignment, multi-horizon normalised momentum, robust
scores, ranking, hysteresis/persistence, basket modes, inverse-vol weights, rebalance planning, costs, score."""
import math

import numpy as np
import pytest

from strategy_agent.suite import xs_s19 as X

H = 3_600_000
T = 500 * H                                   # decision bar open


def make(n_coins=30, n=300, seed=0, trend=None):
    rng = np.random.default_rng(seed)
    bars, meta = {}, {}
    for i in range(n_coins):
        s = f"C{i:02d}USDT"
        mu = (trend or {}).get(s, 0.0)
        lp = np.cumsum(rng.normal(mu, 0.01, n)) + 3
        bars[s] = {T - (n - 1 - k) * H: float(np.exp(lp[k])) for k in range(n)}
        meta[s] = {"tradable": True, "quote_volume": 5e7, "spread_bps": 2.0, "liquidity_rank": i}
    return bars, meta


P = {**X.DEFAULTS}


def test_defaults_and_validation():
    assert (P["short_weight"], P["medium_weight"], P["long_weight"]) == (0.5, 0.3, 0.2)
    assert (P["entry_percentile"], P["exit_percentile"], P["rebalance_minutes"], P["max_long"], P["max_short"]) == (10, 25, 240, 3, 3)
    assert (P["rank_persistence"], P["stop_atr"], P["target_r"], P["vol_lookback"], P["min_universe"]) == (2, 2.0, 2.0, 48, 20)
    assert X.validate(P) == [] and X.validate({**P, "short_weight": 0.6})
    assert sum(X.SCORE_WEIGHTS.values()) == 100


def test_universe_alignment_membership_and_min_size():
    bars, meta = make()
    del bars["C03USDT"][T]                                       # stale coin: last bar missing
    meta["C04USDT"]["tradable"] = False
    members = set(bars) - {"C05USDT"}
    u = X.eligible_universe(bars, meta, members, T, P)
    assert u["excluded"]["C03USDT"] == "STALE_OR_MISSING_DECISION_BAR"
    assert u["excluded"]["C04USDT"] == "NOT_TRADING" and u["excluded"]["C05USDT"] == "NOT_MEMBER_AT_DECISION_TIME"
    assert u["status"] == "OK" and len(u["symbols"]) == 27
    assert X.eligible_universe(bars, meta, None, T, P)["status"] == "UNIVERSE_HISTORY_MISSING"
    small = {k: bars[k] for k in list(bars)[:10]}
    assert X.eligible_universe(small, meta, set(small), T, P)["status"] == "INSUFFICIENT_UNIVERSE"


def test_momentum_formula_matches_definition():
    bars, meta = make()
    s = "C00USDT"
    t = X.momentum_table(bars, [s], T, P)["rows"][s]
    c = np.array([bars[s][T - k * H] for k in range(48, -1, -1)])
    r1 = np.diff(np.log(c))
    sig = max(np.std(r1, ddof=1), P["vol_floor"])
    for h in (4, 12, 24):
        R = math.log(c[-1] / c[-1 - h])
        assert t["R"][h] == pytest.approx(R) and t["M"][h] == pytest.approx(R / (sig * math.sqrt(h) + 1e-9))
    assert t["composite"] == pytest.approx(0.5 * t["M"][4] + 0.3 * t["M"][12] + 0.2 * t["M"][24])
    rv = X.momentum_table(bars, [s], T, {**P, "vol_method": "REALIZED_HORIZON"})["rows"][s]
    assert rv["M"][4] != pytest.approx(t["M"][4])


def test_bad_data_excluded_outlier_winsorized():
    bars, meta = make()
    bars["C01USDT"][T - 3 * H] = bars["C01USDT"][T - 4 * H] * 3     # corrupt print (+110 % in one hour)
    tbl = X.momentum_table(bars, list(bars), T, P)
    assert tbl["excluded"]["C01USDT"] == "SUSPECT_DATA_RETURN"
    vals = {f"S{i}": float(i) for i in range(40)}
    vals["S39"] = 1e6
    sc = X.robust_scores(vals, P)
    assert sc["S39"]["winsor_clipped"] and abs(sc["S39"]["z"]) <= P["score_clip"]


def test_ranking_hysteresis_and_persistence():
    trend = {"C00USDT": 0.004, "C01USDT": 0.004, "C02USDT": 0.004, "C29USDT": -0.004, "C28USDT": -0.004, "C27USDT": -0.004}
    bars, meta = make(trend=trend)
    tbl = X.momentum_table(bars, list(bars), T, P)
    rk = X.rank(tbl, meta, {}, {}, P)
    assert len(rk["long_candidates"]) == 3 and len(rk["short_candidates"]) == 3
    assert rk["table"][0]["percentile"] == 100 and {"rank", "funding_rate", "risk_status", "ret_12h"} <= set(rk["table"][0])
    st = X.RankState()
    z1 = st.update(rk, P)
    assert z1["enter_long"] == [] and z1["enter_short"] == []                 # persistence 2: not on first look
    z2 = X.RankState(st.snapshot()).update(rk, P)
    assert set(z2["enter_long"]) == set(rk["long_candidates"])
    # a holding at the 80th percentile stays (inside top 25 %) - hysteresis
    hold = {rk["table"][5]["symbol"]: {"side": "LONG", "opened_ms": 0}}
    plan = X.rebalance_plan(hold, z2, {}, 20 * H, P)
    assert plan["keep"] == list(hold) and not plan["exit"] and plan["full_rebuild"] is False


def test_basket_modes_and_inverse_vol_bounds():
    vols = {"A": 0.01, "B": 0.02, "C": 0.04, "X": 0.01, "Y": 0.02, "Z": 0.03}
    b = X.basket_weights(["A", "B", "C"], ["X", "Y", "Z"], vols, {}, P)
    w = b["weights"]
    assert b["status"] == "OK" and b["net"] == pytest.approx(0.0) and b["gross"] == pytest.approx(1.0)
    assert w["A"] > w["B"] > w["C"] > 0 and all(0.5 * P["min_weight"] - 1e-9 <= abs(x) <= 0.5 * P["max_weight"] + 1e-9 for x in w.values())
    assert X.basket_weights(["A"], [], vols, {}, P)["status"] == "ONE_SIDED_NOT_ALLOWED"
    betas = {"A": 1.2, "B": 1.0, "C": 1.5, "X": 0.6, "Y": 0.8, "Z": 0.7}
    bn = X.basket_weights(["A", "B", "C"], ["X", "Y", "Z"], vols, betas, {**P, "mode": "BETA_NEUTRAL_BASKET"})
    assert bn["status"] == "OK" and abs(bn["beta_exposure"]) <= P["beta_tolerance"] and bn["net"] != pytest.approx(0.0)
    assert X.basket_weights(["A"], ["X"], vols, {"A": 1, "X": None}, {**P, "mode": "BETA_NEUTRAL_BASKET"})["status"] == "BETA_UNKNOWN"
    d = X.basket_weights(["A", "B"], ["X"], vols, {}, {**P, "mode": "DIRECTIONAL_RANKING"}, regime_side="LONG")
    assert d["status"] == "OK" and all(x > 0 for x in d["weights"].values())
    assert X.basket_weights(["A", "B"], ["X", "Y"], vols, {}, P, free_slots=2)["weights"].keys() == {"A", "X"}


def test_rebalance_turnover_cost_filter_and_exits():
    zones = {"keep_long_zone": set(), "keep_short_zone": set(), "enter_long": [], "enter_short": []}
    hold = {"OLD": {"side": "LONG", "opened_ms": 0}, "NEW": {"side": "LONG", "opened_ms": 20 * H - 60_000}}
    plan = X.rebalance_plan(hold, zones, {"A": 0.3, "B": 0.2, "X": -0.3}, 20 * H, {**P, "max_turnover_per_rebalance": 2},
                            edge_bps={"A": 50, "B": 5, "X": 50})
    assert {"symbol": "OLD", "reason": "RANK_EXIT"} in plan["exit"] and "NEW" in plan["keep"]   # min holding
    assert plan["turnover"] <= 2 and all(e["symbol"] != "B" for e in plan["enter"])           # B fails cost filter


def test_costs_include_adverse_funding_only():
    c = X.expected_cost("LONG", 1000, 2, 0.0001, 2 * H, 0, 24, P)
    assert c["adverse_funding"] == pytest.approx(0.0001 * 1000 * 3) and c["total"] > c["commission"]
    assert X.expected_cost("SHORT", 1000, 2, 0.0001, 2 * H, 0, 24, P)["adverse_funding"] == 0.0
    assert X.expected_cost("LONG", 1000, 2, None, None, 0, 24, P)["funding_known"] is False
    s, t = X.stop_target("SHORT", 100, 2, P)
    assert s == 104 and t == 92


def test_full_evaluation_and_strategy_locked():
    trend = {"C00USDT": 0.004, "C01USDT": 0.004, "C02USDT": 0.004, "C29USDT": -0.004, "C28USDT": -0.004, "C27USDT": -0.004}
    bars, meta = make(trend=trend)
    st = X.RankState()
    X.evaluate(bars, meta, set(bars), T, {}, {}, st, {}, {})
    r = X.evaluate(bars, meta, set(bars), T, {}, {}, st, {}, {})
    assert r["status"] == "OK" and len(r["plan"]["enter"]) == 2                # turnover cap 2 per rebalance
    assert r["basket"]["status"] == "OK" and r["plan"]["deferred"]
    from strategy_agent.suite.s17_19 import S19CrossSectionalMomentum as C
    assert C.available is False and C.default_tf == "1h"
