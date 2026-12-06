"""Operator actions for the orchestrator (paper only).

    python -m orchestrator.admin status
    python -m orchestrator.admin ack-reconciliation --by "Ad" --note "inceleme notu"

STATE_RECONCILIATION_REQUIRED is cleared only after an operator has reviewed exactly the listed
problems (the acknowledgement stores them).  Execution ledger inconsistencies cannot be
acknowledged away: they stay blocking until the execution ledger itself is consistent.
Risk locks are never reset here (see risk_agent.admin).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

from data_agent.config import load_config
from strategy_agent.store import StrategyStore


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
    ev = [r for r in st.get(a.run_id, "event", limit=200) if r.get("event") == "STATE_RECONCILIATION_REQUIRED"]
    if a.action == "status":
        print(json.dumps({"last_reconciliation": ev[0] if ev else None,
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
                   "note": a.note, "problems": ev[0]["problems"], "record_kind": "ack"})
    print(json.dumps({"acknowledged": ev[0]["problems"]}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
