"""Manual review actions on the risk ledger (paper account only).

    python -m risk_agent.admin reset-lock --reviewer "Ad Soyad" --note "inceleme notu" [--config config.yaml]
    python -m risk_agent.admin cash-flow --amount 500 --note "paper deposit"
    python -m risk_agent.admin status

The cumulative drawdown lock is opened ONLY here (when risk.manual_reset_enabled is true);
a new day, a restart or a reconnect never opens it.  Every action is recorded.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

from data_agent.config import load_config
from strategy_agent.store import StrategyStore

from .manager import RiskManager


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="risk_agent.admin")
    ap.add_argument("action", choices=["reset-lock", "cash-flow", "status"])
    ap.add_argument("--config", default=None)
    ap.add_argument("--reviewer", default="")
    ap.add_argument("--note", default="")
    ap.add_argument("--amount", type=float, default=None)
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    os.makedirs(cfg.storage.dir, exist_ok=True)
    store = StrategyStore(os.path.join(cfg.storage.dir, "risk.db"))
    rm = RiskManager(cfg, "LIVE", store=store)
    now = int(time.time() * 1000)
    if a.action == "status":
        print(json.dumps(rm.view(now), indent=2, default=str))
        return 0
    if a.action == "reset-lock":
        if not a.reviewer or not a.note:
            print("reviewer and note are required", file=sys.stderr)
            return 2
        recs = rm.manual_reset(a.reviewer, a.note, now)
        print(json.dumps({"done": bool(recs), "detail": "lock reset recorded" if recs else
                          "nothing reset (no lock, manual reset disabled, or equity unknown without live prices)"}))
        return 0 if recs else 1
    if a.amount is None or a.amount == 0:
        print("--amount required", file=sys.stderr)
        return 2
    rm.cash_flow(a.amount, now, a.note)
    print(json.dumps({"done": True, "amount": a.amount}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
