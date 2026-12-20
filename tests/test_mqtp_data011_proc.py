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
