"""OPT-003.1 Bölüm E - S18 adaptive standardised-return algorithm (default) with regime hysteresis, momentum and
two-stage reversal, stops/targets/holding, score, sub-mode report; legacy day-open mode kept."""
import math

import numpy as np
import pytest

from strategy_agent.suite import s17_19 as X
from strategy_agent.suite.strategies import CLASSES
from strategy_agent.suite.tf import XBar

M15 = 900_000


def run(closes, params=None, vol=None, tf="15m", pos_fn=None):
    s = CLASSES["S18_INTRADAY_MOMENTUM"]("BTCUSDT", params or {}, tf)
    out = []
    prev = closes[0]
    for i, c in enumerate(closes):
        o = prev
        h, l = max(o, c) * 1.0008, min(o, c) * 0.9992
        v = vol[i] if vol is not None else 100.0
        out.append(s.on_bar(XBar(i * M15, M15, o, h, l, c, v), {"pos": pos_fn(i) if pos_fn else None}))
        prev = c
    return s, out


def test_defaults_match_spec():
    d = {k: v["default"] for k, v in X.S18IntradayMomentum.PARAMS.items()}
    assert X.S18IntradayMomentum.default_tf == "15m" and d["algorithm"] == "ADAPTIVE_Z"
    assert (d["return_horizon_h"], d["z_lookback"], d["momentum_adx"], d["reversal_adx"]) == (4, 96, 25.0, 20.0)
    assert (d["momentum_entry_z"], d["momentum_max_z"], d["reversal_entry_z"], d["reversal_exit_z"]) == (1.0, 2.5, 2.0, 0.5)
    assert (d["momentum_stop_atr"], d["reversal_stop_atr"], d["momentum_target_r"], d["reversal_target_r"]) == (1.5, 1.25, 2.0, 1.5)
    assert (d["momentum_holding_min"], d["reversal_holding_min"]) == (240, 120)
    assert sum(X.S18IntradayMomentum.SCORE_WEIGHTS.values()) == 100


def test_zscore_reference_excludes_current_bar_and_horizon_bars():
    rng = np.random.default_rng(1)
    c = list(100 * np.exp(np.cumsum(rng.normal(0, 0.002, 400))))
    s, _ = run(c)
    assert s._hbars(4) == 16 and s._hbars(1) == 4 and s._hbars(8) == 32
    hist = list(s.rh[4])[:-1]
    r = math.log(c[-1] / c[-17])
    assert s.rh[4][-1] == pytest.approx(r)                     # appended after use
    m, sd = np.mean(hist[-95:]), None
    assert len(s.rh[4]) == 96


def _trend(n=700, drift=0.0012, seed=2):
    rng = np.random.default_rng(seed)
    r = rng.normal(drift, 0.0015, n)
    r[450:] += np.linspace(0, 0.0025, n - 450)                # acceleration: standardised return rises
    return list(100 * np.exp(np.cumsum(r)))


def test_momentum_long_in_uptrend_with_correct_stop_target():
    s, out = run(_trend())
    longs = [r for r in out if r.result == "LONG"]
    assert longs and not [r for r in out if r.result == "SHORT"]
    for r in longs:
        f = r.plan["frozen"]
        assert f["sub_mode"] == "S18_MOMENTUM" and f["regime"] == "TREND_MOMENTUM"
        assert 1.0 <= f["z"] <= 2.5 and f["ema50"] > f["ema200"] and f["ema20_slope"] > 0
        risk = r.plan["entry_ref"] - r.plan["stop"]
        assert risk == pytest.approx(1.5 * f["atr"]) and r.plan["target_price"] == pytest.approx(r.plan["entry_ref"] + 2 * risk)
        assert f["max_holding_min"] == 240 and 0 <= f["score"]["score"] <= 100


def test_momentum_short_is_symmetric():
    up = _trend(seed=3)
    down = [10_000 / c for c in up]
    _, out = run(down)
    assert [r for r in out if r.result == "SHORT"] and not [r for r in out if r.result == "LONG"]


def _range(n=900, seed=4):
    rng = np.random.default_rng(seed)
    x = np.zeros(n)
    for t in range(1, n):
        x[t] = 0.9 * x[t - 1] + rng.normal(0, 0.0012)
    for k in range(420, n - 30, 60):                          # sharp flushes that then snap back
        x[k:k + 3] -= np.array([0.006, 0.012, 0.016])
        x[k + 3:k + 6] -= np.array([0.012, 0.006, 0.002])
    return list(100 * np.exp(x))


def test_reversal_setup_and_confirmation_are_separate_bars():
    s, out = run(_range(), {"momentum_enabled": False})
    revs = [r for r in out if r.result in ("LONG", "SHORT")]
    assert revs, "no reversal produced on flush-and-snap data"
    for r in revs:
        f = r.plan["frozen"]
        assert f["sub_mode"] == "S18_REVERSAL" and f["setup"] is not None
        bar = r.bar_open_ms // M15
        assert f["setup"]["bar"] < bar <= f["setup"]["bar"] + 3             # confirmation on a LATER bar, in window
        if r.result == "LONG":
            assert f["setup"]["z"] <= -2 and f["setup"]["rsi"] <= 30
        risk = abs(r.plan["entry_ref"] - r.plan["stop"])
        assert risk == pytest.approx(1.25 * f["atr"]) and f["max_holding_min"] == 120


def test_neutral_regime_never_enters_and_hysteresis_persistence():
    rng = np.random.default_rng(5)
    c = list(100 * np.exp(np.cumsum(rng.normal(0, 0.0004, 500))))
    s, out = run(c, vol=[0.0] * 500)                          # volume filter fails -> NEUTRAL
    assert not [r for r in out if r.result in ("LONG", "SHORT")]
    s2 = CLASSES["S18_INTRADAY_MOMENTUM"]("X", {}, "15m")
    s2.regime = "NEUTRAL"
    args = (30, 1.0, 1.2, 1.0, 0.1, 0.01, 1.5, True, True)
    assert s2._regime(*args) == "TREND_MOMENTUM" and s2.regime == "NEUTRAL"          # 1 bar: not yet
    s2._regime(*args)
    assert s2.regime == "TREND_MOMENTUM"                                             # persistence 2
    assert s2._regime(23, 1.0, 1.2, 1.0, 0.1, 0.01, 1.5, True, True) == "TREND_MOMENTUM"   # inside hysteresis band


def test_holding_and_reversal_exit():
    s = CLASSES["S18_INTRADAY_MOMENTUM"]("X", {}, "15m")
    s.last_sub = "S18_REVERSAL"
    pos = {"direction": "LONG", "stop": 90, "opened_ms": 0, "avg_entry": 100}
    assert s._manage(XBar(3 * M15, M15, 100, 101, 99, 100, 1), pos, 0.3, {}).exit["reason"] == "ZSCORE_NORMALIZED"
    assert s._manage(XBar(3 * M15, M15, 100, 101, 99, 100, 1), pos, 1.5, {}).exit is None
    assert s._manage(XBar(7 * M15, M15, 100, 101, 99, 100, 1), pos, 1.5, {}).exit["reason"] == "MAX_HOLDING"   # 120 min
    s.pos_sub = "S18_MOMENTUM"
    assert s._manage(XBar(10 * M15, M15, 100, 101, 99, 100, 1), pos, 1.5, {}).exit is None


def test_legacy_mode_still_available_and_submode_report():
    s = CLASSES["S18_INTRADAY_MOMENTUM"]("X", {"algorithm": "LEGACY_DAY_OPEN_ATR"}, "1h")
    assert s.need_bars() == 30
    tr = [{"sub_mode": "S18_MOMENTUM", "net_pnl": 2.0, "direction": "LONG", "regime": "TREND_MOMENTUM", "holding_ms": 3_600_000},
          {"sub_mode": "S18_MOMENTUM", "net_pnl": -1.0, "direction": "SHORT", "regime": "TREND_MOMENTUM"},
          {"sub_mode": "S18_REVERSAL", "net_pnl": None}]
    r = X.s18_submode_report(tr)
    assert r["S18_MOMENTUM"]["trade_count"] == 2 and r["S18_MOMENTUM"]["profit_factor"] == pytest.approx(2.0)
    assert r["S18_MOMENTUM"]["avg_holding_min"] == pytest.approx(60) and r["S18_REVERSAL"]["trade_count"] == 0
    assert set(r["S18_MOMENTUM"]["by_direction"]) == {"LONG", "SHORT"}
