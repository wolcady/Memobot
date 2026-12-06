"""Bounded hand-off between the WebSocket readers and the single processing task.

Readers only read a frame, stamp it (receive time + sequence number, so arrival order and REPLAY order stay the
same) and put it here; the consumer parses it and runs the pipeline (engine, features, strategies at bar close).
Nothing is dropped: when the queue is full the READER waits (back-pressure on that one socket) and the wait is
counted (``full_events``, ``blocked_ms``) - candles are never silently discarded and the rest of the program
(UI, REST, timers) keeps running.  Length, oldest pending age and processing delay are measured.
"""
from __future__ import annotations

import asyncio
import time


def _now_ms() -> int:
    return int(time.time() * 1000)


class IngestQueue:
    def __init__(self, maxsize: int):
        self.maxsize = max(100, int(maxsize))
        self.q: asyncio.Queue = asyncio.Queue(self.maxsize)
        self.put_count = 0
        self.done_count = 0
        self.max_len = 0
        self.full_events = 0
        self.blocked_ms = 0.0
        self.max_blocked_ms = 0.0
        self.last_delay_ms = None
        self.max_delay_ms = 0
        self.delays: list[int] = []            # recent processing delays (receive -> processed), ms

    async def put(self, item) -> None:
        """item = (kind, payload, recv_ms, seq, conn); kind "ws" (raw text) or "rec" (a built Rec)."""
        if self.q.full():
            self.full_events += 1
            t0 = time.monotonic()
            await self.q.put(item)
            b = (time.monotonic() - t0) * 1000
            self.blocked_ms += b
            self.max_blocked_ms = max(self.max_blocked_ms, b)
        else:
            self.q.put_nowait(item)
        self.put_count += 1
        n = self.q.qsize()
        if n > self.max_len:
            self.max_len = n

    async def get(self):
        return await self.q.get()

    def done(self, recv_ms: int) -> None:
        self.done_count += 1
        d = max(0, _now_ms() - recv_ms)
        self.last_delay_ms = d
        if d > self.max_delay_ms:
            self.max_delay_ms = d
        if self.done_count % 20 == 0:
            self.delays.append(d)
            del self.delays[:-500]

    def oldest_recv_ms(self):
        """recv_ms of the oldest received-but-not-yet-processed item (None = nothing pending)."""
        dq = getattr(self.q, "_queue", None)
        return dq[0][2] if dq else None

    def oldest_age_ms(self, now: int | None = None):
        dq = getattr(self.q, "_queue", None)
        if not dq:
            return 0
        return max(0, (now or _now_ms()) - dq[0][2])

    def view(self, now: int | None = None) -> dict:
        d = sorted(self.delays)
        p95 = d[int(len(d) * 0.95) - 1] if len(d) >= 20 else None
        return {"length": self.q.qsize(), "capacity": self.maxsize, "max_length": self.max_len,
                "oldest_pending_age_ms": self.oldest_age_ms(now), "enqueued": self.put_count,
                "processed": self.done_count, "full_events": self.full_events,
                "blocked_ms_total": round(self.blocked_ms, 1), "max_blocked_ms": round(self.max_blocked_ms, 1),
                "processing_delay_last_ms": self.last_delay_ms, "processing_delay_p95_ms": p95,
                "processing_delay_max_ms": self.max_delay_ms,
                "policy": "dolunca okuyucu bekler (geri basınç); mesaj/mum atılmaz, bekleme süresi sayılır"}
