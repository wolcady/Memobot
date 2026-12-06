"""Time-weighted spread statistics inside a bar.

A bookTicker observation is held until the next one, but never longer than
``stale_ms``; time beyond that is *unobserved* and is not filled.  The
result always carries ``coverage`` (observed ms / bar ms) and ``complete``.
"""
from __future__ import annotations

from . import common as C


class SpreadStats:
    def __init__(self, stale_ms: int, interval_ms: int = C.INTERVAL_MS, min_coverage: float = 0.9):
        self.stale_ms = stale_ms
        self.interval_ms = interval_ms
        self.min_coverage = min_coverage
        self.bars: dict[int, dict] = {}
        self._last_t: int | None = None
        self._last_v: float | None = None
        self._hold_until: int = 0

    def _acc(self, bar_open: int) -> dict:
        return self.bars.setdefault(bar_open, {"w": 0, "ws": 0.0, "min": None, "max": None, "n": 0})

    def _segment(self, t0: int, t1: int, v: float) -> None:
        """Attribute value v over [t0, t1) to the bars it overlaps."""
        t = t0
        while t < t1:
            b = C.align_bar_open(t, self.interval_ms)
            end = min(t1, b + self.interval_ms)
            a = self._acc(b)
            a["w"] += end - t
            a["ws"] += v * (end - t)
            a["min"] = v if a["min"] is None else min(a["min"], v)
            a["max"] = v if a["max"] is None else max(a["max"], v)
            t = end

    # _last_t: time accounted up to; _hold_until: last observation + stale_ms
    def observe(self, t_ms: int, spread_bps: float) -> None:
        self.flush_to(t_ms)
        a = self._acc(C.align_bar_open(t_ms, self.interval_ms))
        a["n"] += 1
        self._last_t, self._last_v = t_ms, spread_bps
        self._hold_until = t_ms + self.stale_ms

    def flush_to(self, t_ms: int) -> None:
        """Account the held value up to t_ms, never beyond last observation + stale_ms."""
        if self._last_t is None or self._last_v is None:
            return
        end = min(t_ms, self._hold_until)
        if end > self._last_t:
            self._segment(self._last_t, end, self._last_v)
            self._last_t = end

    def invalidate_hold(self) -> None:
        """A feed outage: do not hold the last value across it."""
        self._last_t = None
        self._last_v = None

    def bar(self, bar_open: int) -> dict:
        a = self.bars.get(bar_open)
        if not a or a["w"] == 0:
            return {"value": None, "valid": False, "reason": C.NOT_OBSERVED, "coverage": 0.0,
                    "complete": False, "observed_ms": 0, "updates": 0}
        coverage = a["w"] / self.interval_ms
        complete = coverage >= self.min_coverage
        return {
            "time_weighted_mean_bps": a["ws"] / a["w"],
            "min_bps": a["min"], "max_bps": a["max"],
            "observed_ms": a["w"], "coverage": coverage, "complete": complete,
            "updates": a["n"],
            "valid": complete,
            "reason": None if complete else C.PARTIAL_INTERVAL,
        }

    def prune(self, keep_from_bar_open: int) -> None:
        for k in [k for k in self.bars if k < keep_from_bar_open]:
            del self.bars[k]
