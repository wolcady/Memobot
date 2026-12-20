"""GET /api/metrics - one read-only observability snapshot for the admin screen.

Everything here is *read* from the running components (engine, orchestrator, suite strategy agent,
scanner, REST gate) and from the in-process METRICS registry.  Nothing is estimated: a value that
the process does not track is returned as null, never as 0.  Calling it never changes trading state.
"""
from __future__ import annotations

from data_agent import common as C
from data_agent.metrics import METRICS

INTERVAL_MS = C.INTERVAL_MS


def _sym_rows(ctx, t, usage):
    eng = ctx.engine
    orch = ctx.orchestrator
    exp_bo = C.align_bar_open(t) - INTERVAL_MS                  # the newest bar that should be closed by now
    rows = []
    for sym, st in sorted((getattr(eng, "syms", None) or {}).items()):
        bo = max(st.candles) if st.candles else None
        last_ev = max(st.chan_last.values()) if st.chan_last else None
        lh = st.last_health
        o = (getattr(orch, "syms", None) or {}).get(sym) if orch is not None else None
        lr = (o or {}).get("last_run") or {}
        book = st.book.status() if getattr(st, "book", None) is not None else {}
        u = usage.get(sym, {})
        rows.append({
            "symbol": sym, "scan": bool(getattr(st, "scan", False)), "active": bool(getattr(st, "scan_active", True)),
            "base_interval": C.INTERVAL,
            "timeframes": sorted(u.get("timeframes", ())),           # strategy timeframes built from the 15m stream
            "strategies": sorted(u.get("strategies", ())),
            "last_closed_bar_open_ms": bo,
            "bars_behind": None if bo is None else max(0, (exp_bo - bo) // INTERVAL_MS),
            "last_closed_age_ms": None if bo is None else max(0, t - (bo + INTERVAL_MS)),
            "last_event_ms": last_ev, "last_event_age_ms": None if last_ev is None else max(0, t - last_ev),
            "channels_age_ms": {k: max(0, t - v) for k, v in sorted(st.chan_last.items())},
            "health": None if lh is None else {"state": lh[0], "reasons": list(lh[1])},
            "conns": [c for c in (getattr(st, "conn_market", None), getattr(st, "conn_public", None)) if c],
            "kline_gap_count": st.gap_count, "late_count": st.late_count, "duplicate_closed": st.dup_closed,
            "agg_trade_missing": st.agg_missing,
            "book": {"state": book.get("state"), "resync_count": book.get("resync_count"),
                     "sequence_gap_count": book.get("sequence_gap_count")},
            "backfill_done": st.backfill_done,
            "orchestrator": None if o is None else {
                "data_quality": o.get("data_quality"), "data_reasons": o.get("data_reasons"), "busy": o.get("busy"),
                "last_bar_open_ms": lr.get("bar_open_ms"), "last_outcome": lr.get("outcome"),
                "last_outcome_reasons": lr.get("outcome_reasons")},
        })
    return rows


def _usage(ctx):
    """Union of the active strategies' symbols and timeframes (what the data flow must cover)."""
    st = ctx.settings
    usage, per = {}, {}
    if st is None:
        return usage, per
    for sid, e in sorted(st.all().items()):
        if not e.get("active"):
            continue
        per[sid] = {"symbols": len(e.get("symbols") or []), "timeframe": e.get("timeframe")}
        for s in e.get("symbols") or []:
            u = usage.setdefault(s, {"strategies": set(), "timeframes": set()})
            u["strategies"].add(sid)
            if e.get("timeframe"):
                u["timeframes"].add(e["timeframe"])
    return usage, per


def system_metrics(ctx, t) -> dict:
    usage, per_active = _usage(ctx)
    m = METRICS.view()
    rows = _sym_rows(ctx, t, usage)
    eng = ctx.engine
    runner = getattr(ctx, "runner", None)
    msgs = dict(getattr(runner, "msg_count", {}) or {})
    conns = []
    for name, cs in sorted((getattr(eng, "conn_state", None) or {}).items()):
        conns.append({"conn": name, "state": cs.get("state"), "since_ms": cs.get("since_ms"), "detail": cs.get("detail"),
                      "messages": msgs.get(name),
                      "connects": m["counters"].get(f"ws.conn.{name}.connects", 0),
                      "reconnects": max(0, m["counters"].get(f"ws.conn.{name}.connects", 0) - 1),
                      "disconnects": m["counters"].get(f"ws.conn.{name}.disconnects", 0),
                      "buffer_bytes": m["gauges"].get(f"ws.buffer_bytes.{name}"),
                      "symbols": sum(1 for r in rows if name in r["conns"])})
    gate = getattr(getattr(runner, "rest", None), "gate", None)
    rest = {"requests": m["counters"].get("rest.requests", 0), "retries": m["counters"].get("rest.retries", 0),
            "http_429": m["counters"].get("rest.http_429", 0), "http_418": m["counters"].get("rest.http_418", 0),
            "network_errors": m["counters"].get("rest.network_errors", 0),
            "latency": m["timings"].get("rest.latency"), "queue_wait": m["timings"].get("rest.queue_wait"),
            "waiting_requests": getattr(gate, "waiting", None) if gate is not None else None,
            "weight_budget_1m": getattr(gate, "budget", None) if gate is not None else None,
            "server_used_weight_1m": m["gauges"].get("rest.server_used_weight_1m"),
            "budget_source": "exchangeInfo rateLimits (REQUEST_WEIGHT, 1 dk) × güvenlik oranı"}
    sc = getattr(ctx, "scan", None)
    queue = sc.queue_view() if sc is not None and hasattr(sc, "queue_view") else None
    orch = ctx.orchestrator
    deferred = len(getattr(orch, "deferred", []) or []) if orch is not None else None
    strat = ctx.strategy.perf_view() if ctx.strategy is not None and hasattr(ctx.strategy, "perf_view") else None
    agents = None
    if orch is not None:
        agents = {a: {k: v.get(k) for k in ("calls", "ok", "errors", "timeouts", "last_ok_ms", "error_until_ms")}
                  for a, v in (getattr(orch, "agents", None) or {}).items()}
    on = [r for r in rows if r.get("active", True)]       # DATA-003: coins no longer scanned are not "not ready"
    stale = [r["symbol"] for r in on if r["health"] and r["health"]["state"] not in ("READY",)]
    behind = [r["symbol"] for r in on if r["bars_behind"] not in (None, 0)]
    return {
        "now_ms": t, "since_s": m["since_s"],
        "note": "Değerler bu süreç başladığından beri ölçülür; izlenmeyen değer null döner (0 varsayılmaz).",
        "coverage": {"symbols": len(rows), "symbols_used_by_active_strategies": len(usage),
                     "active_strategies": per_active,
                     "streams": "her sembol için tek merkezi 15m akış; strateji zaman aralıkları yerelde bu akıştan "
                                "türetilir (strateji başına ayrı indirme yok)"},
        "summary": {"not_ready_symbols": stale, "behind_symbols": behind,
                    "loop_lag": m["timings"].get("loop.lag"), "loop_lag_over_500ms": m["counters"].get("loop.lag_over_500ms", 0),
                    "ws_delay_event_to_processed": m["timings"].get("ws.delay_event_to_processed"),
                    "gc_gen2_pause": m["timings"].get("gc.gen2_pause"),
                    "gc_frozen_objects_at_start": m["gauges"].get("gc.frozen_objects_at_start")},
        "symbols": rows, "websocket": conns, "rest": rest,
        "queues": {"history_backfill": queue, "orchestrator_deferred": deferred},
        "strategies": strat, "agents": agents,
        "agent_call_ms": {k[len("agent."):]: v for k, v in m["timings"].items() if k.startswith("agent.")},
        "agent_timeouts": {k[len("agent.timeouts."):]: v for k, v in m["counters"].items() if k.startswith("agent.timeouts.")},
        "api": {k[len("api."):]: v for k, v in m["timings"].items() if k.startswith("api.")},
        "chart": {k: v for k, v in m["timings"].items() if k.startswith("chart.")},
        "db_lock_wait": {k[len("db.lock_wait."):]: v for k, v in m["timings"].items() if k.startswith("db.lock_wait.")},
        "load": _load(runner),
        # DATA-001 (T8): uçtan uca mum kapanışı -> karar (kabul ölçütü P95 < 1 sn) ve onarım kuyruğu
        "latency": {"bar_close_to_decision": m["timings"].get("e2e.bar_close_to_decision"),
                    "bar_close_to_packet": m["timings"].get("e2e.bar_close_to_packet"),
                    # kabul ölçütü A: Binance kapanış mesajı -> karar; Binance'in kendi gecikmesi ayrı
                    "kline_to_decision": m["timings"].get("e2e.kline_to_decision"),
                    "bar_close_to_kline": m["timings"].get("e2e.bar_close_to_kline"),
                    "packet_to_decision": m["timings"].get("e2e.packet_to_decision"),
                    "decisions_over_1s": m["counters"].get("e2e.bar_close_to_decision_over_1s", 0),
                    "actions_queue_wait": m["timings"].get("actions.queue_wait"),
                    "actions_overdue_wait": m["timings"].get("actions.overdue_wait")},
        "ws_disconnects": list(getattr(eng, "ws_downs", None) or [])[-50:],
        "storage_tiers": getattr(runner, "tiering_state", None),     # DATA-006: son taşıma / yedek turu
        "data_workers": (lambda f: f() if f is not None else None)(getattr(eng, "workers_view", None)),
        "eventbus": (lambda b: b.view() if b is not None else None)(getattr(getattr(runner, "pipeline", None), "bus", None)),
        "trade_reconcile": _recon(eng),                                # DATA-007: kline <-> aggTrade mutabakatı
    }


def _load(runner):
    """Live CPU load of the data flow (data_agent.loadmeter) + network process + raw recorder; None = not measured."""
    lm = getattr(runner, "load", None)
    if lm is None:
        return None
    out = lm.view()
    rec = getattr(runner, "recorder", None)
    out["raw_recorder"] = rec.view() if rec is not None and hasattr(rec, "view") else None
    out["feed_error"] = getattr(runner, "feed_error", None)
    return out


def _recon(eng) -> dict | None:
    """DATA-007: kapanan her barda kline (hacim, işlem sayısı, taker alış) ile alınan aggTrade toplamları."""
    syms = getattr(eng, "syms", None)
    if not syms:
        return None
    tot = {"MATCH": 0, "MISMATCH": 0, "PARTIAL": 0, "REPAIR_PENDING": 0, "AGG_BEHIND": 0, "BOUNDARY": 0}
    worst, last = {}, []
    for sym, st in syms.items():
        r = getattr(st, "recon", None) or {}
        for k in tot:
            tot[k] += r.get(k, 0)
        if r.get("MISMATCH"):
            worst[sym] = r["MISMATCH"]
        last += [{"symbol": sym, **x} for x in (getattr(st, "recon_last", None) or [])[-3:]]
    done = tot["MATCH"] + tot["MISMATCH"]
    tot["trades_count_differs"] = sum(getattr(st, "recon_trades_diff", 0) for st in syms.values())
    return {**tot, "match_ratio": round(tot["MATCH"] / done, 4) if done else None,
            "mismatch_by_symbol": dict(sorted(worst.items(), key=lambda x: -x[1])[:10]),
            "last_mismatches": sorted(last, key=lambda x: -x["bar_open_ms"])[:10]}
