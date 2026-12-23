"""Veri hattı görünümü (Veri / Ajan Durumu): subscriptions, source environment, connections, per-symbol data status
and last error, REST budget / weight / retries, queues and the saved load evaluations.

Read-only.  A value the source or the process does not provide is returned as None (shown as "N/A"), never 0.
"""
from __future__ import annotations

import re

from data_agent import common as C
from data_agent.metrics import METRICS

_KLINE = re.compile(r"^([a-z0-9]+)@kline_(\w+)$")


def subscriptions(runner) -> dict:
    """Every stream this process subscribes to, per connection; unique (symbol, interval) kline pairs."""
    conns = {}
    if runner is not None:
        try:
            for name, (_base, streams) in runner.streams().items():
                conns[name] = list(streams)
        except Exception:                                  # noqa: BLE001 - view only
            pass
        sc = getattr(runner, "scan", None)
        for name, (_base, streams) in (getattr(sc, "streams", None) or {}).items():
            conns[name] = list(streams)
        feed = getattr(getattr(runner, "s11", None), "feed", None)
        ws = getattr(feed, "ws", None) or {}
        if ws.get("state") not in (None, "STOPPED"):
            syms = getattr(feed, "symbols", None) or []
            conns["s11-kline_1m"] = [f"{s.lower()}@kline_1m" for s in syms]
    seen, dup = {}, []
    pairs = set()
    for name, streams in conns.items():
        for x in streams:
            if x in seen and seen[x] != name:
                dup.append({"stream": x, "connections": [seen[x], name]})
            seen.setdefault(x, name)
            m = _KLINE.match(x)
            if m:
                pairs.add((m.group(1).upper(), m.group(2)))
    return {"connections": {n: len(s) for n, s in conns.items()}, "total_streams": sum(len(s) for s in conns.values()),
            "unique_streams": len(seen), "duplicate_streams": dup,
            "unique_symbol_interval": len(pairs),
            "symbol_interval_pairs": sorted(f"{s}:{i}" for s, i in pairs)[:400],
            "control_messages": "yok - akışlar bağlantı adresinde (combined stream URL); SUBSCRIBE gönderilmez"}


def environment(cfg, runner) -> dict:
    md = getattr(cfg, "market_data", None)
    src = getattr(md, "source_environment", None)
    order = getattr(md, "order_environment", None)
    cov = getattr(runner, "envcov", None)
    return {"data_source_environment": src, "order_environment": order,
            "cross_environment": bool(src and order and src != order),
            "label": (f"Piyasa verisi: Binance USDⓈ-M {src} (halka açık, salt okunur: {cfg.rest.base_url}, "
                      f"{cfg.ws.market_url}, {cfg.ws.public_url}) · Emirler: {order} "
                      f"({cfg.binance_link.environments.TESTNET.rest_url})") if src else "ortam yazılmamış",
            "order_env_coverage": _order_cov(cov, getattr(runner, "engine", None))}


def _order_cov(cov, eng) -> dict | None:
    """What the engine actually uses (last recorded sys.order_env_info), plus the fetcher's own state."""
    oe = getattr(eng, "order_env", None)
    v = cov.view() if cov is not None else None
    if oe is None:
        return v
    return {**(v or {}), "env": oe.get("env"), "fetched_ms": oe.get("fetched_ms"),
            "symbols": None if oe.get("symbols") is None else len(oe["symbols"]), "error": oe.get("error")}


def symbol_rows(eng, runner, t) -> list[dict]:
    rows = []
    for sym, st in sorted((getattr(eng, "syms", None) or {}).items()):
        if not getattr(st, "scan_active", True):
            continue
        try:
            q = eng.health(st, t)
        except Exception:                                   # noqa: BLE001
            q = {}
        ds = q.get("data_status") or {}
        ws_last = [v for k, v in st.chan_last.items() if k.startswith("ws.")]
        last_ev = max(ws_last) if ws_last else None                   # last STREAM message (not errors / REST)
        # 23.12.2026: st.candles (full engine) is every closed candle object in memory - a SymMirror never has it
        # (data_agent/mirror.py deliberately does not ship the whole dict); the mirror carries only the single
        # open_ms we need here, precomputed worker-side as last_closed_candle_open_ms.
        cs = getattr(st, "candles", None)
        bo = max(cs) if cs else getattr(st, "last_closed_candle_open_ms", None)
        rows.append({
            "symbol": sym, "interval": C.INTERVAL, "scan": bool(st.scan),
            "data_status": ds.get("code"), "data_status_why": ds.get("why"), "quality_state": q.get("state"),
            "data_env": ds.get("data_env"), "order_env": (ds.get("order_env") or {}).get("state"),
            "order_env_detail": (ds.get("order_env") or {}).get("detail"),
            "last_message_ms": last_ev, "last_closed_candle_open_ms": bo,
            "last_error": st.last_error, "backfill": st.backfill_info, "backfill_error": st.backfill_error,
            "kline_gaps": st.gap_count, "late_closes": st.late_count, "duplicate_closes": st.dup_closed,
            "agg_trade_missing": st.agg_missing, "agg_repair_skipped": (getattr(runner, "agg_skipped", None) or {}).get(sym, 0),
            "out_of_order": dict(st.out_of_order), "rest_errors": st.rest_errors,
            "conns": [c for c in (st.conn_market, st.conn_public) if c],
        })
    return rows


def _lt_summary(lt: dict | None) -> dict | None:
    if not lt:
        return None
    out = {"mode": lt.get("mode"), "data_origin": lt.get("data_origin"), "started_ms": lt.get("started_ms"),
           "finished_ms": lt.get("finished_ms"), "source_reachable": lt.get("source_reachable"),
           "summary_tr": lt.get("summary_tr"), "source_error": lt.get("source_error"), "levels": {}}
    for n, lv in (lt.get("levels") or {}).items():
        if lt.get("mode") == "offline":
            out["levels"][n] = {
                "warm_old_block_ms": lv["warm_up"]["old_single_block_ms"],
                "warm_new_stretch_ms": lv["warm_up"]["new_longest_stretch_ms"],
                "msg_cost_us": lv["message_cost_us"], "saturation_msgs_per_s": lv["loop_saturation_msgs_per_s"],
                "bar_close_ms": round(lv["bar_close"]["ws_close_msgs_ms"] + lv["bar_close"]["freeze_tick_ms"], 1),
                "reconnect_weight_old": lv["reconnect_all"]["old_weight"],
                "reconnect_weight_new": lv["reconnect_all"]["new_weight"],
                "reconnect_min_old": lv["reconnect_all"]["old_minutes_to_serve"],
                "reconnect_min_new": lv["reconnect_all"]["new_minutes_to_serve"],
                "startup_weight_old": lv["startup"]["total_weight_old"],
                "startup_weight_new": lv["startup"]["total_weight_new"],
                "funding_old_over_cap": lv["startup"]["funding_old_over_cap"]}
        else:
            out["levels"][n] = {k: lv.get(k) for k in ("measured", "status_counts", "rest_ok", "rest_latency_p50_ms",
                                                       "rest_latency_p95_ms", "retries", "rest_error_classes",
                                                       "server_used_weight_1m", "ws_msgs_per_s", "processing_us_p95",
                                                       "processing_cpu_share", "reason")}
    return out


def pipeline_view(ctx, t) -> dict:
    eng = ctx.engine
    runner = getattr(ctx, "runner", None)
    cfg = ctx.cfg
    m = METRICS.view()
    rest = getattr(runner, "rest", None)
    gate = getattr(rest, "gate", None)
    rows = symbol_rows(eng, runner, t)
    counts = {}
    for r in rows:
        counts[r["data_status"]] = counts.get(r["data_status"], 0) + 1
    conns = []
    last_msg = getattr(runner, "conn_last_msg", None) or {}
    for name, cs in sorted((getattr(eng, "conn_state", None) or {}).items()):
        conns.append({"conn": name, "state": cs.get("state"), "since_ms": cs.get("since_ms"),
                      "last_message_ms": last_msg.get(name), "close_code": cs.get("close_code"),
                      "reconnects": cs.get("reconnects"), "streams": cs.get("streams"), "url": cs.get("url"),
                      "connects": m["counters"].get(f"ws.conn.{name}.connects", 0),
                      "disconnects": m["counters"].get(f"ws.conn.{name}.disconnects", 0),
                      "detail": cs.get("detail")})
    ingest = getattr(runner, "ingest", None)
    from data_agent.loadtest import load_latest
    lt = load_latest(cfg.storage.dir)
    rv = rest.view() if rest is not None and hasattr(rest, "view") else {}
    return {
        "now_ms": t,
        "environment": environment(cfg, runner),
        "active_symbols": len(rows),
        "subscriptions": subscriptions(runner),
        "status_counts": counts,
        "symbols": rows,
        "connections": conns,
        "ws_totals": {"connects": sum(c["connects"] for c in conns), "disconnects": sum(c["disconnects"] for c in conns),
                      "reconnects": sum(c["reconnects"] or 0 for c in conns)},
        "rest": {"requests": m["counters"].get("rest.requests", 0), "retries": m["counters"].get("rest.retries", 0),
                 "http_429": m["counters"].get("rest.http_429", 0), "http_418": m["counters"].get("rest.http_418", 0),
                 "http_5xx": m["counters"].get("rest.http_5xx", 0),
                 "rate_events": (rv.get("rate_events") or [])[-50:],
                 "process_started_ms": int(METRICS.started * 1000),
                 "errors_by_class": {k[len("rest.errors."):]: v for k, v in m["counters"].items() if k.startswith("rest.errors.")},
                 "dedup_skipped": m["counters"].get("rest.dedup_skipped", 0),
                 "agg_repair_skipped": m["counters"].get("rest.agg_repair_skipped", 0),
                 "coalesced": m["counters"].get("actions.coalesced", 0),
                 "server_used_weight_1m": rv.get("server_used_weight_1m"),          # None -> N/A (no header yet)
                 "server_used_weight_at_ms": rv.get("server_used_weight_at_ms"),
                 "last_rate_headers": rv.get("last_rate_headers") or None,
                 "budget": gate.view() if gate is not None and hasattr(gate, "view") else None,
                 "max_concurrent": rv.get("max_concurrent"), "inflight": rv.get("inflight"),
                 "pool_waiting": rv.get("pool_waiting"),
                 "queue_wait": m["timings"].get("rest.queue_wait"), "pool_wait": m["timings"].get("rest.pool_wait"),
                 "latency": m["timings"].get("rest.latency"), "endpoints": rv.get("endpoints")},
        "queues": {"ingest": ingest.view(t) if ingest is not None else None,
                   "actions": {"deferred": m["gauges"].get("actions.deferred"),
                               "inflight": m["gauges"].get("actions.inflight"),
                               "oldest_deferred_age_ms": m["gauges"].get("actions.oldest_deferred_age_ms"),
                               "queue_wait": m["timings"].get("actions.queue_wait")},
                   "history_backfill": getattr(ctx, "scan", None).queue_view() if getattr(ctx, "scan", None) is not None else None},
        "processing_delay": m["timings"].get("ingest.processing_delay"),
        "event_to_processed": m["timings"].get("ws.delay_event_to_processed"),
        "load_tests": {"offline": _lt_summary(lt.get("offline")), "live": _lt_summary(lt.get("live"))},
    }
