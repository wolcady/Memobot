"""Seçenek 1 + 2 (çok çekirdek / verimlilik): ağ süreci, arka plan ham kayıt yazıcısı, örneklemeli metrik, yük ölçümü.
Test verileri SENTETİK test fikstürüdür (gerçek piyasa verisi değildir)."""
import asyncio
import json
import multiprocessing as mp
import os
import time
from types import SimpleNamespace

import pytest

from data_agent.ingest import IngestQueue
from data_agent.loadmeter import LoadMeter, conn_kind
from data_agent.metrics import Metrics
from data_agent.normalize import Rec, ws_to_rec
from data_agent.rawstore import RawRecorder, iter_raw

NOW = 1_764_000_000_000


def _book(sym, u, t):
    return json.dumps({"stream": f"{sym.lower()}@bookTicker",
                       "data": {"e": "bookTicker", "u": u, "s": sym, "b": "100.1", "B": "5", "a": "100.2", "A": "3",
                                "T": t, "E": t}})


# ------------------------------------------------------------------------------------------ raw recorder thread
def test_background_recorder_keeps_order_and_content_identical_to_direct_writes(tmp_path):
    recs = [ws_to_rec(_book("AUSDT", i, NOW + i), NOW + i, i + 1, "public") for i in range(3000)]
    a = RawRecorder(str(tmp_path / "a"), start_seq=1)                     # old path: written on the caller thread
    b = RawRecorder(str(tmp_path / "b"), start_seq=1, background=True)    # new path: writer thread
    for r in recs:
        a.write(r)
        b.write(r)
    a.close()
    b.close()
    ra = [x.to_dict() for x in iter_raw(str(tmp_path / "a"))]
    rb = [x.to_dict() for x in iter_raw(str(tmp_path / "b"))]
    assert len(rb) == 3000 and ra == rb
    assert [x["seq"] for x in rb] == list(range(1, 3001))
    assert b.view()["lines"] == 3000 and b.view()["dropped"] == 0


def test_background_recorder_line_is_built_at_write_time(tmp_path):
    """A record changed after write() must be stored as it was when it was received."""
    b = RawRecorder(str(tmp_path / "b"), start_seq=1, background=True)
    r = ws_to_rec(_book("AUSDT", 1, NOW), NOW, 1, "public")
    b.write(r)
    r.meta["changed_later"] = True
    b.close()
    (got,) = list(iter_raw(str(tmp_path / "b")))
    assert "changed_later" not in got.meta


def test_background_recorder_write_error_is_counted_and_raised_on_next_write(tmp_path, monkeypatch):
    b = RawRecorder(str(tmp_path / "b"), start_seq=1, background=True)

    def boom(self, text):
        raise OSError("disk full (test)")
    monkeypatch.setattr(RawRecorder, "_put_text", boom)
    r = ws_to_rec(_book("AUSDT", 1, NOW), NOW, 1, "public")
    b.write(r)
    deadline = time.time() + 5
    while b.dropped == 0 and time.time() < deadline:
        time.sleep(0.01)
    assert b.dropped == 1 and "disk full" in b.last_error
    with pytest.raises(OSError):
        b.write(r)                                                        # surfaced -> pipeline STORAGE_FAILURE
    b.close()


def test_background_recorder_backpressure_waits_instead_of_dropping(tmp_path, monkeypatch):
    b = RawRecorder(str(tmp_path / "b"), start_seq=1, background=True, max_pending=1000)
    real = RawRecorder._put_text

    def slow(self, text):
        time.sleep(0.05)
        real(self, text)
    monkeypatch.setattr(RawRecorder, "_put_text", slow)
    for i in range(5000):
        b.write(ws_to_rec(_book("AUSDT", i, NOW + i), NOW + i, i + 1, "public"))
    b.close()
    assert b.view()["backpressure_waits"] >= 1
    assert len(list(iter_raw(str(tmp_path / "b")))) == 5000            # nothing dropped


# ------------------------------------------------------------------------------------------ sampled metrics
def test_sampled_timing_counts_every_call_and_keeps_the_exact_max():
    m = Metrics()
    for i in range(100):
        m.timing_sampled("agent.data.engine.process", 50.0 if i == 7 else 0.01, every=16)
    v = m.view()["timings"]["agent.data.engine.process"]
    assert v["count"] == 100 and v["measured"] == 6 and v["sampled_every"] == 16
    assert v["max_ms"] == 50.0                                            # the slow call was not a sampled one


def test_orchestrator_per_message_calls_use_sampled_metric(tmp_path):
    from data_agent.config import load_config
    from data_agent.metrics import METRICS
    from data_agent.runner import LiveRunner
    r = LiveRunner(load_config("config.yaml", {"storage": {"dir": str(tmp_path)}, "news": {"enabled": False},
                                                "archive": {"enabled": False}, "scanner": {"enabled": False}}))
    sym = r.cfg.symbols[0]
    for i in range(40):
        r.pipeline.handle(ws_to_rec(_book(sym, i + 1, 10_000 + i), 10_000 + i, r._seq(), "public"))
    v = METRICS.view()["timings"]["agent.data.engine.process"]
    assert v.get("sampled_every") == 16 and v["count"] >= 40
    r.recorder.close()


# ------------------------------------------------------------------------------------------ load meter
def test_load_meter_accounts_per_stream_and_busy_share():
    lm = LoadMeter()
    lm.add("scan-public", "ws.depth", 2_000_000)
    lm.add("scan-public", "ws.depth", 4_000_000)
    lm.add("core-market", "ws.kline", 1_000_000)
    lm.add_timer(500_000)
    v = lm.view()
    top = v["by_stream"][0]
    assert (top["source"], top["stream"], top["count"]) == ("scan-public", "ws.depth", 2)
    assert top["avg_us"] == 3000.0 and top["max_ms"] == 4.0
    assert v["messages"] == 3 and v["loop_busy_pct_process"] is None     # probe not installed: not measured
    assert conn_kind("scan12-market") == "scan-market" and conn_kind("public") == "core-public"
    assert conn_kind(None) == "local"


def test_loop_probe_measures_busy_and_idle_time():
    lm = LoadMeter()

    async def go():
        assert lm.install_loop_probe(asyncio.get_running_loop())
        lm.roll()
        await asyncio.sleep(0.4)                                          # idle
        t = time.perf_counter()
        while time.perf_counter() - t < 0.4:                              # busy (test only)
            pass
        await asyncio.sleep(0.25)
        lm._w0 -= lm.WINDOW_NS                                            # close the window now
        lm.roll()
    asyncio.run(go())
    w = lm.windows[-1]
    assert w["loop_busy_pct"] is not None and 25 <= w["loop_busy_pct"] <= 70


# ------------------------------------------------------------------------------------------ batch drain consumer
def test_consumer_drains_in_arrival_order_and_measures_each_record(tmp_path):
    from data_agent.runner import LiveRunner
    seen = []
    fake = SimpleNamespace(stop=asyncio.Event(), ingest=None, load=LoadMeter(), sys_rec=lambda *a, **k: None,
                           pipeline=SimpleNamespace(handle=lambda rec: seen.append(rec.seq)))
    fake._consume = lambda item: LiveRunner._consume(fake, item)

    async def go():
        fake.ingest = IngestQueue(1000)
        for i in range(1, 301):
            await fake.ingest.put(("ws", _book("AUSDT", i, NOW + i), NOW + i, i, "scan1-public"))
        task = asyncio.create_task(LiveRunner.ingest_loop(fake))
        while fake.ingest.done_count < 300:
            await asyncio.sleep(0.01)
        fake.stop.set()
        task.cancel()
    asyncio.run(go())
    assert seen == list(range(1, 301))
    row = fake.load.view()["by_stream"][0]
    assert (row["source"], row["stream"], row["count"]) == ("scan-public", "ws.bookTicker", 300)


# ------------------------------------------------------------------------------------------ network process (child logic)
class FakeWS:
    script = []

    def __init__(self, url, max_bytes):
        self.url, self.reader, self.items = url, None, list(FakeWS.script)

    async def connect(self):
        return None

    async def recv(self):
        if not self.items:
            await asyncio.sleep(3600)
        return self.items.pop(0)

    async def close(self):
        return None


def test_worker_parses_frames_batches_them_and_reports_oldest_pending(monkeypatch):
    from data_agent import feedproc as F
    from data_agent import runner as R
    import marshal
    FakeWS.script = [_book("XUSDT", i, NOW + i) for i in range(1, 2501)] + ['{"result":null,"id":1}']
    monkeypatch.setattr(R, "WSClient", FakeWS)
    cmd_r, cmd_w = mp.Pipe(duplex=False)
    data_r, data_w = mp.Pipe(duplex=False)
    shared = mp.RawArray("q", 2)
    wcfg = {"backoff_initial_s": 1, "backoff_max_s": 2, "max_message_bytes": 1 << 20, "proactive_reconnect_s": 86000,
            "proactive_reconnect_jitter_s": 0, "stall_timeout_s": 3600}
    w = F._Worker(cmd_r, data_w, shared, wcfg, "MAINNET_PUBLIC")
    got = []

    async def go():
        task = asyncio.create_task(w.main())
        cmd_w.send(("start", "scan1-public", "wss://x", ["xusdt@bookTicker"]))
        deadline = time.time() + 10
        n = 0
        while n < 2501 and time.time() < deadline:
            if data_r.poll(0.01):
                bid, items = marshal.loads(data_r.recv_bytes())
                got.extend(items)
                n = sum(1 for x in got if x[0] in ("m", "n"))
                assert shared[0] != 0 or not w.inflight                  # unacknowledged batch -> watermark set
                shared[1] = bid                                           # acknowledge (main process side)
            await asyncio.sleep(0)
        cmd_w.send(("shutdown",))
        await asyncio.wait_for(task, 5)
        while data_r.poll(0.2):
            got.extend(marshal.loads(data_r.recv_bytes())[1])
    asyncio.run(go())
    msgs = [x for x in got if x[0] == "m"]
    assert len(msgs) == 2500 and [x[7] for x in msgs] == list(range(1, 2501))   # every frame, in order (source id u)
    assert all(x[3] == "ws.bookTicker" and x[4] == "XUSDT" for x in msgs)
    assert msgs[0][9] == FakeWS.script[0]                                    # original text kept for the recording
    assert sum(1 for x in got if x[0] == "n") == 1                          # the ack frame is counted, not a record
    states = [x[3]["state"] for x in got if x[0] == "s" and x[2] == "sys.ws_state"]
    assert states[0] == "up" and states[-1] == "down"
    w.sendq.put(None)


def test_main_side_delivers_records_in_order_with_child_receive_time():
    from data_agent import feedproc as F
    import marshal
    r = SimpleNamespace(msg_count={}, conn_last_msg={}, ingest=None, load=LoadMeter(), stop=asyncio.Event(),
                        cfg=SimpleNamespace(ws=SimpleNamespace()), source_env=lambda: "X")
    seq = iter(range(1, 10**6))
    r._seq = lambda: next(seq)
    fp = F.FeedProcess(r, "scan")
    fp.shared = mp.RawArray("q", 2)
    rec = ws_to_rec(_book("XUSDT", 5, NOW), NOW - 7, 0, "scan1-public")
    items = [("s", "scan1-public", "sys.ws_state", {"conn": "scan1-public", "state": "up"}, NOW - 9),
             ("m", "scan1-public", NOW - 7, rec.channel, rec.symbol, rec.event_ms, rec.trade_ms, rec.source_id,
              rec.payload, rec.payload_text, rec.meta, rec.source),
             ("h", {"at_ms": NOW, "pid": 1, "cpu_s": 0.5, "conns": 1, "unsent": 0, "unacked_batches": 1, "msgs": {}})]
    marshal.loads(marshal.dumps((3, items)))                                 # the wire format holds these types

    async def go():
        r.ingest = IngestQueue(100)
        await fp._deliver(3, items, fp.gen)
        return [r.ingest.q.get_nowait() for _ in range(2)]
    out = asyncio.run(go())
    assert [x[1].channel for x in out] == ["sys.ws_state", "ws.bookTicker"]
    assert out[1][1].recv_ms == NOW - 7 and out[1][3] > out[0][3]            # child's receive time, our order
    assert out[1][1].payload_text == rec.payload_text and out[1][4] == "scan1-public"
    assert fp.shared[1] == 3 and fp.up["scan1-public"] is True and r.msg_count["scan1-public"] == 1


def test_engine_clock_waits_for_records_still_in_the_network_process():
    from data_agent.runner import LiveRunner
    eng = SimpleNamespace(now_ms=0)
    r = SimpleNamespace(ingest=IngestQueue(100), pipeline=SimpleNamespace(engine=eng),
                        feed=SimpleNamespace(oldest_pending_ms=lambda: NOW - 1500), STALL_EXPLAINS_MS=3000)
    t = LiveRunner.engine_clock(r, NOW)
    assert t == NOW - 1500 and eng.processing_backlog_ms == 1500


def test_feed_mode_is_validated():
    from data_agent.config import load_config
    with pytest.raises(ValueError):
        load_config("config.yaml", {"performance": {"feed_process": "fast"}})
    assert load_config("config.yaml").performance.feed_process in ("scan", "all", "off")


# ------------------------------------------------------------------------------------------ real child process (spawn)
def test_spawned_network_process_reports_unreachable_source_and_is_restarted_after_exit(tmp_path, monkeypatch):
    """A real spawned child (Windows start method).  The address is unreachable on purpose: the child must report it
    (no fake success), and when the child dies every connection it reported UP is marked DOWN, then it restarts."""
    from data_agent import feedproc as F
    for k in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):       # local refusal, not a proxy round trip
        monkeypatch.delenv(k, raising=False)
    cfg = SimpleNamespace(ws=SimpleNamespace(backoff_initial_s=30, backoff_max_s=60, max_message_bytes=1 << 20,
                                             proactive_reconnect_s=86000, proactive_reconnect_jitter_s=0,
                                             stall_timeout_s=10))
    r = SimpleNamespace(msg_count={}, conn_last_msg={}, ingest=None, load=LoadMeter(), stop=asyncio.Event(), cfg=cfg,
                        source_env=lambda: "MAINNET_PUBLIC")
    seq = iter(range(1, 10**6))
    r._seq = lambda: next(seq)

    async def emit_sys(channel, payload):
        s = r._seq()
        await r.ingest.put(("rec", Rec(s, "local", channel, None, int(time.time() * 1000), payload=payload,
                                       payload_text=json.dumps(payload)), 0, s, None))
    r.emit_sys = emit_sys

    async def go():
        r.ingest = IngestQueue(1000)
        fp = F.FeedProcess(r, "scan")
        fp.start()
        task = asyncio.create_task(fp.run_conn("scan1-public", "wss://127.0.0.1:9", ["xusdt@bookTicker"]))
        got = []
        deadline = time.time() + 60
        while time.time() < deadline:
            try:
                item = await asyncio.wait_for(r.ingest.get(), 1)
            except asyncio.TimeoutError:
                continue
            got.append(item[1])
            if any(x.channel == "sys.ws_state" and x.payload.get("state") == "down" for x in got):
                break
        assert any(x.channel == "sys.error" and x.payload.get("kind") == "source_unavailable" for x in got)
        assert all(x.payload.get("state") != "up" for x in got if x.channel == "sys.ws_state")
        # the child dies (simulated crash) while a connection is reported up
        fp.up["scan1-public"] = True
        pid = fp.proc.pid
        fp.proc.kill()
        down = None
        deadline = time.time() + 30
        while time.time() < deadline and down is None:
            try:
                item = await asyncio.wait_for(r.ingest.get(), 1)
            except asyncio.TimeoutError:
                continue
            if item[1].channel == "sys.ws_state" and (item[1].payload.get("diag") or {}).get("stage") == "feed_process":
                down = item[1].payload
        assert down is not None and down["state"] == "down"
        deadline = time.time() + 20
        while time.time() < deadline and not (fp.proc.pid != pid and fp.proc.is_alive()):
            await asyncio.sleep(0.1)
        assert fp.restarts == 1 and fp.proc.pid != pid and fp.proc.is_alive()
        r.stop.set()
        await task
        await fp.stop()
        assert not fp.proc.is_alive()
    asyncio.run(go())


# ------------------------------------------------------------------------------------------ report section
def test_diagnostic_report_shows_measured_load_and_says_when_not_measured():
    from tests.test_reports import svc, ctx_with, T, F
    from reports import diagnostic as G
    s = svc()
    body, md = G.build(s.ctx, s.store, T, F, T)
    assert "## İşlemci yükü" in md and "ölçüm yok" in md and body["event_loop"]["load_now"] is None
    lm = LoadMeter()
    for _ in range(3):
        lm.add("scan-public", "ws.depth", 120_000)
    lm.windows.append({"at_ms": T, "msgs": 3, "consumer_pct": 12.5, "timer_pct": 1.0, "loop_busy_pct": 30.0})
    lm.feed = {"mode": "scan", "alive": True, "cpu_pct_last_s": 41.0, "cpu_s_total": 9.5, "restarts": 0,
               "connections": ["scan1-public"], "unsent": 0}
    ctx = ctx_with()
    ctx.runner = SimpleNamespace(load=lm, stalls=[], feed_error=None,
                                 recorder=SimpleNamespace(view=lambda: {"background": True, "lines": 10, "pending": 0,
                                                                        "backpressure_waits": 0, "dropped": 0,
                                                                        "writer_cpu_s": 0.1}))
    s2 = svc(ctx)
    body, md = G.build(s2.ctx, s2.store, T, F, T)
    assert "| scan-public | ws.depth | 3 |" in md and "Ağ süreci (scan)" in md and "%41.0" in md
    assert any("tüketici meşguliyeti" in x for x in body["findings_measured"])


# ------------------------------------------------------------------------------------------ depth parsed once
def test_depth_levels_parsed_once_give_the_same_book_as_before_and_bad_levels_are_malformed():
    from decimal import Decimal
    from data_agent.book import LocalBook, SYNCED
    from data_agent.engine import _levels
    import random
    rnd = random.Random(3)
    snap = {"lastUpdateId": 100, "bids": [[f"{100 - k * 0.01:.2f}", "5"] for k in range(50)],
            "asks": [[f"{100.01 + k * 0.01:.2f}", "3"] for k in range(50)]}
    a, b = LocalBook(), LocalBook()
    a.on_snapshot(snap, 0)
    b.on_snapshot(snap, 0)
    u = 100
    for i in range(500):
        u0, u = u, u + 1
        raw = {"E": i, "U": 100 if i == 0 else u0 + 1, "u": u, "pu": u0,
               "b": [[f"{100 - k * 0.01:.2f}", f"{rnd.choice([0, rnd.random() * 5]):.3f}"] for k in range(rnd.randint(1, 20))],
               "a": [[f"{100.01 + k * 0.01:.2f}", f"{rnd.choice([0, rnd.random() * 5]):.3f}"] for k in range(rnd.randint(1, 20))]}
        a.on_event(dict(raw), i)                                              # strings, parsed by the book (old path)
        b.on_event({**raw, "b": _levels(raw["b"]), "a": _levels(raw["a"]), "parsed": True}, i)   # parsed once (new)
    assert a.state == b.state == SYNCED and a.bids == b.bids and a.asks == b.asks
    assert a._bid_keys == b._bid_keys and a._ask_keys == b._ask_keys
    assert _levels([["1.5", "2"]]) == [Decimal("1.5"), Decimal("2")]
    for bad in ([["NaN", "1"]], [["1", "Infinity"]], [["abc", "1"]], [["1"]]):
        with pytest.raises((ValueError, ArithmeticError, IndexError)):
            _levels(bad)


def test_engine_marks_a_non_numeric_depth_level_malformed_in_both_book_states():
    from tests.helpers import BASE, SYM, Feed, depth_ev, prepared_engine, snapshot
    from data_agent.book import SYNCED
    f = Feed()
    eng = prepared_engine(f, BASE - 900_000)
    st = eng.syms[SYM]
    eng.process(f.rec("ws.depth", depth_ev(99, 101, 98, a=[("NaN", "1")], t=BASE), BASE))     # not synced yet
    assert st.malformed_last_ms == BASE and not st.book.buffer
    eng.process(f.rec("ws.depth", depth_ev(99, 101, 98, t=BASE + 1), BASE + 1))
    eng.process(f.rec("rest.depth", snapshot(100), BASE + 2, meta={}))
    assert st.book.state == SYNCED
    before = dict(st.book.asks)
    eng.process(f.rec("ws.depth", depth_ev(102, 102, 101, a=[("100.50", "2"), ("x", "1")], t=BASE + 3), BASE + 3))
    assert st.malformed_last_ms == BASE + 3 and st.book.asks == before                         # nothing half-applied
    eng.process(f.rec("ws.depth", depth_ev(102, 102, 101, a=[("100.50", "2")], t=BASE + 4), BASE + 4))
    assert st.book.state == SYNCED and st.book.asks[__import__("decimal").Decimal("100.50")] == 2


def test_worker_does_not_spin_when_the_main_process_is_behind(monkeypatch):
    """Back-pressure: the sender queue is full (main process busy) -> the network process must wait, not busy-loop."""
    from data_agent import feedproc as F
    cmd_r, cmd_w = mp.Pipe(duplex=False)
    data_r, data_w = mp.Pipe(duplex=False)
    w = F._Worker(cmd_r, data_w, mp.RawArray("q", 2), {}, "X")
    w.out = [("m", "c", NOW + i, "ws.bookTicker", "X", NOW, NOW, i, {}, "", {}, "s") for i in range(F.HIGH_WATER)]
    w.out_first = NOW
    w._sender = lambda: None                                 # nobody drains the sender queue
    for _ in range(F.SENDQ_MAX):
        w.sendq.put_nowait(b"x")

    async def go():
        t = asyncio.create_task(w.main())
        await asyncio.sleep(0.3)
        c0 = time.process_time()
        await asyncio.sleep(1.0)
        cpu = time.process_time() - c0
        w.stop.set()
        t.cancel()
        return cpu
    cpu = asyncio.run(go())
    assert cpu < 0.3, f"network process used {cpu:.2f} s CPU in 1 s while waiting"
    assert sum(1 for x in w.out if x[0] == "m") == F.HIGH_WATER   # nothing dropped while waiting


# ------------------------------------------------------------------------------------------ Binance Demo sync per message
def test_demo_sync_rereads_the_adapter_only_after_a_change_or_once_a_second():
    """Root cause of the laptop's full main core: every stream message copied the Demo snapshot and sorted / scanned
    every order and position ever made.  Now: only after the adapter published a change, or for the time-outs."""
    from execution_agent.demo import DemoMixin, SYNC_IDLE_MS

    class Ex:
        def __init__(self):
            self.published, self.pub_seq, self.reads = {}, 0, 0

        def snapshot(self):
            self.reads += 1
            return dict(self.published)

    class A(DemoMixin):
        pass
    a = A()
    a.exchange, a.orders, a.positions = Ex(), {}, {}
    a.demo_sync(1000)
    for t in range(1001, 1500):                       # 499 stream messages, nothing published
        a.demo_sync(t)
    assert a.exchange.reads == 1
    a.exchange.pub_seq += 1                           # the adapter finished a step
    a.demo_sync(1500)
    assert a.exchange.reads == 2                      # applied on the very next message
    a.demo_sync(1500 + SYNC_IDLE_MS)                  # time-outs (STALE_MS) still checked every second
    assert a.exchange.reads == 3


def test_testnet_executor_publish_advances_the_change_counter():
    from binance_link.testnet_exec import TestnetExecutor
    ex = TestnetExecutor.__new__(TestnetExecutor)
    import threading
    ex._pub_lock, ex.published, ex.pub_seq = threading.Lock(), {}, 0
    ex._publish({"trade_id": "a", "state": "OPEN"})
    ex._publish({"trade_id": "a", "state": "CLOSED"})
    assert ex.pub_seq == 2 and ex.snapshot()["a"]["state"] == "CLOSED"
