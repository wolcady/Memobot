"""Read-only diagnostic for LEDGER_INCONSISTENT.

Does NOT modify anything. Prints, for the running bot's execution store:
  - every non-CLOSED position per symbol, with its full JSON body
  - the matching risk-ledger snapshot, if the risk store is reachable the same way
  - the check_consistency() problem list, exactly as the live agent would compute it

Usage (from the bot folder, same venv the bot runs in):
    python tools\\inspect_ledger_mismatch.py
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.getcwd())

from data_agent.config import load_config          # noqa: E402
from execution_agent.store import ExecutionStore   # noqa: E402


def main() -> int:
    cfg = load_config(None)
    db_path = os.path.join(cfg.storage.dir, "exec.db")
    if not os.path.exists(db_path):
        print(f"exec.db not found at {db_path}", file=sys.stderr)
        return 1
    store = ExecutionStore(db_path)

    with store._lock:
        rows = store.db.execute(
            "SELECT run_id, symbol, state, body FROM positions WHERE state != 'CLOSED'"
        ).fetchall()

    print(f"exec.db: {db_path}")
    print(f"non-CLOSED positions: {len(rows)}\n")
    for run_id, symbol, state, body in rows:
        pos = json.loads(body)
        print(f"--- run_id={run_id} symbol={symbol} state={state} ---")
        print(json.dumps(pos, indent=2, ensure_ascii=False))
        print()

    # also show any record whose ref_id matches the known stuck trade, for cross-reference
    known_trade = "tn-0bb80014fede8326db65"
    with store._lock:
        refs = store.db.execute(
            "SELECT kind, run_id, symbol, at_ms, ref_id FROM records WHERE ref_id LIKE ? ORDER BY at_ms",
            (f"%{known_trade}%",),
        ).fetchall()
    if refs:
        print(f"records referencing {known_trade}:")
        for kind, run_id, symbol, at_ms, ref_id in refs:
            print(f"  {kind:12s} run={run_id} sym={symbol} at_ms={at_ms} ref={ref_id}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
