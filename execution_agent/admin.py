"""Operator controls of the execution simulator (paper only).

    python -m execution_agent.admin status
    python -m execution_agent.admin kill-switch on  --by "Ad Soyad" --note "neden"
    python -m execution_agent.admin kill-switch off --by "Ad Soyad" --note "inceleme sonrası"

The kill switch is stored in data/exec.db; a running agent reads it within ~1 s.  Engaged, it
stops new entries and cancels working entry orders; protective stops / targets and closes keep
running.  The agent never engages or releases it by itself, and a restart does not reset it.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

from data_agent.config import load_config

from .store import ExecutionStore


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="execution_agent.admin")
    ap.add_argument("action", choices=["status", "kill-switch"])
    ap.add_argument("value", nargs="?", choices=["on", "off"])
    ap.add_argument("--config", default=None)
    ap.add_argument("--by", default="")
    ap.add_argument("--note", default="")
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    os.makedirs(cfg.storage.dir, exist_ok=True)
    store = ExecutionStore(os.path.join(cfg.storage.dir, "exec.db"))
    if a.action == "status":
        print(json.dumps({"kill_switch": store.control("kill_switch")}, indent=2))
        return 0
    if a.value is None or not a.by or not a.note:
        print("usage: kill-switch on|off --by NAME --note TEXT", file=sys.stderr)
        return 2
    store.set_control("kill_switch", a.value == "on", int(time.time() * 1000), a.by, a.note)
    print(json.dumps({"kill_switch": store.control("kill_switch")}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
