"""OPT-004: RiskAgentBook runs Risk Agent calls on the main asyncio loop when called from another thread
(the UI group-test button).  A fake risk object records which thread touched it (tests only; nothing is sent)."""
import asyncio
import threading
import time

from execution_agent import group_engine as GE


class FakeRisk:
    def __init__(self):
        self.threads, self.reserved, self.released = [], set(), []

    def reserve_group(self, sig, t, pols, caps):
        self.threads.append(threading.get_ident())
        self.reserved.add(sig["group_id"])
        return True, {"leg_quantities": {lg["symbol"]: lg["requested_quantity"] for lg in sig["legs"]}}

    def release_group(self, gid, t, why, keep_symbols=()):
        self.threads.append(threading.get_ident())
        self.reserved.discard(gid)
        self.released.append((gid, why))
        return []


def _sig(gid="g1"):
    return {"group_id": gid, "legs": [{"symbol": "AUSDT", "requested_quantity": 1.0, "expected_entry_price": 10.0}]}


class LoopThread:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.tid = None
        started = threading.Event()

        def run():
            asyncio.set_event_loop(self.loop)
            self.tid = threading.get_ident()
            self.loop.call_soon(started.set)
            self.loop.run_forever()
        self.th = threading.Thread(target=run, daemon=True)
        self.th.start()
        started.wait(5)

    def stop(self):
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.th.join(5)
        self.loop.close()


def _book(risk, lt=None, **kw):
    b = GE.RiskAgentBook(risk, lambda s: None, lambda t: [], clock=lambda: 1000, **kw)
    if lt is not None:
        b.loop, b.loop_thread_id = lt.loop, lt.tid
    return b


def test_no_loop_keeps_direct_behaviour():
    r = FakeRisk()
    b = _book(r)
    assert b.reserve(_sig()) == (True, [])
    assert r.threads == [threading.get_ident()]
    b.release("g1")
    assert r.reserved == set()


def test_call_from_thread_runs_on_loop_thread():
    lt = LoopThread()
    try:
        r = FakeRisk()
        b = _book(r, lt)
        assert threading.get_ident() != lt.tid
        assert b.reserve(_sig()) == (True, [])
        b.release("g1")
        assert r.threads == [lt.tid, lt.tid] and r.reserved == set()
    finally:
        lt.stop()


def test_call_from_loop_thread_is_direct_no_deadlock():
    r = FakeRisk()
    out = {}

    async def main():
        b = _book(r)
        b.attach_loop(asyncio.get_running_loop())
        out["res"] = b.reserve(_sig("g2"))                 # on the loop thread: must not wait on itself
        b.release("g2")
        out["tid"] = threading.get_ident()
    asyncio.run(main())
    assert out["res"] == (True, []) and r.threads == [out["tid"], out["tid"]] and r.reserved == set()


def test_timeout_fails_closed_and_late_reservation_is_released():
    lt = LoopThread()
    try:
        r = FakeRisk()
        b = _book(r, lt, timeout_s=0.1)
        busy = threading.Event()

        async def block():
            busy.set()
            time.sleep(0.6)                                # the loop is busy (blocking work)
        asyncio.run_coroutine_threadsafe(block(), lt.loop)
        busy.wait(2)
        ok, why = b.reserve(_sig("g3"))
        assert not ok and why == ["RISK_AGENT_TIMEOUT"]
        time.sleep(1.0)                                    # loop frees: queued cancel / late reserve, then the release
        assert r.reserved == set()                         # nothing stays reserved
        assert ("g3", "RISK_AGENT_TIMEOUT") in r.released
        assert b.last_error in (None, "RISK_AGENT_TIMEOUT")
    finally:
        lt.stop()


def test_closed_loop_fails_closed():
    lt = LoopThread()
    r = FakeRisk()
    b = _book(r, lt)
    lt.stop()
    ok, why = b.reserve(_sig("g4"))
    assert not ok and why == ["RISK_AGENT_LOOP_CLOSED"] and r.reserved == set()
