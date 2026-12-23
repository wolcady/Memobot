"""Operator actions for the orchestrator (paper only).

    python -m orchestrator.admin status
    python -m orchestrator.admin ack-reconciliation --by "Ad" --note "inceleme notu"

STATE_RECONCILIATION_REQUIRED is cleared only after an operator has reviewed exactly the listed
problems (the acknowledgement stores them).  Execution ledger inconsistencies cannot be
acknowledged away: they stay blocking until the execution ledger itself is consistent.
Risk locks are never reset here (see risk_agent.admin).

24.12.2026: the lookup used to be ``st.get(run_id, "event", limit=200)`` filtered in Python for
event=="STATE_RECONCILIATION_REQUIRED" - that only returns the 200 MOST RECENT event-kind rows for
the run_id, across every event type.  On a long-running bot, STATE_RECONCILIATION_REQUIRED is rare
next to the far higher-volume event types (DATA_QUALITY_CHANGED, AGENT_ERROR, EXECUTION_EVENT, ...),
so it silently fell outside that window and this command always reported "no reconciliation request
recorded" even with an active, currently-blocking event - with no error, just the wrong answer.
Fixed by querying for the event type directly (via json_extract), not by recency.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

from data_agent.config import load_config
from strategy_agent.store import StrategyStore


def _last_event(st: StrategyStore, run_id: str, event_type: str) -> dict | None:
    """Most recent record of one event type for a run_id, found by type - never by a recency window
    that a high-volume run_id could silently push it out of."""
    rows = st.read_query(
        "SELECT body FROM records WHERE kind='event' AND run_id=? AND json_extract(body,'$.event')=? "
        "ORDER BY at_ms DESC LIMIT 1",
        (run_id, event_type))
    return json.loads(rows[0][0]) if rows else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="orchestrator.admin")
    ap.add_argument("action", choices=["status", "ack-reconciliation"])
    ap.add_argument("--config", default=None)
    ap.add_argument("--run-id", default="paper_realtime-orchestrator")
    ap.add_argument("--by", default="")
    ap.add_argument("--note", default="")
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    os.makedirs(cfg.storage.dir, exist_ok=True)
    st = StrategyStore(os.path.join(cfg.storage.dir, "orchestrator.db"))
    ev = _last_event(st, a.run_id, "STATE_RECONCILIATION_REQUIRED")
    if a.action == "status":
        print(json.dumps({"last_reconciliation": ev,
                          "last_ack": (st.get(a.run_id, "ack", limit=1) or [None])[0]}, indent=2, default=str))
        return 0
    if not a.by or not a.note:
        print("--by and --note are required", file=sys.stderr)
        return 2
    if not ev:
        print("no reconciliation request recorded", file=sys.stderr)
        return 1
    now = int(time.time() * 1000)
    st.put("ack", {"record_id": f"ack-{now}", "run_id": a.run_id, "symbol": None, "at_ms": now, "by": a.by,
                   "note": a.note, "problems": ev["problems"], "record_kind": "ack"})
    print(json.dumps({"acknowledged": ev["problems"]}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
