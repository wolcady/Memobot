"""MEMOBOT-OPT-003 U1 (P0) - protective stop safety, lifecycle timestamps, protection latency metrics.

Runs against the stateful FAKE Binance demo exchange of test_testnet_exec (TEST FIXTURE): no real host, no order
reaches Binance Demo or Live."""
import pytest

from binance_link import protection_metrics as PM
from binance_link.testnet_exec import _slippage
from execution_agent.demo import _cand_for_exchange

from .test_testnet_exec import CAND, DEC, FakeDemo, _svc


def _calls(fake):
    return [(m, p) for (m, _h, p, _q) in fake.calls]


def test_stop_is_sent_before_fills_are_read_and_timeline_written_once():
    fake = FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    ex._do_entry(cand={**CAND, "created_ms": 1, "entry_reference_price": 60010.0},
                 dec={**DEC, "decision_ms": 2, "execution_reference_price": 60005.0}, symbol="BTCUSDT")
    tr = next(iter(ex.trades.values()))
    seq = _calls(fake)
    i_entry = seq.index(("POST", "/fapi/v1/order"))
    i_stop = seq.index(("POST", "/fapi/v1/algoOrder"))
    i_fills = seq.index(("GET", "/fapi/v1/userTrades"))
    assert i_entry < i_stop < i_fills, seq                     # protection first, fills afterwards
    tl = tr["timeline"]
    for k in ("signal_created_at", "decision_created_at", "order_submitted_at", "exchange_acknowledged_at",
              "first_fill_at", "final_fill_at", "protection_requested_at", "protection_acknowledged_at",
              "protection_active_at"):
        assert tl.get(k) is not None, k
    assert tl["signal_created_at"] == 1 and tl["decision_created_at"] == 2
    assert tr["stop"]["first_verified_ms"] == tr["stop"]["verified_ms"] == tl["protection_active_at"]
    assert tr["signal_reference_price"] == 60010.0 and tr["execution_reference_price"] == 60005.0
    assert tr["entry_slippage_bps"] is not None                     # fill 60000 vs 60005 (LONG): favourable -> < 0
    assert tr["entry_slippage_bps"] < 0


def test_periodic_reverification_never_moves_the_first_verification_time():
    fake = FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    ex._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT")
    tr = next(iter(ex.trades.values()))
    first = tr["stop"]["verified_ms"]
    import binance_link.testnet_exec as TE
    orig = TE.now_ms
    try:
        TE.now_ms = lambda: first + 3_600_000                       # one hour later
        ex._check_protection(ex.client(), tr, None)
    finally:
        TE.now_ms = orig
    assert tr["stop"]["verified_ms"] == first                       # the 60 s re-check used to overwrite this
    assert tr["stop"]["last_verified_ms"] == first + 3_600_000
    assert tr["protection"]["state"] == "PROTECTED"


def test_rounded_stop_on_the_wrong_side_of_the_mark_skips_the_entry_before_sending():
    # WLFIUSDT 01.12: SHORT, raw stop 0.013484 above mark, but rounded DOWN to the tick it equals the mark
    fake = FakeDemo(mark=60000.0)
    sv = _svc(fake)
    ex = sv.testnet
    c = {**CAND, "direction": "SHORT", "stop_price": 60000.05}      # tick 0.10 -> rounded down to 60000.0 == mark
    ex._do_entry(cand=c, dec=DEC, symbol="BTCUSDT")
    tr = next(iter(ex.trades.values()))
    assert tr["state"] == "SKIPPED"
    assert any(b.startswith("STOP_WRONG_SIDE_AFTER_TICK_ROUNDING") for b in tr["blockers"])
    assert fake.n("POST", "/fapi/v1/order") == 0 and fake.n("POST", "/fapi/v1/algoOrder") == 0


def test_rejected_initial_stop_closes_immediately_without_placing_a_target_first():
    fake = FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    fake.fail_next[("POST", "/fapi/v1/algoOrder")] = "reject"       # -2021 would immediately trigger
    ex._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT")
    tr = next(iter(ex.trades.values()))
    assert tr["state"] == "CLOSED" and tr["exit_reason"] == "PROTECTION_FAILED"
    assert fake.pos["BTCUSDT"] == 0
    assert not [a for a in fake.algos.values() if a["orderType"] == "TAKE_PROFIT_MARKET"]   # no target before close
    pf = tr["protection_failure"]
    assert pf["category"] == "OPERATIONAL_SAFETY" and pf["binance_code"] == -2021
    assert pf["emergency_close"]["state_after"] == "CLOSED"
    assert tr["entry_commission_status"] == "OK"                    # entry fills still read after the close


def test_partial_fill_is_protected_for_the_executed_quantity():
    fake = FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    orig = fake._new_order

    def partial(q):
        o = orig(q)
        if isinstance(o, dict) and not o.get("reduceOnly"):
            half = float(o["executedQty"]) / 2
            fake.pos[q["symbol"]] = round(fake.pos[q["symbol"]] - half, 8)
            o.update(status="PARTIALLY_FILLED", executedQty=f"{half:.3f}")
            fake.trades[-1]["qty"] = f"{half:.3f}"
        return o
    fake._new_order = partial
    ex._do_entry(cand=CAND, dec={**DEC, "quantity": 0.02}, symbol="BTCUSDT")
    tr = next(iter(ex.trades.values()))
    assert tr["state"] == "OPEN" and tr["partial_entry"]["executed_qty"] == pytest.approx(0.01)
    stop = [a for a in fake.algos.values() if a["orderType"] == "STOP_MARKET"][0]
    assert stop["quantity"] == "0.01" and float(stop["quantity"]) == pytest.approx(fake.pos["BTCUSDT"])


def test_entry_snapshot_fields_reach_the_demo_adapter():
    c = {**CAND, "signal_score": 71.5, "strategy_version_key": "s2-1.0+abc", "strategy_config": {"config_hash": "abc"},
         "news_summary": {"flag": "NONE"}, "strategy_confidence": 0.4, "created_ms": 5}
    out = _cand_for_exchange(c)
    assert out["signal_score"] == 71.5 and out["strategy_version_key"] == "s2-1.0+abc"
    fake = FakeDemo()
    sv = _svc(fake)
    sv.testnet._do_entry(cand=out, dec=DEC, symbol="BTCUSDT")
    tr = next(iter(sv.testnet.trades.values()))
    assert tr["strategy_version"] == "s2-1.0+abc" and tr["entry_scores"]["signal_score"] == 71.5
    assert tr["entry_scores"]["strategy_config"] == {"config_hash": "abc"}


def test_slippage_is_informational_and_unknown_stays_none():
    tr = {"direction": "SHORT", "entry_avg": 99.0, "execution_reference_price": 100.0, "signal_reference_price": None,
          "state": "CLOSED", "exit_reason": "STOP", "exit_avg": 101.2, "stop": {"price": 101.0}}
    _slippage(tr)
    assert tr["entry_slippage_bps"] == pytest.approx(100.0)          # sold 1 % below the reference: adverse
    assert tr["entry_slippage_vs_signal_bps"] is None                 # unknown is never 0
    assert tr["exit_slippage_bps"] == pytest.approx(19.802, abs=1e-3)   # bought back above the stop: adverse


# ------------------------------------------------------------------ protection latency metrics
def _trade(opened, accepted, verified=None, last=None, closed=None, state="CLOSED", why="STOP", tl=None, pf=None):
    st = {"version": 1, "accepted_ms": accepted, "verified_ms": verified, "price": 1.0}
    if last:
        st["last_verified_ms"] = last
    t = {"trade_id": f"t{opened}", "symbol": "X", "state": state, "opened_ms": opened, "closed_ms": closed,
         "exit_reason": why, "stop": st, "stop_history": []}
    if tl:
        t["timeline"] = tl
    if pf:
        t["protection_failure"] = pf
    return t


def test_protection_latency_uses_first_confirmation_not_the_periodic_recheck():
    trades = [_trade(1000, 3000, 3100, last=900_000, closed=2_000_000),
              _trade(5000, 9000, 9500, closed=3_000_000),
              _trade(7000, 8000, 8100, tl={"first_fill_at": 6900, "protection_active_at": 8100}, closed=4_000_000)]
    m = PM.latency_report(trades)
    # 1: new record (last_verified_ms present) -> verified_ms is the first confirmation: 2100
    # 2: legacy record (verified_ms may have been overwritten) -> exchange acceptance time: 4000
    # 3: full timeline: protection_active_at - first_fill_at = 1200
    assert m["count"] == 3 and m["max_ms"] == 4000 and m["min_ms"] == 1200
    assert m["over_60s"] == 0 and m["median_ms"] == 2100
    assert m["unprotected_total_ms"] == 2100 + 4000 + 1200
    assert m["methods"] == {"VERIFIED_FIRST": 1, "ACCEPTED_LEGACY": 1, "TIMELINE": 1}


def test_protection_failed_is_an_operational_safety_count_not_a_strategy_loss():
    trades = [_trade(1000, 3000, 3100, closed=50_000),
              _trade(2000, None, None, closed=20_000, why="PROTECTION_FAILED",
                     pf={"stage": "INITIAL_STOP", "binance_code": -2021})]
    trades[1]["stop"] = None
    m = PM.latency_report(trades)
    assert m["protection_failures"] == 1 and m["failures"][0]["binance_code"] == -2021
    assert m["failures"][0]["unprotected_ms"] == 18_000              # fill -> emergency close
    assert m["count"] == 1


def test_latency_report_with_no_data_is_insufficient_not_zero():
    m = PM.latency_report([])
    assert m["status"] == "INSUFFICIENT_SAMPLE" and m["median_ms"] is None


def test_symbol_not_tradable_on_demo_is_refused_before_the_queue_and_releases_risk():
    """OPT-003 A4: EVAAUSDT (PENDING_TRADING on the demo host) was queued 122 times and counted as ORDER_SUBMITTED."""
    from tests.test_binance_demo import demo
    from tests.test_execution import NORMAL, cand
    fake, sv, tn, m, rm, ex, o = demo()
    tn.reconcile()
    tn._filters = {**(tn._filters or {"ETHUSDT": {"status": "TRADING"}}),
                   "BTCUSDT": {**((tn._filters or {}).get("BTCUSDT") or {}), "status": "PENDING_TRADING"}}
    assert tn.symbol_unavailable("BTCUSDT") == "SYMBOL_NOT_TRADING:PENDING_TRADING"
    assert tn.symbol_unavailable("NOPEUSDT") == "SYMBOL_NOT_ON_TESTNET"
    from tests.test_binance_demo import T
    m.fresh(T)
    c = cand(sid="s-ua", t=T)
    ok, dec, _ = rm.on_candidate(c, NORMAL, T)
    assert ok
    sub, _, recs = ex.on_approved(c, NORMAL, dec, T)
    assert not sub and not tn.trades                         # nothing queued, nothing sent
    od = next(x for x in ex.orders.values() if x["candidate_id"] == "s-ua")
    assert od["state"] == "REJECTED" and od["reason"] == "UNSUPPORTED_IN_ENVIRONMENT"
    assert "BTCUSDT" not in rm.positions and "s-ua" not in (getattr(rm, "reservations", {}) or {})
    tn._filters = {}
    assert tn.symbol_unavailable("BTCUSDT") is None          # exchangeInfo not read yet: the worker decides


def test_order_lifecycle_never_counts_submitted_as_opened():
    from binance_link.lifecycle import lifecycle
    trs = [{"strategy_id": "S11", "symbol": "EVAAUSDT", "state": "SKIPPED", "created_ms": 5,
            "blockers": ["SYMBOL_NOT_TRADING:PENDING_TRADING", "LEVERAGE_MISMATCH:20≠3.0"]},
           {"strategy_id": "S11", "symbol": "BTCUSDT", "state": "SKIPPED", "created_ms": 5,
            "blockers": ["CANCELLED_BEFORE_SEND:DATA_QUALITY_BLOCK"]},
           {"strategy_id": "S11", "symbol": "BTCUSDT", "state": "NOT_OPENED", "entry_result": "EXPIRED",
            "entry_order_id": 7, "created_ms": 5},
           {"strategy_id": "S11", "symbol": "BTCUSDT", "state": "CLOSED", "entry_qty": "1", "entry_order_id": 8,
            "created_ms": 5},
           {"strategy_id": "S11", "symbol": "BTCUSDT", "state": "CLOSED", "entry_qty": "1", "created_ms": 99}]
    s = lifecycle(trs, 0, 50)["S11"]
    assert s["submitted_to_adapter"] == 4 and s["opened"] == 1 and s["exchange_accepted"] == 2
    assert s["UNSUPPORTED_IN_ENVIRONMENT"] == 1 and s["CANCELLED_BEFORE_SEND"] == 1 and s["EXPIRED"] == 1
    assert s["unsupported_symbols"] == {"EVAAUSDT": 1}
