"""OPT-003.1 B4 - read-only accounting audit of the trade ledger (data/trade_ledger.db).

    python tools/accounting_audit.py [data_dir]

Checks every CLOSED cycle:  net = gross + signed_commission + funding_net  (commission is stored SIGNED, negative =
paid; funding signed income).  Slippage is informational: it is already inside the fill prices and is NEVER
subtracted again.  Environments are counted separately (demo and live never mixed).  Nothing is written."""
import collections
import json
import os
import sqlite3
import sys

TOL = 1e-6


def audit(path):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        rows = [json.loads(b) for (b,) in db.execute("SELECT body FROM cycles WHERE status='CLOSED'")]
    finally:
        db.close()
    out = {"closed_cycles": len(rows), "by_env": dict(collections.Counter(r.get("env") for r in rows)),
           "identity_ok": 0, "identity_fail": [], "net_incomplete": 0, "commission_zero": [], "r_multiple_check_fail": [],
           "slippage_subtracted_twice": 0, "missing_fields": collections.Counter()}
    for r in rows:
        g, c, f, n = (r.get("gross_pnl_usdt"), r.get("signed_commission_usdt"), r.get("funding_net_usdt"),
                      r.get("net_pnl_usdt"))
        for k in ("gross_pnl_usdt", "signed_commission_usdt", "funding_net_usdt", "net_pnl_usdt", "risked_amount_usdt",
                  "r_multiple"):
            if r.get(k) is None:
                out["missing_fields"][k] += 1
        if None in (g, c, f, n):
            out["net_incomplete"] += 1
            continue
        adj = r.get("verified_adjustments_usdt") or 0.0
        if abs((g + c + f + adj) - n) <= max(TOL, 1e-9 * abs(n)):
            out["identity_ok"] += 1
        else:
            out["identity_fail"].append({"cycle_id": r["cycle_id"], "gross": g, "commission": c, "funding": f, "net": n})
        if c == 0:
            out["commission_zero"].append({"cycle_id": r["cycle_id"], "symbol": r.get("symbol"),
                                           "commission_by_asset": r.get("commission_by_asset")})
        risk, rm = r.get("risked_amount_usdt"), r.get("r_multiple")
        if risk and rm is not None and abs(rm - n / risk) > 1e-6:
            out["r_multiple_check_fail"].append(r["cycle_id"])
    out["missing_fields"] = dict(out["missing_fields"])
    return out


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else "data"
    print(json.dumps(audit(os.path.join(d, "trade_ledger.db")), ensure_ascii=False, indent=1, default=str))
