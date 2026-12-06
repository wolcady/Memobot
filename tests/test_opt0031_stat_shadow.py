"""OPT-003.1 M/N - shadow composite never applied; missing inputs stay null; portfolio stats observe-only."""
import numpy as np
import pytest

from orchestrator import stat_shadow as S


def test_composite_shadow_and_missing():
    cp = S.conditional_performance([1.5, -1, 2, -1, 1.2, -1, 0.8, 1.1])
    assert cp["status"] == "OK" and 0.5 < cp["shrunk_win_rate"] < cp["raw_win_rate"]      # shrunk toward 0.5
    c = S.composite_shadow(60.0, cp, 0.05)
    assert c["composite_score"] is not None and c["applied_to_decision"] is False and c["mode"] == "SHADOW"
    m = S.composite_shadow(60.0, S.conditional_performance([]), 0.05)
    assert m["composite_score"] is None and "conditional_performance" in m["missing"]
    assert S.composite_shadow(60.0, cp, None)["expected_value_r"] is None                  # no cost -> not guessed


def test_portfolio_stats_and_correlation_observe_only():
    rng = np.random.default_rng(1)
    a = rng.normal(0, 0.01, 200)
    r = {"A": a, "B": a * 0.9 + rng.normal(0, 0.002, 200), "C": rng.normal(0, 0.01, 200)}
    p = S.portfolio_stats({"A": 0.5, "B": -0.5, "X": 0.1}, r)
    assert p["status"] == "OK" and p["missing"] == ["X"] and p["portfolio_vol_per_bar"] > 0
    cc = S.candidate_correlation(r["A"], {"B": r["B"], "C": r["C"]})
    assert "B" in cc["above_threshold"] and cc["applied_to_decision"] is False
    assert S.vol_scaled_size_suggestion(1.0, 0.02, 0.01)["suggested_qty"] == pytest.approx(0.5)
    assert S.vol_scaled_size_suggestion(1.0, 0.005, 0.01)["suggested_qty"] == pytest.approx(1.0)   # never increased
