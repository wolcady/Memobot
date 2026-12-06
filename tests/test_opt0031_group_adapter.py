"""MEMOBOT-OPT-003.1 C8 - the real Binance Demo adapter for the multi-leg engine.

What is proven here (no network, no order): a LIVE link is refused outright, a quantity below the exchange minimum is
refused BEFORE anything is sent, an unknown POST is reported as TIMEOUT so the engine reconciles by client order id
(never read as "no fill"), a genuinely unknown id reads as None while an unreadable one reads as TIMEOUT, and the
start-up gate stays closed: with `multileg.enabled` false every PAIR / BASKET signal is refused.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from binance_link.group_adapter import DemoGroupAdapter
from binance_link.signed import LinkError

F = {"market_step": Decimal("0.001"), "market_min_qty": Decimal("0.001"), "min_notional": Decimal("5"),
     "tick": Decimal("0.01"), "price_step": Decimal("0.01")}


class FakeLink:
    def __init__(self, env="TESTNET"):
        self.environment = env


class FakeEx:
    """Only the primitives the adapter uses.  Every call is recorded, so a test can assert what was NOT sent."""

    def __init__(self, env="TESTNET", blockers=(), place=("FILLED", None), mark="1000"):
        self.link = FakeLink(env)
        self._bl = list(blockers)
        self._place_result = place
        self.mark = mark
        self.sent: list[dict] = []
        self.query_raise = None
        self.query_result = {"status": "FILLED", "executedQty": "0.010", "avgPrice": "100"}

    def base_blockers(self):
        return list(self._bl)

    def client(self):
        return "CL"

    def filters(self, cl, sym):
        return dict(F)

    def symbol_state(self, cl, sym):
        return {"mark": self.mark}

    def symbol_blockers(self, cl, sym, f, st):
        return []

    def _place(self, cl, sym, params, cid, algo=False):
        self.sent.append(dict(params))
        return self._place_result

    def _wait_filled(self, cl, sym, cid, r):
        return {"status": "FILLED", "executedQty": params_qty(self.sent[-1]), "avgPrice": "100", "orderId": 1}

    def _trades_of(self, cl, sym, order_id, role, start_ms=None):
        return []

    def get(self, *a, **k):
        raise AssertionError("adapter must not call the client directly")


def params_qty(p):
    return p["quantity"]


class FakeClient:
    def __init__(self, ex):
        self.ex = ex

    def get(self, path, params, signed=False):
        if self.ex.query_raise is not None:
            raise self.ex.query_raise
        return self.ex.query_result


def adapter(ex):
    a = DemoGroupAdapter(ex)
    ex.client = lambda: FakeClient(ex)                       # query() goes through the signed client
    return a


# ----------------------------------------------------------------------------------------- safety before sending
def test_live_environment_is_refused_and_nothing_is_sent():
    ex = FakeEx(env="LIVE")
    a = adapter(ex)
    with pytest.raises(RuntimeError) as e:
        a.submit("BTCUSDT", "BUY", 0.01, "cid1")
    assert "Demo" in str(e.value)
    assert ex.sent == []


def test_base_blockers_refuse_before_sending():
    ex = FakeEx(blockers=["LIVE_KILIDI"])
    a = adapter(ex)
    with pytest.raises(RuntimeError):
        a.submit("BTCUSDT", "BUY", 0.01, "cid1")
    assert ex.sent == []


def test_below_minimum_is_refused_before_sending():
    ex = FakeEx()
    a = adapter(ex)
    assert a.submit("BTCUSDT", "BUY", 0.0004, "cid1")["reason"] == "BELOW_MIN"      # under minQty
    ex2 = FakeEx(mark="10")                                                          # 0.001 * 10 = 0.01 < 5 USDT
    assert adapter(ex2).submit("BTCUSDT", "BUY", 0.001, "cid2")["reason"] == "BELOW_MIN"
    assert ex.sent == [] and ex2.sent == []


def test_quantity_is_rounded_down_and_reduce_only_passed_through():
    ex = FakeEx()
    a = adapter(ex)
    out = a.submit("BTCUSDT", "SELL", 0.0129, "cid1", reduce_only=True)
    assert ex.sent[0]["quantity"] == "0.012" and ex.sent[0]["reduceOnly"] == "true"
    assert ex.sent[0]["type"] == "MARKET" and ex.sent[0]["newClientOrderId"] == "cid1"
    assert out["status"] == "FILLED" and out["filled_qty"] == pytest.approx(0.012)


# ----------------------------------------------------------------------------------------- unknown / timeout
def test_unknown_post_is_a_timeout_so_the_engine_reconciles():
    ex = FakeEx(place=("UNKNOWN", None))
    assert adapter(ex).submit("BTCUSDT", "BUY", 0.01, "cid1") == {"status": "TIMEOUT", "filled_qty": 0.0}


def test_absent_after_unknown_is_canceled_not_filled():
    ex = FakeEx(place=("ABSENT_AFTER_UNKNOWN", None))
    out = adapter(ex).submit("BTCUSDT", "BUY", 0.01, "cid1")
    assert out["status"] == "CANCELED" and out["filled_qty"] == 0.0


def test_query_absent_is_none_but_unreadable_is_timeout():
    ex = FakeEx()
    a = adapter(ex)
    ex.query_raise = LinkError("binance", "Order does not exist", code=-2013)
    assert a.query("BTCUSDT", "cid1") is None                 # Binance really does not know it: never sent
    ex.query_raise = LinkError("network", "gateway timeout", code=-1001)
    assert a.query("BTCUSDT", "cid1") == {"status": "TIMEOUT", "filled_qty": 0.0}   # unreadable != no fill
    ex.query_raise = None
    assert a.query("BTCUSDT", "cid1")["status"] == "FILLED"


# ----------------------------------------------------------------------------------------- the gate stays closed
def test_gate_refuses_every_group_while_multileg_is_disabled():
    from data_agent.config import DEFAULTS
    from execution_agent.multileg import group_gate

    assert DEFAULTS["multileg"]["enabled"] is False           # ships OFF; enabling stays the user's decision
    sig = {"group_id": "g1", "strategy_id": "S17", "signal_type": "PAIR",
           "legs": [{"symbol": "AUSDT", "stop_price": 1.0}, {"symbol": "BUSDT", "stop_price": 2.0}]}
    why = group_gate(sig, DEFAULTS["multileg"], None)
    assert "MULTI_LEG_EXECUTION_NOT_ENABLED" in why and "MULTI_LEG_EXECUTOR_MISSING" in why
    assert group_gate({"signal_type": "SINGLE_SYMBOL"}, None, None) == []   # single-symbol path unchanged
