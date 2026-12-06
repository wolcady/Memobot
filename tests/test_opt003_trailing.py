"""MEMOBOT-OPT-003 C2-C6 - optional trailing stages; the defaults reproduce trailing-2 exactly."""
import pytest

from risk_agent import trailing as TR

COST = TR.cost_inputs(0.05, "OK", 0.0, "OK", 0.0005, 0.0005)
BASE = {"activation_r": 0.5, "atr_mult": 0.75, "atr_period": 14}


def d(p, mark, best, stop=98.0, atr=1.0, side=1):
    return TR.decide(p, side, 100.0, 1.0, 98.0, stop, mark, best, atr, 0.01, COST)


def test_defaults_are_unchanged_trailing2():
    old = d(BASE, 101.5, 101.5)
    new = d({**BASE, **TR.EXT_DEFAULTS}, 101.5, 101.5)
    assert old == new and old["kind"] == "ATR_TRAILING"
    assert TR.validate_general({**TR.DEFAULTS}) == []


def test_breakeven_r_trigger_and_buffer():
    p = {**BASE, "activation_r": 5.0, "breakeven_trigger_type": "R", "breakeven_trigger_r": 0.75}
    assert d(p, 101.2, 101.2)["breakeven_status"].startswith("WAITING_R")     # MFE 0.6R < 0.75R
    r = d(p, 101.6, 101.6)
    assert r["kind"] == "BREAKEVEN" and r["proposal"] is not None
    b = d({**p, "breakeven_buffer_bps": 10}, 101.6, 101.6)
    assert b["breakeven"] == pytest.approx(r["breakeven"] + 0.1)


def test_profit_lock_levels_and_never_loosen():
    p = {**BASE, "activation_r": 9.0, "profit_lock_enabled": True}
    r = d(p, 103.1, 103.1)                                   # MFE 1.55R -> +0.75R lock = 101.5
    assert r["kind"] == "PROFIT_LOCK" and r["proposal"] == pytest.approx(101.5)
    assert d(p, 103.1, 103.1, stop=102.0)["status"] == "HOLD_NO_TICK_IMPROVEMENT"      # never looser
    s = TR.decide(p, -1, 100.0, 1.0, 102.0, 102.0, 96.9, 96.9, 1.0, 0.01, COST)       # SHORT mirror
    assert s["kind"] == "PROFIT_LOCK" and s["proposal"] == pytest.approx(98.5)


def test_percent_and_r_multiple_methods_and_minimum_ticks():
    assert d({**BASE, "trailing_method": "PERCENT_TRAILING", "trailing_distance_pct": 1.0}, 103, 104)["proposal"] == \
        pytest.approx(102.96)
    assert d({**BASE, "trailing_method": "R_MULTIPLE_TRAILING", "trailing_r_distance": 1.0}, 103, 104)["proposal"] == \
        pytest.approx(102.0)
    assert d({**BASE, "minimum_stop_update_ticks": 1000}, 103, 104)["status"] == "HOLD_NO_TICK_IMPROVEMENT"


def test_new_methods_and_partial_tp_are_selectable_and_validated():
    # OPT-003.1 K: CHANDELIER / SWING / STATISTICAL and partial TP are wired (still OFF by default)
    for m in TR.BAR_METHODS:
        assert TR.validate_ext({"trailing_method": m}) == []
    assert TR.validate_ext({"partial_tp_enabled": True}) == []
    assert TR.validate_ext({"trailing_method": "NOPE"})
    assert TR.validate_ext({"statvol_min_pct": 5.0, "statvol_max_pct": 2.0})
    assert TR.validate_ext({"profit_lock_levels": [[1.0, 1.5]]})               # lock above activation refused
    assert TR.EXT_DEFAULTS["trailing_method"] == "ATR_TRAILING" and TR.EXT_DEFAULTS["partial_tp_enabled"] is False


def test_bar_methods_in_the_common_rule_only_tighten():
    bars = [(i, 100 + i * 0.1 + 0.5, 100 + i * 0.1 - 0.5, 100 + i * 0.1) for i in range(60)]
    p = {**BASE, **TR.EXT_DEFAULTS, "trailing_method": "CHANDELIER_TRAILING", "chandelier_lookback": 22,
         "chandelier_atr_mult": 3.0}
    r = TR.decide(p, 1, 100.0, 1.0, 98.0, 98.0, 106.0, 106.4, 1.0, 0.01, COST, bars=bars)
    hh = max(b[1] for b in bars[-22:])
    assert r["kind"] == "CHANDELIER_TRAILING" and r["atr_candidate"] == pytest.approx(hh - 3.0)
    r2 = TR.decide(p, 1, 100.0, 1.0, 98.0, 104.0, 106.0, 106.4, 1.0, 0.01, COST, bars=bars)
    assert r2["proposal"] is None or r2["proposal"] >= 104.0                    # never loosened
    q = {**p, "trailing_method": "STATISTICAL_VOLATILITY_TRAILING"}
    r3 = TR.decide(q, 1, 100.0, 1.0, 98.0, 98.0, 106.0, 106.4, 1.0, 0.01, COST, bars=bars)
    assert r3["kind"] == "STATISTICAL_VOLATILITY_TRAILING" and r3["atr_candidate"] < 106.4
    r4 = TR.decide(q, 1, 100.0, 1.0, 98.0, 98.0, 106.0, 106.4, 1.0, 0.01, COST, bars=bars[:10])
    assert r4["kind"] != "STATISTICAL_VOLATILITY_TRAILING" and r4["atr_candidate"] is None   # no fake volatility


def test_minimum_update_interval():
    st = {"params": {"minimum_stop_update_interval_ms": 60_000}, "last_proposal_ms": 1_000}
    assert TR._too_soon(st, 30_000) and st["status"] == "HOLD_MIN_INTERVAL"
    assert not TR._too_soon(st, 61_001)
