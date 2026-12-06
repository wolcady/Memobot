"""Manual close of a PAPER position from the UI.  Order book / prices are SYNTHETIC TEST FIXTURES."""
from types import SimpleNamespace

import pytest

from memobot import api as A

from .test_execution import LAT, NORMAL, TS, cand, filled_long, openpos, step


def test_manual_close_fills_from_the_book_and_cancels_protective_orders():
    r = filled_long()
    p = openpos(r)[0]
    t = TS + 5000
    r.m.snap("BTCUSDT", t, bids=[(100.40, 50)], asks=[(100.45, 50)], u=400)
    r.m.px("BTCUSDT", 100.42, t)
    ok, code, recs = r.ex.manual_close(p["position_id"], t, "tester", "elle")
    assert ok and code == "CLOSE_REQUESTED" and p["state"] == "CLOSE_PENDING"
    assert any(x.get("event") == "MANUAL_CLOSE_REQUESTED" for x in recs)
    assert r.ex.orders[p["stop_order_id"]]["state"] == "CANCELED"
    assert r.ex.manual_close(p["position_id"], t + 1, "tester")[1] == "ALREADY_CLOSING"   # no double close
    step(r, t + LAT + 1)
    assert p["state"] == "CLOSED" and p["exit_reason"] == "MANUAL_CLOSE"
    f = r.ex.fills[p["exit_fill_ids"][-1]]
    assert f["price"] == pytest.approx(100.40) and f["order_kind"] == "EXIT"     # long sells into the bid
    assert p["manual_close"]["by"] == "tester" and r.rm.positions.get("BTCUSDT", {}).get("qty", 0) == 0
    assert r.ex.manual_close(p["position_id"], t + 2000, "tester")[1] == "POSITION_NOT_OPEN"
    assert r.ex.manual_close("nope", t, "tester")[1] == "POSITION_NOT_FOUND"


def test_manual_close_works_with_kill_switch_and_waits_without_a_valid_book():
    r = filled_long()
    p = openpos(r)[0]
    t = TS + 5000
    r.ex.set_kill_switch(True, "operator", "test", t - 10)
    r.m.syms["BTCUSDT"].book.state = "SYNCING"                 # no valid book: no invented exit price
    ok, _, _ = r.ex.manual_close(p["position_id"], t, "tester")
    assert ok
    step(r, t + LAT + 1)
    assert p["state"] == "CLOSE_PENDING" and not p["exit_fill_ids"]
    r.m.snap("BTCUSDT", t + 2000, bids=[(99.90, 50)], asks=[(99.95, 50)], u=900)
    r.m.px("BTCUSDT", 99.92, t + 2000)
    step(r, t + 2000)
    assert p["state"] == "CLOSED"


def _ctx(ex, local=True, orch=None):
    peer = "127.0.0.1" if local else "192.168.1.5"
    c = SimpleNamespace(cfg=SimpleNamespace(server=SimpleNamespace(host="127.0.0.1")), execution=ex, orchestrator=orch)
    c.req = {"headers": {"host": "127.0.0.1:8787"}, "peer": peer}
    return c


def test_api_requires_confirmation_and_loopback():
    r = filled_long()
    p = openpos(r)[0]
    assert A.manual_close(_ctx(r.ex), {"position_id": p["position_id"]}, TS + 5000)[0] == 400
    assert A.manual_close(_ctx(r.ex, local=False), {"position_id": p["position_id"], "confirm": True}, TS + 5000)[0] == 403
    assert A.manual_close(_ctx(r.ex), {"position_id": "x", "confirm": True}, TS + 5000)[0] == 404
    code, body = A.manual_close(_ctx(r.ex), {"position_id": p["position_id"], "confirm": True}, TS + 5000)
    assert code == 200 and body["position_state"] == "CLOSE_PENDING" and "Binance" in body["note"]
    assert A.manual_close(_ctx(r.ex), {"position_id": p["position_id"], "confirm": True}, TS + 5001)[0] == 409


def test_orchestrator_manual_close_records_event_and_drops_pending_reverse():
    from orchestrator.orchestrator import Orchestrator
    from .test_execution import C
    r = filled_long()
    c = r.c
    c.orchestrator.mode = "PAPER_REALTIME"
    o = Orchestrator(c, "PAPER_REALTIME", execution=r.ex, risk=r.rm, clock=lambda: 0.0)
    p = openpos(r)[0]
    o.reverse_pending["BTCUSDT"] = {"cand": cand(sid="rev", d="SHORT", reverse_of=p["position_id"]), "run_id": "x"}
    ok, code, recs = o.manual_close(p["position_id"], TS + 5000, "tester", "n")
    assert ok and "BTCUSDT" not in o.reverse_pending
    ev = [x["event"] for x in recs if x.get("record_kind") == "event"]
    assert "MANUAL_CLOSE_REQUESTED" in ev and "REVERSE_DROPPED" in ev


def test_manual_close_records_request_and_result():
    r = filled_long()
    p = openpos(r)[0]
    t = TS + 5000
    r.m.snap("BTCUSDT", t, bids=[(100.40, 50)], asks=[(100.45, 50)], u=400)
    r.m.px("BTCUSDT", 100.42, t)
    r.ex.manual_close(p["position_id"], t, "tester", "n")
    step(r, t + LAT + 1)
    recs = [x for x in r.ex.records if x["record_kind"] == "manual_close"]
    assert [x["status"] for x in recs] == ["REQUESTED", "CLOSED"]
    req, res = recs
    assert req["requested_ms"] == t and req["mode"] == "TEST_FIXTURE" and req["exit_reason"] == "MANUAL_CLOSE"
    assert res["position_id"] == p["position_id"] and res["strategy_id"] == p["strategy_id"]
    assert res["closed_ms"] == p["closed_ms"] and res["requested_ms"] == t
    assert res["filled_qty"] == pytest.approx(p["entry_qty"]) and res["avg_exit_price"] == pytest.approx(100.40)
    assert res["exit_fees_usdt"] == pytest.approx(p["exit_fees"]) and res["slippage_vs_touch_usdt"] == pytest.approx(0.0)
    assert res["remaining_qty"] == 0 and res["error"] is None
    # no linked working order remains; risk no longer counts the position
    assert not [o for o in r.ex.orders.values() if o.get("position_id") == p["position_id"]
                and o["state"] not in ("FILLED", "CANCELED", "REJECTED", "EXPIRED")]
    assert not r.ex.exposure("BTCUSDT")


def test_same_old_signal_cannot_reopen_after_manual_close_but_a_new_one_can():
    from orchestrator.orchestrator import Orchestrator
    r = filled_long()
    p = openpos(r)[0]
    o = Orchestrator(r.c, "PAPER_REALTIME", execution=r.ex, risk=r.rm, clock=lambda: 0.0)
    c0 = r.ex.orders[p["entry_order_id"]]["candidate"]
    assert o._manual_same_signal(dict(c0)) == []                      # not manually closed yet
    r.m.snap("BTCUSDT", TS + 5000, bids=[(100.40, 50)], asks=[(100.45, 50)], u=400)
    r.ex.manual_close(p["position_id"], TS + 5000, "tester")
    step(r, TS + 5000 + LAT + 1)
    assert o._manual_same_signal(dict(c0)) == ["MANUAL_CLOSE_SAME_SIGNAL"]
    new = cand(sid="s-new", bar=c0["bar_open_ms"] + 900_000, t=TS + 900_000)
    assert o._manual_same_signal(new) == []
    assert o._manual_same_signal(cand(sid="s-eth", sym="ETHUSDT")) == []   # other symbols unaffected
    assert not r.ex.kill_switch()                                         # never toggled by a manual close
