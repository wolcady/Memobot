"""MEMOBOT-OPT-003 U1 / E8-E10 - multi-leg state machine, hedge sizing, recovery plan, execution gate (pure logic)."""
import pytest

from execution_agent import multileg as ML


def _g():
    return ML.Group("g1", "PAIR", [{"symbol": "AUSDT", "side": "BUY", "qty": 10.0, "stop_price": 1.0},
                                   {"symbol": "BUSDT", "side": "SELL", "qty": 4.0, "stop_price": 3.0}], 0)


def test_state_machine_allows_only_documented_transitions():
    g = _g()
    g.to("RISK_RESERVED", 1).to("LEG_A_SUBMITTED", 2).to("LEG_B_SUBMITTED", 3)
    with pytest.raises(ML.TransitionError):
        g.to("ACTIVE", 4)                                    # must be FULLY_HEDGED first
    g.to("FULLY_HEDGED", 4).to("ACTIVE", 5).to("EXIT_REQUESTED", 6).to("CLOSED", 7)
    with pytest.raises(ML.TransitionError):
        g.to("ACTIVE", 8)                                    # CLOSED is terminal
    assert [h["state"] for h in g.history][-1] == "CLOSED"


def test_one_leg_filled_other_failed_recovers_or_closes_never_resends_blindly():
    g = _g()
    g.on_fill(0, 10.0, 1000)
    g.on_fill(1, 0.0, 1000)
    assert g.hedge_status() == "PARTIALLY_HEDGED"
    p = g.recovery_plan(2000, can_complete_hedge=True)
    assert p["action"] == "COMPLETE_HEDGE" and p["legs"] == [{"symbol": "BUSDT", "missing_qty": 4.0}]
    assert "reconciliation" in p["requires"]
    p2 = g.recovery_plan(2000 + g.params["max_partial_fill_duration_ms"] + 1, can_complete_hedge=True)
    assert p2["action"] == "CLOSE_OPEN_LEGS_REDUCE_ONLY" and p2["record"] == "FAILED_GROUP_EXECUTION"
    assert p2["legs"] == [{"symbol": "AUSDT", "close_qty": 10.0, "side": "BUY"}] and p2["notify"]


def test_recovery_attempts_are_bounded():
    g = _g()
    g.on_fill(0, 10.0, 0)
    for _ in range(g.params["max_recovery_attempts"]):
        assert g.recovery_plan(10, True)["action"] == "COMPLETE_HEDGE"
    assert g.recovery_plan(10, True)["action"] == "CLOSE_OPEN_LEGS_REDUCE_ONLY"


def test_pair_quantities_use_notional_weights_and_check_hedge_error():
    # beta 1.5 -> weights 0.4 / 0.6 of gross notional; quantities floored to step
    q = ML.pair_quantities(1000.0, 1.5, price_a=2.0, price_b=30.0, step_a="1", step_b="0.1", min_qty_a=1, min_qty_b=0.1)
    assert q["weight_a"] == pytest.approx(0.4) and q["weight_b"] == pytest.approx(0.6)
    assert q["qty_a"] == 200.0 and q["qty_b"] == 20.0
    assert q["hedge_error_pct"] == pytest.approx(0.0) and q["ok"]
    bad = ML.pair_quantities(30.0, 1.5, price_a=2.0, price_b=30.0, step_a="1", step_b="1", min_qty_a=1, min_qty_b=1)
    assert not bad["ok"] and "MIN_QTY_BREAKS_HEDGE" in bad["reasons"]
    # B: 2.6 -> 2 coins: 60/52 vs 1.5 = 23 % hedge error
    coarse = ML.pair_quantities(130.0, 1.5, price_a=2.0, price_b=30.0, step_a="1", step_b="1", min_qty_a=1, min_qty_b=1)
    assert not coarse["ok"] and "HEDGE_ERROR_ABOVE_LIMIT" in coarse["reasons"]


def test_gate_refuses_multileg_by_default_single_symbol_unchanged():
    single = {"signal_type": "SINGLE_SYMBOL"}
    pair = {"signal_type": "PAIR", "legs": [{"symbol": "A", "stop_price": 1}, {"symbol": "B", "stop_price": 2}]}
    assert ML.group_gate(single, None, None) == []
    r = ML.group_gate(pair, None, None)
    assert "MULTI_LEG_EXECUTION_NOT_ENABLED" in r and "MULTI_LEG_EXECUTOR_MISSING" in r
    r2 = ML.group_gate({"signal_type": "PAIR", "legs": [{"symbol": "A"}]}, {"enabled": True}, object())
    assert "MULTI_LEG_SIGNAL_INCOMPLETE" in r2 and "LEG_CATASTROPHIC_STOP_MISSING" in r2
