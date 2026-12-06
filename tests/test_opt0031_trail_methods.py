"""OPT-003.1 K - chandelier / swing / statistical-volatility candidates, never-loosen, partial TP planner, cost breakeven."""
import pytest

from risk_agent import trail_methods as T


def test_chandelier_and_never_loosen():
    h, l = [10, 12, 11, 13, 12], [9, 10, 10, 11, 11]
    assert T.chandelier("LONG", h, l, 1.0, 3, 2) == pytest.approx(11)
    assert T.chandelier("SHORT", h, l, 1.0, 3, 2) == pytest.approx(12)
    assert T.tighten("LONG", 11.5, 11) == 11.5 and T.tighten("SHORT", 11.5, 12) == 11.5
    assert T.tighten("LONG", 10, 11) == 11


def test_swing_pivot_needs_closed_right_bars():
    h = [5, 6, 7, 6, 5, 6, 7]
    l = [4, 3, 5, 4, 2, 4, 5]
    ph, pl = T.confirmed_pivots(h, l, 2, 2)
    assert (4, 2) in pl and (2, 7) in ph                          # index 4 confirmed: 2 bars after it exist
    ph2, pl2 = T.confirmed_pivots(h[:6], l[:6], 2, 2)
    assert (4, 2) not in pl2                                      # only one bar after it: not a pivot yet
    assert T.swing_structure("LONG", h, l, 1.0, 2, 2, 0.5) == pytest.approx(1.5)


def test_statistical_volatility_and_no_fake_vol():
    r = T.statistical_volatility("LONG", 100, 0.02, 2, 0.1, 50)
    assert r["source"] == "MODEL" and r["candidate"] == pytest.approx(100 * 2.718281828459045 ** -0.04, rel=1e-9)
    assert T.statistical_volatility("LONG", 100, None, 2, 0.1, 50)["candidate"] is None
    assert T.statistical_volatility("SHORT", 100, None, 2, 0.1, 50, fallback_distance=3)["candidate"] == 103


def test_partial_tp_idempotent_min_rules_and_confirmation():
    p = {**T.PARTIAL_DEFAULTS, "partial_tp_enabled": True}
    pos = {"side": "LONG", "entry": 100, "initial_stop": 98, "filled_qty": 1.0, "partial_key": "tn-1"}
    assert T.plan_partial_tp(pos, 101, p, 0.001, 0.001, 5)["reason"] == "TRIGGER_NOT_REACHED"
    a = T.plan_partial_tp(pos, 102.5, p, 0.001, 0.001, 5)
    assert a["action"] == "REDUCE_ONLY_CLOSE" and a["qty"] == pytest.approx(0.5) and a["protective_stop_qty_after"] == pytest.approx(0.5)
    assert T.plan_partial_tp({**pos, "partial_pending": True}, 102.5, p, 0.001, 0.001, 5)["action"] is None
    assert T.plan_partial_tp(pos, 102.5, p, 0.001, 0.001, 80)["reason"] == "PARTIAL_BELOW_MIN"
    done = T.confirm_partial(pos, 0.4)                            # only 0.4 actually filled
    assert done["filled_qty"] == pytest.approx(0.6) and done["protective_stop_qty"] == pytest.approx(0.6)
    assert T.plan_partial_tp(done, 103, p, 0.001, 0.001, 5)["action"] is None
    assert not T.PARTIAL_DEFAULTS["partial_tp_enabled"]


def test_cost_breakeven_levels():
    b = T.cost_breakeven("LONG", 100, 1.0, 0.05, 0.0005, 0.0, 0.0, 0)
    assert b["remaining_position_breakeven"] > 100 and b["trade_group_breakeven"] == pytest.approx(b["remaining_position_breakeven"])
    b2 = T.cost_breakeven("LONG", 100, 1.0, 0.05, 0.0005, 0.0, 1.0, 0)
    assert b2["trade_group_breakeven"] < b2["remaining_position_breakeven"]
    s = T.cost_breakeven("SHORT", 100, 1.0, 0.05, 0.0005, 0.0, 0.0, 0)
    assert s["remaining_position_breakeven"] < 100
