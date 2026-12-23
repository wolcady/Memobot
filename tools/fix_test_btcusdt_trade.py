"""One-off: fixes the one field that crashes reconcile() for the leftover test BTCUSDT trade in
data/testnet_exec.db (24.12.2026).

Root cause (confirmed by reading the code, not guessed): this trade (trade_id starting "test-",
almost certainly created by tonight's connectivity test order) was saved with created_ms=None and
no opened_ms. Every reconcile() attempt reaches binance_link/testnet_exec.py:_exit_fills() ->
_trades_of(..., start_ms=tr.get("opened_ms") or tr.get("created_ms")), where start_ms ends up None,
and _trades_of does `"startTime": int(start_ms)` -> TypeError: int() argument must be ... not
'NoneType'. That crash is caught by the poll loop, logged as RECONCILE_ERROR, and reconcile()
never reaches the line that sets self.reconciled_ms - so EXCHANGE_RECONCILIATION_PENDING never
clears, and because this same trade is state=CLOSING with protection=null, it also blocks entries
as UNPROTECTED_POSITION:BTCUSDT.

The user confirmed Binance Demo shows no open BTCUSDT position right now, so this trade is a local
bookkeeping leftover, not a real position - there is nothing on the exchange to protect or lose.

This script does NOT force the trade to CLOSED by hand (that would skip the bot's own exchange
verification / protective-order cleanup in _finish()). It only patches the one broken field
(created_ms) with a real timestamp (the trade's own last updated_ms, which is a safe stand-in -
it only needs to be a valid past timestamp within Binance's query window, not exact), as a new
version of the record. Once the bot is restarted, its own reconcile() will run normally: it will
itself query Binance, see BTCUSDT flat, and close this trade out through the real, verified code
path (same as it would for any ordinary trade) - no exchange action is taken by this script.

Default is dry-run; pass --apply to actually write. A restart of the bot is required afterward for
the in-memory trade (loaded once at startup) to pick up the fix.

Usage (from the bot folder, same venv the bot runs in):
    python tools\\fix_test_btcusdt_trade.py [--apply]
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

TRADE_ID = "test-8fd24fba34ff07e4"
SYMBOL = "BTCUSDT"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    a = ap.parse_args()

    cfg = load_config(None)
    db_path = os.path.join(cfg.storage.dir, "testnet_exec.db")
    st = StrategyStore(db_path)

    rows = st.read_query(
        "SELECT body FROM records WHERE kind='tn_trade' AND ref_id=? ORDER BY at_ms ASC", (TRADE_ID,))
    if not rows:
        print(f"no tn_trade records found for trade_id={TRADE_ID!r}", file=sys.stderr)
        return 1
    versions = [json.loads(r[0]) for r in rows]
    tr = versions[-1]   # latest version (ascending at_ms, so last write wins)

    if tr.get("symbol") != SYMBOL:
        print(f"WARNING: expected symbol {SYMBOL}, found {tr.get('symbol')!r} - stopping, check manually",
              file=sys.stderr)
        return 1
    if tr.get("created_ms") is not None:
        print("created_ms is already set - nothing to fix. current record:")
        print(json.dumps(tr, indent=2, default=str))
        return 0

    stand_in_created_ms = tr.get("opened_ms") or tr.get("updated_ms") or int(time.time() * 1000)
    new_version = (tr.get("version") or 0) + 1

    print(f"trade_id: {TRADE_ID}  symbol: {tr.get('symbol')}  state: {tr.get('state')}")
    print(f"current created_ms: {tr.get('created_ms')!r}, opened_ms: {tr.get('opened_ms')!r}")
    print(f"will set created_ms = {stand_in_created_ms} (from updated_ms/opened_ms, a safe past timestamp)")
    print(f"new version: {new_version}")

    if not a.apply:
        print("\n(dry-run - pass --apply to actually write the fix)")
        return 0

    new_tr = {**tr, "created_ms": stand_in_created_ms, "version": new_version,
              "manual_correction": {
                  "at_ms": int(time.time() * 1000),
                  "by": "tools/fix_test_btcusdt_trade.py",
                  "reason": "created_ms was None, crashing reconcile()._exit_fills()._trades_of() with "
                            "'int() argument ... not NoneType' on every attempt (see RECONCILE_ERROR log rows); "
                            "set to a safe past timestamp so the bot's own reconcile() can finish normally. "
                            "No exchange action taken here; user confirmed Binance shows no open BTCUSDT position.",
                  "old_created_ms": tr.get("created_ms")}}
    now = int(time.time() * 1000)
    rec = {**new_tr, "record_id": f"{TRADE_ID}:{new_version}", "ref_id": TRADE_ID, "at_ms": now,
           "record_kind": "tn_trade", "mode": "BINANCE_DEMO",
           "label": "BINANCE DEMO — gerçek bakiye veya gerçek para değildir"}
    st.put("tn_trade", rec, run_id="testnet")
    print("\nwritten. restart the bot for this to take effect (trades are loaded into memory at startup).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
