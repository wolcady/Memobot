"""OPT-003.1 J - new optional filters (default OFF): EMA retest, rolling VWAP slope, VWAP residual z, completed-HTF trend."""
from types import SimpleNamespace as B

from strategy_agent.suite import optfilters as OF
from strategy_agent.suite.strategies import Res

H = 3_600_000


def _run(cfg, closes, vol=1.0, tf=H):
    f = OF.Filter(cfg)
    for i, c in enumerate(closes):
        f.update(B(open_ms=i * tf, tf_ms=tf, o=c, h=c * 1.001, l=c * 0.999, c=c, v=vol))
    return f


def _res(d="LONG"):
    return Res("S02_EMA_TREND", result=d, plan={"direction": d})


def test_defaults_off_and_new_filters_enabled_only_explicitly():
    assert all(not v["enabled"] for v in OF.defaults().values())
    assert OF.validate({"htf_trend": {"enabled": True}}) == [] and OF.validate({"liquidity": {"enabled": True}})


def test_htf_trend_uses_only_completed_buckets():
    up = [100 + i for i in range(4 * 60)]
    f = _run({"htf_trend": {"enabled": True, "htf_minutes": 240, "length": 5}}, up)
    assert f._check("htf_trend", f.cfg["htf_trend"], "LONG")[0] is True
    assert f._check("htf_trend", f.cfg["htf_trend"], "SHORT")[0] is False
    g = _run({"htf_trend": {"enabled": True, "htf_minutes": 240, "length": 5}}, up[:7])     # < one full 4h EMA
    assert g._check("htf_trend", g.cfg["htf_trend"], "LONG")[0] is None


def test_vwap_slope_residual_and_missing_volume():
    up = [100 + 0.5 * i + (1.5 if i % 3 == 0 else -0.7) for i in range(200)]
    cfg = {"vwap_slope": {"enabled": True, "window": 20, "slope_bars": 4},
           "vwap_residual_z": {"enabled": True, "window": 20, "z_window": 50, "max_abs": 2.0}}
    f = _run(cfg, up)
    assert f._check("vwap_slope", f.cfg["vwap_slope"], "LONG")[0] is True
    assert f._check("vwap_residual_z", f.cfg["vwap_residual_z"], "LONG")[1] is not None
    g = _run(cfg, up, vol=None)
    r = g.apply(_res(), False)
    assert r.result == "NONE" and "DATA_MISSING" in r.reason_codes[0]


def test_retest_requires_touch_of_ema():
    c = [100 + i for i in range(60)]
    f = _run({"retest": {"enabled": True, "length": 20, "bars": 3}}, c)              # far above EMA, no touch
    assert f._check("retest", f.cfg["retest"], "LONG")[0] is False
