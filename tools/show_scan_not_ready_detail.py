"""Read-only: hits the bot's own local API (same one the dashboard uses) to find exactly which
scanned symbols are behind SCAN_NOT_READY_N_OF_M and why, instead of guessing from the aggregate
count. Per-symbol data_quality/scan state lives only in the running process's memory (not in any
sqlite file), so this is the only way to see it live.

Usage (from the bot folder, bot must be running):
    python tools\\show_scan_not_ready_detail.py
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request

sys.path.insert(0, os.getcwd())

from data_agent.config import load_config          # noqa: E402


def main() -> int:
    cfg = load_config(None)
    host = getattr(cfg.server, "host", "127.0.0.1")
    port = getattr(cfg.server, "port", 8787)
    url = f"http://{host}:{port}/api/orchestrator/state"
    print(f"GET {url}")
    with urllib.request.urlopen(url, timeout=10) as r:
        state = json.loads(r.read())

    syms = state.get("symbols") or {}
    scanned = {s: v for s, v in syms.items() if v.get("scan") and v.get("scan_active")}
    bad = {s: v for s, v in scanned.items() if v.get("data_quality") not in ("READY", "DEGRADED")}

    print(f"\nscanned (scan=true, scan_active=true): {len(scanned)}")
    print(f"not READY/DEGRADED: {len(bad)}\n")
    if not bad:
        print("none - the aggregate count must have just cleared.")
        return 0

    from collections import Counter
    by_quality = Counter(v.get("data_quality") for v in bad.values())
    print("breakdown by data_quality:", dict(by_quality))

    by_reason = Counter()
    for v in bad.values():
        for r in v.get("data_reasons") or []:
            by_reason[r] += 1
    print("breakdown by reason code:", dict(by_reason))

    print("\nper-symbol detail:")
    for s, v in sorted(bad.items()):
        print(f"  {s}: quality={v.get('data_quality')} reasons={v.get('data_reasons')} "
              f"step={v.get('current_step')} counters={v.get('counters')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
