"""Read-only orchestrator API."""
from __future__ import annotations


def handle_orchestrator_api(orch, path, q, now_ms):
    if orch is None:
        return 503, {"error": "orchestrator disabled"}
    lim = int(q.get("limit", 30))
    if path == "/api/orchestrator/state":
        return 200, orch.view(now_ms)
    if path == "/api/orchestrator/runs":
        sym = (q.get("symbol") or "").upper() or None
        return 200, [r for r in reversed(orch.records) if r["record_kind"] == "run"
                     and (sym is None or r.get("symbol") == sym)][:lim]
    if path == "/api/orchestrator/events":
        return 200, [r for r in reversed(orch.records) if r["record_kind"] == "event"][:lim]
    return 404, {"error": "unknown orchestrator endpoint"}
