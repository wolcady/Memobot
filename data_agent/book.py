"""Local order book for Binance USD-M futures.

Implements the official futures algorithm (verified against the docs page
"How to manage a local order book correctly"):

1. buffer diff-depth events,
2. fetch a REST snapshot (``lastUpdateId``),
3. drop buffered events with ``u < lastUpdateId``,
4. the first applied event must satisfy ``U <= lastUpdateId <= u``,
5. every following event must have ``pu == previous u``; otherwise the book
   is marked invalid and re-synchronised from step 2,
6. quantities are absolute; quantity 0 removes the level.
"""
from __future__ import annotations

from bisect import bisect_left, insort
from decimal import Decimal

from . import common as C

SYNCING = "SYNCING"
SYNCED = "SYNCED"
INVALID = "INVALID"


class LocalBook:
    def __init__(self, buffer_max: int = 20000):
        self.buffer_max = buffer_max
        self.reset("init")
        self.resync_count = 0
        self.gap_count = 0

    # ------------------------------------------------------------------ state
    def reset(self, reason: str) -> None:
        self.state = SYNCING
        self.invalid_reason = reason
        self.bids: dict[Decimal, Decimal] = {}
        self.asks: dict[Decimal, Decimal] = {}
        self._bid_keys: list[Decimal] = []   # ascending
        self._ask_keys: list[Decimal] = []   # ascending
        self.buffer: list[dict] = []
        self.snapshot: dict | None = None
        self.last_u: int | None = None
        self.snapshot_requested = False
        self.last_event_recv_ms: int | None = None
        self.last_event_ms: int | None = None
        self.synced_at_ms: int | None = None

    def invalidate(self, reason: str) -> None:
        if reason == C.BOOK_SEQUENCE_GAP:
            self.gap_count += 1
        self.resync_count += 1
        self.reset(reason)
        self.state = INVALID

    @property
    def needs_snapshot(self) -> bool:
        return self.state in (SYNCING, INVALID) and not self.snapshot_requested

    # ----------------------------------------------------------------- events
    def on_event(self, ev: dict, recv_ms: int) -> list[str]:
        """Feed one depthUpdate payload. Returns reason codes raised."""
        raised: list[str] = []
        self.last_event_recv_ms = recv_ms
        self.last_event_ms = ev.get("E")
        if self.state == SYNCED:
            if ev["pu"] != self.last_u:
                self.invalidate(C.BOOK_SEQUENCE_GAP)
                self._buffer(ev, raised)
                return raised + [C.BOOK_SEQUENCE_GAP]
            self._apply(ev)
            if self._crossed():
                self.invalidate(C.CROSSED_BOOK)
                return raised + [C.CROSSED_BOOK]
            return raised
        self._buffer(ev, raised)
        if self.snapshot is not None:
            raised += self._try_sync(recv_ms)
        return raised

    def _buffer(self, ev: dict, raised: list[str]) -> None:
        if self.state == INVALID:
            self.state = SYNCING
        if len(self.buffer) >= self.buffer_max:
            self.buffer.clear()
            self.snapshot = None
            self.snapshot_requested = False
            raised.append(C.BUFFER_OVERFLOW)
        self.buffer.append(ev)

    def on_snapshot(self, snap: dict, recv_ms: int) -> list[str]:
        """snap: {lastUpdateId, bids:[[p,q]..], asks:[[p,q]..]}"""
        self.snapshot = snap
        self.snapshot_requested = False
        return self._try_sync(recv_ms)

    def _try_sync(self, recv_ms: int) -> list[str]:
        lid = self.snapshot["lastUpdateId"]
        buf = [e for e in self.buffer if e["u"] >= lid]       # drop u < lastUpdateId
        self.buffer = buf
        if not buf:
            return []                                          # wait for newer events
        first = buf[0]
        if first["U"] > lid:
            # snapshot is older than the earliest buffered event: take a new one
            self.snapshot = None
            self.snapshot_requested = False
            return []
        # load the snapshot, then apply buffered events in order
        self.bids = {Decimal(p): Decimal(q) for p, q in self.snapshot["bids"] if Decimal(q) != 0}
        self.asks = {Decimal(p): Decimal(q) for p, q in self.snapshot["asks"] if Decimal(q) != 0}
        self._bid_keys = sorted(self.bids)
        self._ask_keys = sorted(self.asks)
        prev_u = None
        for i, ev in enumerate(buf):
            if i == 0:
                if not (ev["U"] <= lid <= ev["u"]):
                    return self._fail(C.BOOK_SEQUENCE_GAP)
            elif ev["pu"] != prev_u:
                return self._fail(C.BOOK_SEQUENCE_GAP)
            self._apply(ev)
            prev_u = ev["u"]
        self.buffer = []
        self.last_u = prev_u
        if self._crossed():
            return self._fail(C.CROSSED_BOOK)
        self.state = SYNCED
        self.invalid_reason = None
        self.synced_at_ms = recv_ms
        return []

    def _fail(self, code: str) -> list[str]:
        self.invalidate(code)
        return [code]

    # ----------------------------------------------------------------- levels
    def _apply(self, ev: dict) -> None:
        parsed = ev.get("parsed", False)              # levels already parsed by the engine: flat [p, q, p, q, ...]
        for side, keys, book in (("b", self._bid_keys, self.bids), ("a", self._ask_keys, self.asks)):
            lv = ev.get(side, [])
            if parsed:
                it = iter(lv)
                pairs = zip(it, it)
            else:
                pairs = ((Decimal(p_s), Decimal(q_s)) for p_s, q_s in lv)
            for p, q in pairs:
                if q == 0:
                    if p in book:
                        del book[p]
                        i = bisect_left(keys, p)
                        if i < len(keys) and keys[i] == p:
                            keys.pop(i)
                    continue                                   # removing an unknown level is normal
                if p not in book:
                    insort(keys, p)
                book[p] = q
        self.last_u = ev["u"]

    def _crossed(self) -> bool:
        return bool(self._bid_keys and self._ask_keys and self._bid_keys[-1] >= self._ask_keys[0])

    # ---------------------------------------------------------------- queries
    def best(self):
        if self.state != SYNCED or not self._bid_keys or not self._ask_keys:
            return None
        b, a = self._bid_keys[-1], self._ask_keys[0]
        return b, self.bids[b], a, self.asks[a]

    def levels(self):
        """(bids descending, asks ascending) as lists of (price, qty)."""
        return ([(p, self.bids[p]) for p in reversed(self._bid_keys)],
                [(p, self.asks[p]) for p in self._ask_keys])

    def top(self, n: int):
        """En iyi n seviye (levels()[:n] ile aynı, tüm defteri kopyalamadan)."""
        bk, ak = self._bid_keys[-n:], self._ask_keys[:n]
        return [(p, self.bids[p]) for p in reversed(bk)], [(p, self.asks[p]) for p in ak]

    def status(self) -> dict:
        return {
            "state": self.state,
            "invalid_reason": self.invalid_reason,
            "last_update_id": self.last_u,
            "bid_levels": len(self.bids),
            "ask_levels": len(self.asks),
            "buffered_events": len(self.buffer),
            "resync_count": self.resync_count,
            "sequence_gap_count": self.gap_count,
            "synced_at_ms": self.synced_at_ms,
        }
