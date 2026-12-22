"""DATA-011 2. dilim adım 2c: GERÇEK işçi süreçleri (spawn) - altın akış süreçlerden geçince paketler birebir aynı,
ayna doluyor, kapanış temiz."""
import copy

import pytest

from data_agent.config import load_config
from data_agent.sharded import ShardedEngine
from data_agent.workerproc import WorkerProxy

from .test_mqtp_data011_shard import SYMS, _by_sym, _run_single, _stream


@pytest.fixture
def proc_engine(tmp_path):
    cfg = load_config(None, {"symbols": SYMS, "storage": {"dir": str(tmp_path)}})
    engines = [WorkerProxy(k, cfg, "LIVE", 0, "TEST", None) for k in range(2)]
    eng = ShardedEngine(cfg, "LIVE", 2, engines=engines)
    yield eng
    eng.shutdown()


def _seed(eng):
    from .helpers import BASE, IV, history
    for s in SYMS:
        eng.seed_closed_candles(s, history(BASE - IV, 100))


def test_packets_through_worker_processes_identical(proc_engine):
    from .helpers import BASE, IV, history
    eng = proc_engine
    _seed(eng)
    stream, end = _stream()
    single = _by_sym(_run_single(stream, end, backfill_done=False))   # history state comes from records only
    pk = []
    for r in stream:
        pk += eng.process(copy.copy(r))
    pk += eng.tick(end)
    got = _by_sym(pk)
    assert set(got) == set(single)
    for s in SYMS:
        assert len(got[s]) == len(single[s])
        for a, b in zip(got[s], single[s]):
            ka = {k for k in a if a.get(k) != b.get(k)}
            assert not ka, (s, ka)
    # the mirror knows every symbol, from the right worker; health comes from the worker
    assert set(eng.syms) == set(SYMS)
    st = eng.syms["SOLUSDT"]
    assert eng.health(st, end)["state"]
    assert all(v["alive"] for v in eng.workers_view())


def test_live_runner_with_worker_processes_backfills_routes_and_shuts_down(tmp_path):
    """Runner (gerçek LiveRunner) process taşımasıyla: REST geçmişi işçiye gider, ayna dolar, eylemler gelir,
    sağlık işçiden okunur, kapanışta süreçler kapanır."""
    import asyncio
    from data_agent.runner import LiveRunner
    from .helpers import BASE, IV, history
    o = {"storage": {"dir": str(tmp_path)}, "news": {"enabled": False}, "archive": {"enabled": False},
         "scanner": {"enabled": False}, "rest": {"retry_base_s": 0.0, "retry_cap_s": 0.0},
         "performance": {"data_workers": 2, "data_worker_transport": "process"}}
    r = LiveRunner(load_config("config.yaml", o))
    try:
        from data_agent.sharded import ShardedEngine
        assert isinstance(r.engine, ShardedEngine) and r.engine.worker_for_conn("market") is not None
        import time
        from data_agent.normalize import Rec
        r.pipeline.restore()                                             # history seeding goes to the workers
        r.engine.seed_closed_candles("BTCUSDT", history(BASE - IV, 50))
        st = r.engine.syms["BTCUSDT"]
        assert len(st.candles) >= 50                                     # keys known in the main process
        r.pipeline.handle(Rec(r._seq(), "binance_usdm_rest", "rest.time", None, BASE + 2,
                              payload={"serverTime": BASE + 2}, payload_text="{}", meta={"send_ms": BASE + 2}))
        time.sleep(0.6)                                                  # one snapshot period
        r.pipeline.tick(BASE + 500)
        assert r.engine.clock_synced                                     # symbol-less record reached worker 0
        r.pipeline.tick(BASE + 1000)
        assert r.engine.health(st, BASE + 1000)["state"]
        assert r.engine.now_ms >= 0
        assert all(v["alive"] for v in r.engine.workers_view())
    finally:
        r.engine.shutdown()
    assert not any(e.proc.is_alive() for e in r.engine.engines)


def test_dead_worker_is_restarted_symbols_down_until_resynced(proc_engine):
    import time
    from data_agent.normalize import Rec
    from .helpers import BASE
    eng = proc_engine
    seen = []
    eng.on_worker_restart = lambda w, syms: seen.append((w, sorted(syms)))
    p = {"serverTime": BASE + 2}
    eng.process(Rec(1, "binance_usdm_rest", "rest.time", None, BASE + 2, payload=p, payload_text="{}",
                    meta={"send_ms": BASE + 2}))
    import json
    sc = {"symbols": {"AAAUSDT": {"market": "scan1-market", "public": "scan1-public"},
                      "BBBUSDT": {"market": "scan1-market", "public": "scan1-public"}}}
    eng.process(Rec(2, "local", "sys.scan_set", None, BASE + 3, payload=sc, payload_text=json.dumps(sc)))
    w1 = eng.engines[1]
    sym = next(s for s, k in eng.assignment.items() if k == 1)
    assert sym in eng.syms
    old_pid = w1.proc.pid
    w1.proc.kill()                                             # SIGKILL / TerminateProcess (Windows)
    w1.proc.join(5)
    assert w1.dead()
    eng.tick(BASE + 10)                                        # ticker notices and restarts
    assert w1.restarts == 1 and w1.proc.pid != old_pid and not w1.dead()
    assert seen and seen[0][0] == 1 and sym in seen[0][1]
    st = eng.health(eng.syms[sym], BASE + 10)["state"]
    assert st in ("DOWN", "WARMING_UP", "NOT_READY", "STALE")      # never shown as ready after a restart
    t0 = eng.syms[sym].snapshot_ms
    time.sleep(1.3)                                             # taranan semboller 1 sn'de bir özetlenir
    eng.tick(BASE + 20)
    assert eng.syms[sym].snapshot_ms > t0                           # the new process reports
    assert eng.workers_view()[1]["restarts"] == 1



def test_worker_incidents_reach_main_for_reports():
    """İşçi düzeninde veri olayları ana sürece (rapor deposuna) ulaşmalı - 21.12 kabul raporunda boş kalmıştı."""
    from types import SimpleNamespace
    from data_agent.workerproc import DataWorker
    from data_agent.sharded import ShardedEngine
    w = DataWorker.__new__(DataWorker)
    inc = {"symbol": "SOLUSDT", "start_ms": 1000, "end_ms": None, "duration_ms": None, "status": "OPEN", "_rest0": 0}
    w.eng = SimpleNamespace(incidents=[inc], INCIDENTS_MAX=300,
                            incidents_view=lambda now, s, n: [{k: v for k, v in x.items() if not k.startswith("_")}
                                                              for x in reversed(w.eng.incidents)][:n])
    rows = w._incidents_changed(2000)
    assert rows and rows[0]["symbol"] == "SOLUSDT" and "_rest0" not in rows[0]
    assert w._incidents_changed(2250) is not None          # açık olay: süre güncel kalsın diye her seferinde
    inc.update(status="RECOVERED", end_ms=3000)
    assert w._incidents_changed(3250)[0]["status"] == "RECOVERED"
    assert w._incidents_changed(3500) is None               # değişmedi: gönderme
    # ana süreç tarafı: vekil son listeyi tutar, cephe işçileri birleştirir
    p1, p2 = WorkerProxy.__new__(WorkerProxy), WorkerProxy.__new__(WorkerProxy)
    p1.incidents_cache = [{"symbol": "SOLUSDT", "start_ms": 1000, "status": "RECOVERED"}]
    p2.incidents_cache = [{"symbol": "XRPUSDT", "start_ms": 2000, "status": "OPEN"}]
    sh = ShardedEngine.__new__(ShardedEngine)
    sh.engines = [p1, p2]
    got = sh.incidents_view(4000, None, 300)
    assert [x["symbol"] for x in got] == ["XRPUSDT", "SOLUSDT"]


def test_dropped_symbols_reach_main_mirror():
    """Tarama-dışı kaldığı için işçide silinen sembol, ana sürecin aynasından (mirror) da düşmeli - yoksa ayna
    sembolü sonsuza kadar bayat tutar (22.12 kabulünde bulunan GC/bellek büyümesinin ikinci ayağı)."""
    import collections

    from data_agent.mirror import EngineMirror

    p = WorkerProxy.__new__(WorkerProxy)
    p.mirror, p.inbox = EngineMirror(), collections.deque()
    p.mirror.apply([{"symbol": "SOLUSDT", "snapshot_ms": 1000}, {"symbol": "BTCUSDT", "snapshot_ms": 1000}])
    snap = {"symbol": "BTCUSDT", "snapshot_ms": 2000}
    p.inbox.append(("snap", [snap], {"dropped": ["SOLUSDT"]}, {"at_ms": 2000}))
    p.drain_inbox()
    assert set(p.mirror.syms) == {"BTCUSDT"} and p.eng_snap["dropped"] == ["SOLUSDT"]
