"""MQTP DATA-011 2. dilim, adım 2c: veri işçisi SÜREÇLERİ (performance.data_worker_transport: process).

Her işçi ayrı bir süreçte (ayrı çekirdek) kendi sembollerinin Engine'ini çalıştırır ve kendi WebSocket
bağlantılarını OKUR + UYGULAR.  Ana süreç ham akışı görmez; ana süreçteki `WorkerProxy`, Engine'in runner/pipeline
tarafından kullanılan arayüzünü sunar ve `ShardedEngine` cephesine bir motor gibi takılır:

  ana -> işçi : ("recs", id, [Rec])     ana süreçten gelen kayıtlar (REST cevapları, sistem kayıtları, başka işçinin
                                         yaydığı kayıtlar) - eşzamanlı, cevap beklenir
                ("tick", id, now_ms)    motor saatini ilerlet (ana süreç ticker'ı, 200 ms) - eşzamanlı
                ("call", ad, argümanlar) snapshot_failed / seed_closed_candles / mark_known / release_gap
                ("set", alan, değer)    weight_limit / storage_failed / processing_*  (yayılan alanlar)
                ("ws", "start"|"update"|"stop", ...)  bu işçinin bağlantıları
                ("shutdown",)
  işçi -> ana : ("reply", id, çıktı)    eşzamanlı isteğin cevabı
                ("async", çıktı)        kendi WebSocket kayıtlarından doğan çıktı (paket, eylem, yayılacak kayıt)
                ("snap", özetler, motor özeti, kalp atışı)   her ~250 ms (mirror.py)

Çıktı = {"out": paketler, "actions": REST istekleri, "foreign": başka işçilerin de görmesi gereken kayıtlar
(sistem kayıtları: bağlantı durumu; sahibi başka işçide olan sembolün kaydı: tüm piyasa likidasyonu), "candles":
kalıcılaştırılacak mumlar, "snaps": değişen sembollerin özeti}.

Veri kuralları aynı: hiçbir kayıt atlanmaz; sembol içinde sıra korunur; işçi kendi kayıtlarını kendi ham kayıt
dosyasına yazar (rawstore tag="w<k>").  İşçi ölürse ana süreç sembollerini kopuk sayar ve yeniden başlatır (adım 3).
"""
from __future__ import annotations

import asyncio
import itertools
import multiprocessing as mp
import os
import pickle
import threading
import time
from collections import deque
from types import SimpleNamespace

SNAP_S = 0.25
FLUSH_S = 0.005
REPLY_TIMEOUT_S = 10.0
SEQ_SPAN = 10 ** 11              # işçi k'nın sıra numaraları: base + (k+1) * SEQ_SPAN + n (benzersiz, artan)


def now_ms() -> int:
    return int(time.time() * 1000)


# ============================================================================================== İŞÇİ SÜRECİ
class _Sink:
    """run_ws_session hedefi: kayıt alındığı anda bu süreçteki motora uygulanır."""

    def __init__(self, w, name):
        self.w, self.name = w, name

    async def sys(self, channel, payload):
        self.w.on_sys(channel, payload)

    def sys_now(self, channel, payload):
        self.w.on_sys(channel, payload)

    async def msg(self, text, t):
        from .normalize import ws_to_rec
        w = self.w
        k = w.count[self.name] = w.count.get(self.name, 0) + 1
        w.last[self.name] = t
        rec = ws_to_rec(text, t, w.next_seq(), self.name)
        if rec is not None:
            w.on_rec(rec)
        return k

    def inc(self, metric, n=1):
        self.w.metrics[metric] = self.w.metrics.get(metric, 0) + n

    def gauge(self, metric, value):
        self.w.gauges[metric] = value

    def source_env(self):
        return self.w.source_env

    def last_msg_ms(self):
        return self.w.last.get(self.name)


class DataWorker:
    def __init__(self, k: int, cfg, mode: str, conn, seq_base: int, source_env: str, raw_root: str | None):
        from .engine import Engine
        self.k, self.cfg, self.conn, self.source_env = k, cfg, conn, source_env
        self.eng = Engine(cfg, mode)
        if k > 0:
            for s in tuple(cfg.symbols):
                self.eng.syms.pop(s, None)
        self._seq = itertools.count(seq_base + (k + 1) * SEQ_SPAN + 1)
        self.recorder = None
        if raw_root:
            from .rawstore import RawRecorder
            self.recorder = RawRecorder(raw_root, cfg.storage.raw_rotate_s, cfg.storage.raw_rotate_bytes,
                                        background=True, tag=f"w{k}")
        self.pend = {"out": [], "actions": [], "foreign": [], "candles": [], "syms": set()}
        self.count, self.last, self.metrics, self.gauges = {}, {}, {}, {}
        self.tasks, self.live = {}, {}
        self.stop = None
        self.lock = threading.Lock()                  # gönderim boru hattı tek yazar
        self.busy_ns = 0

    def next_seq(self) -> int:
        return next(self._seq)

    # ---------------------------------------------------------------- uygulama
    def _apply(self, rec, from_main=False) -> None:
        t0 = time.perf_counter_ns()
        if self.recorder is not None and not from_main:
            try:
                self.recorder.write(rec)
            except OSError:
                self.metrics["raw.write_errors"] = self.metrics.get("raw.write_errors", 0) + 1
        self.pend["out"] += self.eng.process(rec)
        if rec.symbol:
            self.pend["syms"].add(rec.symbol)
        self._collect()
        self.busy_ns += time.perf_counter_ns() - t0

    def on_rec(self, rec) -> None:
        self._apply(rec)
        if rec.symbol and rec.symbol not in self.eng.syms:
            self.pend["foreign"].append(rec)          # ör. tüm piyasa likidasyonu: sahibi başka işçide

    def on_sys(self, channel, payload) -> None:
        import json
        from .normalize import Rec
        t = now_ms()
        rec = Rec(self.next_seq(), "local", channel, None, t, payload=payload, payload_text=json.dumps(payload))
        self._apply(rec)
        self.pend["foreign"].append(rec)              # bağlantı durumu: tek motordaki gibi her motor görür

    def _collect(self) -> None:
        e = self.eng
        self.pend["actions"] += e.drain_actions()
        for p in self.pend["out"]:
            sym, bo = p.get("symbol"), p.get("bar_open_time_ms")
            if sym in e.syms and bo is not None:
                st = e.syms[sym]
                c = st.candles.get(bo) or st.evicted.get(bo)
                if c is not None:
                    self.pend["candles"].append((sym, bo, c, False))
        for sym in list(e.touched):
            st = e.syms.get(sym)
            if st is not None:
                for bo in st.ingested:
                    c = st.candles.get(bo) or st.evicted.get(bo)
                    if c is not None:
                        self.pend["candles"].append((sym, bo, c, True))

    SLOW_EVERY = 4                                    # taranan semboller: 4 özette bir (1 sn); çekirdek her özet

    def _periodic(self, tm) -> list:
        """Dönemsel özet.  Çekirdek semboller her 250 ms, taranan semboller 1 sn; defter yalnız değiştiyse."""
        from .mirror import snapshot
        self.tick_n = getattr(self, "tick_n", 0) + 1
        slow_turn = self.tick_n % self.SLOW_EVERY == 0
        sent_u = self.__dict__.setdefault("sent_u", {})
        out = []
        for st in self.eng.syms.values():
            # 24.12.2026: a boosted (scanned symbol with an open/pending position) gets the same every-tick
            # cadence as core - see Engine.boost()/.boosted.
            if st.symbol not in self.eng.core and st.symbol not in self.eng.boosted and not slow_turn:
                continue
            d = snapshot(self.eng, st, tm)
            key = (st.book.state, st.book.last_u)
            if sent_u.get(st.symbol) == key:
                d["book"] = None
            else:
                sent_u[st.symbol] = key
            out.append(d)
        return out

    def _take(self) -> dict:
        from .mirror import snapshot
        p, self.pend = self.pend, {"out": [], "actions": [], "foreign": [], "candles": [], "syms": set()}
        t = now_ms()
        p["snaps"] = [snapshot(self.eng, self.eng.syms[s], t) for s in p.pop("syms") if s in self.eng.syms]
        return p

    def _incidents_changed(self, tm):
        """Veri olayları: değiştiyse (ya da açık olay varsa) son 300 olay, yoksa None. Ana süreç rapor deposuna yazar."""
        inc = self.eng.incidents
        last = inc[-1] if inc else {}
        sig = (len(inc), id(last), last.get("status"), last.get("end_ms"))
        if sig == getattr(self, "inc_sig", None) and not any(x.get("status") == "OPEN" for x in inc[-20:]):
            return None
        self.inc_sig = sig
        return self.eng.incidents_view(tm, None, getattr(self.eng, "INCIDENTS_MAX", 300))

    def _send(self, obj) -> None:
        blob = pickle.dumps(obj, protocol=pickle.HIGHEST_PROTOCOL)
        with self.lock:
            try:
                self.conn.send_bytes(blob)
            except (OSError, EOFError, ValueError):
                os._exit(0)                           # ana süreç yok

    # ---------------------------------------------------------------- komutlar
    def command(self, cmd) -> None:
        op = cmd[0]
        if op == "recs":
            _, rid, recs = cmd
            for r in recs:
                had = r.symbol is not None and r.symbol in self.eng.syms
                self._apply(r, from_main=True)
                if r.channel == "sys.scan_set":
                    self.pend["syms"] |= set(self.eng.syms)
                elif r.symbol and not had and r.symbol in self.eng.syms:
                    self.pend["syms"].add(r.symbol)
            self._send(("reply", rid, self._take()))
        elif op == "tick":
            _, rid, t = cmd
            t0 = time.perf_counter_ns()
            self.pend["out"] += self.eng.tick(t)
            self._collect()
            self.busy_ns += time.perf_counter_ns() - t0
            self._send(("reply", rid, self._take()))
        elif op == "call":
            _, name, args = cmd
            getattr(self.eng, name)(*args)
            if args and isinstance(args[0], str):
                self.pend["syms"].add(args[0])
        elif op == "set":
            setattr(self.eng, cmd[1], cmd[2])
        elif op == "ws":
            self._ws(cmd[1:])
        elif op == "shutdown":
            self.stop.set()

    def _ws(self, c) -> None:
        from .runner import apply_stream_update, run_ws_session
        if c[0] == "start":
            _, name, base, streams = c
            old = self.tasks.pop(name, None)
            if old is not None:
                old.cancel()
            lst, ctl = list(streams), asyncio.Queue()
            self.live[name] = (lst, ctl)
            self.tasks[name] = asyncio.get_running_loop().create_task(
                run_ws_session(name, base, lst, self.cfg.ws, _Sink(self, name), self.stop, ctl))
        elif c[0] == "update":
            _, name, add, remove = c
            cur = self.live.get(name)
            if cur is not None:
                ad, rm = apply_stream_update(cur[0], add, remove)
                if rm:
                    cur[1].put_nowait(("UNSUBSCRIBE", rm))
                if ad:
                    cur[1].put_nowait(("SUBSCRIBE", ad))
        elif c[0] == "stop":
            self.live.pop(c[1], None)
            t = self.tasks.pop(c[1], None)
            if t is not None:
                t.cancel()

    def _reader(self, loop) -> None:
        while True:
            try:
                cmd = pickle.loads(self.conn.recv_bytes())
            except (EOFError, OSError):
                cmd = ("shutdown",)
            try:
                loop.call_soon_threadsafe(self.command, cmd)
            except RuntimeError:
                return
            if cmd[0] == "shutdown":
                return

    async def main(self) -> None:
        from .mirror import engine_snapshot, snapshot
        loop = asyncio.get_running_loop()
        self.stop = asyncio.Event()
        threading.Thread(target=self._reader, args=(loop,), name=f"worker{self.k}-cmd", daemon=True).start()
        next_snap = 0.0
        while not self.stop.is_set():
            if self.pend["out"] or self.pend["actions"] or self.pend["foreign"] or self.pend["candles"]:
                self._send(("async", self._take()))
            t = time.monotonic()
            if t >= next_snap:
                next_snap = t + SNAP_S
                tm = now_ms()
                es = engine_snapshot(self.eng, tm)
                for k in ("rate_limited_until", "last_rate_limit", "source_error", "global_malformed_ms", "now_ms"):
                    es[k] = getattr(self.eng, k, None)
                rows = self._incidents_changed(tm)
                if rows is not None:
                    es["incidents"] = rows
                dropped = self.eng.pop_dropped()
                if dropped:
                    es["dropped"] = dropped
                hb = {"at_ms": tm, "pid": os.getpid(), "cpu_s": round(time.process_time(), 3), "rss_mb": _rss_mb(),
                      "busy_s": round(self.busy_ns / 1e9, 3), "conns": len(self.tasks), "msgs": dict(self.count),
                      "metrics": dict(self.metrics), "gauges": dict(self.gauges), "symbols": len(self.eng.syms)}
                self._send(("snap", self._periodic(tm), es, hb))
            await asyncio.sleep(FLUSH_S)
        for t in list(self.tasks.values()):
            t.cancel()
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)
        if self.pend["out"] or self.pend["foreign"]:
            self._send(("async", self._take()))
        if self.recorder is not None:
            self.recorder.close()


def _rss_mb():
    try:
        import psutil
        return round(psutil.Process().memory_info().rss / 2**20)
    except Exception:                                 # noqa: BLE001 - psutil yok / okunamadı: ölçülmedi
        return None


def worker_main(k, cfg, mode, conn, seq_base, source_env, raw_root):
    """İşçi süreci giriş noktası (spawn için içe aktarılabilir)."""
    try:
        asyncio.run(DataWorker(k, cfg, mode, conn, seq_base, source_env, raw_root).main())
    except KeyboardInterrupt:
        pass


# ============================================================================================== ANA SÜREÇ
class _CandleView:
    """Ana süreçte bir sembolün mum anahtarları (+ son kalıcılaştırılacak mumlar).  runner: `bo in st.candles`,
    `for k in st.candles`; pipeline: `st.candles.get(bo)`."""
    __slots__ = ("keys_", "recent")

    def __init__(self):
        self.keys_, self.recent = set(), {}

    def add(self, bo, c):
        self.keys_.add(bo)
        self.recent[bo] = c
        if len(self.recent) > 64:
            for k in sorted(self.recent)[:-32]:
                del self.recent[k]

    def __contains__(self, bo):
        return bo in self.keys_

    def __iter__(self):
        return iter(sorted(self.keys_))

    def __len__(self):
        return len(self.keys_)

    def get(self, bo, default=None):
        return self.recent.get(bo, default)

    def __getitem__(self, bo):
        return self.recent[bo]

    def __bool__(self):
        return bool(self.keys_)

    def keys(self):
        return sorted(self.keys_)

    def items(self):
        """Yalnız bellekteki son mumlar (en fazla ~32) - işçi düzeninde tüm geçmiş ana süreçte tutulmaz."""
        return sorted(self.recent.items())


class WorkerProxy:
    """Bir veri işçisi süreci, ana süreçte Engine gibi (ShardedEngine.engines içinde)."""

    def __init__(self, k: int, cfg, mode: str, seq_base: int, source_env: str, raw_root: str | None):
        from .mirror import EngineMirror, SymMirror
        self.k, self.cfg, self.mode = k, cfg, mode
        self.core = tuple(cfg.symbols)
        self.mirror = EngineMirror()
        if k == 0:
            for s in self.core:
                self.mirror.syms[s] = self._decorate(SymMirror(s))
        self.touched: set = set()
        self.inbox: deque = deque()
        self.replies: dict = {}
        self.cv = threading.Condition()
        self.rid = itertools.count(1)
        self.hb: dict | None = None
        self.eng_snap: dict = {}
        self.foreign: list = []
        self.errors = 0
        self.restarts = 0
        self.last_restart_ms = None
        self._args = (mode, seq_base, source_env, raw_root)
        self.wlock = threading.Lock()
        self._spawn()

    def _spawn(self) -> None:
        mode, seq_base, source_env, raw_root = self._args
        # yeniden başlatmada sıra numarası çakışmasın: her başlatma kendi aralığında
        seq = seq_base + self.restarts * SEQ_SPAN * 64
        ctx = mp.get_context("spawn")
        a, b = ctx.Pipe(duplex=True)
        self.proc = ctx.Process(target=worker_main, args=(self.k, self.cfg, mode, b, seq, source_env, raw_root),
                                name=f"memobot-data{self.k}", daemon=True)
        self.proc.start()
        b.close()
        self.conn = a
        self.alive = True
        self.inbox, self.replies = deque(), {}
        threading.Thread(target=self._reader, args=(a,), name=f"data{self.k}-reader", daemon=True).start()

    def dead(self) -> bool:
        return not self.alive or not self.proc.is_alive()

    def restart(self) -> None:
        """Ölen işçiyi yeniden başlat.  Sembolleri yeni özet gelene kadar KOPUK görünür (hazır sayılmaz);
        motor durumu (defter, mum) yeniden kurulur: cephe genel kayıtları yeniden gönderir, runner geçmişi tohumlar
        ve bağlantıları yeniden açar (ShardedEngine.check_workers)."""
        try:
            self.conn.close()
        except OSError:
            pass
        if self.proc.is_alive():
            self.proc.terminate()
            self.proc.join(2)
        self.restarts += 1
        self.last_restart_ms = now_ms()
        for sm in self.mirror.syms.values():
            sm.health_cached = {"state": "DOWN", "reasons": ["DATA_WORKER_RESTART"], "worker": self.k}
            sm.book = type(sm.book)({"state": "SYNCING"})
        self._spawn()

    @staticmethod
    def _decorate(sm):
        sm.candles, sm.evicted, sm.ingested = _CandleView(), {}, []
        return sm

    # ---------------------------------------------------------------- boru hattı
    def _send(self, obj) -> None:
        blob = pickle.dumps(obj, protocol=pickle.HIGHEST_PROTOCOL)
        with self.wlock:
            try:
                self.conn.send_bytes(blob)
            except (OSError, EOFError, ValueError):
                self.alive = False                    # ShardedEngine.check_workers yeniden başlatır

    def _reader(self, conn) -> None:
        while True:
            try:
                msg = pickle.loads(conn.recv_bytes())
            except (EOFError, OSError):
                break
            if conn is not self.conn:                 # eski (ölmüş) sürecin artığı
                break
            if msg[0] == "reply":
                with self.cv:
                    self.replies[msg[1]] = msg[2]
                    self.cv.notify_all()
            else:
                self.inbox.append(msg)
        if conn is self.conn:
            self.alive = False
        with self.cv:
            self.cv.notify_all()

    def _request(self, op, arg) -> dict:
        rid = next(self.rid)
        self._send((op, rid, arg))
        return rid

    def _wait(self, rid) -> dict:
        end = time.monotonic() + REPLY_TIMEOUT_S
        with self.cv:
            while rid not in self.replies and self.alive:
                left = end - time.monotonic()
                if left <= 0:
                    break
                self.cv.wait(left)
            r = self.replies.pop(rid, None)
        if r is None:
            self.errors += 1
            return {"out": [], "actions": [], "foreign": [], "candles": [], "snaps": []}
        return r

    # ---------------------------------------------------------------- gelenleri uygula (ana iş parçacığı)
    def _absorb(self, part: dict) -> list:
        from .mirror import SymMirror
        for d in part.get("snaps") or []:
            if d["symbol"] not in self.mirror.syms:
                self.mirror.syms[d["symbol"]] = self._decorate(SymMirror(d["symbol"]))
        self.mirror.apply(part.get("snaps") or [])
        for sym, bo, c, ingested in part.get("candles") or []:
            sm = self.mirror.syms.get(sym)
            if sm is None:
                sm = self.mirror.syms[sym] = self._decorate(SymMirror(sym))
            sm.candles.add(bo, c)
            if ingested:
                sm.ingested.append(bo)
                self.touched.add(sym)
        self.actions_buf.extend(part.get("actions") or [])
        self.foreign.extend(part.get("foreign") or [])
        return part.get("out") or []

    actions_buf: list = None

    def drain_inbox(self) -> list:
        from .mirror import SymMirror
        if self.actions_buf is None:
            self.actions_buf = []
        out = []
        while self.inbox:
            m = self.inbox.popleft()
            if m[0] == "async":
                out += self._absorb(m[1])
            elif m[0] == "snap":
                for d in m[1]:
                    if d["symbol"] not in self.mirror.syms:
                        self.mirror.syms[d["symbol"]] = self._decorate(SymMirror(d["symbol"]))
                self.mirror.apply(m[1], m[2])
                self.eng_snap, self.hb = m[2], m[3]
                if "incidents" in m[2]:
                    self.incidents_cache = m[2]["incidents"]
                if "dropped" in m[2]:
                    self.mirror.drop(m[2]["dropped"])
        return out

    def clear_step(self) -> None:
        for s in self.touched:
            sm = self.mirror.syms.get(s)
            if sm is not None:
                sm.ingested = []
        self.touched = set()

    # ---------------------------------------------------------------- Engine arayüzü
    def process(self, rec) -> list:
        return self.process_many([rec])

    def process_many(self, recs) -> list:
        out = self.drain_inbox()
        return out + self._absorb(self._wait(self._request("recs", list(recs))))

    def tick_send(self, now_ms_: int) -> int:
        return self._request("tick", now_ms_)

    def tick_wait(self, rid) -> list:
        out = self.drain_inbox()
        return out + self._absorb(self._wait(rid))

    def tick(self, now_ms_: int) -> list:
        return self.tick_wait(self.tick_send(now_ms_))

    def drain_actions(self) -> list:
        self.drain_inbox()
        a, self.actions_buf = (self.actions_buf or []), []
        return a

    def take_foreign(self) -> list:
        f, self.foreign = self.foreign, []
        return f

    def _call(self, name, *args) -> None:
        self._send(("call", name, args))

    def snapshot_failed(self, symbol):
        self._call("snapshot_failed", symbol)

    def seed_closed_candles(self, symbol, candles):
        self._call("seed_closed_candles", symbol, list(candles))
        sm = self.mirror.syms.get(symbol)
        if sm is not None:
            for c in candles:
                sm.candles.keys_.add(c.open_time_ms)

    def mark_known(self, symbol, event_type, bar_open):
        self._call("mark_known", symbol, event_type, bar_open)

    def release_gap(self, symbol, start, end):
        self._call("release_gap", symbol, start, end)

    def boost(self, symbol):
        self._call("boost", symbol)

    def unboost(self, symbol):
        self._call("unboost", symbol)

    def ws(self, *cmd) -> None:
        self._send(("ws",) + tuple(cmd))

    def set_attr(self, name, value) -> None:
        self.__dict__.setdefault("local_attrs", {})[name] = value
        self._send(("set", name, value))

    @property
    def syms(self) -> dict:
        return self.mirror.syms

    @property
    def conn_state(self) -> dict:
        return self.mirror.conn_state

    @property
    def now_ms(self) -> int:
        return int((self.eng_snap or {}).get("now_ms") or 0)

    def health(self, st, now):
        return self.mirror.health(st, now)

    def incidents_view(self, now, symbol=None, limit=50):
        """İşçinin son gönderdiği veri olayları (en yeni önce; ~5 sn tazelikte)."""
        rows = self.__dict__.get("incidents_cache") or []
        if symbol is not None:
            rows = [x for x in rows if x.get("symbol") == symbol]
        return rows[:limit]

    LOCAL_DEFAULTS = {"storage_failed": False, "weight_limit": None, "processing_backlog_ms": 0,
                      "processing_lag_ms": 0}

    def __getattr__(self, name):
        la = self.__dict__.get("local_attrs") or {}
        if name in la:
            return la[name]
        if name in self.LOCAL_DEFAULTS:
            return self.LOCAL_DEFAULTS[name]
        es = self.__dict__.get("eng_snap") or {}
        if name in ("clock_offset_ms", "clock_synced", "rtt_ms", "rate_limited_until", "last_rate_limit",
                    "source_error", "global_malformed_ms"):
            return es.get(name, 0 if name in ("clock_offset_ms", "rate_limited_until") else None)
        raise AttributeError(name)

    def view(self) -> dict:
        return {"worker": self.k, "pid": self.proc.pid, "alive": not self.dead(), "symbols": len(self.mirror.syms),
                "reply_timeouts": self.errors, "restarts": self.restarts, "last_restart_ms": self.last_restart_ms,
                "heartbeat": self.hb}

    def shutdown(self) -> None:
        try:
            self._send(("shutdown",))
        except (OSError, EOFError, ValueError):
            pass
        self.proc.join(3)
        if self.proc.is_alive():
            self.proc.terminate()
