# Memobot Binance Demo emir denetimi: SALT OKUNUR. data/testnet_exec.db icinden son 3 gunun islem ve iptal kayitlarini disa aktarir.
# Binance e baglanmaz, emir gondermez/iptal etmez, anahtar okumaz. tradebot klasorunde calistir: python memobot_emir_denetim.py
import sqlite3, json, time, os
db = sqlite3.connect(r"data/testnet_exec.db".replace("/", os.sep))
since = int(time.time() * 1000) - 3 * 86400000
out = []
last = {}
for rid, body in db.execute("SELECT ref_id, body FROM records WHERE kind='tn_trade' AND at_ms>=? ORDER BY at_ms", (since,)):
    last[rid] = json.loads(body)
P = lambda x: None if not x else {k: x.get(k) for k in ("kind", "client_id", "price", "status", "version", "source", "verified_ms")}
for t in sorted(last.values(), key=lambda t: t.get("opened_ms") or 0):
    out.append({"trade": t.get("trade_id"), "symbol": t.get("symbol"), "side": t.get("side"), "state": t.get("state"),
                "opened": t.get("opened_ms"), "closed": t.get("closed_ms"), "exit_reason": t.get("exit_reason"),
                "stop": P(t.get("stop")), "target": P(t.get("target")),
                "stop_history": [P(x) for x in t.get("stop_history") or []], "cleanup": t.get("cleanup"),
                "alarms": t.get("alarms")})
logs = [json.loads(b) for (b,) in db.execute("SELECT body FROM records WHERE kind='tn_order' AND at_ms>=? ORDER BY at_ms", (since,))]
keep = ("CANCEL", "CANCEL_FAILED", "QUERY_FAILED", "REJECTED", "UNKNOWN", "ABSENT", "POLL_ERROR")
logs = [{k: x.get(k) for k in ("at_ms", "step", "detail", "symbol", "client_id", "binance_code")} for x in logs if x.get("step") in keep]
with open("memobot_emir_denetim.txt", "w", encoding="utf-8") as f:
    json.dump({"trades": out, "logs": logs}, f, ensure_ascii=False, indent=1)
print("yazildi: memobot_emir_denetim.txt", len(out), "islem,", len(logs), "log")
