"""GitHub Actions elle koşu (workflow_dispatch): form girdilerini iş çıktısı satırlarına çevirir."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from strategy_agent.suite.strategies import CLASSES, ORDER  # noqa: E402

raw = os.environ["STRATS"].strip()
if raw.upper() == "ALL":
    sids = [s for s in ORDER if CLASSES[s].available and s != "S11_CROSS_CRYPTO_LEAD_LAG"]
else:
    sids = [s.strip() for s in raw.split(",") if s.strip()]
    bad = [s for s in sids if s not in CLASSES]
    if bad:
        raise SystemExit(f"bilinmeyen strateji: {bad}")
print("matrix=" + json.dumps({"strategy": sids}))
for k, e in (("symbols", "SYMS"), ("start", "START"), ("end", "END"), ("trials", "TRIALS"), ("folds", "FOLDS")):
    print(f"{k}={os.environ[e].strip()}")
print("mode=manual")
