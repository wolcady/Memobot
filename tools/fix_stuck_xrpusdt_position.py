"""One-off manual ledger correction for the stuck XRPUSDT CLOSE_PENDING position.

Context (23.12.2026): position_id 0d6b0390a282032690b0c56c (run_id
binance_demo-exec-77d7bde58a1770cf) was manually closed from the UI
(exit_reason=MANUAL_CLOSE) but the exit/fill confirmation was never recorded
locally - exit_fill_ids stayed empty, avg_exit/closed_ms stayed null, and the
position never left CLOSE_PENDING. The user confirmed Binance shows no open
XRPUSDT position (it IS closed on the exchange); the bot UI still shows it
open because of this stuck local record. The risk ledger already dropped it,
which is exactly the cross-ledger mismatch behind the LEDGER_INCONSISTENT
warning.

This script does NOT invent an exit price, fee, or realized PnL - those were
never confirmed, so fabricating them would misrepresent the paper-trading
history. It only forces the bookkeeping fields needed to make the position
internally consistent and out of the open set:
  state:      CLOSE_PENDING -> CLOSED
  qty:        796.0 -> 0.0        (check_consistency: "CLOSED with quantity")
  closed_ms:  null -> manual_close.requested_ms (the known close intent time)
and adds a "manual_correction" key documenting what was changed and why, so
the record stays auditable. avg_exit / exit_qty / exit_fill_ids / gross_realized
are left exactly as they were (null / 0.0 / [] ) - i.e. explicitly "unknown",
not a guess.

MUST be run while the bot process is STOPPED (so it can't overwrite this
change from its in-memory copy on its next write), then restart the bot.

Usage (from the bot folder, same venv the bot runs in):
    python tools\\fix_stuck_xrpusdt_position.py            # dry run, prints the diff
    python tools\\fix_stuck_xrpusdt_position.py --apply     # writes the fix
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import time

sys.path.insert(0, os.getcwd())

from data_agent.config import load_config          # noqa: E402
from execution_agent.store import ExecutionStore   # noqa: E402

POSITION_ID = "0d6b0390a282032690b0c56c"
RUN_ID = "binance_demo-exec-77d7bde58a1770cf"
SYMBOL = "XRPUSDT"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="write the fix (default: dry run only)")
    a = ap.parse_args()

    cfg = load_config(None)
    db_path = os.path.join(cfg.storage.dir, "exec.db")
    if not os.path.exists(db_path):
        print(f"exec.db not found at {db_path}", file=sys.stderr)
        return 1
    store = ExecutionStore(db_path)

    with store._lock:
        row = store.db.execute(
            "SELECT body FROM positions WHERE position_id=? AND run_id=? AND symbol=?",
            (POSITION_ID, RUN_ID, SYMBOL),
        ).fetchone()
    if row is None:
        print("position not found - already fixed, or ids changed since diagnosis. "
              "Re-run tools\\inspect_ledger_mismatch.py first.", file=sys.stderr)
        return 1

    pos = json.loads(row[0])
    if pos["state"] == "CLOSED":
        print("position is already CLOSED - nothing to do.")
        return 0

    before = copy.deepcopy(pos)
    pos["state"] = "CLOSED"
    pos["qty"] = 0.0
    pos["closed_ms"] = pos.get("manual_close", {}).get("requested_ms") or int(time.time() * 1000)
    pos["manual_correction"] = {
        "at_ms": int(time.time() * 1000),
        "reason": ("execution ledger stuck in CLOSE_PENDING with no exit/fill confirmation ever "
                   "recorded; Binance confirmed (23.12.2026, user check) the position is actually "
                   "closed; risk ledger had already dropped it (LEDGER_INCONSISTENT). State forced "
                   "to CLOSED and qty to 0 to resolve the cross-ledger mismatch. Exit price, fees "
                   "and realized PnL are intentionally left as they were (unknown) - not estimated."),
        "tool": "tools/fix_stuck_xrpusdt_position.py",
    }

    print("BEFORE:")
    print(json.dumps({k: before[k] for k in ("state", "qty", "closed_ms")}, indent=2))
    print("AFTER:")
    print(json.dumps({k: pos[k] for k in ("state", "qty", "closed_ms", "manual_correction")}, indent=2))

    if not a.apply:
        print("\nDry run only - nothing written. Re-run with --apply to write this fix.")
        return 0

    store.commit(positions=[pos])
    print("\nWritten. Restart the bot now; LEDGER_INCONSISTENT should clear within the next "
          "15s recheck (or immediately at startup).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
