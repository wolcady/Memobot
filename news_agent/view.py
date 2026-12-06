"""Read-only views for the UI / API (no new information is computed here)."""
from __future__ import annotations

from data_agent import common as DC

from .constants import SYMBOLS
from .sources import BY_ID, enabled_sources


def packet_summary(p: dict) -> dict:
    if p["event_type"] == "news_source_health":
        return {"source_id": p["source_id"], "status": p["status"], "error": p.get("error")}
    first = (p.get("items") or [{}])[0]
    return {"event_id": p["event_id"], "event_version": p["event_version"], "symbols": sorted(p["symbols"]),
            "news_event_type": p["news_event_type"], "verification": p["verification"],
            "lifecycle": p["lifecycle"], "impact": p["impact"], "history_load": p["history_load"],
            "change": p.get("change"), "title": first.get("title") or p.get("summary_tr"),
            "publisher": first.get("publisher"), "url": first.get("url"), "summary_tr": p.get("summary_tr")}


def status(news, now_ms: int) -> dict:
    srcs = []
    on = {s.id for s in enabled_sources(news.cfg)}
    for s in BY_ID.values():
        st = news.sources.get(s.id, {})
        srcs.append({
            "source_id": s.id, "name": s.name, "publisher": s.publisher, "tier": s.tier, "kind": s.kind,
            "url": s.url if s.kind != "binance_ws" else "wss://api.binance.com/sapi/wss (signed; key not shown)",
            "enabled": s.id in on, "doc_check": s.verified, "notes": s.notes,
            "last_status": st.get("last_status", "NOT_YET_CHECKED" if s.id in on else "DISABLED"),
            "last_attempt_ms": st.get("last_attempt_ms"), "last_success_ms": st.get("last_success_ms"),
            "last_http_status": st.get("last_http_status"), "last_latency_ms": st.get("last_latency_ms"),
            "last_error": st.get("last_error"), "items_new_total": st.get("items_seen", 0),
            "consecutive_failures": st.get("consecutive_failures", 0),
            "check_age_ms": (now_ms - st["last_success_ms"]) if st.get("last_success_ms") else None,
            "required_for": [sym for sym in SYMBOLS if s.id in getattr(news.cfg.news.required_sources, sym, [])],
        })
    checked = [x for x in srcs if x["last_attempt_ms"]]
    succ = [x["last_success_ms"] for x in srcs if x["last_success_ms"]]
    per = {sym: news.quality(news.coverage(sym, now_ms), 0) for sym in SYMBOLS}
    return {"now_ms": now_ms, "data_mode": news.mode, "llm": "configured" if news.llm_enabled else "not configured",
            "sources": srcs, "sources_enabled": len(on), "sources_checked": len(checked),
            "last_successful_check_ms": max(succ) if succ else None,
            "items_total": len(news.items), "events_total": sum(1 for e in news.events.values() if e["versions"]),
            "quality": per, "storage_failed": news.storage_failed}


def handle_news_api(news, path: str, q: dict, now_ms: int):
    if news is None:
        return 503, {"error": "news agent disabled"}
    sym = (q.get("symbol") or "").upper() or None
    if sym and sym not in SYMBOLS:
        return 404, {"error": f"unknown symbol {sym}"}
    if path == "/api/news/status":
        return 200, status(news, now_ms)
    if path == "/api/news/events":
        cutoff = int(q.get("cutoff_ms") or now_ms)
        out = {}
        for s in ([sym] if sym else list(SYMBOLS)):
            cur, up = news.events_asof(s, cutoff)
            out[s] = {"events": [_strip(v) for v in cur[: int(q.get("limit", 30))]],
                      "upcoming": [_strip(v) for v in up[:20]]}
        return 200, {"cutoff_ms": cutoff, "symbols": out}
    if path == "/api/news/context":
        if not sym:
            return 400, {"error": "symbol required"}
        cutoff = int(q.get("cutoff_ms") or now_ms)
        return 200, news.context(sym, cutoff, q.get("data_snapshot_id"))
    if path == "/api/news/contexts":
        if not sym or news.store is None:
            return 400, {"error": "symbol required (and a store)"}
        return 200, news.store.contexts(sym, int(q.get("limit", 10)))
    return 404, {"error": "unknown news endpoint"}


def _strip(v):
    return {k: x for k, x in v.items() if k != "_meta"}


__all__ = ["status", "handle_news_api", "packet_summary", "DC"]
