"""MQTP DATA-011: tek veri alımı -> bütün tüketicilere dağıtım (EventBus).

Veri bir kez alınır (runner -> Pipeline -> Engine); Pipeline'ın ürettiği her kayıt (veri paketi, haber bağlamı,
strateji / risk / yürütme kaydı) bu veri yoluna yayınlanır ve abonelere dağıtılır.  Karar zinciri (Engine ->
Orkestratör -> ajanlar) bilinçli olarak veri yolunun DIŞINDA, doğrudan çağrıyla kalır: en kısa gecikme yolu odur
(DATA-001 kabulü).  Veri yolu yan tüketiciler içindir: arayüz, bildirimler, kayıt, analiz, ileride ayrı süreçler.

Kurallar (kullanıcı şartı: veri eksiksiz, atlama/birleştirme yok):
  * Hiçbir kayıt düşürülmez.  "sync" abone yayın anında çağrılır; "thread" abone kendi sınırsız kuyruğundan kendi
    iş parçacığında okur - yavaş bir abone karar yolunu ya da başka aboneyi bekletmez.  Kuyruk derinliği ve gecikme
    ölçülür; yüksek su seviyesi aşılırsa uyarı sayacı artar (kayıt yine düşürülmez).
  * Bir abonenin hatası diğerlerini durdurmaz; hata sessizce yutulmaz: sayılır ve son hata saklanır.
  * Sıra korunur: her abone kayıtları yayın sırasıyla alır.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque

from .metrics import METRICS

_log = logging.getLogger("data_agent.eventbus")

HIGH_WATER = 50_000          # thread abone kuyruğu bu derinliği aşarsa uyarı (kayıt düşürülmez)


def _kind(rec) -> str:
    if isinstance(rec, dict):
        return str(rec.get("event_type") or rec.get("type") or rec.get("kind") or "record")
    return type(rec).__name__


class _Sub:
    def __init__(self, name, fn, kinds, mode):
        self.name, self.fn, self.mode = name, fn, mode
        self.kinds = frozenset(kinds) if kinds else None
        self.delivered = 0
        self.errors = 0
        self.last_error = None
        self.max_depth = 0
        self.high_water_hits = 0
        self.max_lag_ms = 0
        self.q: deque = deque()
        self.cv = threading.Condition()
        self.closed = False
        self.thread = None

    def wants(self, rec) -> bool:
        return self.kinds is None or _kind(rec) in self.kinds

    def call(self, rec) -> None:
        try:
            self.fn(rec)
            self.delivered += 1
        except Exception as e:                       # isolated: one subscriber never stops the others
            self.errors += 1
            self.last_error = f"{type(e).__name__}: {e}"[:300]
            METRICS.inc(f"bus.{self.name}.error")
            if self.errors <= 3 or self.errors % 1000 == 0:
                _log.warning("EVENTBUS_SUBSCRIBER_ERROR sub=%s n=%d %s", self.name, self.errors, self.last_error)

    def push(self, items) -> None:
        with self.cv:
            t = time.monotonic()
            for r in items:
                self.q.append((t, r))
            d = len(self.q)
            if d > self.max_depth:
                self.max_depth = d
            if d > HIGH_WATER:
                self.high_water_hits += 1
                if self.high_water_hits == 1 or self.high_water_hits % 1000 == 0:
                    _log.warning("EVENTBUS_HIGH_WATER sub=%s depth=%d (kayıt düşürülmedi)", self.name, d)
            self.cv.notify()

    def run(self) -> None:
        while True:
            with self.cv:
                while not self.q and not self.closed:
                    self.cv.wait(0.5)
                if not self.q and self.closed:
                    return
                batch = list(self.q)
                self.q.clear()
            now = time.monotonic()
            lag = int((now - batch[0][0]) * 1000)
            if lag > self.max_lag_ms:
                self.max_lag_ms = lag
            for _t, r in batch:
                self.call(r)


class EventBus:
    def __init__(self):
        self.subs: list[_Sub] = []
        self.published = 0
        self._lock = threading.Lock()

    def subscribe(self, name: str, fn, kinds=None, mode: str = "sync") -> _Sub:
        """kinds: yalnız bu event_type'lar (None = hepsi).  mode: "sync" (yayın anında) | "thread" (kendi kuyruğu)."""
        if mode not in ("sync", "thread"):
            raise ValueError(f"mode {mode!r}")
        with self._lock:
            if any(s.name == name for s in self.subs):
                raise ValueError(f"abone adı zaten var: {name}")
            s = _Sub(name, fn, kinds, mode)
            if mode == "thread":
                s.thread = threading.Thread(target=s.run, name=f"bus-{name}", daemon=True)
                s.thread.start()
            self.subs = self.subs + [s]                # copy-on-write: publish never takes the lock
        return s

    def unsubscribe(self, name: str) -> None:
        with self._lock:
            keep, gone = [s for s in self.subs if s.name != name], [s for s in self.subs if s.name == name]
            self.subs = keep
        for s in gone:
            self._close(s)

    def publish(self, records) -> None:
        if not records:
            return
        self.published += len(records)
        for s in self.subs:
            items = [r for r in records if s.wants(r)]
            if not items:
                continue
            if s.mode == "sync":
                for r in items:
                    s.call(r)
            else:
                s.push(items)

    def close(self, timeout: float = 2.0) -> None:
        for s in list(self.subs):
            self._close(s, timeout)

    @staticmethod
    def _close(s: _Sub, timeout: float = 2.0) -> None:
        if s.thread is None:
            return
        with s.cv:
            s.closed = True
            s.cv.notify()
        s.thread.join(timeout)

    def view(self) -> dict:
        return {"published": self.published,
                "subscribers": [{"name": s.name, "mode": s.mode, "kinds": sorted(s.kinds) if s.kinds else None,
                                 "delivered": s.delivered, "errors": s.errors, "last_error": s.last_error,
                                 "queue": len(s.q), "max_queue": s.max_depth, "high_water_hits": s.high_water_hits,
                                 "max_lag_ms": s.max_lag_ms} for s in self.subs]}
