"""MEMOBOT-OPT-003 D - optional strategy entry filters: default OFF, block-only, NOT_IMPLEMENTED refused."""
from types import SimpleNamespace as NS

from coordinator.scoring import config_version
from orchestrator import signal_score as SS
from strategy_agent.suite import optfilters as OF
from strategy_agent.suite.settings import SettingsStore, default_entry, validate
from strategy_agent.suite.strategies import Res


def bar(c, v=100.0):
    return NS(o=c, h=c + 0.5, l=c - 0.5, c=c, v=v, open_ms=0)


def entry_res(d="LONG"):
    return Res("S02_EMA_TREND", result=d, plan={"direction": d})


def test_defaults_off_and_config_version_unchanged():
    e = default_entry("S02_EMA_TREND", ["BTCUSDT"])
    assert "opt_filters" not in e and OF.key(OF.defaults()) == ""
    assert all(not v["enabled"] for v in OF.defaults().values())
    assert config_version({**e, "opt_filters": OF.defaults()}) == config_version(e)
    on = {**e, "opt_filters": {"adx_min": {"enabled": True}}}
    assert config_version(on) != config_version(e)


def test_validation_refuses_not_implemented_and_bad_values():
    e = default_entry("S02_EMA_TREND", ["BTCUSDT"])
    assert validate("S02_EMA_TREND", e, ["BTCUSDT"]) == []
    bad = {**e, "opt_filters": {"liquidity": {"enabled": True}}}   # OPT-003.1: retest implemented
    assert any("NOT_IMPLEMENTED" in x for x in validate("S02_EMA_TREND", bad, ["BTCUSDT"]))
    bad2 = {**e, "opt_filters": {"adx_min": {"enabled": True, "min": 500}}}
    assert validate("S02_EMA_TREND", bad2, ["BTCUSDT"])
    s11 = {**default_entry("S11_CROSS_CRYPTO_LEAD_LAG", ["BTCUSDT"]), "opt_filters": {"cooldown": {"enabled": True}}}
    assert any("NOT_CONNECTED" in x for x in validate("S11_CROSS_CRYPTO_LEAD_LAG", s11, ["BTCUSDT"]))


def test_settings_store_merges_filters_per_id(tmp_path):
    st = SettingsStore(str(tmp_path / "s.json"), ["BTCUSDT"])
    ok, err, _ = st.update("S02_EMA_TREND", {"opt_filters": {"adx_min": {"enabled": True, "min": 25}}})
    assert ok, err
    ok, err, e = st.update("S02_EMA_TREND", {"opt_filters": {"rsi_band": {"enabled": False}}})
    assert ok and e["opt_filters"]["adx_min"]["min"] == 25
    assert SettingsStore(str(tmp_path / "s.json"), ["BTCUSDT"]).get("S02_EMA_TREND")["opt_filters"]["adx_min"]["enabled"]


def test_filter_blocks_entry_only_and_data_missing_blocks():
    f = OF.Filter({"volume_z": {"enabled": True, "window": 5, "z_min": 0.0}})
    f.update(bar(100, None))
    r = f.apply(entry_res(), has_pos=False)
    assert r.result == "NONE" and r.plan is None and "DATA_MISSING" in r.reason_codes[0]
    # an exit / stop update for an open position is never touched
    ex = Res("S02_EMA_TREND", result="NONE", exit={"reason": "X"})
    assert f.apply(ex, has_pos=True).exit == {"reason": "X"}


def test_ema_trend_roc_aroon_and_cooldown():
    f = OF.Filter({"ema_trend": {"enabled": True, "length": 5}, "roc_atr": {"enabled": True, "roc_len": 3, "min_atr": 0.5},
                   "aroon": {"enabled": True, "length": 5}, "cooldown": {"enabled": True, "bars": 2}})
    for i in range(30):
        f.update(bar(100 + i))
    r = f.apply(entry_res("LONG"), False)
    assert r.result == "LONG", r.conditions
    f.update(bar(131))
    r2 = f.apply(entry_res("LONG"), False)
    assert r2.result == "NONE" and "cooldown" in r2.reason_codes[0]
    s = f.apply(entry_res("SHORT"), False)
    assert s.result == "NONE"


def test_regression_filter_uses_statlib():
    f = OF.Filter({"regression": {"enabled": True, "window": 10, "r2_min": 0.9}})
    for i in range(12):
        f.update(bar(100 + i))
    assert f.apply(entry_res("LONG"), False).result == "LONG"
    assert f.apply(entry_res("SHORT"), False).result == "NONE"


def test_signal_score_momentum_is_observe_only():
    mc = {"roc10_atr14": 1.2, "aroon25_up_minus_down": 40.0}
    m = SS.momentum_observe("LONG", mc)
    assert m["both_confirm"] is True and m["used_in_score"] is False
    assert SS.momentum_observe("SHORT", mc)["both_confirm"] is False
    assert SS.momentum_observe("LONG", {})["both_confirm"] is None
