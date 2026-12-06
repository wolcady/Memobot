"""Binance Demo protective-order hygiene (29.11 order audit: 684x -4116 'ClientOrderId is duplicated', trailing stop
stuck, left-over reduce-only orders).  The exchange is the stateful FAKE demo (TEST FIXTURE); no real host."""
import threading
import time

from .test_testnet_exec import CAND, DEC, FakeDemo, _svc


def test_poll_cannot_run_while_an_entry_is_placing_its_first_stop():
    """The race seen on Binance Demo: poll saw the trade OPEN before stop v1 was recorded and placed v2, which
    was then overwritten (untracked).  All trade operations are serialized now."""
    fake = FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    gate = threading.Event()
    orig = fake.route

    def slow(m, p, q, mode):
        if m == "POST" and p == "/fapi/v1/algoOrder" and q["clientAlgoId"].startswith("mbs") and not gate.is_set():
            gate.set()
            time.sleep(0.3)                     # the first stop is in flight; the poller wakes now (test only)
        return orig(m, p, q, mode)
    fake.route = slow
    t = threading.Thread(target=ex._do_entry, kwargs={"cand": CAND, "dec": DEC, "symbol": "BTCUSDT"})
    t.start()
    gate.wait(2)
    ex._verify_ms.clear()
    ex.poll()                                  # waits for the entry instead of placing a second stop
    t.join()
    tr = next(iter(ex.trades.values()))
    stops = [c for c, a in fake.algos.items() if c.startswith("mbs") and a["algoStatus"] == "NEW"]
    assert stops == [tr["stop"]["client_id"]]
    assert fake.n("POST", "/fapi/v1/algoOrder") == 2          # stop + target only: the poller placed nothing


def test_stop_versions_never_reused_and_duplicate_id_is_adopted_not_looped():
    fake = FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    ex._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT")
    tr = next(iter(ex.trades.values()))
    # an untracked open order carrying the NEXT version's id (what the race left behind on Binance)
    nxt = tr["stop"]["version"] + 1
    ghost = ex._protect(ex.client(), dict(tr), "STOP", 59500.0, ex.filters(ex.client(), "BTCUSDT"), nxt)
    assert fake.algos[ghost["client_id"]]["algoStatus"] == "NEW"          # same level / size as the wanted stop
    tr.pop("stop_seq", None)
    n_rej = sum(1 for r in ex.log if r["step"] == "REJECTED")
    ex._do_stop(symbol="BTCUSDT", new_stop=59500.0, source="TRAILING_STOP")
    assert sum(1 for r in ex.log if r["step"] == "REJECTED") == n_rej + 1      # one -4116, then adopted
    assert tr["stop"]["client_id"] == ghost["client_id"] and tr["stop"].get("verified_ms")
    v = tr["stop"]["version"]
    ex._do_stop(symbol="BTCUSDT", new_stop=59600.0, source="TRAILING_STOP")
    assert tr["stop"]["version"] == v + 1 and tr["stop"]["price"] == 59600.0       # moves on, no loop
    assert ex.next_stop_version(tr) == v + 2 and ex.next_stop_version(tr) == v + 3


def test_unverified_restore_is_withdrawn_and_every_accepted_order_is_cleaned_at_close():
    fake = FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    ex._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT")
    tr = next(iter(ex.trades.values()))
    fake.algos[tr["stop"]["client_id"]]["algoStatus"] = "REJECTED"           # the demo reports the stop gone
    real = ex._verify_algo
    calls = {"n": 0}

    def flaky(cl, cid, want=("NEW",), tries=3):
        calls["n"] += 1
        if calls["n"] == 2:                                                  # the re-placed one: not confirmed
            return False, None, "timeout"
        return real(cl, cid, want, tries)
    ex._verify_algo = flaky
    ex._check_protection(ex.client(), tr, None)
    ex._verify_algo = real
    withdrawn = [h for h in tr["stop_history"] if h.get("status") in ("CANCELED", "UNVERIFIED_WITHDRAW_PENDING")]
    assert withdrawn and all(fake.algos[h["client_id"]]["algoStatus"] != "NEW" for h in withdrawn)
    # an accepted id that is in no list (simulated record loss) is still cancelled when the trade closes
    lost = ex._protect(ex.client(), tr, "STOP", 59300.0, ex.filters(ex.client(), "BTCUSDT"), ex.next_stop_version(tr))
    tr["stop_history"] = [h for h in tr["stop_history"] if h["client_id"] != lost["client_id"]]
    ex._do_exit(symbol="BTCUSDT", reason="TEST")
    assert fake.algos[lost["client_id"]]["algoStatus"] == "CANCELED"
    assert not [c for c, a in fake.algos.items() if a["algoStatus"] == "NEW"]


def test_orphan_scan_is_read_only_and_cancel_needs_confirmation_and_skips_in_use_and_foreign():
    fake = FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    ex._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT")
    tr = next(iter(ex.trades.values()))
    fake.algos["mbs" + "o" * 20 + "v9"] = {"algoId": 1, "clientAlgoId": "mbs" + "o" * 20 + "v9", "algoStatus": "NEW",
                                          "orderType": "STOP_MARKET", "symbol": "BTCUSDT", "side": "SELL",
                                          "quantity": "0.023", "triggerPrice": "58000", "reduceOnly": True}
    fake.algos["my-own"] = {**fake.algos["mbs" + "o" * 20 + "v9"], "algoId": 2, "clientAlgoId": "my-own"}
    n_post = fake.n("POST", "/fapi/v1/algoOrder")
    n_del = fake.n("DELETE", "/fapi/v1/algoOrder")
    code, sc = ex.orphan_scan()
    assert code == 200 and fake.n("DELETE", "/fapi/v1/algoOrder") == n_del and fake.n("POST", "/fapi/v1/algoOrder") == n_post
    cls = {x["client_id"]: x["class"] for x in sc["items"]}
    assert cls["mbs" + "o" * 20 + "v9"] == "ORPHAN" and cls["my-own"] == "FOREIGN"
    assert cls[tr["stop"]["client_id"]] == "IN_USE" and cls[tr["target"]["client_id"]] == "IN_USE"
    assert ex.orphan_cancel(sc["scan_id"], list(cls), False)[0] == 400                  # no confirmation, nothing
    assert fake.n("DELETE", "/fapi/v1/algoOrder") == n_del
    code, r = ex.orphan_cancel(sc["scan_id"], list(cls), True)
    res = {x["client_id"]: x["result"] for x in r["results"]}
    assert res["mbs" + "o" * 20 + "v9"] == "CANCELED"
    assert res["my-own"] == "SKIPPED" and res[tr["stop"]["client_id"]] == "SKIPPED"
    assert fake.algos["my-own"]["algoStatus"] == "NEW" and fake.algos[tr["stop"]["client_id"]]["algoStatus"] == "NEW"
    assert ex.orphan_cancel("nope", [], True)[0] == 409


def test_quantity_above_market_max_is_skipped_before_sending():
    fake = FakeDemo()
    sv = _svc(fake)
    sv.testnet._do_entry(cand=CAND, dec={**DEC, "quantity": 150.0}, symbol="BTCUSDT")   # MARKET maxQty 120 (fixture)
    tr = next(iter(sv.testnet.trades.values()))
    assert tr["state"] == "SKIPPED" and any(b.startswith("QTY_ABOVE_MAX") for b in tr["blockers"])
    assert fake.n("POST", "/fapi/v1/order") == 0


def test_repeated_identical_stop_failure_is_notified_once_per_30_minutes():
    from notify import messages as MSG
    base = {"event_type": "execution_position_event", "event": "STOP_UPDATE_FAILED", "execution_mode": "BINANCE_DEMO",
            "symbol": "PORTALUSDT", "direction": "SHORT",
            "position_id": "p1", "attempted_stop": 0.01417, "stage": "REJECTED", "binance_code": -4116,
            "reason": "dup", "old_stop": 0.01533, "old_stop_status": "NEW"}
    ids = set()
    for i, at in enumerate((1_000_000, 1_030_000, 1_600_000)):
        for n in MSG.classify({**base, "record_id": f"r{i}", "at_ms": at}, {"orders": {}, "fills": {}}):
            ids.add(n["event_id"])
    assert len(ids) == 1
    for n in MSG.classify({**base, "record_id": "r9", "at_ms": 1_000_000 + 1_800_000}, {"orders": {}, "fills": {}}):
        ids.add(n["event_id"])
    assert len(ids) == 2


def test_duplicate_id_with_another_level_is_withdrawn_and_replaced_under_a_new_version():
    fake = FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    ex._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT")
    tr = next(iter(ex.trades.values()))
    nxt = tr["stop"]["version"] + 1
    ghost = ex._protect(ex.client(), dict(tr), "STOP", 59100.0, ex.filters(ex.client(), "BTCUSDT"), nxt)
    tr.pop("stop_seq", None)
    ex._do_stop(symbol="BTCUSDT", new_stop=59500.0, source="TRAILING_STOP")
    assert fake.algos[ghost["client_id"]]["algoStatus"] == "CANCELED"          # left-over at 59100 withdrawn
    assert tr["stop"]["price"] == 59500.0 and tr["stop"]["version"] == nxt + 1
    assert float(fake.algos[tr["stop"]["client_id"]]["triggerPrice"]) == 59500.0
    assert [c for c, a in fake.algos.items() if c.startswith("mbs") and a["algoStatus"] == "NEW"] == [tr["stop"]["client_id"]]
