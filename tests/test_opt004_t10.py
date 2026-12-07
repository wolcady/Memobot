"""OPT-004 T10 (protection safety): partial-fill re-size, stop replacement, orphan cleanup blocker, restart.
FakeDemo only (TEST FIXTURE): no network, no real order."""
import json

from binance_link import testnet_exec as te

from .test_testnet_exec import CAND, DEC, DEMO, FakeDemo, _svc

SYM = "BTCUSDT"


def _open(fake=None):
    fake = fake or FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    ex._do_entry(cand=CAND, dec=DEC, symbol=SYM)
    tr = next(iter(ex.trades.values()))
    assert tr["state"] == "OPEN" and tr["stop"]["qty"] == "0.023"
    ex.primary = True
    ex.reconciled_ms = te.now_ms()
    return fake, ex, tr


def _stops(fake, status="NEW"):
    return [a for a in fake.algos.values() if a["orderType"] == "STOP_MARKET" and a["algoStatus"] == status]


def _reject_next_algo(fake):
    fake.fail_next[("POST", "/fapi/v1/algoOrder")] = "reject"


def _patch_route(fake, fn):
    orig = fake.route

    def route(m, p, q, mode):
        r = fn(m, p, q, mode)
        return orig(m, p, q, mode) if r is None else r
    fake.route = route
    return orig


# ------------------------------------------------------------------ (a) partial fills
def test_failed_qty_resync_is_retried_next_poll():
    fake, ex, tr = _open()
    fake.pos[SYM] = 0.03                                         # position grew (late partial fill)
    _reject_next_algo(fake)
    ex.poll()
    assert tr["qty_str"] == "0.023" and tr["stop"]["qty"] == "0.023"          # new qty NOT stored before verification
    assert any(f["stage"] == "QTY_RESYNC_FAILED" for f in tr["stop_failures"])
    assert tr["protection"]["state"] == "UNPROTECTED"
    ex.poll()                                                                  # retried, succeeds
    assert tr["qty_str"] == "0.03" and tr["stop"]["qty"] == "0.03"
    assert [x["quantity"] for x in _stops(fake)] == ["0.03"]
    assert tr["protection"]["state"] == "PROTECTED"
    assert tr["qty_changes"][-1]["from"] == "0.023" and tr["qty_changes"][-1]["to"] == "0.03"


def test_position_growth_with_undersized_stop_blocks_entries():
    fake, ex, tr = _open()
    assert not [b for b in ex.entry_blockers() if b.startswith("UNPROTECTED_POSITION")]
    fake.pos[SYM] = 0.03
    _reject_next_algo(fake)
    ex.poll()
    assert tr["protection"] == {**tr["protection"], "state": "UNPROTECTED", "detail": "STOP_UNDERSIZED"}
    assert f"UNPROTECTED_POSITION:{SYM}" in ex.entry_blockers()
    ex.poll()                                                                  # re-size done -> unblocked
    assert f"UNPROTECTED_POSITION:{SYM}" not in ex.entry_blockers()


def test_qty_reduction_keeps_single_verified_stop():
    fake, ex, tr = _open()
    old = tr["stop"]["client_id"]
    fake.pos[SYM] = 0.01
    ex.poll()
    assert [x["quantity"] for x in _stops(fake)] == ["0.01"] and fake.algos[old]["algoStatus"] == "CANCELED"
    assert tr["stop"]["qty"] == "0.01" and tr["protection"]["state"] == "PROTECTED"
    # a failed re-size after a further reduction: the LARGER reduce-only stop stays valid (can only close what is open)
    fake.pos[SYM] = 0.005
    _reject_next_algo(fake)
    ex.poll()
    assert tr["protection"]["state"] == "PROTECTED" and len(_stops(fake)) == 1 and tr["qty_str"] == "0.01"
    assert f"UNPROTECTED_POSITION:{SYM}" not in ex.entry_blockers()


def test_qty_resync_old_cancel_unconfirmed_raises_alarm():
    fake, ex, tr = _open()
    old = tr["stop"]["client_id"]
    _patch_route(fake, lambda m, p, q, mode: fake.algos[q["clientAlgoId"]]
                 if (m, p) == ("DELETE", "/fapi/v1/algoOrder") else None)       # cancel acknowledged, order stays NEW
    fake.pos[SYM] = 0.03
    ex.poll()
    assert any(a["what"] == "OLD_STOP_NOT_CANCELLED" and old in a["detail"] for a in tr["alarms"])
    assert next(h for h in tr["stop_history"] if h["client_id"] == old)["status"] == "NEW"   # kept for the close cleanup
    assert tr["stop"]["qty"] == "0.03"


# ------------------------------------------------------------------ (b) replacement
def test_unreadable_stop_status_marks_unverified_without_second_stop():
    fake, ex, tr = _open()
    n0, cid = fake.n("POST", "/fapi/v1/algoOrder"), tr["stop"]["client_id"]
    state = {"down": True}
    _patch_route(fake, lambda m, p, q, mode: (503, json.dumps({"code": -1007, "msg": "timeout"}))
                 if state["down"] and (m, p) == ("GET", "/fapi/v1/algoOrder") else None)
    ex._verify_ms[tr["trade_id"]] = 0
    ex.poll()
    assert tr["protection"]["state"] == "UNVERIFIED"
    assert fake.n("POST", "/fapi/v1/algoOrder") == n0 and tr["stop"]["client_id"] == cid       # NOTHING placed
    assert len(_stops(fake)) == 1
    assert f"UNPROTECTED_POSITION:{SYM}" in ex.entry_blockers()
    state["down"] = False
    ex._verify_ms[tr["trade_id"]] = 0
    ex.poll()
    assert tr["protection"]["state"] == "PROTECTED" and f"UNPROTECTED_POSITION:{SYM}" not in ex.entry_blockers()


def test_cancelled_stop_is_restored_at_same_level_never_looser():
    fake, ex, tr = _open()
    ex._do_stop(symbol=SYM, new_stop=59500.0, source="TRAILING_STOP")
    assert tr["stop"]["price"] == 59500.0
    dead = tr["stop"]["client_id"]
    fake.algos[dead]["algoStatus"] = "CANCELED"
    ex._verify_ms[tr["trade_id"]] = 0
    ex.poll()
    assert tr["stop"]["client_id"] != dead and tr["stop"]["price"] == 59500.0 and tr["stop"]["verified_ms"]
    assert [float(x["triggerPrice"]) for x in _stops(fake)] == [59500.0]
    assert tr["protection"]["state"] == "PROTECTED"
    assert any(a["what"] == "PROTECTION_RESTORED" for a in tr["alarms"])
    assert any(h["client_id"] == dead for h in tr["stop_history"])


def test_replacement_never_leaves_zero_open_stops():
    fake, ex, tr = _open()
    seen = []

    def guard(m, p, q, mode):
        if (m, p) == ("DELETE", "/fapi/v1/algoOrder"):
            others = [a for a in _stops(fake) if a["clientAlgoId"] != q["clientAlgoId"]]
            seen.append(len(others))                              # another OPEN stop must already exist
        return None
    _patch_route(fake, guard)
    ex._do_stop(symbol=SYM, new_stop=59500.0, source="TRAILING_STOP")           # stop move
    fake.pos[SYM] = 0.03
    ex.poll()                                                                   # quantity re-size
    fake.algos[tr["stop"]["client_id"]]["algoStatus"] = "CANCELED"
    ex._verify_ms[tr["trade_id"]] = 0
    ex.poll()                                                                   # restore
    assert len(seen) >= 3 and all(n >= 1 for n in seen), seen
    assert len(_stops(fake)) == 1


# ------------------------------------------------------------------ (c) orphans
def _exit_with_stuck_cancel():
    fake, ex, tr = _open()
    state = {"stuck": True}
    _patch_route(fake, lambda m, p, q, mode: fake.algos[q["clientAlgoId"]]
                 if state["stuck"] and (m, p) == ("DELETE", "/fapi/v1/algoOrder") else None)
    ex._do_exit(symbol=SYM, reason="STRATEGY_EXIT:X", strategy_id="S02_EMA_TREND")
    return fake, ex, tr, state


def test_uncancelled_leftover_blocks_new_entries_on_symbol():
    fake, ex, tr, _ = _exit_with_stuck_cancel()
    assert tr["state"] == "CLOSED" and tr["cleanup"]["still_open"]
    assert f"PROTECTIVE_CLEANUP_PENDING:{SYM}" in ex.entry_blockers()
    ex._do_entry(cand={**CAND, "signal_id": "sig-2"}, dec=DEC, symbol=SYM)
    new = [t for t in ex.trades.values() if t["signal_id"] == "sig-2"][0]
    assert new["state"] == "SKIPPED" and f"PROTECTIVE_CLEANUP_PENDING:{SYM}" in new["blockers"]


def test_orphan_cancel_clears_cleanup_pending_blocker():
    fake, ex, tr, state = _exit_with_stuck_cancel()
    left = list(tr["cleanup"]["still_open"])
    state["stuck"] = False
    code, scan = ex.orphan_scan()
    assert code == 200 and {x["client_id"] for x in scan["items"] if x["class"] == "ORPHAN"} >= set(left)
    n_del = fake.n("DELETE", "/fapi/v1/algoOrder")
    assert f"PROTECTIVE_CLEANUP_PENDING:{SYM}" in ex.entry_blockers()          # a scan alone cancels / clears nothing
    assert fake.n("DELETE", "/fapi/v1/algoOrder") == n_del
    assert ex.orphan_cancel(scan["scan_id"], left, False)[0] == 400            # user confirmation required
    code, r = ex.orphan_cancel(scan["scan_id"], left, True)
    assert code == 200 and all(x["result"] == "CANCELED" for x in r["results"])
    assert tr["cleanup"]["still_open"] == [] and tr["cleanup"]["verified"] is True
    assert f"PROTECTIVE_CLEANUP_PENDING:{SYM}" not in ex.entry_blockers()


def test_leftover_already_gone_on_binance_is_cleared_by_scan_and_poller():
    """Live 07.12: cleanup 'still_open' was recorded, the order later vanished on Binance (scan: 0 ORPHAN) but the
    PROTECTIVE_CLEANUP_PENDING block stayed forever - nothing left to cancel, so nothing ever cleared it."""
    fake, ex, tr, state = _exit_with_stuck_cancel()
    left = list(tr["cleanup"]["still_open"])
    assert left and f"PROTECTIVE_CLEANUP_PENDING:{SYM}" in ex.entry_blockers()
    for cid in left:
        fake.algos[cid]["algoStatus"] = "CANCELED"                         # gone on Binance
    n_del = fake.n("DELETE", "/fapi/v1/algoOrder")
    assert ex.cleanup_recheck_due()
    assert sorted(ex.cleanup_recheck()) == sorted(left)                    # poller path (read-only)
    assert tr["cleanup"]["still_open"] == [] and f"PROTECTIVE_CLEANUP_PENDING:{SYM}" not in ex.entry_blockers()
    assert fake.n("DELETE", "/fapi/v1/algoOrder") == n_del and not ex.cleanup_recheck_due()


def test_scan_clears_only_gone_leftovers_never_open_ones():
    fake, ex, tr, state = _exit_with_stuck_cancel()
    left = list(tr["cleanup"]["still_open"])
    gone, keep = left[0], left[1:]
    fake.algos[gone]["algoStatus"] = "CANCELED"
    code, _ = ex.orphan_scan()
    assert code == 200 and tr["cleanup"]["still_open"] == keep
    assert (f"PROTECTIVE_CLEANUP_PENDING:{SYM}" in ex.entry_blockers()) == bool(keep)


def _algo(cid, sym=SYM):
    return {"algoId": 9000 + len(cid), "clientAlgoId": cid, "algoStatus": "NEW", "orderType": "STOP_MARKET", "symbol": sym,
            "side": "SELL", "quantity": "0.1", "triggerPrice": "50000", "reduceOnly": True}


def test_foreign_and_in_use_orders_never_cancelled_regression():
    fake, ex, tr = _open()
    fake.algos["my-own-order"] = _algo("my-own-order")
    fake.algos["mbsorphanXYZ"] = _algo("mbsorphanXYZ")
    _, scan = ex.orphan_scan()
    cls = {x["client_id"]: x["class"] for x in scan["items"]}
    in_use = tr["stop"]["client_id"]
    assert cls == {in_use: "IN_USE", tr["target"]["client_id"]: "IN_USE", "my-own-order": "FOREIGN", "mbsorphanXYZ": "ORPHAN"}
    code, r = ex.orphan_cancel(scan["scan_id"], [in_use, "my-own-order", "mbsorphanXYZ"], True)
    res = {x["client_id"]: x["result"] for x in r["results"]}
    assert res == {in_use: "SKIPPED", "my-own-order": "SKIPPED", "mbsorphanXYZ": "CANCELED"}
    assert fake.algos[in_use]["algoStatus"] == "NEW" and fake.algos["my-own-order"]["algoStatus"] == "NEW"


# ------------------------------------------------------------------ (d) restart
def test_restart_closing_flat_is_settled_and_cleaned():
    fake, ex, tr = _open()
    tr["state"], tr["exit_reason"] = "CLOSING", "MANUAL_CLOSE"
    fake.trades.append({"orderId": 999, "id": 998, "price": "60100", "side": "SELL", "qty": "0.023",
                        "commission": "0.69", "commissionAsset": "USDT", "realizedPnl": "2.3", "time": fake.now + 5})
    fake.pos[SYM] = 0.0
    ex.reconciled_ms = None                                          # as after a restart
    n_orders = fake.n("POST", "/fapi/v1/order")
    ex.reconcile()
    assert tr["state"] == "CLOSED" and tr["exit_reason"] == "MANUAL_CLOSE"
    assert any(f["role"] == "EXIT" for f in tr["fills"])
    assert not _stops(fake) and all(a["algoStatus"] != "NEW" for a in fake.algos.values())
    assert tr["cleanup"]["verified"] and fake.n("POST", "/fapi/v1/order") == n_orders          # nothing resent


def test_restart_closing_not_flat_reverts_to_open_and_reverifies_stop():
    fake, ex, tr = _open()
    tr["state"] = "CLOSING"
    fake.algos[tr["stop"]["client_id"]]["algoStatus"] = "CANCELED"           # stop lost while we were down
    ex.reconciled_ms = None
    n_orders = fake.n("POST", "/fapi/v1/order")
    ex.reconcile()
    assert tr["state"] == "OPEN" and any(a["what"] == "CLOSE_INTERRUPTED" for a in tr["alarms"])
    assert fake.n("POST", "/fapi/v1/order") == n_orders and fake.pos[SYM] == 0.023       # close NOT resent
    assert len(_stops(fake)) == 1 and tr["protection"]["state"] == "PROTECTED"          # re-verified (restored) in the same run
    assert ex.reconciled_ms is not None


def test_closing_is_persisted_before_the_close_order_is_sent():
    fake, ex, tr = _open()
    seen = []

    def spy(m, p, q, mode):
        if (m, p) == ("POST", "/fapi/v1/order") and q.get("reduceOnly") == "true":
            seen.append(ex.snapshot()[tr["trade_id"]]["state"])
        return None
    _patch_route(fake, spy)
    ex._do_exit(symbol=SYM, reason="STRATEGY_EXIT:X", strategy_id="S02_EMA_TREND")
    assert seen == ["CLOSING"] and tr["state"] == "CLOSED"


def test_restart_unrecorded_mbs_order_is_reported_and_blocks_entry_not_cancelled():
    fake = FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    ex.primary = True
    fake.algos["mbsLOSTRECORD"] = _algo("mbsLOSTRECORD")
    fake.algos["my-own-order"] = _algo("my-own-order")
    ex.reconcile()
    assert any("mbsLOSTRECORD" in n["note"] for n in ex.reconcile_notes)
    assert not any("my-own-order" in n["note"] for n in ex.reconcile_notes)
    assert f"PROTECTIVE_CLEANUP_PENDING:{SYM}" in ex.entry_blockers()
    assert fake.n("DELETE", "/fapi/v1/algoOrder") == 0
    assert fake.algos["mbsLOSTRECORD"]["algoStatus"] == "NEW" and fake.algos["my-own-order"]["algoStatus"] == "NEW"
    assert all(c[0] == "GET" or c[2] in ("/fapi/v1/listenKey",) for c in fake.calls if "algo" in c[2].lower())


def test_restart_partial_sending_entry_protected_for_executed_qty():
    fake = FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    ex.primary = True
    cid = "mbePARTIAL00000000000000"
    tr = {"trade_id": "tn-partial", "signal_id": "sig-p", "symbol": SYM, "direction": "LONG", "strategy_id": "S02_EMA_TREND",
          "created_ms": te.now_ms(), "stop_planned": 59000.03, "target_price_planned": None, "target_r": 2.0,
          "test": False, "fills": [], "stop": None, "target": None, "alarms": [], "exit_reason": None, "timeline": {},
          "state": "SENDING", "entry_client_id": cid, "qty_str": "0.05", "risk_qty": 0.05}
    ex.trades[tr["trade_id"]] = tr
    fake.orders[200] = {"orderId": 200, "clientOrderId": cid, "symbol": SYM, "side": "BUY", "type": "MARKET",
                        "origQty": "0.05", "reduceOnly": False, "status": "PARTIALLY_FILLED", "executedQty": "0.010",
                        "avgPrice": "60000", "updateTime": fake.now}
    fake.pos[SYM] = 0.01
    ex.reconcile()
    assert tr["state"] == "OPEN" and tr["qty_str"] == "0.01"
    assert tr["stop"]["qty"] == "0.01" and tr["stop"]["verified_ms"]
    assert [x["quantity"] for x in _stops(fake)] == ["0.01"]                  # executed qty, not the requested 0.05
    assert any(a["what"] == "PARTIAL_FILL_PROTECTED" for a in tr["alarms"])
    assert tr["protection"]["state"] == "PROTECTED" and f"UNPROTECTED_POSITION:{SYM}" not in ex.entry_blockers()
    assert all(c[1] == DEMO for c in fake.calls)
