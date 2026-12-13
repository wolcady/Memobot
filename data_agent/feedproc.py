"""Network process: reads the Binance WebSocket connections on another CPU core.

Why: the bot's data work ran on ONE core - the event loop read every frame (TLS, WebSocket framing), parsed its
JSON and then applied it to the engine and the agents.  This process takes the reading part: TLS, frames, JSON
parsing and field validation (``ws_to_rec``, the same function as before) run here; the main process receives the
finished records in batches and applies them in the same order as before.

Data rules (unchanged):
* nothing is skipped, merged or coalesced: every frame becomes exactly one record, with the original text
  (``payload_text``) so the raw recording and a REPLAY see the same inputs;
* receive time is stamped here at the moment the frame is read;
* back-pressure instead of dropping: when the main process falls behind, the pipe fills, this process stops reading
  its sockets (TCP flow control) - the same rule as the in-process queue;
* the main process's engine clock never runs past a record that was received here but not applied there
  (``oldest_pending_ms`` from shared memory), so a busy moment cannot make data look stale;
* if this process exits, every connection it held is reported DOWN to the engine (gap repair / stale states work as
  for a network drop) and the process is restarted with back-off; nothing is synthesised.

Windows: started with the ``spawn`` method (as the backtest pool); the child imports only the data_agent modules.
"""
from __future__ import annotations

import asyncio
import json
import marshal
import multiprocessing as mp
import os
import queue
import threading
import time
from collections import deque
from types import SimpleNamespace

WS_KEYS = ("backoff_initial_s", "backoff_max_s", "max_message_bytes", "proactive_reconnect_s",
           "proactive_reconnect_jitter_s", "stall_timeout_s", "stable_after_s", "max_connects_per_5m")
FLUSH_S = 0.005                 # a batch is sent at least every 5 ms
BATCH_MAX = 2000                # ... or when this many records are waiting
HIGH_WATER = 20_000             # readers wait (socket back-pressure) above this many unsent records
SENDQ_MAX = 16                  # batches handed to the sender thread


def now_ms() -> int:
    return int(time.time() * 1000)


# ============================================================================================== CHILD PROCESS
class _RemoteSink:
    """run_ws_session target inside the network process."""

    def __init__(self, w, name):
        self.w, self.name = w, name

    async def sys(self, channel, payload):
        self.w.add(("s", self.name, channel, payload, now_ms()))
        await self.w.room()

    def sys_now(self, channel, payload):
        self.w.add(("s", self.name, channel, payload, now_ms()))

    async def msg(self, text, t):
        from .normalize import ws_to_rec
        w, name = self.w, self.name
        k = w.count[name] = w.count.get(name, 0) + 1
        w.last[name] = t
        rec = ws_to_rec(text, t, 0, name)
        if rec is None:
            w.add(("n", name, t))
        else:
            w.add(("m", name, t, rec.channel, rec.symbol, rec.event_ms, rec.trade_ms, rec.source_id, rec.payload,
                   rec.payload_text, rec.meta, rec.source))
        if len(w.out) >= HIGH_WATER:
            await w.room()
        return k

    def inc(self, metric, n=1):
        self.w.add(("c", metric, n))

    def gauge(self, metric, value):
        self.w.add(("g", metric, value))

    def source_env(self):
        return self.w.source_env

    def last_msg_ms(self):
        return self.w.last.get(self.name)


class _Worker:
    def __init__(self, cmd_r, data_w, shared, wcfg: dict, source_env: str):
        self.cmd_r, self.data_w, self.shared = cmd_r, data_w, shared
        self.w = SimpleNamespace(**wcfg)
        self.source_env = source_env
        self.out: list = []
        self.out_first = None               # receive time of the oldest unsent record
        self.inflight: deque = deque()      # (batch id, oldest receive time) sent, not yet acknowledged
        self.bid = 0
        self.count: dict = {}
        self.last: dict = {}
        self.tasks: dict = {}
        self.live: dict = {}                # name -> (stream list, control queue)  DATA-003
        self.sendq: queue.Queue = queue.Queue(SENDQ_MAX)
        self.stop = None

    def add(self, item):
        if self.out_first is None and item[0] in ("m", "n", "s"):
            self.out_first = item[2] if item[0] in ("m", "n") else item[4]
        self.out.append(item)

    async def room(self):
        while len(self.out) >= HIGH_WATER and not self.stop.is_set():
            await asyncio.sleep(FLUSH_S)

    def _sender(self):
        while True:
            blob = self.sendq.get()
            if blob is None:
                return
            try:
                self.data_w.send_bytes(blob)
            except (OSError, EOFError, ValueError):
                os._exit(0)                 # main process gone: nothing to deliver to

    def _commands(self, loop):
        while True:
            try:
                cmd = self.cmd_r.recv()
            except (EOFError, OSError):
                cmd = ("shutdown",)
            try:
                loop.call_soon_threadsafe(self._command, cmd)
            except RuntimeError:            # loop closed
                return
            if cmd[0] == "shutdown":
                return

    def _command(self, cmd):
        from .runner import run_ws_session
        op = cmd[0]
        if op == "start":
            _, name, base, streams = cmd
            old = self.tasks.pop(name, None)
            if old is not None:
                old.cancel()
            lst, ctl = list(streams), asyncio.Queue()
            self.live[name] = (lst, ctl)
            self.tasks[name] = asyncio.get_running_loop().create_task(
                run_ws_session(name, base, lst, self.w, _RemoteSink(self, name), self.stop, ctl))
        elif op == "update":                        # DATA-003: SUBSCRIBE / UNSUBSCRIBE on the live connection
            from .runner import apply_stream_update
            _, name, add, remove = cmd
            cur = self.live.get(name)
            if cur is not None:
                ad, rm = apply_stream_update(cur[0], add, remove)
                if rm:
                    cur[1].put_nowait(("UNSUBSCRIBE", rm))
                if ad:
                    cur[1].put_nowait(("SUBSCRIBE", ad))
        elif op == "stop":
            self.live.pop(cmd[1], None)
            t = self.tasks.pop(cmd[1], None)
            if t is not None:
                t.cancel()
        elif op == "shutdown":
            self.stop.set()
            for t in self.tasks.values():
                t.cancel()

    def _flush(self) -> bool:
        """Hand one batch to the sender thread.  Returns True when a batch was handed over."""
        acked = self.shared[1]
        while self.inflight and self.inflight[0][0] <= acked:
            self.inflight.popleft()
        sent = False
        if self.out and not self.sendq.full():
            items, first = self.out[:BATCH_MAX], self.out_first
            del self.out[:BATCH_MAX]                  # in place (no copy of the remaining records)
            self.bid += 1
            self.sendq.put_nowait(marshal.dumps((self.bid, items)))
            self.inflight.append((self.bid, first))
            sent = True
            self.out_first = None
            for it in self.out:                       # oldest receive time among the records still waiting
                if it[0] in ("m", "n", "s"):
                    self.out_first = it[2] if it[0] in ("m", "n") else it[4]
                    break
        firsts = [x for x in ((self.inflight[0][1] if self.inflight else None), self.out_first) if x]
        self.shared[0] = min(firsts) if firsts else 0
        return sent

    async def main(self):
        loop = asyncio.get_running_loop()
        self.stop = asyncio.Event()
        threading.Thread(target=self._sender, name="feed-sender", daemon=True).start()
        threading.Thread(target=self._commands, args=(loop,), name="feed-commands", daemon=True).start()
        next_hb = 0.0
        while not self.stop.is_set():
            sent = self._flush()
            t = time.monotonic()
            if t >= next_hb:
                next_hb = t + 1.0
                self.out.append(("h", {"at_ms": now_ms(), "pid": os.getpid(), "cpu_s": round(time.process_time(), 3),
                                       "conns": len(self.tasks), "unsent": len(self.out),
                                       "unacked_batches": len(self.inflight), "msgs": dict(self.count)}))
            # sleep(0) only while a full batch is waiting AND the sender has room; when the main process is behind
            # (sender queue full) this process waits instead of spinning (back-pressure, no busy loop)
            await asyncio.sleep(0 if (sent and len(self.out) >= BATCH_MAX and not self.sendq.full()) else FLUSH_S)
        for t in list(self.tasks.values()):
            t.cancel()
        await asyncio.gather(*self.tasks.values(), return_exceptions=True)
        deadline = time.monotonic() + 2
        while self.out and time.monotonic() < deadline:    # final DOWN states of the connections
            self._flush()
            await asyncio.sleep(0.01)
        self.sendq.put(None)


def worker_main(cmd_r, data_w, shared, wcfg, source_env):
    """Entry point of the network process (importable: required by the spawn start method)."""
    try:
        asyncio.run(_Worker(cmd_r, data_w, shared, wcfg, source_env).main())
    except KeyboardInterrupt:
        pass
    finally:
        time.sleep(0.2)                     # let the sender thread hand over the last batch


# ============================================================================================== MAIN PROCESS
class FeedProcess:
    """Main-process side: owns the child process, forwards start / stop of connections and feeds the received
    records into the runner's ingest queue (same queue, same order rules, same consumer)."""

    RESTART_MAX_S = 30.0

    def __init__(self, runner, mode: str):
        if mode not in ("scan", "all"):
            raise ValueError(f"performance.feed_process scan / all / off olmalı ({mode!r})")
        self.r, self.mode = runner, mode
        self.active: dict = {}              # name -> (token, base, streams)
        self.up: dict = {}                  # name -> last state reported by the child was "up"
        self.proc = None
        self.cmd_w = None
        self.shared = None
        self.gen = 0
        self.stopping = False
        self.loop = None
        self.restarts = 0
        self.exits: list = []
        self.batches = 0
        self.records = 0
        self.started_ms = None
        self._hb_prev = None
        self.lags: deque = deque(maxlen=1000)

    def handles(self, name) -> bool:
        return self.mode == "all" or str(name).startswith("scan")

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        self.loop = asyncio.get_running_loop()
        self._spawn()

    def _spawn(self) -> None:
        ctx = mp.get_context("spawn")
        cmd_r, cmd_w = ctx.Pipe(duplex=False)
        data_r, data_w = ctx.Pipe(duplex=False)
        shared = ctx.RawArray("q", 2)       # [oldest pending receive ms (0 = none), last acknowledged batch id]
        ws = self.r.cfg.ws
        wcfg = {k: getattr(ws, k) for k in WS_KEYS if hasattr(ws, k)}
        p = ctx.Process(target=worker_main, args=(cmd_r, data_w, shared, wcfg, self.r.source_env()),
                        name="memobot-feed", daemon=True)
        p.start()
        cmd_r.close()
        data_w.close()
        self.proc, self.cmd_w, self.shared = p, cmd_w, shared
        self.gen += 1
        self.started_ms = now_ms()
        self._hb_prev = None
        threading.Thread(target=self._reader, args=(data_r, self.gen), name="feed-reader", daemon=True).start()
        for name, (_tok, base, streams) in list(self.active.items()):
            self._send(("start", name, base, streams))

    def _send(self, cmd) -> None:
        try:
            if self.cmd_w is not None:
                self.cmd_w.send(cmd)
        except (OSError, EOFError, ValueError):
            pass                            # process gone: the restart re-sends every active connection

    def update(self, name, add, remove) -> bool:
        """DATA-003: change a running connection's streams (main side keeps the list for a worker restart)."""
        cur = self.active.get(name)
        if cur is None:
            return False
        from .runner import apply_stream_update
        ad, rm = apply_stream_update(cur[2], add, remove)
        if ad or rm:
            self._send(("update", name, ad, rm))
        return True

    async def run_conn(self, name, base, streams) -> None:
        tok = object()
        self.active[name] = (tok, base, list(streams))
        self._send(("start", name, base, list(streams)))
        try:
            await self.r.stop.wait()
        finally:
            cur = self.active.get(name)
            if cur is not None and cur[0] is tok:
                self.active.pop(name, None)
                self._send(("stop", name))

    async def stop(self) -> None:
        self.stopping = True
        self._send(("shutdown",))
        p = self.proc
        if p is not None:
            await asyncio.to_thread(p.join, 3)
            if p.is_alive():
                p.terminate()

    # ------------------------------------------------------------------ receiving (reader thread)
    def _reader(self, conn, gen) -> None:
        while True:
            try:
                blob = conn.recv_bytes()
            except (EOFError, OSError):
                break
            bid, items = marshal.loads(blob)
            try:
                asyncio.run_coroutine_threadsafe(self._deliver(bid, items, gen), self.loop).result()
            except Exception:               # noqa: BLE001 - loop closed (shutdown)
                break
        try:
            conn.close()
        except OSError:
            pass
        if not self.stopping:
            try:
                asyncio.run_coroutine_threadsafe(self._on_exit(gen), self.loop)
            except RuntimeError:
                pass

    async def _deliver(self, bid, items, gen) -> None:
        from .normalize import Rec
        from .metrics import METRICS
        r = self.r
        q = r.ingest
        for it in items:
            k = it[0]
            if k == "m":
                _, conn, t, ch, sym, ev, tr, sid, payload, text, meta, src = it
                r.msg_count[conn] = r.msg_count.get(conn, 0) + 1
                r.conn_last_msg[conn] = t
                seq = r._seq()
                await q.put(("rec", Rec(seq, src, ch, sym, t, ev, tr, sid, payload, text, meta), t, seq, conn))
                self.records += 1
            elif k == "s":
                _, conn, ch, payload, t = it
                if ch == "sys.ws_state":
                    self.up[conn] = payload.get("state") == "up"
                seq = r._seq()
                rec = Rec(seq, "local", ch, None, t, payload=payload, payload_text=json.dumps(payload))
                await q.put(("rec", rec, t, seq, None))
            elif k == "n":
                _, conn, t = it
                r.msg_count[conn] = r.msg_count.get(conn, 0) + 1
                r.conn_last_msg[conn] = t
            elif k == "c":
                METRICS.inc(it[1], it[2])
            elif k == "g":
                METRICS.gauge(it[1], it[2])
            elif k == "h":
                self._heartbeat(it[1])
        if gen == self.gen and self.shared is not None:
            self.shared[1] = bid
        self.batches += 1
        first = next((it[2] for it in items if it[0] == "m"), None)
        if first is not None:                       # receive (network process) -> queued here, oldest record of the batch
            self.lags.append(now_ms() - first)

    def _heartbeat(self, hb) -> None:
        prev, self._hb_prev = self._hb_prev, hb
        cpu_pct = None
        if prev is not None and hb["at_ms"] > prev["at_ms"]:
            cpu_pct = round((hb["cpu_s"] - prev["cpu_s"]) * 1000 * 100 / (hb["at_ms"] - prev["at_ms"]), 1)
        lm = getattr(self.r, "load", None)
        if lm is not None:
            lm.feed = self.view(cpu_pct)

    async def _on_exit(self, gen) -> None:
        if gen != self.gen or self.stopping:
            return
        from .metrics import METRICS
        p = self.proc
        await asyncio.to_thread(p.join, 2)
        code = p.exitcode
        METRICS.inc("feed.process_exits")
        self.exits.append({"at_ms": now_ms(), "exitcode": code})
        del self.exits[:-20]
        self.shared = None
        for conn, up in list(self.up.items()):
            if up:
                self.up[conn] = False
                await self.r.emit_sys("sys.ws_state", {
                    "conn": conn, "state": "down", "was_connected": True,
                    "detail": f"ağ süreci kapandı (çıkış kodu {code}); yeniden başlatılıyor",
                    "diag": {"stage": "feed_process", "detail": f"exitcode {code}", "proxy_status": None,
                             "http_status": None},
                    "close_code": None, "last_msg_ms": self.r.conn_last_msg.get(conn)})
        delay = min(self.RESTART_MAX_S, 2.0 ** min(self.restarts, 5))
        self.restarts += 1
        await asyncio.sleep(delay)
        if not self.stopping and not self.r.stop.is_set():
            self._spawn()

    # ------------------------------------------------------------------ views
    def oldest_pending_ms(self):
        sh = self.shared
        v = sh[0] if sh is not None else 0
        return v or None

    def _lag_view(self):
        s = sorted(self.lags)
        if not s:
            return None
        return {"batches": len(s), "p50": s[len(s) // 2], "p95": s[min(len(s) - 1, int(len(s) * 0.95))], "max": s[-1]}

    def view(self, cpu_pct=None) -> dict:
        hb = self._hb_prev or {}
        p = self.proc
        return {"mode": self.mode, "pid": hb.get("pid"), "alive": bool(p is not None and p.is_alive()),
                "started_ms": self.started_ms, "restarts": self.restarts, "exits": list(self.exits),
                "connections": sorted(n for n, *_ in self.active.items()), "batches": self.batches,
                "records": self.records, "cpu_pct_last_s": cpu_pct, "cpu_s_total": hb.get("cpu_s"),
                "unsent": hb.get("unsent"), "unacked_batches": hb.get("unacked_batches"),
                "oldest_pending_ms": self.oldest_pending_ms(), "handover_ms": self._lag_view(),
                "note": "ağ süreci: TLS, WebSocket çerçeveleri ve JSON ayrıştırma burada; %100 = bir çekirdek"}
