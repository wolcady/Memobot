"""Regression (24.12.2026): a ROUND_TRIP connectivity test (test_plan/test_run) used to leave a
trade record with created_ms=None in the tn_trade ledger. Every later reconcile() for that run
crashed in _exit_fills() -> _trades_of() with "int() argument ... not NoneType" (startTime=
int(opened_ms or created_ms), both None) - which never let self.reconciled_ms get set, so
EXCHANGE_RECONCILIATION_PENDING stayed in BINANCE_DEMO_NOT_READY forever, blocking all new entries,
and the same crash hit every open/closing trade on that run, not just the test one.

Fixed two ways: (1) the ROUND_TRIP test dict now always carries created_ms from creation, so a
future test run never produces a defective record; (2) _trades_of() degrades to a "fills unknown"
record instead of crashing when both order_id and start_ms are missing, so a future record defect
(from anywhere) can never again block reconciliation for every trade on the run."""
import time

from binance_link import testnet_exec as te

from .test_testnet_exec import CAND, DEC, FakeDemo, _svc

SYM = "BTCUSDT"


def test_round_trip_connectivity_test_leaves_a_trade_with_created_ms_set():
    fake = FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    # _close() persists the test trade via _save_trade() - not into the live self.trades dict (that is only
    # populated from the store at startup/_load()); capture what actually gets saved, which is exactly what a
    # restart would load back and crash reconcile() on if created_ms were missing.
    saved = []
    orig_save = ex._save_trade

    def spy_save(tr):
        saved.append(dict(tr))
        return orig_save(tr)
    ex._save_trade = spy_save

    code, plan = ex.test_plan(SYM, "ROUND_TRIP")
    assert code == 200
    code, res = ex.test_run(plan["plan_id"], True)
    assert code == 200 and res["ok"], res

    test_trades = [t for t in saved if t["trade_id"].startswith("test-")]
    assert test_trades, "the ROUND_TRIP test should have saved its trade"
    for tr in test_trades:
        assert tr.get("created_ms") is not None, "created_ms missing - this crashed reconcile() on every restart"


def test_reconcile_does_not_crash_on_a_closing_trade_with_no_created_ms_or_opened_ms():
    """Defense in depth: even a pre-existing/foreign record missing both timestamps (the exact shape
    of the live, already-crashing record found tonight in data/testnet_exec.db) must degrade
    gracefully, not abort reconcile() for the whole run."""
    fake = FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    ex.primary = True
    tid = "test-leftover"
    ex.trades[tid] = {"trade_id": tid, "symbol": SYM, "direction": "LONG", "qty_str": "0.01", "qty": 0.01,
                      "state": "CLOSING", "fills": [], "alarms": [], "stop": None, "target": None,
                      "protection": None, "exit_reason": "MANUAL_CLOSE", "created_ms": None, "opened_ms": None,
                      "updated_ms": int(time.time() * 1000)}
    fake.pos[SYM] = 0.0   # flat on the exchange, same as the live situation (user confirmed no open position)

    ex.reconcile()        # must not raise

    assert ex.reconciled_ms is not None
    assert ex.trades[tid]["state"] == "CLOSED"
    assert f"UNPROTECTED_POSITION:{SYM}" not in ex.entry_blockers()
    assert "EXCHANGE_RECONCILIATION_PENDING" not in ex.entry_blockers()
