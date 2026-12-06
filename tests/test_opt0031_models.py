"""OPT-003.1 H1-H8 - mathematical tests of the eight new models against known values / simulated ground truth."""
import math

import numpy as np
import pytest

from statlib import core2 as C


def test_f_distribution_and_bh_fdr_reference_values():
    assert C.f_sf(4.9646, 1, 10) == pytest.approx(0.05, abs=5e-4)          # F(1,10) 95 % quantile
    assert C.f_sf(2.7109, 3, 30) == pytest.approx(0.0625, abs=5e-3)
    assert C.betainc(2, 3, 0.4) == pytest.approx(0.5248, abs=1e-4)
    r = C.bh_fdr([0.01, 0.02, 0.03, 0.2], 0.05)
    assert r["rejected"] == [True, True, True, False]
    assert C.bh_fdr([0.01, 0.5, 0.6], 0.05)["rejected"] == [True, False, False]


def test_sm22_logistic_recovers_truth_and_refuses_one_class():
    rng = np.random.default_rng(1)
    s = rng.uniform(0, 100, 3000)
    y = (rng.random(3000) < 1 / (1 + np.exp(-(-3 + 0.06 * s)))).astype(float)
    m = C.logistic_calibration(s, y, l2=0.0)
    assert m["status"] == "OK" and m["a"] == pytest.approx(-3, abs=0.4) and m["b"] == pytest.approx(0.06, abs=0.008)
    assert m["test"]["calibration_error"] < 0.05 and 0 < m["test"]["brier"] < 0.25
    assert C.logistic_calibration(s, np.ones(3000))["status"] == "INSUFFICIENT_SAMPLE"
    assert C.logistic_calibration(s[:20], y[:20])["status"] == "INSUFFICIENT_SAMPLE"


def test_sm23_pav_and_isotonic():
    assert C.pav([1, 3, 2]).tolist() == [1, 2.5, 2.5]
    rng = np.random.default_rng(2)
    s = rng.uniform(0, 100, 2000)
    y = (rng.random(2000) < s / 100).astype(float)
    r = C.isotonic_calibration(s, y)
    assert r["status"] == "OK" and r["test"]["calibration_error"] < 0.07 and "vs_logistic" in r
    assert np.all(np.diff(r["knots"]["y"]) >= -1e-12)


def test_sm25_monte_carlo_methods():
    pn = [1.0] * 50
    r = C.monte_carlo(pn, 200)
    assert r["median_ending_equity"] == pytest.approx(1050) and r["prob_ruin"] == 0 and r["max_drawdown_pct"]["p95"] == 0
    rng = np.random.default_rng(3)
    x = rng.normal(0.1, 5, 300)
    for meth in ("iid", "block", "stationary"):
        assert C.monte_carlo(x, 200, method=meth, block_length=10)["status"] == "OK"
    m2 = C.monte_carlo(np.column_stack([x, -x]), 100)
    assert m2["correlation_preserving"] and m2["median_ending_equity"] == pytest.approx(1000.0)
    assert C.monte_carlo([1.0] * 5)["status"] == "INSUFFICIENT_SAMPLE"


def test_sm27_garch_recovers_simulated_parameters():
    rng = np.random.default_rng(4)
    w, a, b, n = 1e-5, 0.10, 0.85, 3000
    r, s2 = np.empty(n), w / (1 - a - b)
    for t in range(n):
        r[t] = rng.normal() * math.sqrt(s2)
        s2 = w + a * r[t] ** 2 + b * s2
    g = C.garch11(r)
    assert g["status"] == "OK" and g["persistence"] == pytest.approx(0.95, abs=0.04) and g["alpha"] == pytest.approx(0.1, abs=0.05)
    assert g["omega"] > 0 and g["persistence"] < 1 and len(g["forecast_vol"]) == 1
    assert C.garch11(r[:50])["status"] == "INSUFFICIENT_SAMPLE"


def test_sm28_hmm_separates_volatility_regimes_with_filtered_probs():
    rng = np.random.default_rng(5)
    st = np.repeat([0, 1, 0, 1], 150)
    x = np.where(st == 0, rng.normal(0, 0.5, st.size), rng.normal(0, 3.0, st.size))
    h = C.hmm_gaussian(np.abs(x), 2)
    pred = h["filtered"].argmax(axis=1)
    assert h["status"] == "OK" and np.mean(pred == st) > 0.85
    assert h["variances"][0][0] < h["variances"][1][0]                     # label 0 = calm
    assert C.hmm_gaussian(x[:50])["status"] == "INSUFFICIENT_SAMPLE"


def test_sm29_var_selects_lag_and_is_stable():
    rng = np.random.default_rng(6)
    A = np.array([[0.5, 0.2], [0.0, 0.3]])
    Y = np.zeros((1500, 2))
    for t in range(1, 1500):
        Y[t] = A @ Y[t - 1] + rng.normal(0, 1, 2)
    v = C.var_fit(Y, max_lag=4, criterion="bic")
    assert v["status"] == "OK" and v["lag"] == 1 and v["stable"]
    assert np.allclose(np.array(v["coef"])[1:].T, A, atol=0.07)
    assert v["oos_rmse"][0] < v["oos_rmse_zero_forecast"][0]


def test_sm30_granger_detects_lead_and_not_noise():
    rng = np.random.default_rng(7)
    x = rng.normal(size=800)
    y = np.concatenate([[0], 0.6 * x[:-1]]) + rng.normal(scale=0.5, size=800)
    assert C.granger(y, x, 3)["any_significant"]
    z = rng.normal(size=800)
    assert not C.granger(z, x, 3)["any_significant"]


def test_sm32_pbo_noise_high_true_edge_low():
    rng = np.random.default_rng(8)
    noise = rng.normal(0, 1, (400, 20))
    r = C.pbo_cscv(noise, 8)
    assert r["status"] == "OK" and 0.25 < r["pbo"] < 0.8 and r["experiment_count"] == 70
    edge = noise.copy()
    edge[:, 3] += 0.5
    assert C.pbo_cscv(edge, 8)["pbo"] < 0.05
    assert C.pbo_cscv(noise[:, :2])["status"] == "INSUFFICIENT_SAMPLE"
