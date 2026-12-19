"""MQTP DATA-011 2. dilim, adım 2: birden çok Engine'i tek Engine gibi gösteren cephe (ShardedEngine).

Runner ve Pipeline bugün `self.engine` ile konuşur (process / tick / drain_actions / syms / health / saat ...).
ShardedEngine aynı arayüzü sunar; arkada sembol gruplarına bölünmüş motorlar (veri işçileri) vardır:
  * sembollü kayıt -> yalnız o sembolün motoru;  sembolsüz kayıt -> hepsi (shard.targets)
  * sys.scan_set (tarayıcının sembol listesi) -> her motora YALNIZ kendi sembolleri (yenileri en hafif motora atanır)
  * çıktılar (paketler, eylemler) birleştirilir; global alanlar (saat, oran sınırı ...) bütün motorlara yayılan
    kayıtlardan gelir, bu yüzden motorlarda aynıdır.

Bu dosya "inproc" taşımadır: motorlar aynı süreçte, eşzamanlı.  Amacı arayüzün TAM olduğunu bütün test paketiyle
kanıtlamaktır (performance.data_workers > 0, data_worker_transport: inproc).  Gerçek süreçler (transport: process)
aynı cepheyi kullanır; motorlar ayrı çekirdeklerde çalışır, `syms` aynaya (mirror.EngineMirror) bağlanır.
"""
from __future__ import annotations

import copy

from .engine import Engine
from .shard import targets

# runner / pipeline'ın motora YAZDIĞI global alanlar: bütün motorlara yayılır
BROADCAST_ATTRS = ("weight_limit", "storage_failed", "processing_backlog_ms", "processing_lag_ms")


class _SymsView(dict):
    """Birleşik sembol sözlüğü.  Doğrudan ekleme/çıkarma (araçlar, testler) sahibi motora yansıtılır."""

    def __init__(self, owner):
        super().__init__()
        self._o = owner

    def __setitem__(self, sym, st):
        o = self._o
        if sym not in o.assignment:
            o._assign_new([sym])
        o.engines[o.assignment[sym]].syms[sym] = st
        super().__setitem__(sym, st)

    def pop(self, sym, *default):
        o = self._o
        w = o.assignment.get(sym)
        if w is not None:
            o.engines[w].syms.pop(sym, None)
        return super().pop(sym, *default)


class ShardedEngine:
    def __init__(self, cfg, mode: str, workers: int):
        if workers < 1:
            raise ValueError("workers >= 1")
        object.__setattr__(self, "engines", [Engine(cfg, mode) for _ in range(workers)])
        core = tuple(cfg.symbols)
        for e in self.engines[1:]:
            for s in core:
                e.syms.pop(s, None)                 # çekirdek semboller yalnız işçi 0'da (e.core aynı kalır)
        object.__setattr__(self, "assignment", {s: 0 for s in core})
        object.__setattr__(self, "_syms", {})
        self._rebuild()

    # ------------------------------------------------------------------ yardımcılar
    @property
    def n(self) -> int:
        return len(self.engines)

    def _rebuild(self) -> None:
        m = _SymsView(self)
        for e in self.engines:
            dict.update(m, e.syms)
        object.__setattr__(self, "_syms", m)

    def _owner(self, sym) -> Engine | None:
        w = self.assignment.get(sym)
        return None if w is None else self.engines[w]

    def _assign_new(self, syms) -> None:
        load = {w: 0 for w in range(1, self.n)} if self.n > 1 else {0: 0}
        for s, w in self.assignment.items():
            if w in load:
                load[w] += 1
        for s in sorted(syms):
            if s in self.assignment:
                continue
            w = min(load, key=lambda k: (load[k], k))
            self.assignment[s] = w
            load[w] += 1

    # ------------------------------------------------------------------ Engine arayüzü: yazma
    def process(self, rec) -> list[dict]:
        if rec.channel == "sys.scan_set":
            p = (rec.payload or {}).get("symbols") or {}
            self._assign_new([s for s in p if s not in self.engines[0].core])
            out = []
            for w, e in enumerate(self.engines):
                r = copy.copy(rec)
                r.payload = {**(rec.payload or {}), "symbols": {s: c for s, c in p.items()
                                                                if self.assignment.get(s) == w}}
                out += e.process(r)
            self._rebuild()
            return out
        out = []
        for w in targets(rec, self.assignment, self.n):
            out += self.engines[w].process(rec)
        return out

    def tick(self, now_ms: int) -> list[dict]:
        out = []
        for e in self.engines:
            out += e.tick(now_ms)
        return out

    def drain_actions(self) -> list[dict]:
        out = []
        for e in self.engines:
            out += e.drain_actions()
        return out

    def snapshot_failed(self, symbol: str) -> None:
        e = self._owner(symbol)
        if e is not None:
            e.snapshot_failed(symbol)

    def seed_closed_candles(self, symbol: str, candles) -> None:
        e = self._owner(symbol)
        if e is not None:
            e.seed_closed_candles(symbol, candles)

    def mark_known(self, symbol: str, event_type: str, bar_open: int) -> None:
        e = self._owner(symbol)
        if e is not None:
            e.mark_known(symbol, event_type, bar_open)

    # ------------------------------------------------------------------ Engine arayüzü: okuma
    @property
    def syms(self) -> dict:
        return self._syms

    def health(self, st, now: int) -> dict:
        e = self._owner(st.symbol) or self.engines[0]
        return e.health(st, now)

    def incidents_view(self, now, symbol=None, limit=50):
        if symbol is not None:
            e = self._owner(symbol) or self.engines[0]
            return e.incidents_view(now, symbol, limit)
        parts = [e.incidents_view(now, None, limit) for e in self.engines]
        if all(isinstance(p, list) for p in parts):
            return sorted((x for p in parts for x in p), key=lambda x: -(x.get("start_ms") or 0))[:limit]
        return parts[0]

    @property
    def conn_state(self) -> dict:
        m = {}
        for e in reversed(self.engines):            # işçi 0 (çekirdek bağlantılar) en son: onun değeri geçerli
            m.update(e.conn_state)
        return m

    @property
    def now_ms(self) -> int:
        return max(e.now_ms for e in self.engines)

    def __getattr__(self, name):
        # global alanlar (saat farkı, oran sınırı, cfg, mode ...) bütün motorlara yayılan kayıtlardan gelir: işçi 0
        return getattr(self.engines[0], name)

    def __setattr__(self, name, value):
        if name in BROADCAST_ATTRS:
            for e in self.engines:
                setattr(e, name, value)
            return
        object.__setattr__(self, name, value)


def make_engine(cfg, mode: str):
    """performance.data_workers: 0 = tek motor (bugünkü); N > 0 = N işçi (transport inproc | process)."""
    perf = getattr(cfg, "performance", None)
    n = int(getattr(perf, "data_workers", 0) or 0)
    if mode != "LIVE" or n <= 0:
        return Engine(cfg, mode)
    tr = str(getattr(perf, "data_worker_transport", "inproc"))
    if tr == "inproc":
        return ShardedEngine(cfg, mode, n)
    raise ValueError(f"performance.data_worker_transport {tr!r} henüz yok")
