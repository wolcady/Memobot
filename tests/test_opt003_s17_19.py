"""MEMOBOT-OPT-003 - S17-S19: default OFF, S17/S19 cannot be activated (NOT_CONNECTED), S18 runs on bars."""
import numpy as np

from strategy_agent.suite import s17_19 as X
from strategy_agent.suite.settings import default_entry, validate
from strategy_agent.suite.strategies import CLASSES, ORDER
from strategy_agent.suite.tf import XBar

H = 3_600_000


def test_registered_default_off_and_unavailable():
    # S17-S19 bu üç ardışık sırada kayıtlı olmalı - S20+ sonradan eklenen stratejiler bunu bozmaz
    assert ORDER[16:19] == ["S17_COINTEGRATION_PAIRS", "S18_INTRADAY_MOMENTUM", "S19_CROSS_SECTIONAL_MOMENTUM"]
    for sid in ORDER[16:19]:
        assert default_entry(sid, ["BTCUSDT"])["active"] is False
    for sid in ("S17_COINTEGRATION_PAIRS", "S19_CROSS_SECTIONAL_MOMENTUM"):
        e = {**default_entry(sid, ["BTCUSDT"]), "active": True}
        assert any("NOT_CONNECTED" in x for x in validate(sid, e, ["BTCUSDT"]))
    assert validate("S18_INTRADAY_MOMENTUM", {**default_entry("S18_INTRADAY_MOMENTUM", ["BTCUSDT"]), "active": True},
                    ["BTCUSDT"]) == []


def test_pair_signal_cointegrated_and_not():
    rng = np.random.default_rng(3)
    x = np.exp(np.cumsum(rng.normal(0, 0.01, 600)) + 4)
    noise = np.zeros(600)
    for i in range(1, 600):
        noise[i] = 0.5 * noise[i - 1] + rng.normal(0, 0.01)
    noise[-1] = 0.035                                         # spread far above its mean
    y = np.exp(0.2 + 1.0 * np.log(x) + noise)
    # OPT-003.1 replaced S17 PARAMS (pairs_s17.py); the v0 research function keeps its own v0 parameters
    p = {"train_bars": 500, "z_window": 100, "z_entry": 2.0, "z_exit": 0.5, "z_stop": 4.0, "max_hold_bars": 72}
    r = X.pair_signal(list(y), list(x), p)
    assert r["cointegrated_5pct"] and r["signal"]["legs"][0] == {"leg": "y", "direction": "SHORT"}
    walk = np.exp(np.cumsum(rng.normal(0, 0.02, 600)) + 4)
    assert X.pair_signal(list(walk), list(x), p)["signal"] is None
    assert X.pair_signal([1.0] * 10, [1.0] * 10, p)["status"] == "INSUFFICIENT_DATA"


def test_xs_momentum_ranks_and_keeps_missing_null():
    closes = {"A": [100] * 10 + [130], "B": [100] * 10 + [110], "C": [100] * 10 + [90], "D": [100] * 10 + [70], "E": [1.0]}
    r = X.xs_momentum(closes, {"lookback_bars": 5, "skip_bars": 0, "top_k": 1})
    assert r["long"] == ["A"] and r["short"] == ["D"] and r["excluded_missing"] == ["E"]


def test_s18_momentum_entry_once_and_session_exit():
    s = CLASSES["S18_INTRADAY_MOMENTUM"]("BTCUSDT", {"algorithm": "LEGACY_DAY_OPEN_ATR", "formation_bars": 3,
                                                   "min_move_atr": 1.0}, "1h")
    day0 = 20 * 86_400_000
    out = []
    for i in range(30):                                       # warm-up: flat previous day
        t = day0 - (30 - i) * H
        s.on_bar(XBar(t, H, 100, 100.5, 99.5, 100), {"pos": None})
    for i in range(5):                                        # rally at the day open
        c = 100 + 2 * (i + 1)
        out.append(s.on_bar(XBar(day0 + i * H, H, c - 2, c + 0.2, c - 2.2, c), {"pos": None}))
    assert [r.result for r in out].count("LONG") == 1 and out[2].result == "LONG"
    last = s.on_bar(XBar(day0 + 23 * H, H, 110, 111, 109, 110), {"pos": {"direction": "LONG", "stop": 100}})
    assert last.exit == {"reason": "SESSION_END"}
    rv = CLASSES["S18_INTRADAY_MOMENTUM"]("BTCUSDT", {"algorithm": "LEGACY_DAY_OPEN_ATR", "formation_bars": 3,
                                                    "min_move_atr": 1.0, "legacy_mode": "REVERSAL"}, "1h")
    for i in range(30):
        rv.on_bar(XBar(day0 - (30 - i) * H, H, 100, 100.5, 99.5, 100), {"pos": None})
    res = [rv.on_bar(XBar(day0 + i * H, H, 100 + 2 * i, 102.2 + 2 * i, 99.8 + 2 * i, 102 + 2 * i), {"pos": None}) for i in range(3)]
    assert res[2].result == "SHORT"
