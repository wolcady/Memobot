"""OPT-003.1 B4 - the accounting audit detects a broken net PnL identity and never mixes environments."""
import json
import sqlite3
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import accounting_audit as A  # noqa: E402


def test_identity_check(tmp_path):
    p = tmp_path / "l.db"
    db = sqlite3.connect(p)
    db.execute("CREATE TABLE cycles (cycle_id TEXT, status TEXT, body TEXT)")
    good = {"cycle_id": "a", "env": "BINANCE_DEMO", "gross_pnl_usdt": 10.0, "signed_commission_usdt": -0.5,
            "funding_net_usdt": 0.2, "net_pnl_usdt": 9.7, "risked_amount_usdt": 5.0, "r_multiple": 1.94}
    bad = {**good, "cycle_id": "b", "net_pnl_usdt": 9.0, "env": "BINANCE_LIVE"}
    for r in (good, bad):
        db.execute("INSERT INTO cycles VALUES (?,?,?)", (r["cycle_id"], "CLOSED", json.dumps(r)))
    db.commit()
    db.close()
    out = A.audit(str(p))
    assert out["identity_ok"] == 1 and out["identity_fail"][0]["cycle_id"] == "b"
    assert out["by_env"] == {"BINANCE_DEMO": 1, "BINANCE_LIVE": 1}
