"""DATA-011 2. dilim adım 2: ShardedEngine cephesi - runner/pipeline arayüzü, tarayıcı ataması, yayılan alanlar.
(Tüm test paketi ayrıca MEMOBOT_DATA_WORKERS=3 ile cephe üzerinden koşar: CI işi.)"""
import json

from data_agent.config import load_config
from data_agent.normalize import Rec
from data_agent.sharded import ShardedEngine, make_engine


def _cfg(**perf):
    return load_config(None, {"symbols": ["BTCUSDT", "ETHUSDT"], "performance": perf})


def _scan(eng, syms, t=1):
    p = {"symbols": {s: {"market": f"scan{i % 2 + 1}-market", "public": f"scan{i % 2 + 1}-public"}
                     for i, s in enumerate(syms)}}
    return eng.process(Rec(1, "local", "sys.scan_set", None, t, payload=p, payload_text=json.dumps(p)))


def test_factory_default_is_single_engine():
    from data_agent.engine import Engine
    assert type(make_engine(_cfg(data_workers=0), "LIVE")) is Engine
    assert type(make_engine(_cfg(data_workers=3), "REPLAY")) is Engine          # replay/backtest unchanged
    assert isinstance(make_engine(_cfg(data_workers=3), "LIVE"), ShardedEngine)


def test_core_on_worker0_scanned_spread_and_never_duplicated():
    e = ShardedEngine(_cfg(), "LIVE", 3)
    _scan(e, ["A", "B", "C", "D"])
    assert e.assignment["BTCUSDT"] == e.assignment["ETHUSDT"] == 0
    assert sorted(e.assignment[s] for s in "ABCD") == [1, 1, 2, 2]
    owners = {s: [w for w, x in enumerate(e.engines) if s in x.syms] for s in ["BTCUSDT", "ETHUSDT", *"ABCD"]}
    assert all(len(v) == 1 for v in owners.values()), owners                    # every symbol in exactly one engine
    assert set(e.syms) == set(owners)
    _scan(e, ["A", "B"])                                                          # C, D leave: inactive, not moved
    assert not e.syms["C"].scan_active and e.assignment["C"] == owners["C"][0]


def test_broadcast_attrs_and_merged_views():
    e = ShardedEngine(_cfg(), "LIVE", 2)
    _scan(e, ["A"])
    e.weight_limit = 777
    assert all(x.weight_limit == 777 for x in e.engines)
    assert "scan1-market" in e.conn_state and "market" in e.conn_state
    assert e.health(e.syms["A"], 10)["state"]
