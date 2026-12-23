"""Read-only: prints the full detail (blocker code list) of the most recent
BINANCE_DEMO_NOT_READY warning record, which the UI currently only shows as a
bare code with no detail.

Usage (from the bot folder, same venv the bot runs in):
    python tools\\show_demo_not_ready_detail.py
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
            "SELECT body FROM records WHERE kind='warning' ORDER BY at_ms DESC, rowid DESC LIMIT 400"
        ).fetchall()

    shown = 0
    for (body,) in rows:
        rec = json.loads(body)
        if rec.get("code") == "BINANCE_DEMO_NOT_READY":
            print(json.dumps(rec, indent=2, ensure_ascii=False))
            print()
            shown += 1
            if shown >= 5:
                break
    if not shown:
        print("no BINANCE_DEMO_NOT_READY warning record found in the last 400 warnings.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
