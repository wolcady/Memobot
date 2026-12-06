"""MEMOBOT-OPT-003 T1/T2 - statistical models: mathematical checks against known values; registry / config /
dependency / persistence / mode rules of the engine."""
import json
import math

import numpy as np
import pytest

from statlib import core as K
from statlib import registry as R
from statlib.engine import StatEngine


def _ar1(phi, n, seed=1):
    rng = np.random.default_rng(seed)
    x = [0.0]
    for _ in range(n - 1):
        x.append(phi * x[-1] + rng.normal())
    return np.array(x)


# ------------------------------------------------------------------ T1 mathematics
def test_descriptive_and_zscores():
    x = [1, 2, 3, 4, 5]
    r = K.rolling_mean_std(x, 5)
    assert r["mean"] == 3 and r["std"] == pytest.approx(math.sqrt(2.5))
    assert K.zscore(x, 5)["z"] == pytest.approx((5 - 3) / math.sqrt(2.5))
    assert K.robust_zscore([1, 2, 3, 4, 100], 5)["robust_z"] == pytest.approx((100 - 3) / (1.4826 * 1))
    assert K.percentile_rank([1, 2, 3, 4, 5], 5)["percentile"] == 100
    assert K.zscore([1, 1, 1], 3)["status"] == K.INVALID
    assert K.zscore([1, 2], 5)["status"] == K.INSUFFICIENT
    assert K.zscore([1, float("nan"), 3, 4, 5], 5)["status"] == K.INVALID


def test_ols_recovers_known_coefficients_and_slope_r2():
    rng = np.random.default_rng(3)
    x = rng.normal(size=500)
    y = 2.0 + 3.0 * x + rng.normal(scale=0.1, size=500)
    r = K.ols(y, x)
    assert r["coef"][0] == pytest.approx(2.0, abs=0.02) and r["coef"][1] == pytest.approx(3.0, abs=0.02)
    assert r["r2"] > 0.99
    s = K.slope_r2(np.arange(50) * 2.0 + 5, 50)
    assert s["slope"] == pytest.approx(2.0) and s["r2"] == pytest.approx(1.0)


def test_correlations():
    x = np.arange(100, dtype=float)
    assert K.pearson(x, 3 * x + 1)["r"] == pytest.approx(1.0)
    assert K.pearson(x, -x)["r"] == pytest.approx(-1.0)
    assert K.spearman(x, x ** 3)["rho"] == pytest.approx(1.0)                # monotone, non-linear
    rng = np.random.default_rng(5)
    a = rng.normal(size=400)
    b = np.r_[np.zeros(3), a[:-3]] + rng.normal(scale=0.1, size=400)        # b follows a by 3 bars
    cc = K.cross_correlation(a, b, 6)
    assert cc["best_lag"] == 3 and cc["best_r"] > 0.9


def test_stationarity_cointegration_half_life_against_known_processes():
    assert K.mackinnon_cv(1, 10 ** 9)["5%"] == pytest.approx(-2.86154, abs=1e-6)
    st = K.adf(_ar1(0.5, 1000), lags=1)
    rw = K.adf(np.cumsum(np.random.default_rng(2).normal(size=1000)), lags=1)
    assert st["stationary_5pct"] and not rw["stationary_5pct"] and st["p_value"] is None
    rng = np.random.default_rng(9)
    x = np.cumsum(rng.normal(size=1500)) + 100
    y = 1.5 * x + 5 + _ar1(0.6, 1500, seed=4)
    eg = K.engle_granger(y, x)
    assert eg["cointegrated_5pct"] and eg["beta"] == pytest.approx(1.5, abs=0.02)
    z = np.cumsum(np.random.default_rng(10).normal(size=1500))
    assert not K.engle_granger(z, x)["cointegrated_5pct"]
    hl = K.ar1_half_life(_ar1(0.9, 20000, seed=7))
    assert hl["half_life_bars"] == pytest.approx(-math.log(2) / math.log(0.9), rel=0.08)


def test_volatility_covariance_beta_and_risk_contribution():
    p = 100 * np.exp(np.cumsum(np.full(50, 0.01)))
    assert K.historical_vol(p, 20)["vol"] == pytest.approx(0.0, abs=1e-12)
    # seed variance 0 (constant first 20), then 30 squared returns of 0.02: v = 0.0004 (1 - 0.94^30)
    assert K.ewma_vol(np.r_[np.full(20, 0.02), np.full(30, -0.02)])["vol"] == \
        pytest.approx(math.sqrt(0.0004 * (1 - 0.94 ** 30)), rel=1e-9)
    rng = np.random.default_rng(1)
    X = rng.normal(size=(300, 4))
    lw = K.ledoit_wolf(X)
    assert 0 <= lw["shrinkage"] <= 1 and np.all(np.linalg.eigvalsh(np.array(lw["cov"])) > 0)
    m = rng.normal(scale=0.01, size=1000)
    b = K.beta(1.3 * m + rng.normal(scale=0.001, size=1000), m)
    assert b["beta"] == pytest.approx(1.3, abs=0.02)
    rc = K.risk_contribution([0.5, 0.5], [[0.04, 0.01], [0.01, 0.09]])
    assert sum(rc["contributions"]) == pytest.approx(rc["portfolio_vol"])


def test_probability_shrinkage_interval_and_dsr():
    s = K.beta_binomial_shrink(3, 3, 0.5, 20)                  # 3/3 wins -> pulled strongly to the prior
    assert s["raw"] == 1.0 and s["shrunk"] == pytest.approx((3 + 10) / 23)
    big = K.beta_binomial_shrink(600, 1000, 0.5, 20)
    assert big["shrunk"] == pytest.approx(610 / 1020)
    w = K.wilson_interval(12, 20)
    assert w["lo"] == pytest.approx(0.3866, abs=1e-3) and w["hi"] == pytest.approx(0.7812, abs=1e-3)
    assert K._ndtri(0.975) == pytest.approx(1.959964, abs=1e-6) and K._ndtri(0.01) == pytest.approx(-2.326348, abs=1e-6)
    r = np.random.default_rng(4).normal(0.001, 0.01, 500)
    one, many = K.deflated_sharpe(r, 1), K.deflated_sharpe(r, 1000)
    assert one["sr0"] == 0 and many["sr0"] > 0 and many["dsr"] < one["dsr"]
    bs = K.mean_ci_bootstrap(r, n_boot=500, block=5)
    assert bs["lo"] < bs["mean"] < bs["hi"]


def test_regime_ranking_cusum_mahalanobis():
    up = 100 * np.exp(np.cumsum(np.r_[np.random.default_rng(1).normal(0, 0.002, 600), np.full(100, 0.003)]))
    reg = K.market_regime(up, window=96)
    assert reg["market_regime"] == "TREND_UP"
    cs = K.cross_sectional_rank({"A": 1.0, "B": 2.0, "C": 3.0, "D": None})
    assert cs["n"] == 3 and cs["ranks"]["C"]["percentile"] == 100 and "D" not in cs["ranks"]
    rng = np.random.default_rng(2)
    al = K.cusum(np.r_[rng.normal(0, 1, 100), rng.normal(3, 1, 50)])
    assert al["alarms"] and al["alarms"][0]["index"] >= 100 and al["alarms"][0]["direction"] == "UP"
    H = rng.normal(size=(200, 2))
    assert K.mahalanobis([5, 5], H)["distance"] > K.mahalanobis([0, 0], H)["distance"]


# ------------------------------------------------------------------ registry / engine rules
def test_registry_has_35_models_and_unimplemented_are_never_ready():
    assert len(R.MODELS) == 35 and [m["model_id"] for m in R.MODELS][0] == "SM01"
    for m in R.MODELS:
        assert m["implementation_status"] in (R.IMPL, R.NI)
        if m["implementation_status"] == R.NI:
            assert m["fn"] is None
        else:
            assert callable(m["fn"])
        for d in m["dependencies"]:
            assert d in R.BY_ID
    # OPT-003.1: all 35 implemented and math-tested; counts come from the registry; none economically validated
    assert R.counts()["total"] == 35 and R.counts()["by_economic_validation"]["NOT_EVALUATED"] == 35
    assert all(m["economic_validation"] == "NOT_EVALUATED" for m in R.MODELS)


def test_engine_defaults_off_modes_dependencies_overrides_persistence(tmp_path):
    e = StatEngine(str(tmp_path))
    v = e.view()
    assert not v["global_enabled"] and v["summary"]["enabled"] == 0 and v["summary"]["validated"] == 0
    assert e.run("SM02", [1, 2, 3, 4, 5])["status"] == "MODEL_OFF"
    assert e.apply({"models": {"SM02": {"enabled": True}}})[0] == 400                    # confirm required
    code, out = e.apply({"confirm": True, "models": {"SM02": {"enabled": True}}})
    assert code == 400 and "SM01" in out["error"]                                       # dependency
    assert e.apply({"confirm": True, "models": {"SM27": {"enabled": True, "mode": "ACTIVE"}}})[0] == 400
    assert e.apply({"confirm": True, "models": {"SM01": {"enabled": True, "mode": "ACTIVE"}}})[0] == 400
    assert e.apply({"confirm": True, "models": {"SM01": {"params": {"window": 2}}}})[0] == 400   # bounds
    code, _ = e.apply({"confirm": True, "global_enabled": True,
                       "models": {"SM01": {"enabled": True}, "SM02": {"enabled": True, "mode": "SHADOW",
                                                                     "params": {"window": 5}}},
                       "links": {"S05": {"SM02": {"mode": "SHADOW", "params": {"window": 7}}}}})
    assert code == 200
    assert e.effective_params("SM02") == {"window": 5} and e.effective_params("SM02", "S05") == {"window": 7}
    x = list(range(1, 11))
    a = e.run("SM02", x, cache_key=("BTCUSDT", "15m", 1))
    b = e.run("SM02", x, cache_key=("BTCUSDT", "15m", 1))
    assert a["status"] == "OK" and b is a and e.cache_hits == 1                         # same inputs: not recomputed
    assert e.run("SM02", x, strategy="S06")["status"] == "MODEL_OFF"                    # not linked to S06
    assert e.run("SM02", x, strategy="S05")["n"] == 7                                    # strategy override used
    # disabling a dependency of an enabled model needs cascade
    assert e.apply({"confirm": True, "models": {"SM01": {"enabled": False}}})[0] == 400
    assert e.apply({"confirm": True, "models": {"SM01": {"enabled": False}}, "cascade": True})[0] == 200
    assert not e.cfg["models"]["SM02"]["enabled"]
    # restart keeps the settings; audit has every change
    e2 = StatEngine(str(tmp_path))
    assert e2.cfg["global_enabled"] and e2.cfg["links"]["S05"]["SM02"]["params"] == {"window": 7}
    assert len(e2.audit_tail()) == 2


def test_profiles_and_model_test_screen(tmp_path):
    e = StatEngine(str(tmp_path))
    e.apply({"confirm": True, "global_enabled": True, "models": {"SM13": {"enabled": True}}})
    assert e.save_profile("deney-1")[0] == 200
    e.apply({"confirm": True, "models": {"SM13": {"enabled": False}}})
    assert e.load_profile("deney-1")[0] == 200 and e.cfg["models"]["SM13"]["enabled"]
    for m in R.MODELS:
        t = e.test(m["model_id"])
        json.dumps(t)                                                                   # JSON-safe for the API
        if m["implementation_status"] == R.NI:
            assert t["result"]["status"] == "NOT_IMPLEMENTED"
        else:
            assert t["result"]["status"] == "OK", (m["model_id"], t["result"])


def test_api_reads_everywhere_changes_only_locally(tmp_path):
    from types import SimpleNamespace
    from memobot import api as A
    e = StatEngine(str(tmp_path))
    srv = SimpleNamespace(statlib=e, cfg=SimpleNamespace(server=SimpleNamespace(host="127.0.0.1")))
    ctx = A.Ctx(srv)
    ctx.req = {"headers": {"host": "127.0.0.1:8080"}, "peer": "100.64.0.9"}
    code, v = A.stats_api(ctx, "GET", "/api/stats/models", None)
    assert code == 200 and len(v["models"]) == 35 and v["summary"]["validated"] == 0
    assert A.stats_api(ctx, "POST", "/api/stats/models", {"confirm": True, "global_enabled": True})[0] == 403
    ctx.req = {"headers": {"host": "127.0.0.1:8080"}, "peer": "127.0.0.1"}
    assert A.stats_api(ctx, "POST", "/api/stats/models", {"confirm": True, "global_enabled": True})[0] == 200
    code, t = A.stats_api(ctx, "POST", "/api/stats/test", {"model_id": "SM12"})
    assert code == 200 and t["result"]["status"] == "OK"
