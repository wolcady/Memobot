"""Old PAPER executions as READ-ONLY history (PAPER order execution is off).

Loaded straight from exec.db without constructing a running agent: nothing is restored, stepped, cancelled or
written, so the stored PAPER records are never changed or deleted.  Archived positions are never shown as active
positions or orders."""
from __future__ import annotations

from types import SimpleNamespace


def load_archive(cfg, store):
    if store is None:
        return None
    try:
        with store._lock:
            rows = store.db.execute("SELECT DISTINCT run_id FROM positions WHERE run_id LIKE 'paper_realtime-exec-%'"
                                    ).fetchall()
        runs = [r[0] for r in rows]
    except Exception:                                    # noqa: BLE001 - no archive shown, never invented
        return None
    if not runs:
        return None
    from execution_agent.agent import ExecutionAgent
    ex = ExecutionAgent(cfg, "PAPER_REALTIME", run_id="paper-archive", data=None, risk=None, store=None)
    for rid in runs:
        orders, pos, fills, _ids = store.load(rid)
        ex.orders.update({o["order_id"]: o for o in orders})
        for p in pos:
            p = dict(p)
            p["archived"] = True
            ex.positions[p["position_id"]] = p
        ex.fills.update({x["fill_id"]: x for x in fills})
    ex.archive = SimpleNamespace(run_ids=runs, positions=len(ex.positions),
                                 open_at_switch=sum(1 for p in ex.positions.values() if p["state"] != "CLOSED"))
    return ex
