"""MQTP DATA-012: sağlık özeti - eşikler, UNKNOWN genel durumu bozmaz, disk yokluğu, saat belirsizliği."""
from types import SimpleNamespace as NS

from memobot import health as H


def _t(p95, n=10):
    return {"count": n, "p95_recent_ms": p95}


def test_clock_uses_rtt_uncertainty():
    eng = NS(clock_synced=True, clock_offset_ms=1200, rtt_ms=900)
    assert H.clock(eng, 1000)["state"] == "WARN"                 # 1200 - 450 < 1000: maybe fine, flagged only
    eng.clock_offset_ms = 1600
    assert H.clock(eng, 1000)["state"] == "FAIL"
    eng.clock_offset_ms, eng.rtt_ms = 30, 20
    assert H.clock(eng, 1000)["state"] == "OK"
    assert H.clock(NS(clock_synced=False), 1000)["state"] == "UNKNOWN"


def test_latency_thresholds_are_the_data001_acceptance():
    ok = {"packet_to_decision": _t(300), "kline_to_decision": _t(2500), "bar_close_to_decision": _t(5000),
          "bar_close_to_kline": _t(2600)}
    assert H.latency(ok)["state"] == "OK"                  # Binance's own close delay does not fail acceptance
    assert "Binance kapanış gecikmesi" in H.latency(ok)["detail"]
    assert H.latency({**ok, "packet_to_decision": _t(1200)})["state"] == "WARN"
    assert H.latency({**ok, "kline_to_decision": _t(3100)})["state"] == "WARN"
    assert H.latency({})["state"] == "UNKNOWN"


def test_connections_core_down_fails_scan_down_warns():
    up = {"state": "up"}
    assert H.connections([{"conn": "market", **up}, {"conn": "public", **up}])["state"] == "OK"
    assert H.connections([{"conn": "market", "state": "down"}, {"conn": "public", **up}])["state"] == "FAIL"
    assert H.connections([{"conn": "market", **up}, {"conn": "scan0-market", "state": "down"}])["state"] == "WARN"


def test_reconcile_needs_enough_bars():
    assert H.reconcile({"MATCH": 10, "MISMATCH": 0, "match_ratio": 1.0})["state"] == "UNKNOWN"
    assert H.reconcile({"MATCH": 998, "MISMATCH": 2, "match_ratio": 0.998})["state"] == "WARN"
    assert H.reconcile({"MATCH": 1000, "MISMATCH": 0, "match_ratio": 1.0})["state"] == "OK"


def test_disks_missing_backup_warns_missing_live_fails(tmp_path):
    r = {c["name"]: c["state"] for c in H.disks({"canlı veri": str(tmp_path), "yedek": str(tmp_path / "yok")})}
    assert r["disk: yedek"] == "WARN" and r["disk: canlı veri"] in ("OK", "WARN", "FAIL")
    assert H.disks({"canlı veri": str(tmp_path / "yok")})[0]["state"] == "FAIL"


def test_overall_is_worst_and_unknown_does_not_degrade(tmp_path):
    cfg = NS(clock=NS(max_skew_ms=1000), storage=NS(dir=str(tmp_path), raw_cold_dir=None, backup_dir=None))
    eng = NS(clock_synced=False)
    m = {"websocket": [{"conn": "market", "state": "up"}, {"conn": "public", "state": "up"}],
         "summary": {"loop_lag": _t(20), "gc_gen2_pause": {"max_ms": 100}}, "coverage": {"symbols": 2},
         "latency": {}, "eventbus": {"published": 5, "subscribers": []}}
    h = H.health(m, eng, cfg)
    states = {c["name"]: c["state"] for c in h["checks"]}
    assert states["saat (Binance)"] == "UNKNOWN"
    assert h["state"] in ("OK", "WARN")                    # disk free of the CI box decides OK/WARN, never UNKNOWN
    m["websocket"][0]["state"] = "down"
    assert H.health(m, eng, cfg)["state"] == "FAIL"


def test_health_on_real_metrics_of_a_fresh_engine(tmp_path):
    from data_agent.config import load_config
    from data_agent.engine import Engine
    from memobot.metrics_view import system_metrics
    from strategy_agent.suite.settings import SettingsStore
    cfg = load_config("config.yaml", {"storage": {"dir": str(tmp_path)}})
    eng = Engine(cfg)
    ctx = NS(engine=eng, orchestrator=None, strategy=None, scan=None, settings=SettingsStore(str(tmp_path / "s.json")),
             runner=None)
    h = H.health(system_metrics(ctx, 10**13), eng, cfg)
    names = [c["name"] for c in h["checks"]]
    assert "saat (Binance)" in names and "karar gecikmesi" in names and h["state"] in ("OK", "WARN", "FAIL")


def test_workers_check():
    assert H.workers(None)["state"] == "UNKNOWN"
    ok = [{"worker": 0, "alive": True, "restarts": 0, "reply_timeouts": 0, "heartbeat": {"rss_mb": 300}}]
    assert H.workers(ok)["state"] == "OK"
    assert H.workers([{**ok[0], "restarts": 1}])["state"] == "WARN"
    assert H.workers([{**ok[0], "alive": False}])["state"] == "FAIL"
