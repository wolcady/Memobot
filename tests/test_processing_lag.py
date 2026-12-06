"""Bayat veri yanlış alarmı: motor saati, alınmış ama işlenmemiş mesajların gerisine geçmez; olay döngüsü
blokajı / kuyruk gecikmesi LOCAL_PROCESSING_LAG olarak adlandırılır.  Kayıtlar TEST FİKSTÜRÜDÜR."""
import asyncio
from types import SimpleNamespace

from data_agent import common as C
from data_agent.ingest import IngestQueue
from data_agent.quality import evaluate
from data_agent.runner import LiveRunner


def runner_with(queue_items, stall=None):
    q = IngestQueue(100)
    for it in queue_items:
        q.q.put_nowait(it)
    eng = SimpleNamespace(processing_lag_ms=0, processing_backlog_ms=0, now_ms=0)
    r = SimpleNamespace(ingest=q, pipeline=SimpleNamespace(engine=eng), _last_stall=stall,
                        STALL_EXPLAINS_MS=LiveRunner.STALL_EXPLAINS_MS)
    return r, eng


def test_engine_clock_never_passes_oldest_unprocessed_message():
    r, eng = runner_with([("ws", "{}", 10_000, 1, "market"), ("ws", "{}", 10_500, 2, "market")])
    assert LiveRunner.engine_clock(r, 17_000) == 10_000
    assert eng.processing_backlog_ms == 7_000 and eng.processing_lag_ms == 7_000
    r2, eng2 = runner_with([])
    assert LiveRunner.engine_clock(r2, 17_000) == 17_000 and eng2.processing_lag_ms == 0
    r3, eng3 = runner_with([], stall=(16_000, 6_200))                  # loop blocked 6.2 s, ended 1 s ago
    assert LiveRunner.engine_clock(r3, 17_000) == 17_000
    assert eng3.processing_lag_ms == 6_200 and eng3.processing_backlog_ms == 0
    assert LiveRunner.engine_clock(r3, 16_000 + LiveRunner.STALL_EXPLAINS_MS + 1) and eng3.processing_lag_ms == 0


def _q(features, **ctx):
    return evaluate(list(features), features, {"backfill_done": True, "book_ever_synced": True, "any_live_data": True, **ctx})


def test_local_lag_named_with_stale_codes_but_never_creates_a_new_degraded_state():
    ok = {"quote": {"valid": True}}
    stale = {"quote": {"valid": False, "reason": C.QUOTE_STALE}}
    assert _q(ok, processing_lag=True)["state"] == C.READY                       # 1-5 s lag alone: nothing
    q = _q(stale, processing_lag=True)
    assert q["state"] == C.STALE and set(q["reason_codes"]) == {C.QUOTE_STALE, C.LOCAL_PROCESSING_LAG}
    assert C.LOCAL_PROCESSING_LAG not in _q(stale)["reason_codes"]               # real source staleness stays as is
    q = _q(ok, processing_lag=True, processing_lag_stale=True)                   # backlog older than the limit
    assert q["state"] == C.STALE and q["reason_codes"] == [C.LOCAL_PROCESSING_LAG]


def test_ticker_skips_one_tick_after_a_loop_stall():
    calls = []

    class P:
        engine = SimpleNamespace()

        def tick(self, t):
            calls.append(t)

        def checkpoint(self):
            pass

    stop = asyncio.Event()
    r = SimpleNamespace(stop=stop, pipeline=P(), ingest=IngestQueue(100), recorder=SimpleNamespace(flush=lambda: None),
                        TICK_STALL_MS=LiveRunner.TICK_STALL_MS, STALL_EXPLAINS_MS=LiveRunner.STALL_EXPLAINS_MS)
    r.engine_clock = lambda w: LiveRunner.engine_clock(r, w)

    async def go():
        task = asyncio.create_task(LiveRunner.ticker(r))
        await asyncio.sleep(0.05)
        import time
        time.sleep(1.5)                                                     # block the loop (test only)
        await asyncio.sleep(0.02)
        n_after_block = len(calls)
        await asyncio.sleep(0.3)
        stop.set()
        await task
        return n_after_block
    n = asyncio.run(go())
    assert r._last_stall[1] >= 1200 and r.stalls[-1]["ms"] >= 1200
    assert len(calls) > n                                                   # ticking resumed after the skip


def test_core_stream_message_without_packet_takes_the_light_path(tmp_path):
    """Core coins now get the scanned coins' rule: per message only the execution agent steps; the rest of the
    orchestrator's housekeeping runs at most every 200 ms (ticker / first message after 200 ms)."""
    import json
    from data_agent.config import load_config
    from data_agent.normalize import ws_to_rec
    r = LiveRunner(load_config("config.yaml", {"storage": {"dir": str(tmp_path)}, "news": {"enabled": False},
                                                "archive": {"enabled": False}, "scanner": {"enabled": False}}))
    sym = r.cfg.symbols[0]
    calls = {"light": 0, "full": 0}
    orch = r.orchestrator
    real_after = orch.after

    def after(t, light=False):
        calls["light" if light else "full"] += 1
        return real_after(t, light=light)
    orch.after = after
    msg = {"e": "bookTicker", "u": 1, "s": sym, "b": "100.1", "B": "5", "a": "100.2", "A": "3", "T": 1, "E": 1}
    for i in range(5):
        msg["u"] = i + 1
        rec = ws_to_rec(json.dumps({"stream": "x", "data": msg}), 10_000 + i, r._seq(), "public")
        r.pipeline.handle(rec)
    assert calls["light"] >= 4 and calls["full"] <= 1           # a message WITH a packet (state change) stays full
    r.recorder.close()


def test_watchdog_captures_the_blocking_code():
    import time
    from data_agent.watchdog import LoopWatchdog
    wd = LoopWatchdog(threshold_ms=300, check_s=0.05)

    def busy_block():
        t = time.monotonic()
        while time.monotonic() - t < 0.8:          # Python code holding the loop (test only)
            sum(range(1000))

    async def go():
        stop = asyncio.Event()
        task = asyncio.create_task(wd.heartbeat(stop))
        await asyncio.sleep(0.15)
        busy_block()
        await asyncio.sleep(0.1)
        stop.set()
        await task
    asyncio.run(go())
    assert wd.captures and any("busy_block" in x for x in wd.captures[-1]["loop_stack"])


def test_backtest_files_parsed_once_until_they_change(tmp_path, monkeypatch):
    """Score refresh used to json-parse every backtest file for every strategy x symbol pair on the event loop
    (measured 1.5-3 s stall every 10 min).  Now: one parse per changed file.  Files here are TEST FIXTURES."""
    import json, os
    from coordinator.agent import StrategyCoordinator as Coordinator
    d = tmp_path / "backtests"
    d.mkdir()
    (d / "a.json").write_text(json.dumps({"id": "a", "finished_ms": 1, "params": {"start_ms": 0, "end_ms": 1},
                                          "per_strategy": {}, "singles": {}}))
    co = Coordinator.__new__(Coordinator)
    co.data_dir = str(tmp_path)
    n = {"loads": 0}
    real = json.load

    def counting(fh, *a, **k):
        n["loads"] += 1
        return real(fh, *a, **k)
    monkeypatch.setattr("coordinator.agent.json.load", counting)
    for _ in range(5):
        co._bt_trades("S1", "BTCUSDT", "v")
    assert n["loads"] == 1
    p = d / "a.json"
    p.write_text(p.read_text() + " ")
    os.utime(p, ns=(1, 10**18))
    co._bt_trades("S1", "BTCUSDT", "v")
    assert n["loads"] == 2
    p.unlink()
    assert co._bt_index() == ([], 0)


def test_engine_clock_never_goes_backwards():
    r, eng = runner_with([("ws", "{}", 9_000, 1, "market")])
    eng.now_ms = 12_000                                   # already reached (a packet with cutoff 12 000 may be frozen)
    assert LiveRunner.engine_clock(r, 15_000) == 12_000   # not 9 000: no CUTOFF_IN_FUTURE for that packet
