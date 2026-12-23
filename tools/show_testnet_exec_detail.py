"""Read-only: inspects the live TestnetExecutor state from data/testnet_exec.db to explain two
entry-gate codes seen in the BINANCE_DEMO_NOT_READY detail (24.12.2026):

  EXCHANGE_RECONCILIATION_PENDING  -> self.reconciled_ms is still None: the one-time post-start
                                      reconciliation (binance_link/testnet_exec.py:reconcile())
                                      has not completed yet. It only runs once manage_blockers()
                                      (a simpler link-level check) is clear, and only from the
                                      poll loop every POLL_S / up to 10s. If it keeps failing it
                                      logs a "RECONCILE_ERROR" row every attempt - this script
                                      shows the most recent ones so that is visible either way.
  UNPROTECTED_POSITION:<symbol>    -> that symbol has an OPEN/CLOSING trade whose protective stop
                                      is not yet verified (state UNPROTECTED or UNVERIFIED) on the
                                      exchange. This can be a brief in-flight window right after a
                                      restart (protection re-verifies on the next poll) or a real
                                      problem; this script prints the current protection state and
                                      timestamps so you can tell which.

Usage (from the bot folder, same venv the bot runs in):
    python tools\\show_testnet_exec_detail.py
"""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.getcwd())

from data_agent.config import load_config          # noqa: E402
from strategy_agent.store import StrategyStore     # noqa: E402


def main() -> int:
    cfg = load_config(None)
    db_path = os.path.join(cfg.storage.dir, "testnet_exec.db")
    print(f"testnet_exec.db path: {db_path}")
    if not os.path.exists(db_path):
        print("  -> does NOT exist.", file=sys.stderr)
        return 1
    print(f"  -> exists, {os.path.getsize(db_path)} bytes")
    st = StrategyStore(db_path)

    print("\n--- most recent tn_order log rows (last 25) ---")
    rows = st.read_query(
        "SELECT body FROM records WHERE kind='tn_order' ORDER BY at_ms DESC LIMIT 25")
    for (body,) in reversed(rows):
        d = json.loads(body)
        print(f"  [{d.get('at_ms')}] {d.get('step')}: {str(d.get('detail'))[:160]}"
              + (f"  (symbol={d['symbol']})" if d.get("symbol") else ""))

    print("\n--- RECONCILE / RECONCILE_ERROR / POLL_LOOP_ERROR rows (last 10 each) ---")
    for step in ("RECONCILE", "RECONCILE_ERROR", "POLL_LOOP_ERROR"):
        rows = st.read_query(
            "SELECT body FROM records WHERE kind='tn_order' AND body LIKE ? ORDER BY at_ms DESC LIMIT 10",
            (f'%"step": "{step}"%',))
        print(f"{step}: {len(rows)} shown")
        for (body,) in rows:
            d = json.loads(body)
            print(f"  [{d.get('at_ms')}] {str(d.get('detail'))[:200]}")

    print("\n--- latest version of every open (non-CLOSED) tn_trade ---")
    rows = st.read_query(
        "SELECT ref_id, body FROM records WHERE kind='tn_trade' ORDER BY ref_id, at_ms")
    latest: dict[str, dict] = {}
    for ref_id, body in rows:
        latest[ref_id] = json.loads(body)      # relies on ascending at_ms order: last write wins per ref_id
    open_trades = [t for t in latest.values() if t.get("state") in ("OPEN", "CLOSING", "SENDING")]
    if not open_trades:
        print("  (none)")
    for t in open_trades:
        print(f"  {t.get('symbol')}: state={t.get('state')} trade_id={t.get('trade_id')}")
        print(f"    protection: {json.dumps(t.get('protection'), default=str)}")
        print(f"    updated_ms={t.get('updated_ms')} created_ms={t.get('created_ms')}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
