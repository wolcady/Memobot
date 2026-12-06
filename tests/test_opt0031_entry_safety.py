"""OPT-003.1 A2/A3 - entry scenarios that had no dedicated test, on the FAKE demo exchange (TEST FIXTURE; nothing
reaches Binance).  Design audited: MARKET entry -> protective STOP_MARKET (algo, reduce-only) placed right after the
fill is seen, BEFORE fills are read; no protective order exists before the entry, so an unfilled / cancelled /
rejected entry can never leave an orphan stop."""
import json

import pytest

from .test_testnet_exec import CAND, DEC, FakeDemo, _svc


class EntryFake(FakeDemo):
    def __init__(self, entry_mode=None, **kw):
        super().__init__(**kw)
        self.entry_mode = entry_mode

    def _new_order(self, q):
        if q["type"] == "MARKET" and q.get("reduceOnly") != "true" and self.entry_mode:
            if self.entry_mode == "reject":
                return 400, json.dumps({"code": -2019, "msg": "Margin is insufficient."})
            o = {"orderId": self._id(), "clientOrderId": q["newClientOrderId"], "symbol": q["symbol"], "side": q["side"],
                 "type": "MARKET", "origQty": q["quantity"], "reduceOnly": False, "status": self.entry_mode,
                 "executedQty": "0", "avgPrice": "0", "updateTime": self.now}
            self.orders[o["orderId"]] = o
            return o
        return super()._new_order(q)


@pytest.mark.parametrize("mode", ["EXPIRED", "CANCELED", "reject"])
def test_unfilled_cancelled_or_rejected_entry_never_places_protection(mode):
    fake = EntryFake(mode)
    ex = _svc(fake).testnet
    ex._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT")
    tr = next(iter(ex.trades.values()))
    assert tr["state"] == "NOT_OPENED"
    assert fake.n("POST", "/fapi/v1/algoOrder") == 0 and not fake.algos          # no orphan protective order
    assert fake.pos["BTCUSDT"] == 0


def test_existing_position_of_another_strategy_blocks_the_entry_before_sending():
    fake = FakeDemo()
    fake.pos["BTCUSDT"] = 0.05                                                    # someone else is in this symbol
    ex = _svc(fake).testnet
    ex._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT")
    tr = next(iter(ex.trades.values()))
    assert tr["state"] == "SKIPPED" and "POSITION_ALREADY_OPEN_ON_TESTNET" in tr["blockers"]
    assert fake.n("POST", "/fapi/v1/order") == 0


def test_hedge_mode_account_is_refused():
    fake = FakeDemo(dual=True)
    sv = _svc(fake, dual=True)
    assert any("HEDGE" in b or "DUAL" in b or "POSITION_MODE" in b for b in sv.testnet.base_blockers())


def test_long_and_short_stop_rounding_toward_entry_and_reduce_only():
    for d, raw, want in (("LONG", 59000.03, 59000.1), ("SHORT", 61000.07, 61000.0)):
        fake = FakeDemo()
        ex = _svc(fake).testnet
        ex._do_entry(cand={**CAND, "signal_id": f"s-{d}", "direction": d, "stop_price": raw}, dec=DEC, symbol="BTCUSDT")
        stop = next(a for a in fake.algos.values() if a["orderType"] == "STOP_MARKET")
        assert float(stop["triggerPrice"]) == pytest.approx(want) and stop["reduceOnly"] and stop["side"] == ("SELL" if d == "LONG" else "BUY")
        assert stop["workingType"] == "MARK_PRICE"
        assert float(stop["quantity"]) == pytest.approx(abs(fake.pos["BTCUSDT"]))            # stop qty == filled qty


def test_long_stop_that_rounds_onto_the_mark_is_skipped_before_sending():
    fake = FakeDemo(mark=60000.0)
    ex = _svc(fake).testnet
    ex._do_entry(cand={**CAND, "stop_price": 59999.95}, dec=DEC, symbol="BTCUSDT")   # rounds UP to 60000.0 == mark
    tr = next(iter(ex.trades.values()))
    assert tr["state"] == "SKIPPED" and any(b.startswith("STOP_WRONG_SIDE_AFTER_TICK_ROUNDING") for b in tr["blockers"])
    assert fake.n("POST", "/fapi/v1/order") == 0


def test_min_notional_and_min_qty_are_checked_before_sending():
    fake = FakeDemo()
    ex = _svc(fake).testnet
    ex._do_entry(cand={**CAND, "signal_id": "tiny"}, dec={**DEC, "quantity": 0.0005}, symbol="BTCUSDT")
    tr = ex.trades[next(iter(ex.trades))]
    assert tr["state"] == "SKIPPED" and any(b.startswith(("QTY_BELOW_MIN", "NOTIONAL_BELOW_MIN")) for b in tr["blockers"])
    assert fake.n("POST", "/fapi/v1/order") == 0
