"""Read-only API for the strategy agent (no new decisions are computed here)."""
from __future__ import annotations

from data_agent import common as DC


def _recent(agent, kind, symbol=None, limit=20):
    out = [r for r in reversed(agent.records) if r["record_kind"] == kind and (symbol is None or r.get("symbol") == symbol)]
    return out[:limit]


def state(agent, symbol, now_ms):
    st = agent.syms[symbol]
    pol = agent.policy.evaluate(symbol, now_ms, agent.news, agent.data, list(st.ind.bars))
    snap = st.last_snap or {}
    return {
        "symbol": symbol, "run_id": agent.run_id, "data_mode": agent.mode, "config_hash": agent.config_hash,
        "variant_id": agent.variant_id(), "news_policy": agent.policy.scenario, "now_ms": now_ms,
        "strategies": agent.strategies, "owner_priority": agent.sc.owner_priority,
        "warmup": ({"suite": True, "warm": bool(snap.get("warm")), "ready": snap.get("ready") or {},
                    "required": agent.warm_need(), "resets": st.ind.resets} if snap.get("suite") else
                   {"contiguous_bars": snap.get("contiguous_bars", 0), "required": agent.sc.warmup_bars,
                    "warm": bool(snap.get("warm")), "resets": st.ind.resets}),
        "last_evaluation": st.last_eval,
        "policy_now": {k: v for k, v in pol.items()},
        "pending_candidates": list(st.pending.values()),
        "simulated_position": st.position,
        "real_account_position": "UNKNOWN (no account access by design)",
        "recent_trades": _recent(agent, "sim_trade", symbol, 20),
        "recent_checks": _recent(agent, "permission_check", symbol, 20),
        "recent_transitions": _recent(agent, "policy_transition", symbol, 20),
        "storage_failed": agent.storage_failed,
    }


def handle_strategy_api(agent, path, q, now_ms):
    if agent is None:
        return 503, {"error": "strategy agent disabled"}
    sym = (q.get("symbol") or "").upper()
    if sym and sym not in agent.syms:
        return 404, {"error": f"unknown symbol {sym}"}
    if path == "/api/strategy/state":
        if not sym:
            return 400, {"error": "symbol required"}
        return 200, state(agent, sym, now_ms)
    if path == "/api/strategy/evaluations":
        return 200, _recent(agent, "evaluation", sym or None, int(q.get("limit", 20)))
    if path == "/api/strategy/transitions":
        return 200, _recent(agent, "policy_transition", sym or None, int(q.get("limit", 50)))
    if path == "/api/strategy/trades":
        return 200, _recent(agent, "sim_trade", sym or None, int(q.get("limit", 50)))
    if path == "/api/strategy/policy":
        if not sym:
            return 400, {"error": "symbol required"}
        t = int(q.get("at_ms") or now_ms)
        st = agent.syms[sym]
        return 200, agent.policy.evaluate(sym, t, agent.news, agent.data, list(st.ind.bars))
    return 404, {"error": "unknown strategy endpoint"}


__all__ = ["handle_strategy_api", "state", "DC"]
