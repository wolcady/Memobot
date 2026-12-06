"""In-process performance metrics (observability).  Cheap, lock-free enough for one event loop plus
a few worker threads; values are only ever shown, never used for trading decisions."""
from __future__ import annotations

import threading
import time
from collections import Counter, deque


class _Timing:
    __slots__ = ("n", "total", "max", "last", "recent", "seen", "every")

    def __init__(self):
        self.n, self.total, self.max, self.last = 0, 0.0, 0.0, None
        self.recent = deque(maxlen=200)
        self.seen, self.every = 0, 1          # sampled timings: every call counted (seen), every Nth one measured

    def add(self, ms: float):
        self.n += 1
        self.total += ms
        self.max = max(self.max, ms)
        self.last = ms
        self.recent.append(ms)

    def view(self):
        r = sorted(self.recent)
        p95 = r[min(len(r) - 1, int(len(r) * 0.95))] if r else None
        out = {"count": self.n, "avg_ms": round(self.total / self.n, 3) if self.n else None,
               "p95_recent_ms": round(p95, 3) if p95 is not None else None,
               "max_ms": round(self.max, 3), "last_ms": round(self.last, 3) if self.last is not None else None}
        if self.every > 1:
            # count = every call; avg / p95 / last from every Nth call (unbiased sample); max covers EVERY call
            out.update(count=self.seen, measured=self.n, sampled_every=self.every)
        return out


class Metrics:
    def __init__(self):
        self.started = time.time()
        self.counters: Counter = Counter()
        self.timings: dict[str, _Timing] = {}
        self.gauges: dict[str, object] = {}
        self._lock = threading.Lock()

    def inc(self, name: str, n: int = 1):
        with self._lock:
            self.counters[name] += n

    def timing(self, name: str, ms: float):
        with self._lock:
            t = self.timings.get(name)
            if t is None:
                t = self.timings[name] = _Timing()
            t.add(ms)

    def timing_sampled(self, name: str, ms: float, every: int = 16):
        """For per-message timings (several per stream message): every call is counted and the maximum is exact,
        but only every ``every``-th duration enters avg / p95 (no lock and no deque work on the other calls)."""
        t = self.timings.get(name)
        if t is None:
            with self._lock:
                t = self.timings.setdefault(name, _Timing())
        t.every = every
        t.seen += 1
        if ms > t.max:
            t.max = ms
        if t.seen % every == 0:
            with self._lock:
                t.add(ms)

    def gauge(self, name: str, value):
        self.gauges[name] = value

    def timer(self, name: str):
        return _Ctx(self, name)

    def view(self, prefix: str | None = None):
        with self._lock:
            c = {k: v for k, v in self.counters.items() if not prefix or k.startswith(prefix)}
            t = {k: v.view() for k, v in self.timings.items() if not prefix or k.startswith(prefix)}
        g = {k: v for k, v in self.gauges.items() if not prefix or k.startswith(prefix)}
        return {"since_s": round(time.time() - self.started, 1), "counters": dict(sorted(c.items())),
                "timings": dict(sorted(t.items())), "gauges": dict(sorted(g.items()))}


class _Ctx:
    __slots__ = ("m", "name", "t0")

    def __init__(self, m, name):
        self.m, self.name = m, name

    def __enter__(self):
        self.t0 = time.perf_counter()
        return self

    def __exit__(self, *a):
        self.m.timing(self.name, (time.perf_counter() - self.t0) * 1000)
        return False


METRICS = Metrics()


_GC = {"t": 0.0}


from collections import deque as _deque
GC_PAUSES = _deque(maxlen=500)          # full collections >= 100 ms: {"at_ms", "ms", "collected"} (wall clock)


def install_gc_metrics() -> None:
    """Record how long each full (generation 2) garbage collection stops the process.  A full
    collection walks every live object, so with a big history in memory it is the longest
    single pause; it shows up as `gc.gen2_pause` on the Sistem page."""
    import gc
    if getattr(install_gc_metrics, "done", False):
        return

    def cb(phase, info):
        if phase == "start":
            _GC["t"] = time.perf_counter()
        elif info.get("generation") == 2:
            ms = (time.perf_counter() - _GC["t"]) * 1000
            METRICS.timing("gc.gen2_pause", ms)
            if ms >= 100:
                GC_PAUSES.append({"at_ms": int(time.time() * 1000), "ms": round(ms, 1),
                                  "collected": info.get("collected")})
    gc.callbacks.append(cb)
    install_gc_metrics.done = True
