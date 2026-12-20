"""Raw record recorder: rotating gzip JSON-lines files in ingest order.

Every line is one ``Rec.to_dict()`` (including the original payload text), so
the stream, REST responses and snapshots are enough to rebuild order books and
features offline.  Rotation is by age or size.
"""
from __future__ import annotations

import glob
import gzip
import json
import os
import threading
import time
from collections import deque

from .normalize import Rec


class RawRecorder:
    """``background=True`` (live): the line is serialised on the caller's thread at write time (so the record is
    exactly what was received, even if an object is changed later), compression and file I/O run on one writer
    thread in write order.  zlib releases the GIL while it compresses, so this work no longer runs inside the data
    consumer.  Nothing is dropped silently: when the writer falls ``max_pending`` lines behind, ``write`` waits
    (counted in ``backpressure_waits``); a write error is counted in ``dropped`` and raised (OSError) on the next
    ``write`` call so the pipeline shows STORAGE_FAILURE exactly as before."""

    def __init__(self, root: str, rotate_s: int = 3600, rotate_bytes: int = 134217728, start_seq: int = 1,
                 background: bool = False, max_pending: int = 200_000, tag: str | None = None):
        self.root = root
        self.tag = tag                           # DATA-011: veri işçisi dosyaları ayrı ad (çakışma yok)
        self.rotate_s, self.rotate_bytes = rotate_s, rotate_bytes
        self.seq = start_seq - 1
        self._f = None
        self._opened_at = 0.0
        self._bytes = 0
        self._session = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
        self._part = 0
        self.dropped = 0
        self.last_error: str | None = None
        self.background = bool(background)
        self.max_pending = max(1000, int(max_pending))
        self._q: deque = deque()
        self._cv = threading.Condition()
        self._thread = None
        self._closing = False
        self._flush_req = False
        self._err_pending: str | None = None     # writer error not yet raised to the caller
        self.lines = 0
        self.backpressure_waits = 0
        self.max_queue = 0
        self.write_ns = 0                        # time spent compressing + writing (writer thread)
        os.makedirs(root, exist_ok=True)

    def next_seq(self) -> int:
        self.seq += 1
        return self.seq

    def _open(self):
        self._close_file()
        self._part += 1
        day = time.strftime("%Y%m%d", time.gmtime())
        d = os.path.join(self.root, day)
        os.makedirs(d, exist_ok=True)
        name = f"{self._session}-{self.tag}-{self._part:04d}" if self.tag else f"{self._session}-{self._part:04d}"
        path = os.path.join(d, f"{name}.jsonl.gz")
        self._f = gzip.open(path, "at", encoding="utf-8")
        self._opened_at, self._bytes, self.path = time.time(), 0, path

    def _put_text(self, text: str) -> None:
        if self._f is None or time.time() - self._opened_at >= self.rotate_s or self._bytes >= self.rotate_bytes:
            self._open()
        self._f.write(text)
        self._bytes += len(text)

    def write(self, rec: Rec) -> None:
        line = json.dumps(rec.to_dict(), separators=(",", ":")) + "\n"
        if not self.background:
            try:
                self._put_text(line)
                self.lines += 1
                self.last_error = None
            except OSError as e:                  # surfaced, never silently ignored
                self.dropped += 1
                self.last_error = str(e)
                raise
            return
        with self._cv:
            if self._err_pending is not None:
                err, self._err_pending = self._err_pending, None
                raise OSError(f"ham kayıt yazılamadı: {err}")
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="raw-recorder", daemon=True)
                self._thread.start()
            if len(self._q) >= self.max_pending:
                self.backpressure_waits += 1
                while len(self._q) >= self.max_pending and self._thread.is_alive():
                    self._cv.wait(0.5)
            self._q.append(line)
            n = len(self._q)
            if n > self.max_queue:
                self.max_queue = n
            if n == 1:
                self._cv.notify_all()

    def _run(self) -> None:
        while True:
            with self._cv:
                while not self._q and not self._closing and not self._flush_req:
                    self._cv.wait(1.0)
                batch = list(self._q)
                self._q.clear()
                flush, self._flush_req = self._flush_req, False
                closing = self._closing
                self._cv.notify_all()             # writers waiting on a full queue
            if batch:
                t0 = time.perf_counter_ns()
                try:
                    self._put_text("".join(batch))
                    self.lines += len(batch)
                    self.last_error = None
                except Exception as e:            # noqa: BLE001 - counted and raised on the next write
                    with self._cv:
                        self.dropped += len(batch)
                        self.last_error = str(e)
                        self._err_pending = str(e)
                    self._close_file(quiet=True)
                self.write_ns += time.perf_counter_ns() - t0
            if flush and self._f is not None:
                try:
                    self._f.flush()
                except OSError as e:
                    self.last_error = str(e)
            if closing:
                with self._cv:
                    if self._q:
                        continue
                return

    def pending(self) -> int:
        return len(self._q)

    def view(self) -> dict:
        return {"background": self.background, "lines": self.lines, "pending": len(self._q),
                "max_pending_seen": self.max_queue, "backpressure_waits": self.backpressure_waits,
                "dropped": self.dropped, "last_error": self.last_error,
                "writer_cpu_s": round(self.write_ns / 1e9, 2)}

    def flush(self) -> None:
        if not self.background:
            if self._f is not None:
                self._f.flush()
            return
        with self._cv:
            if self._thread is not None:
                self._flush_req = True
                self._cv.notify_all()

    def _close_file(self, quiet: bool = False) -> None:
        if self._f is not None:
            try:
                self._f.close()
            except OSError:
                if not quiet:
                    raise
            finally:
                self._f = None

    def close(self) -> None:
        th = self._thread
        if th is not None:
            with self._cv:
                self._closing = True
                self._cv.notify_all()
            th.join()
            self._thread = None
            with self._cv:
                self._closing = False
        self._close_file()


def iter_raw(root_or_files):
    """Yield Rec objects from raw files in recorded (chronological, then seq) order."""
    if isinstance(root_or_files, (list, tuple)):
        files = list(root_or_files)
    elif os.path.isdir(root_or_files):
        files = sorted(glob.glob(os.path.join(root_or_files, "**", "*.jsonl.gz"), recursive=True))
    else:
        files = [root_or_files]
    tagged = any(_TAG_RE.search(os.path.basename(f)) for f in files)
    if not tagged:
        for fp in files:
            yield from _iter_file(fp)
        return
    # DATA-011: ana süreç ve veri işçileri ayrı dosyalara yazar -> dosyalar (alış zamanı, sıra) ile birleştirilir;
    # yalnız zaman aralığı çakışan dosyalar aynı anda açıktır
    import heapq
    firsts = []
    for fp in files:
        it = _iter_file(fp)
        r = next(it, None)
        if r is not None:
            firsts.append(((r.recv_ms, r.seq), fp, r, it))
    firsts.sort(key=lambda x: x[0])
    heap, i, n = [], 0, 0
    while heap or i < len(firsts):
        while i < len(firsts) and (not heap or firsts[i][0] <= heap[0][0]):
            k, _fp, r, it = firsts[i]
            heapq.heappush(heap, (k, n, r, it))
            n += 1
            i += 1
        _k, _n, r, it = heapq.heappop(heap)
        yield r
        nx = next(it, None)
        if nx is not None:
            heapq.heappush(heap, ((nx.recv_ms, nx.seq), n, nx, it))
            n += 1


_TAG_RE = __import__("re").compile(r"-w\d+-\d{4}\.jsonl\.gz$")


def _iter_file(fp):
    with gzip.open(fp, "rt", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                yield Rec.from_dict(json.loads(line))
