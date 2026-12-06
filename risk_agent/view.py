"""Read-only API for the risk manager."""
from __future__ import annotations


def handle_risk_api(risk, path, q, now_ms):
    if risk is None:
        return 503, {"error": "risk manager disabled"}
    if path == "/api/risk/state":
        return 200, risk.view(now_ms)
    if path == "/api/risk/decisions":
        sym = (q.get("symbol") or "").upper() or None
        recs = [r for r in reversed(risk.records) if r["record_kind"] == "decision"
                and (sym is None or r.get("symbol") == sym)]
        return 200, recs[: int(q.get("limit", 30))]
    if path == "/api/risk/events":
        recs = [r for r in reversed(risk.records) if r["record_kind"] in ("account_event", "state")]
        return 200, recs[: int(q.get("limit", 50))]
    return 404, {"error": "unknown risk endpoint"}
