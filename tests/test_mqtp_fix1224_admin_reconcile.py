"""Regression (24.12.2026): orchestrator.admin's ack-reconciliation/status used to look up the
active STATE_RECONCILIATION_REQUIRED event with st.get(run_id, "event", limit=200), which only
returns the 200 MOST RECENT event-kind rows for the run_id across every event type. On a run_id
with heavy, frequent event traffic (DATA_QUALITY_CHANGED, AGENT_ERROR, ...), a rare
STATE_RECONCILIATION_REQUIRED record falls outside that window and the command silently reports
"no reconciliation request recorded" even though one is active - the exact failure seen live
tonight. Fixed to look up by event type (json_extract), never by recency."""
from __future__ import annotations

import json
from types import SimpleNamespace

from orchestrator import admin
from strategy_agent.store import StrategyStore

RUN_ID = "binance_demo-orchestrator"


def _cfg(tmp_path):
    return SimpleNamespace(storage=SimpleNamespace(dir=str(tmp_path)))


def _seed_busy_run(db_path):
    """A run_id with far more than 200 event-kind rows of OTHER types, all newer than the one
    STATE_RECONCILIATION_REQUIRED event - reproducing the exact silent-miss shape."""
    st = StrategyStore(db_path)
    for i in range(300):
        st.put("event", {"record_id": f"noise-{i}", "run_id": RUN_ID, "at_ms": 1_000_000 + i,
                         "event": "DATA_QUALITY_CHANGED", "symbol": "XRPUSDT"})
    st.put("event", {"record_id": "recon-1", "run_id": RUN_ID, "at_ms": 500_000,   # older than all the noise above
                     "event": "STATE_RECONCILIATION_REQUIRED",
                     "problems": ["open positions before restart ['XRPUSDT'] != restored []"]})
    return st


def test_ack_reconciliation_finds_event_buried_under_high_volume_noise(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(admin, "load_config", lambda path: _cfg(tmp_path))
    _seed_busy_run(str(tmp_path / "orchestrator.db"))

    rc = admin.main(["ack-reconciliation", "--run-id", RUN_ID, "--by", "Mehmet", "--note", "test"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "open positions before restart ['XRPUSDT'] != restored []" in out


def test_status_reports_the_buried_event_too(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(admin, "load_config", lambda path: _cfg(tmp_path))
    _seed_busy_run(str(tmp_path / "orchestrator.db"))

    rc = admin.main(["status", "--run-id", RUN_ID])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert out["last_reconciliation"]["event"] == "STATE_RECONCILIATION_REQUIRED"


def test_ack_reconciliation_still_reports_absence_honestly(tmp_path, monkeypatch, capsys):
    """No STATE_RECONCILIATION_REQUIRED event at all (not just buried) - the honest "none recorded"
    path must still work."""
    monkeypatch.setattr(admin, "load_config", lambda path: _cfg(tmp_path))
    StrategyStore(str(tmp_path / "orchestrator.db"))     # empty db

    rc = admin.main(["ack-reconciliation", "--run-id", RUN_ID, "--by", "Mehmet", "--note", "test"])
    assert rc == 1
