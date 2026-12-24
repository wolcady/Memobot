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
    def __init__(self, cfg, mode: str, workers: int, engines=None):
        if workers < 1:
            raise ValueError("workers >= 1")
        core = tuple(cfg.symbols)
        if engines is None:
            engines = [Engine(cfg, mode) for _ in range(workers)]
            for e in engines[1:]:
                for s in core:
                    e.syms.pop(s, None)             # çekirdek semboller yalnız işçi 0'da (e.core aynı kalır)
        object.__setattr__(self, "engines", list(engines))
        object.__setattr__(self, "_core", core)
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

    def conn_worker(self, conn: str | None) -> int | None:
        """Bağlantının sahibi işçi: çekirdek bağlantılar 0; 'scanK-...' -> 1 + (K-1) mod (n-1) (aynı grup = aynı işçi,
        böylece bir bağlantının bütün sembolleri tek motorda)."""
        if not conn or self.n == 1:
            return 0
        if not str(conn).startswith("scan"):
            return 0
        import re
        m = re.match(r"scan(\d+)", str(conn))
        if m is None:
            return None
        return 1 + (int(m.group(1)) - 1) % (self.n - 1)

    def _assign_new(self, syms, conns=None) -> None:
        load = {w: 0 for w in range(1, self.n)} if self.n > 1 else {0: 0}
        for s, w in self.assignment.items():
            if w in load:
                load[w] += 1
        for s in sorted(syms):
            if s in self.assignment:
                continue
            w = self.conn_worker(((conns or {}).get(s) or {}).get("market"))
            if w is None or (w == 0 and self.n > 1 and (conns or {}).get(s)):
                w = min(load, key=lambda k: (load[k], k))
            self.assignment[s] = w
            if w in load:
                load[w] += 1

    # ------------------------------------------------------------------ Engine arayüzü: yazma
    # genel (sembolsüz) kayıtların sonuncusu: yeniden başlayan işçiye yeniden gönderilir
    REPLAY_CHANNELS = ("rest.exchangeInfo", "rest.time", "sys.scan_set")

    def check_workers(self) -> list[int]:
        """Ölen işçi süreçlerini yeniden başlat (ticker'dan çağrılır).  Dönen liste: yeniden başlayan işçiler."""
        done = []
        for w, e in enumerate(self.engines):
            dead = getattr(e, "dead", None)
            if dead is None or not dead():
                continue
            e.restart()
            cache = self.__dict__.get("_last_global") or {}
            recs = [cache[c] for c in self.REPLAY_CHANNELS if c in cache]
            for r in recs:
                if r.channel == "sys.scan_set":
                    p = (r.payload or {}).get("symbols") or {}
                    r = copy.copy(r)
                    r.payload = {**(r.payload or {}), "symbols": {s: c for s, c in p.items()
                                                                  if self.assignment.get(s) == w}}
                e.process(r)
            cb = self.__dict__.get("on_worker_restart")
            if cb is not None:
                cb(w, [s for s, k in self.assignment.items() if k == w])
            done.append(w)
        return done

    def process(self, rec) -> list[dict]:
        if rec.symbol is None and rec.channel in self.REPLAY_CHANNELS:
            self.__dict__.setdefault("_last_global", {})[rec.channel] = rec
        if rec.channel == "sys.scan_set":
            p = (rec.payload or {}).get("symbols") or {}
            self._assign_new([s for s in p if s not in self._core], p)
            out = []
            for w, e in enumerate(self.engines):
                r = copy.copy(rec)
                r.payload = {**(rec.payload or {}), "symbols": {s: c for s, c in p.items()
                                                                if self.assignment.get(s) == w}}
                out += e.process(r)
            self._rebuild()
            return out
        self._clear_step()
        out = []
        for w in targets(rec, self.assignment, self.n):
            out += self.engines[w].process(rec)
        return out + self._route_foreign()

    def tick(self, now_ms: int) -> list[dict]:
        self.check_workers()
        self._clear_step()
        out = []
        if all(hasattr(e, "tick_send") for e in self.engines):        # süreçler: hepsine gönder, sonra topla
            rids = [e.tick_send(now_ms) for e in self.engines]
            for e, rid in zip(self.engines, rids):
                out += e.tick_wait(rid)
        else:
            for e in self.engines:
                out += e.tick(now_ms)
        return out + self._route_foreign()

    def _route_foreign(self) -> list[dict]:
        """İşçinin kendi WebSocket'inden gelip başka işçilerin de görmesi gereken kayıtlar (bağlantı durumu, sahibi
        başka işçide olan sembol): tek motordaki gibi her ilgili motora uygulanır (kaynak işçi hariç)."""
        out = []
        for _ in range(3):                                            # yayılan kayıt yeni yayılım doğurmaz; sınır
            moved = False
            for w, e in enumerate(self.engines):
                tf = getattr(e, "take_foreign", None)
                for r in (tf() if tf is not None else []):
                    for k in targets(r, self.assignment, self.n):
                        if k != w:
                            out += self.engines[k].process(r)
                            moved = True
            if not moved:
                break
        if any(getattr(e, "touched", None) for e in self.engines):
            self._rebuild_if_new()
        return out

    def _rebuild_if_new(self) -> None:
        if sum(len(e.syms) for e in self.engines) != len(self._syms):
            self._rebuild()

    def _clear_step(self) -> None:
        for e in self.engines:
            cs = getattr(e, "clear_step", None)
            if cs is not None:
                cs()

    @property
    def touched(self) -> set:
        t = set()
        for e in self.engines:
            t |= set(getattr(e, "touched", ()) or ())
        return t

    def release_gap(self, symbol: str, start: int, end: int) -> None:
        e = self._owner(symbol)
        if e is not None:
            e.release_gap(symbol, start, end)

    def boost(self, symbol: str) -> None:
        """24.12.2026: give a scanned symbol (an open/pending position) the ~250ms core mirror cadence instead
        of the default ~1s - see Engine.boost(). A no-op under inproc transport (there, self.syms already IS the
        real, unmirrored SymState - nothing to speed up), and under process transport it's a no-op too until the
        matching Engine.boost() ships in the same deploy, so it's safe to call opportunistically either way."""
        e = self._owner(symbol)
        if e is not None and hasattr(e, "boost"):
            e.boost(symbol)

    def unboost(self, symbol: str) -> None:
        e = self._owner(symbol)
        if e is not None and hasattr(e, "unboost"):
            e.unboost(symbol)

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
        if name == "on_worker_restart":
            object.__setattr__(self, name, value)
            return
        if name in BROADCAST_ATTRS:
            for e in self.engines:
                sa = getattr(e, "set_attr", None)
                if sa is not None:
                    sa(name, value)
                else:
                    setattr(e, name, value)
            return
        object.__setattr__(self, name, value)


    # ------------------------------------------------------------------ süreç taşıması
    def worker_for_conn(self, name):
        """runner.ws_loop: bu bağlantıyı okuyan işçi vekili (yalnız süreç taşımasında)."""
        w = self.conn_worker(name)
        e = self.engines[w] if w is not None else None
        return e if e is not None and hasattr(e, "ws") else None

    def workers_view(self) -> list:
        return [e.view() for e in self.engines if hasattr(e, "view")]

    def shutdown(self) -> None:
        for e in self.engines:
            sd = getattr(e, "shutdown", None)
            if sd is not None:
                sd()


def make_engine(cfg, mode: str, seq_base: int = 0, source_env: str = "", raw_root: str | None = None):
    """performance.data_workers: 0 = tek motor (bugünkü); N > 0 = N işçi (transport inproc | process)."""
    perf = getattr(cfg, "performance", None)
    n = int(getattr(perf, "data_workers", 0) or 0)
    if mode != "LIVE" or n <= 0:
        return Engine(cfg, mode)
    tr = str(getattr(perf, "data_worker_transport", "inproc"))
    if tr == "inproc":
        return ShardedEngine(cfg, mode, n)
    if tr == "process":
        from .workerproc import WorkerProxy
        return ShardedEngine(cfg, mode, n, engines=[WorkerProxy(k, cfg, mode, seq_base, source_env, raw_root)
                                                    for k in range(n)])
    raise ValueError(f"performance.data_worker_transport {tr!r}: inproc | process")
