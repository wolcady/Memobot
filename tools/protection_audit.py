"""OPT-003.1 A1 - read-only protection latency audit on the Binance Demo adapter records (sends nothing).

    python tools/protection_audit.py [data_dir]
"""
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from binance_link.protection_metrics import latency_report  # noqa: E402


def load(data_dir):
    db = sqlite3.connect(f"file:{os.path.join(data_dir, 'testnet_exec.db')}?mode=ro", uri=True)
    try:
        tr = {}
        for rid, body in db.execute("SELECT ref_id, body FROM records WHERE kind='tn_trade' ORDER BY rowid"):
            tr[rid] = json.loads(body)                        # last version per trade wins
        return tr
    finally:
        db.close()


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else "data"
    r = latency_report(load(d))
    r["failures"] = [{k: f[k] for k in ("trade_id", "symbol", "stage", "binance_code", "unprotected_ms")} for f in r["failures"]]
    print(json.dumps(r, ensure_ascii=False, indent=1))
