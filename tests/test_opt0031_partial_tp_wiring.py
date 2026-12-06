"""OPT-003.1 K4 wiring: partial take profit is planned from the filled qty, sent ONCE to the Binance Demo adapter and
marked done only when the adapter reports the fill (mock adapter - no order is sent)."""
from types import SimpleNamespace

from orchestrator.orchestrator import Orchestrator


class FakeEx:
    def __init__(self):
        self.sent, self.rec = [], None

    def demo_filters(self, sym):
        return {"market_step": "0.001", "market_min_qty": "0.001", "min_notional": "5", "missing": []}

    def demo_partial_state(self, sym):
        return self.rec

    def demo_partial(self, pos, qty, key, meta=None):
        self.sent.append((pos["symbol"], qty, key))
        self.rec = {"status": "SENDING", "requested_ms": 1}
        return {"status": "SENT", "blockers": None}


def _o():
    o = SimpleNamespace()
    o._event = lambda kind, t, sym, **kw: [{"kind": kind, **kw}]
    return o


def test_partial_tp_sent_once_and_done_only_on_fill():
    ex, o = FakeEx(), _o()
    pos = {"symbol": "BTCUSDT", "side": 1, "avg_entry": 100.0, "qty": 1.0, "position_id": "p1"}
    st = {"initial_stop": 98.0, "params": {"partial_tp_enabled": True, "partial_tp_trigger_r": 1.0,
                                            "partial_tp_close_pct": 50.0}}
    f = Orchestrator._partial_tp
    assert f(o, ex, pos, st, {"mark": 101.0}, 10) == [] and not ex.sent          # 0.5R: not triggered
    ev = f(o, ex, pos, st, {"mark": 102.5}, 20)
    assert ev[0]["kind"] == "PARTIAL_TP_SENT" and ex.sent == [("BTCUSDT", 0.5, "p1-ptp1")]
    assert f(o, ex, pos, st, {"mark": 103.0}, 30) == [] and len(ex.sent) == 1     # pending: never sent twice
    assert st["partial"]["status"] == "SENT"
    ex.rec = {"status": "FILLED", "filled_qty": 0.5, "avg_price": 102.5}
    ev = f(o, ex, pos, st, {"mark": 103.0}, 40)
    assert ev[0]["kind"] == "PARTIAL_TP_FILLED" and st["partial"]["status"] == "FILLED"
    assert f(o, ex, pos, st, {"mark": 105.0}, 50) == [] and len(ex.sent) == 1


def test_partial_tp_disabled_by_default_and_adopts_after_restart():
    ex, o = FakeEx(), _o()
    pos = {"symbol": "BTCUSDT", "side": -1, "avg_entry": 100.0, "qty": 1.0, "position_id": "p2"}
    off = {"initial_stop": 102.0, "params": {}}
    assert Orchestrator._partial_tp(o, ex, pos, off, {"mark": 90.0}, 1) == [] and not ex.sent
    ex.rec = {"status": "SENDING", "requested_ms": 5}                               # adapter already has one
    st = {"initial_stop": 102.0, "params": {"partial_tp_enabled": True}}
    Orchestrator._partial_tp(o, ex, pos, st, {"mark": 90.0}, 6)
    assert not ex.sent and st["partial"]["status"] == "SENT"
