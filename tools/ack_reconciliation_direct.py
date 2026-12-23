"""One-off: writes the STATE_RECONCILIATION_REQUIRED acknowledgement directly, bypassing the
``python -m orchestrator.admin ack-reconciliation`` command, which has a bug (24.12.2026): it reads
``st.get(run_id, "event", limit=200)`` which only returns the 200 MOST RECENT event-kind rows for
the run_id, across every event type. STATE_RECONCILIATION_REQUIRED is rare (a handful of times
ever) next to hundreds of thousands of DATA_QUALITY_CHANGED/AGENT_ERROR/EXECUTION_EVENT rows for
the same run_id, so on a long-running bot it never falls inside that window - the admin command
reports "no reconciliation request recorded" even when one is active. (The proper fix - querying
by event type instead of recency - is being prepared separately, tested, and will only merge to
mqtp with explicit approval, per standing protocol; this script does NOT touch that.)

This script does exactly what the admin command would have done once it found the event: writes
one "ack" record with the same shape (record_id, run_id, symbol, at_ms, by, note, problems,
record_kind), using the real STATE_RECONCILIATION_REQUIRED event found by direct SQL lookup
instead of the buggy limit=200 fetch. Default is dry-run; pass --apply to actually write.

Usage (from the bot folder, same venv the bot runs in):
    python tools\\ack_reconciliation_direct.py --by "Mehmet" --note "..." [--run-id binance_demo-orchestrator] [--apply]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.getcwd())

from data_agent.config import load_config          # noqa: E402
from strategy_agent.store import StrategyStore     # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", default="binance_demo-orchestrator")
    ap.add_argument("--by", required=True)
    ap.add_argument("--note", required=True)
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()

    cfg = load_config(None)
    db_path = os.path.join(cfg.storage.dir, "orchestrator.db")
    st = StrategyStore(db_path)

    rows = st.read_query(
        "SELECT body FROM records WHERE kind='event' AND run_id=? AND body LIKE '%STATE_RECONCILIATION_REQUIRED%' "
        "ORDER BY at_ms DESC",
        (a.run_id,),
    )
    evs = [json.loads(r[0]) for r in rows]
    evs = [e for e in evs if e.get("event") == "STATE_RECONCILIATION_REQUIRED"]
    if not evs:
        print(f"no STATE_RECONCILIATION_REQUIRED event found for run_id={a.run_id!r}", file=sys.stderr)
        return 1
    last = evs[0]

    ack_rows = st.read_query(
        "SELECT body FROM records WHERE kind='ack' AND run_id=? ORDER BY at_ms DESC LIMIT 1", (a.run_id,))
    if ack_rows:
        existing = json.loads(ack_rows[0][0])
        if existing.get("problems") == last["problems"]:
            print("already acknowledged - nothing to do. existing ack:")
            print(json.dumps(existing, indent=2, default=str))
            return 0

    print(f"will acknowledge, for run_id={a.run_id!r}, by={a.by!r}:")
    print("problems:")
    for p in last["problems"]:
        print(f"  - {p}")

    if not a.apply:
        print("\n(dry-run - pass --apply to actually write the ack record)")
        return 0

    now = int(time.time() * 1000)
    rec = {"record_id": f"ack-{now}", "run_id": a.run_id, "symbol": None, "at_ms": now, "by": a.by,
           "note": a.note, "problems": last["problems"], "record_kind": "ack"}
    st.put("ack", rec)
    print("\nacknowledged:")
    print(json.dumps({"acknowledged": last["problems"]}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
