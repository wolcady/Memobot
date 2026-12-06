"""Event-loop watchdog: when the loop has not run for >= 1 s, a background thread records WHAT was running -
the event-loop thread's stack and the busy worker threads' stacks - so a stall can be traced to its code instead
of guessed.  Read-only; costs one thread waking every 200 ms.

Limits (stated in the report): if a C call holds the GIL for the whole stall (e.g. a garbage collection, a huge
json.loads), this thread can only run after it, so the stack may show the moment just after; full garbage
collections are therefore recorded separately (metrics.GC_PAUSES)."""
from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
import traceback
from collections import deque

IDLE = ("wait", "select", "_poll", "sleep", "acquire", "get", "_worker", "run_forever", "_run_once", "accept",
        "readinto", "recv_into", "GetQueuedCompletionStatus", "poll")


def _short(frames, limit=14):
    out = []
    for fs in traceback.extract_stack(frames)[-limit:]:
        f = fs.filename.replace("\\", "/")
        for marker in ("/tradebot/", "/site-packages/", "/Lib/", "/lib/"):
            if marker in f:
                f = f.split(marker, 1)[1]
                break
        else:
            f = os.path.basename(f)
        out.append(f"{f}:{fs.lineno} {fs.name}")
    return out


class LoopWatchdog:
    def __init__(self, threshold_ms=1000, check_s=0.2):
        self.threshold_ms, self.check_s = threshold_ms, check_s
        self.beat = time.monotonic()
        self.loop_tid = None
        self.captures = deque(maxlen=100)
        self._stop = threading.Event()
        self._captured_for = None

    async def heartbeat(self, stop: asyncio.Event):
        self.loop_tid = threading.get_ident()
        th = threading.Thread(target=self._watch, name="loop-watchdog", daemon=True)
        th.start()
        try:
            while not stop.is_set():
                self.beat = time.monotonic()
                await asyncio.sleep(0.1)
        finally:
            self._stop.set()

    def _watch(self):
        while not self._stop.wait(self.check_s):
            beat = self.beat
            age = (time.monotonic() - beat) * 1000
            if age < self.threshold_ms or self._captured_for == beat:
                continue
            self._captured_for = beat
            try:
                frames = sys._current_frames()
                names = {t.ident: t.name for t in threading.enumerate()}
                loop = frames.get(self.loop_tid)
                others = {}
                for tid, fr in frames.items():
                    if tid in (self.loop_tid, threading.get_ident()):
                        continue
                    st = _short(fr, 8)
                    if st and not any(st[-1].endswith(" " + w) for w in IDLE):
                        others[names.get(tid, str(tid))] = st
                self.captures.append({"at_ms": int(time.time() * 1000), "blocked_ms_at_capture": int(age),
                                      "loop_stack": _short(loop) if loop is not None else None,
                                      "busy_threads": others})
            except Exception:                         # noqa: BLE001 - diagnostics never break the bot
                pass

    def capture_near(self, at_ms, window_ms=5000):
        best = None
        for c in reversed(self.captures):
            if abs(c["at_ms"] - at_ms) <= window_ms:
                best = c
                break
        return best
