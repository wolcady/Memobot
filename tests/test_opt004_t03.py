"""OPT-004 T03 (BINANCE_DEMO_NOT_READY): reconcile timestamp race, poller death, hung SENDING.
Fake client / fake clock only - no network."""
import asyncio

import pytest

from binance_link import testnet_exec as te

T = 1_000_000_000_000


def _tn():
    from .test_testnet_exec import FakeDemo, _svc
    sv = _svc(FakeDemo())
    tn = sv.testnet
    tn.primary = True
    return sv, tn


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def clock(monkeypatch):
    c = Clock(T)
    monkeypatch.setattr(te, "now_ms", c)
    return c


def test_stream_reconnect_during_reconcile_keeps_pending(clock):
    sv, tn = _tn()
    tn.reconciled_ms = T - 5_000
    sv.sync["TESTNET"]["stream"] = {"connected_ms": T - 100}
    assert tn.reconnect_pending()
    orig = tn._positions_all

    def positions(cl):
        sv.sync["TESTNET"]["stream"] = {"connected_ms": T + 10}     # stream reconnects while reconcile runs
        clock.t = T + 50
        return orig(cl)
    tn._positions_all = positions
    tn.reconcile(True)
    assert tn.reconciled_ms == T                                     # time taken at the START
    assert tn.reconnect_pending() and "RECONNECT_RECONCILIATION_PENDING" in tn.entry_blockers()


def test_reconcile_with_fake_clock_really_clears_pending(clock):
    sv, tn = _tn()
    tn.reconciled_ms = T - 5_000
    sv.sync["TESTNET"]["stream"] = {"connected_ms": T - 100}
    assert tn.reconnect_pending()
    tn.reconcile(True)                                               # reconciled_ms is NOT written by hand
    assert tn.reconciled_ms == T
    assert not tn.reconnect_pending() and "RECONNECT_RECONCILIATION_PENDING" not in tn.entry_blockers()


def test_failed_reconcile_keeps_pending(clock):
    sv, tn = _tn()
    tn.reconciled_ms = T - 5_000
    sv.sync["TESTNET"]["stream"] = {"connected_ms": T - 100}

    def boom(cl):
        raise RuntimeError("network down (fake)")
    tn._positions_all = boom
    with pytest.raises(RuntimeError):
        tn.reconcile(True)
    assert tn.reconciled_ms == T - 5_000
    assert tn.reconnect_pending() and "RECONNECT_RECONCILIATION_PENDING" in tn.entry_blockers()


def test_dead_poller_is_restarted_by_ensure_worker():
    sv, tn = _tn()

    async def go():
        assert tn.ensure_worker()
        old = tn.poller
        old.cancel()
        await asyncio.gather(old, return_exceptions=True)
        assert tn.poller.done() and not tn.worker.done()
        assert tn.ensure_worker()
        assert tn.poller is not old and not tn.poller.done()
        tn.worker.cancel()
        tn.poller.cancel()
        await asyncio.gather(tn.worker, tn.poller, return_exceptions=True)
    asyncio.run(go())


def test_poll_loop_survives_an_error_in_its_body():
    sv, tn = _tn()
    calls = []

    async def once():
        calls.append(1)
        await asyncio.sleep(0)               # gerçek _poll_once hep bekler; beklemeyen sahte döngüyü kilitliyordu (CI)
        if len(calls) == 1:
            raise RuntimeError("dict changed size (fake)")

    async def go():
        tn._poll_once = once
        tn.queue = asyncio.Queue()
        t = asyncio.get_running_loop().create_task(tn._poll_loop())
        for _ in range(300):
            await asyncio.sleep(0.01)
            if len(calls) >= 2:
                break
        assert not t.done()
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
    asyncio.run(go())
    assert len(calls) >= 2


def test_stale_sending_blocks_entries_and_is_left_untouched(clock):
    sv, tn = _tn()
    tn.reconcile()
    tn.reconciled_ms = T                                             # stream state irrelevant for this check
    old = {"trade_id": "tn-1", "signal_id": "s1", "symbol": "BTCUSDT", "state": "SENDING",
           "entry_client_id": "mbe1", "updated_ms": T - 121_000}
    fresh = {"trade_id": "tn-2", "signal_id": "s2", "symbol": "ETHUSDT", "state": "SENDING",
             "entry_client_id": "mbe2", "updated_ms": T - 10_000}
    tn.trades["tn-1"], tn.trades["tn-2"] = dict(old), dict(fresh)
    bl = tn.entry_blockers()
    assert "STALE_SENDING_ENTRY:BTCUSDT" in bl and "STALE_SENDING_ENTRY:ETHUSDT" not in bl
    assert tn.trades["tn-1"] == old and tn.trades["tn-2"] == fresh   # nothing was edited
    # a stale SENDING does not make its symbol "mine": a position there is shown as unknown
    tn._positions_all = lambda cl: {"BTCUSDT": {"amount": 0.01}, "ETHUSDT": {"amount": 0.02}}
    tn.reconcile(True)
    assert "BTCUSDT" in tn.unknown_positions and "ETHUSDT" not in tn.unknown_positions
    assert tn.trades["tn-1"]["state"] == "SENDING" and tn.trades["tn-2"]["state"] == "SENDING"
