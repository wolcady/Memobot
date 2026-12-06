"""Read-only API of the execution agent (simulated orders only)."""
from __future__ import annotations


def handle_execution_api(ex, path, q, now_ms):
    if ex is None:
        return 503, {"error": "execution agent disabled"}
    lim = int(q.get("limit", 50))
    if path == "/api/execution/state":
        return 200, ex.view(now_ms)
    if path == "/api/execution/orders":
        return 200, [r for r in reversed(ex.records) if r["record_kind"] == "order_event"][:lim]
    if path == "/api/execution/fills":
        return 200, [r for r in reversed(ex.records) if r["record_kind"] == "fill"][:lim]
    if path == "/api/execution/events":
        return 200, [r for r in reversed(ex.records)
                     if r["record_kind"] in ("position_event", "warning", "control")][:lim]
    return 404, {"error": "unknown execution endpoint"}
