"""Test 6: futures order book pu/u sequence handling and re-synchronisation."""
from decimal import Decimal

from data_agent import common as C
from data_agent.book import INVALID, SYNCED, SYNCING, LocalBook

from .helpers import SYM, Feed, depth_ev, prepared_engine, BASE, snapshot


def ev(U, u, pu, b=(), a=()):
    return depth_ev(U, u, pu, b, a)


def snap(last_id, bids=(("99", "1"),), asks=(("101", "1"),)):
    return {"lastUpdateId": last_id, "bids": [list(x) for x in bids], "asks": [list(x) for x in asks]}


def test_sync_drops_stale_and_requires_overlap():
    b = LocalBook()
    b.on_event(ev(90, 95, 89), 1)                  # u < lastUpdateId  -> dropped
    b.on_event(ev(96, 104, 95), 2)                 # U <= 100 <= u     -> first applied event
    b.on_event(ev(105, 106, 104, b=[("99", "3")], a=[("101", "0")]), 3)
    assert b.state == SYNCING and b.needs_snapshot
    b.snapshot_requested = True
    b.on_snapshot(snap(100, asks=(("101", "1"), ("102", "2"))), 4)
    assert b.state == SYNCED
    assert b.bids[Decimal("99")] == Decimal("3")   # quantities are absolute
    assert Decimal("101") not in b.asks            # quantity 0 removes the level
    assert b.best()[0] == Decimal("99") and b.best()[2] == Decimal("102")


def test_snapshot_older_than_buffer_requests_a_new_one():
    b = LocalBook()
    b.on_event(ev(200, 205, 199), 1)
    b.snapshot_requested = True
    b.on_snapshot(snap(100), 2)                    # first event U=200 > lastUpdateId
    assert b.state == SYNCING and b.snapshot is None and b.needs_snapshot


def test_pu_mismatch_invalidates_and_resyncs():
    b = LocalBook()
    b.on_event(ev(99, 101, 98), 1)
    b.on_snapshot(snap(100), 2)
    b.on_event(ev(102, 102, 101, b=[("98", "1")]), 3)
    assert b.state == SYNCED and b.last_u == 102
    raised = b.on_event(ev(105, 106, 103, b=[("97", "1")]), 4)   # pu 103 != previous u 102
    assert C.BOOK_SEQUENCE_GAP in raised
    assert b.state != SYNCED and b.gap_count == 1 and b.resync_count == 1
    assert b.best() is None                        # no stale book is served
    assert b.needs_snapshot
    b.snapshot_requested = True
    b.on_snapshot(snap(105, bids=(("96", "4"),), asks=(("100", "2"),)), 5)
    assert b.state == SYNCED and b.best()[0] == Decimal("97")     # buffered event applied on top
    b.on_event(ev(107, 107, 106), 6)
    assert b.state == SYNCED


def test_crossed_book_is_invalid():
    b = LocalBook()
    b.on_event(ev(99, 101, 98), 1)
    b.on_snapshot(snap(100), 2)
    raised = b.on_event(ev(102, 102, 101, b=[("105", "1")]), 3)    # bid above ask
    assert C.CROSSED_BOOK in raised and b.state == INVALID


def test_buffer_overflow_is_not_silent():
    b = LocalBook(buffer_max=3)
    raised = []
    for i in range(5):
        raised += b.on_event(ev(10 + i, 10 + i, 9 + i), i)
    assert C.BUFFER_OVERFLOW in raised


def test_engine_marks_book_features_invalid_after_gap_and_requests_snapshot():
    f = Feed()
    eng = prepared_engine(f, BASE - 900_000)
    t = BASE
    eng.process(f.rec("ws.depth", depth_ev(99, 101, 98, t=t), t))
    assert eng.drain_actions()[0]["kind"] == "fetch_snapshot"
    eng.process(f.rec("rest.depth", snapshot(100), t + 1))
    st = eng.syms[SYM]
    assert st.book.state == SYNCED
    eng.process(f.rec("ws.depth", depth_ev(110, 111, 105, t=t + 2), t + 2))     # sequence lost
    assert st.book.state != SYNCED
    assert any(a["kind"] == "fetch_snapshot" for a in eng.drain_actions())
    q = eng.health(st, t + 5)
    assert q["_features"]["book_bands"]["reason"] == C.BOOK_SEQUENCE_GAP
    assert q["_features"]["book_bands"]["valid"] is False
