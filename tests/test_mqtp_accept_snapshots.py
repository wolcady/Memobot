"""DATA-001 kabul ölçümleri diske: bot kapansa da rapor aracı son görüntüden değerlendirir (21.12 kabulü bot kapanınca
ölçümler kaybolmuştu)."""
import json
from types import SimpleNamespace as NS

from reports import diagnostic as G
from reports.store import ReportStore


def _ctx(tmp_path):
    from data_agent.config import load_config
    from data_agent.engine import Engine
    from strategy_agent.suite.settings import SettingsStore
    cfg = load_config("config.yaml", {"storage": {"dir": str(tmp_path)}})
    return NS(engine=Engine(cfg), orchestrator=None, strategy=None, scan=None, cfg=cfg,
              settings=SettingsStore(str(tmp_path / "s.json")), runner=None)


def test_acceptance_snapshot_on_real_metrics(tmp_path):
    snap = G.acceptance_snapshot(_ctx(tmp_path), 10**13)
    assert set(G.ACCEPT_KEYS) <= set(snap)
    assert snap["health"].get("checks"), snap["health"]
    json.dumps(snap, default=str)                          # diske yazılabilir


def test_store_keeps_last_and_coverage(tmp_path):
    st = ReportStore(str(tmp_path / "r.db"))
    st.put_accept(1_000, 500, {"latency": {"a": 1}})
    st.put_accept(301_000, 500, {"latency": {"a": 2}})
    last = st.last_accept()
    assert last["latency"] == {"a": 2} and last["first_at_ms"] == 1_000 and last["snapshots"] == 2
    st.put_accept(400_000, 390_000, {"latency": {"a": 3}})   # yeni süreç: kapsam yalnız onun görüntüleri
    last = st.last_accept()
    assert last["process_started_ms"] == 390_000 and last["snapshots"] == 1
    st.prune(0, 350_000)
    assert st.last_accept()["at_ms"] == 400_000
    st.prune(0, 500_000)
    assert st.last_accept() is None


def test_service_tick_accept_writes_and_never_raises(tmp_path, monkeypatch):
    from reports.service import ReportService
    st = ReportStore(str(tmp_path / "r.db"))
    svc = ReportService(_ctx(tmp_path), st, clock=lambda: 10**13)
    assert svc.tick_accept() is not None and st.last_accept()["at_ms"] == 10**13

    def boom(ctx, t):
        raise RuntimeError("x")
    monkeypatch.setattr(G, "acceptance_snapshot", boom)
    assert svc.tick_accept(10**13 + 1) is None              # hata: botu durdurmaz, eski kayıt kalır
    assert st.last_accept()["at_ms"] == 10**13


def test_report_tool_falls_back_to_stored_when_bot_closed(tmp_path):
    from tools import data001_report as R
    st = ReportStore(str(tmp_path / "reports.db"))
    st.put_accept(1_000_000, 400_000, {"latency": {"kline_to_decision": {"p95": 900}}, "ws_disconnects": []})
    st.db.close()
    out = tmp_path / "rep.json"
    R.main(["--data", str(tmp_path), "--url", "http://127.0.0.1:1", "--out", str(out)])
    rep = json.loads(out.read_text(encoding="utf-8"))
    assert "error" in rep["metrics"]
    ms = rep["metrics_stored"]
    assert ms["source"] == "reports.db" and ms["covered_s"] == 600.0
    assert ms["latency"]["kline_to_decision"]["p95"] == 900
