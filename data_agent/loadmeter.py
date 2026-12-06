"""Live CPU load measurement of the data flow (observability only - never used for a trading decision).

* per source and stream (``core-public / ws.depth``, ``scan-market / ws.aggTrade``, ``timer / tick`` ...): how many
  messages were processed and how much processing time they cost in the main process (perf_counter_ns around
  ``pipeline.handle``; about 0.1 us per message);
* consumer busy %: the share of wall time the single consumer spent processing (per second, kept 10 minutes);
* event-loop busy %: 1 - the share of wall time the event loop waited in its selector (= idle).  Everything else
  (WebSocket reads, REST answers, UI requests, timers, the consumer) is busy time.  On Windows the proactor's
  ``select`` also runs completion callbacks, so this is an approximation and is labelled as such;
* the network process (``feedproc``) reports its own CPU time; it is shown separately.

Nothing is estimated: a value that was not measured is None.
"""
from __future__ import annotations

import time
from collections import deque

_ns = time.perf_counter_ns


def conn_kind(conn) -> str:
    """'scan3-public' -> 'scan-public', 'public' -> 'core-public', None -> 'local'."""
    if not conn:
        return "local"
    c = str(conn)
    if c.startswith("scan"):
        return "scan-" + c.rsplit("-", 1)[-1]
    if c in ("market", "public"):
        return "core-" + c
    return c


class LoadMeter:
    WINDOW_NS = 1_000_000_000

    def __init__(self, keep_s: int = 600):
        self.started_ns = _ns()
        self.started_ms = int(time.time() * 1000)
        self.by: dict = {}                       # (kind, channel) -> [n, total_ns, max_ns]
        self.busy_ns = 0                         # consumer processing time (process total)
        self.timer_ns = 0                        # ticker (pipeline.tick) time
        self.msgs = 0
        self.idle_ns = 0                         # event loop time spent waiting in select (process total)
        self.loop_probe = None                   # None = not installed (loop busy % not measured)
        self._w0 = _ns()
        self._wb = self._wt = self._wi = self._wm = 0
        self.windows: deque = deque(maxlen=keep_s)
        self.feed: dict | None = None            # last heartbeat of the network process (feedproc)

    # ------------------------------------------------------------------ recording (hot path)
    def add(self, kind: str, channel: str, ns: int) -> None:
        k = (kind, channel)
        e = self.by.get(k)
        if e is None:
            e = self.by[k] = [0, 0, 0]
        e[0] += 1
        e[1] += ns
        if ns > e[2]:
            e[2] = ns
        self.busy_ns += ns
        self._wb += ns
        self.msgs += 1
        self._wm += 1

    def add_timer(self, ns: int) -> None:
        e = self.by.get(("timer", "tick"))
        if e is None:
            e = self.by[("timer", "tick")] = [0, 0, 0]
        e[0] += 1
        e[1] += ns
        if ns > e[2]:
            e[2] = ns
        self.timer_ns += ns
        self._wt += ns

    def install_loop_probe(self, loop) -> bool:
        """Wrap the loop's selector ``select`` to measure idle time (selector and proactor loops)."""
        sel = getattr(loop, "_selector", None)
        orig = getattr(sel, "select", None)
        if orig is None or getattr(sel, "_memobot_probe", False):
            return False
        meter = self

        def select(timeout=None, _orig=orig):
            t = _ns()
            try:
                return _orig(timeout)
            finally:
                d = _ns() - t
                meter.idle_ns += d
                meter._wi += d
        try:
            sel.select = select
            sel._memobot_probe = True
        except (AttributeError, TypeError):
            return False
        self.loop_probe = type(sel).__name__
        return True

    def roll(self, now_ns: int | None = None) -> None:
        """Close the current 1-second window (called by the ticker every 200 ms)."""
        now = now_ns or _ns()
        dt = now - self._w0
        if dt < self.WINDOW_NS:
            return
        self.windows.append({
            "at_ms": int(time.time() * 1000), "msgs": self._wm,
            "consumer_pct": round(self._wb * 100 / dt, 1), "timer_pct": round(self._wt * 100 / dt, 1),
            "loop_busy_pct": round(max(0.0, 100 - self._wi * 100 / dt), 1) if self.loop_probe else None})
        self._w0 = now
        self._wb = self._wt = self._wi = self._wm = 0

    # ------------------------------------------------------------------ views
    def _span(self, seconds: int) -> dict:
        w = list(self.windows)[-seconds:]
        if not w:
            return {"seconds": 0}
        out = {"seconds": len(w), "msgs_per_s": round(sum(x["msgs"] for x in w) / len(w), 1)}
        for k in ("consumer_pct", "timer_pct", "loop_busy_pct"):
            v = [x[k] for x in w if x[k] is not None]
            out[k] = {"avg": round(sum(v) / len(v), 1), "max": max(v)} if v else None
        return out

    def view(self, top: int = 40) -> dict:
        wall = max(1, _ns() - self.started_ns)
        rows = []
        for (kind, ch), (n, tot, mx) in self.by.items():
            rows.append({"source": kind, "stream": ch, "count": n, "avg_us": round(tot / n / 1000, 1) if n else None,
                         "max_ms": round(mx / 1e6, 2), "total_s": round(tot / 1e9, 2),
                         "share_of_wall_pct": round(tot * 100 / wall, 2)})
        rows.sort(key=lambda r: -r["total_s"])
        return {
            "since_ms": self.started_ms, "seconds": round(wall / 1e9, 1), "messages": self.msgs,
            "consumer_busy_pct_process": round(self.busy_ns * 100 / wall, 1),
            "timer_busy_pct_process": round(self.timer_ns * 100 / wall, 1),
            "loop_busy_pct_process": round(max(0.0, 100 - self.idle_ns * 100 / wall), 1) if self.loop_probe else None,
            "loop_probe": self.loop_probe,
            "last_10s": self._span(10), "last_60s": self._span(60), "last_600s": self._span(600),
            "by_stream": rows[:top],
            "feed_process": self.feed,
            "note": ("ana süreç ölçümü: tüketici = mesajların işlenmesi (motor, ajanlar); zamanlayıcı = 200 ms tick; "
                     "döngü meşguliyeti = olay döngüsünün beklemediği süre (WS okuma, REST, arayüz dahil, yaklaşık). "
                     "%100 = tek çekirdeğin tamamı."),
        }

    def compact(self) -> dict:
        """Small form for the 10-minute telemetry rows of the report store."""
        v = self.view(top=12)
        return {k: v[k] for k in ("seconds", "messages", "consumer_busy_pct_process", "timer_busy_pct_process",
                                  "loop_busy_pct_process", "loop_probe", "last_60s", "last_600s", "by_stream",
                                  "feed_process")}
