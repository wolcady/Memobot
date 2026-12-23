"""Read-only: finds the orchestrator's run_id(s) with an outstanding STATE_RECONCILIATION_REQUIRED
and prints exactly what it's blocking on, plus the ready-to-run acknowledgement command.

Context (23.12/24.12.2026): after tonight's manual one-off correction of the stuck XRPUSDT
CLOSE_PENDING position (forced to CLOSED - see tools/fix_stuck_xrpusdt_position.py) and the
restart that followed, the orchestrator compared the previous session's saved open-position
list against what was actually restored and found they differ (expected: XRPUSDT was open
before, closed now). That is exactly what STATE_RECONCILIATION_REQUIRED is for - it is a
deliberate fail-closed safety gate (orchestrator/orchestrator.py), not a bug, and it does NOT
clear on its own or on a timer. It only clears once an operator runs
``python -m orchestrator.admin ack-reconciliation`` acknowledging exactly the listed problems
(see orchestrator/admin.py). Per that module's own docstring: an execution-ledger inconsistency
cannot be acknowledged away - only a genuine state-vs-saved-ledger mismatch can be.

v2 (24.12.2026): v1 silently printed nothing when records existed but none matched the
STATE_RECONCILIATION_REQUIRED filter (a `continue` with no diagnostic). This version always
prints what it actually found - counts, run_ids, every event kind/type seen - so a miss is
visible instead of a blank terminal.

Usage (from the bot folder, same venv the bot runs in):
    python tools\\show_reconciliation_detail.py
"""
from __future__ import annotations

import os
import sys
from collections import Counter

sys.path.insert(0, os.getcwd())

from data_agent.config import load_config          # noqa: E402
from strategy_agent.store import StrategyStore     # noqa: E402


def main() -> int:
    cfg = load_config(None)
    db_path = os.path.join(cfg.storage.dir, "orchestrator.db")
    print(f"orchestrator.db path: {db_path}")
    if not os.path.exists(db_path):
        print("  -> does NOT exist.", file=sys.stderr)
        return 1
    print(f"  -> exists, {os.path.getsize(db_path)} bytes")
    st = StrategyStore(db_path)

    total = st.read_query("SELECT COUNT(*) FROM records")[0][0]
    print(f"total rows in records: {total}")
    if total == 0:
        print("database is empty - nothing has been written to it yet.")
        return 0

    by_kind = st.read_query("SELECT kind, COUNT(*) FROM records GROUP BY kind")
    print("rows by kind:", dict(by_kind))

    run_ids = [r[0] for r in st.read_query("SELECT DISTINCT run_id FROM records")]
    print(f"distinct run_ids ({len(run_ids)}): {run_ids}")

    event_rows = st.read_query("SELECT run_id, body FROM records WHERE kind='event'")
    print(f"kind='event' rows: {len(event_rows)}")
    if event_rows:
        import json
        etypes = Counter()
        for rid, body in event_rows:
            d = json.loads(body)
            etypes[(rid, d.get("event"))] += 1
        print("event types seen, per run_id:")
        for (rid, etype), n in sorted(etypes.items()):
            print(f"  {rid} / {etype}: {n}")

    print()
    import json as _json
    found_any = False
    for rid in run_ids:
        # NOTE (24.12.2026 fix): st.get(rid, "event", limit=200) only returns the 200 MOST RECENT
        # event-kind rows for this run_id across every event type. STATE_RECONCILIATION_REQUIRED is
        # rare (3 times total here) next to hundreds of thousands of DATA_QUALITY_CHANGED/AGENT_ERROR/
        # EXECUTION_EVENT rows, so it never made it into that window - that was the silent-miss bug.
        # Query the table directly instead, filtered by event type, not by recency.
        rows = st.read_query(
            "SELECT body FROM records WHERE kind='event' AND run_id=? AND body LIKE '%STATE_RECONCILIATION_REQUIRED%' "
            "ORDER BY at_ms DESC",
            (rid,),
        )
        evs = [_json.loads(r[0]) for r in rows]
        evs = [e for e in evs if e.get("event") == "STATE_RECONCILIATION_REQUIRED"]
        if not evs:
            continue
        found_any = True
        last = evs[0]
        ack_rows = st.read_query(
            "SELECT body FROM records WHERE kind='ack' AND run_id=? ORDER BY at_ms DESC LIMIT 1", (rid,))
        acks = [_json.loads(r[0]) for r in ack_rows]
        acked = bool(acks) and acks[0].get("problems") == last["problems"]
        print(f"=== run_id: {rid} ===")
        print(f"last STATE_RECONCILIATION_REQUIRED at_ms={last['at_ms']}, already acknowledged: {acked}")
        print("problems:")
        for p in last["problems"]:
            print(f"  - {p}")
        if not acked:
            print()
            print("If the problems above are exactly the expected ones (and nothing else), acknowledge with:")
            print(f'  python -m orchestrator.admin ack-reconciliation --run-id "{rid}" --by "YOUR NAME" '
                  f'--note "XRPUSDT CLOSE_PENDING manually corrected to CLOSED before this restart (23.12.2026); '
                  f'expected open-position-list mismatch"')
        print()
    if not found_any:
        print("no STATE_RECONCILIATION_REQUIRED event found for any run_id (see the breakdown above).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
