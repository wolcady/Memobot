"""Memobot JSON API (strategies, chart universe, backtest lab, logs, daily PnL, controls).

Read endpoints never compute new trading decisions.  Write endpoints (POST) change settings, start a historical
backtest, or act on the BINANCE DEMO account through the Execution Agent (manual close, prioritised signal that
runs through every Risk rule again).  Nothing here can reach a Binance production host (LIVE is locked).
POST requires the header ``X-Memobot: 1`` and a JSON body (blocks cross-site form posts).
"""
from __future__ import annotations

import copy
import threading
from collections import Counter
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from strategy_agent.suite.settings import describe
from strategy_agent.suite.strategies import CLASSES, ORDER

IST = ZoneInfo("Europe/Istanbul")


class Ctx:
    def __init__(self, server):
        self.s = server

    def __getattr__(self, k):
        return getattr(self.s, k, None)


def _suite(ctx):
    st = ctx.strategy
    return st if st is not None and hasattr(st, "strategy_view") and getattr(ctx, "settings", None) is not None else None


# ------------------------------------------------------------------ strategies
def adaptive_regime_view(ag) -> dict:
    """T31 (read only): H01 adaptive regime per symbol, straight from the agent's existing OBSERVE buffers.
    Never enters the score or an entry (used_in_score false)."""
    try:
        from statlib import core as _sc
        mode = _sc.H01_MODE
    except Exception:                                              # noqa: BLE001
        return {"H01_MODE": None, "used_in_score": False, "status": "UNRATED", "reasons": ["H01_MODE_NOT_READ"], "symbols": {}}
    ss = getattr(ag, "ss", None)
    if ag is None or not hasattr(ss, "items"):
        return {"H01_MODE": mode, "used_in_score": False, "status": "UNRATED", "reasons": ["STRATEGY_AGENT_MISSING"], "symbols": {}}
    out = {}
    for sym, s in list(ss.items()):
        try:
            v = s.regime.adaptive.view()
            out[sym] = {k: v.get(k) for k in ("mode", "status", "market_regime", "volatility_regime", "bars", "reasons")}
        except Exception as e:                                     # noqa: BLE001
            out[sym] = {"mode": mode, "status": "UNRATED", "reasons": [f"ADAPTIVE_NOT_READ:{type(e).__name__}"]}
    return {"H01_MODE": mode, "used_in_score": False, "status": "OK" if out else "UNRATED",
            "reasons": [] if out else ["NO_SYMBOL_STATE"], "symbols": out}


def strategies_list(ctx, t):
    ag = _suite(ctx)
    if ag is None:
        return 503, {"error": "10 strateji paketi (strategy.engine: SUITE10) bu süreçte çalışmıyor",
                     "engine": getattr(getattr(ctx.cfg, "strategy", None), "engine", None)}
    items = ag.strategy_view(t)
    lg = getattr(ctx.link, "ledger", None) if ctx.link is not None else None
    orch = getattr(ctx, "orchestrator", None)
    for it in items:                                  # strategy confidence of the CURRENT version (Binance Demo ledger)
        try:
            ver = orch.strategy_version_key(it["strategy_id"]) if orch is not None and hasattr(orch, "strategy_version_key") else None
            it["confidence"] = lg.confidence(it["strategy_id"], ver, t) if (lg is not None and ver) else \
                {"status": "UNAVAILABLE", "note": "işlem defteri yok"}
            if it["confidence"].get("status") == "RATED" or it["confidence"].get("n") is not None:
                it["confidence"] = {k: it["confidence"].get(k) for k in ("status", "confidence", "n", "strategy_version",
                                                                         "classification", "computed_at_ms",
                                                                         "total_net_pnl_usdt", "avg_r", "note")}
        except Exception as e:                        # noqa: BLE001
            it["confidence"] = {"status": "ERROR", "note": f"{type(e).__name__}"}
    return 200, {"engine": "SUITE10", "now_ms": t, "settings_version": ctx.settings.version,
                 "settings_updated_at_ms": ctx.settings.updated_at_ms, "settings_load_error": ctx.settings.load_error,
                 "items": items, "adaptive_regime": adaptive_regime_view(ag),
                 "note": "Son sinyal yalnızca Strateji Ajanı kayıtlarından gelir; durdurma açık pozisyonu kapatmaz."}


def _strategy_records(ag, sid, limit=40):
    evs, sigs, acts = [], [], []
    for r in reversed(ag.records):
        k = r.get("record_kind")
        if k == "evaluation":
            d = (r.get("raw_technical_results") or {}).get(sid)
            if d and d.get("status") not in (None, "NOT_DUE") and len(evs) < limit:
                evs.append({"at_ms": r["at_ms"], "symbol": r["symbol"], "status": d.get("status"),
                            "result": d.get("result"), "reason_codes": d.get("reason_codes") or [],
                            "conditions": d.get("conditions") or [], "timeframe": d.get("timeframe"),
                            "tf_bar_open_ms": d.get("tf_bar_open_ms"), "plan": d.get("plan"),
                            "final_result": r.get("final_result"), "entry_permission": r.get("entry_permission"),
                            "evaluation_reasons": r.get("reason_codes") or [], "signal_id": r.get("signal_id"),
                            "settings_version": r.get("settings_version"),
                            "data_snapshot_id": r.get("data_snapshot_id")})
        elif k == "signal" and (r.get("owner_strategy") == sid or sid in (r.get("supporting_strategies") or [])):
            if len(sigs) < limit:
                sigs.append({x: r.get(x) for x in ("signal_id", "symbol", "direction", "owner_strategy",
                                                    "supporting_strategies", "timeframe", "tf_bar_open_ms",
                                                    "bar_open_ms", "entry_reference_price", "stop_price", "target_r",
                                                    "target_price", "stop_rule", "frozen", "created_ms",
                                                    "valid_until_ms", "reverse_of", "status", "settings_version",
                                                    "data_snapshot_id")})
        elif k in ("exit_request", "stop_update") and r.get("strategy_id") == sid and len(acts) < limit:
            acts.append({x: r.get(x) for x in ("record_kind", "symbol", "at_ms", "reason", "new_stop", "old_stop",
                                                "position_id", "timeframe")})
    return evs, sigs, acts


def _proof_latest(ctx, sid, item):
    """OPT-003 U7: the latest Kanıt Masası result of this strategy (None when never tested)."""
    try:
        from memobot.backtest_service import proof_for
        d = getattr(getattr(ctx, "backtest", None), "dir", None)
        return proof_for(d, sid, item.get("settings")) if d else None
    except Exception:                                    # noqa: BLE001 - informational only
        return None


_DIAG = {"lock": threading.Lock(), "cache": {}, "latest": {}, "inflight": set()}
DIAG_WINDOW_MS = 86_400_000


def _diag_unrated(reason, t):
    return {"schema": "T26.v1", "status": "UNRATED", "unrated_reason": reason, "strategies": {}, "unclassified_codes": {},
            "window": {"from_ms": t - DIAG_WINDOW_MS, "to_ms": t}}


def _diag_compute(ctx, sid, t):
    """T26 read path: stage funnel of ONE strategy over the last 24h from the persisted run records.  Never raises."""
    try:
        from reports import signal_diag as SD
        store = getattr(getattr(ctx, "orchestrator", None), "store", None)
        return SD.diagnostics(store, t - DIAG_WINDOW_MS, t, sid=sid)
    except Exception as e:                                           # noqa: BLE001 - informational only
        return _diag_unrated(f"ERROR:{type(e).__name__}", t)


def _diag_store(sid, minute, val):
    with _DIAG["lock"]:
        _DIAG["cache"][(sid, minute)] = val
        _DIAG["latest"][sid] = (minute, val)
        for k in [k for k in _DIAG["cache"] if k[1] < minute - 2]:
            del _DIAG["cache"][k]


def _diag_refresh(ctx, sid, t, minute):
    try:
        _diag_store(sid, minute, _diag_compute(ctx, sid, t))
    finally:
        with _DIAG["lock"]:
            _DIAG["inflight"].discard(sid)


def diagnostics_for(ctx, sid, t, wait=True):
    """60 s cache keyed (sid, minute).  wait=True computes inline (tests / direct calls).  wait=False (HTTP handler, which runs
    on the bot's event loop) never blocks: it returns the cache, else the previous result marked stale, else an UNRATED
    DIAGNOSTICS_COMPUTING placeholder, and refreshes in a background thread (one per strategy)."""
    minute = int(t) // 60_000
    with _DIAG["lock"]:
        hit = _DIAG["cache"].get((sid, minute))
        if hit is not None:
            return hit
        prev = _DIAG["latest"].get(sid)
        start = not wait and sid not in _DIAG["inflight"]
        if start:
            _DIAG["inflight"].add(sid)
    if wait:
        val = _diag_compute(ctx, sid, t)
        _diag_store(sid, minute, val)
        return val
    if start:
        try:
            threading.Thread(target=_diag_refresh, args=(ctx, sid, t, minute), daemon=True, name="t26-diag").start()
        except Exception:                                            # noqa: BLE001
            with _DIAG["lock"]:
                _DIAG["inflight"].discard(sid)
    if prev is not None:
        return {**prev[1], "stale": True, "stale_minutes": minute - prev[0]}
    return _diag_unrated("DIAGNOSTICS_COMPUTING", t)


def config_history(ctx, sid, limit=50):
    """T27: last settings changes of one strategy (strategy_settings_history.jsonl), newest first.  Never raises."""
    try:
        from .cohorts import config_timeline
        h = getattr(ctx.settings, "history", None)
        if h is None:
            return {"status": "UNRATED", "reason": "HISTORY_UNAVAILABLE", "records": [], "timeline": []}
        recs = h(sid)
        return {"status": "OK", "total": len(recs), "records": recs[-limit:][::-1], "timeline": config_timeline(recs)[:limit * 4]}
    except Exception as e:                                           # noqa: BLE001 - informational only
        return {"status": "UNRATED", "reason": f"ERROR:{type(e).__name__}", "records": [], "timeline": []}


def strategy_cohorts(ctx, sid, q, t):
    """GET /api/strategies/<sid>/cohorts?config=<hash,...>&from=YYYY-MM-DD&to=YYYY-MM-DD  (read only).
    MFE / MAE are UNRATED here (K4): they need candles and are produced only by the daily report."""
    if sid not in CLASSES:
        return 404, {"error": "bilinmeyen strateji"}
    from . import cohorts as CO
    from . import strategy_perf as SP
    f = SP.parse_filters({k: q.get(k) for k in ("from", "to") if q.get(k)})
    v = q.get("config")
    v = v[0] if isinstance(v, list) and v else v
    configs = [x for x in str(v or "").split(",") if x.strip()]
    if any(not CO.HASH_RE.match(x.strip()) for x in configs):
        return 400, {"error": "config: virgülle ayrılmış 12 karakterlik hash listesi olmalı"}
    lg = getattr(ctx.link, "ledger", None) if getattr(ctx, "link", None) is not None else None
    cycles = lg.db.cycles(lg.env) if lg is not None else []
    cur = SP.version_key_fn(ctx.orchestrator, ctx.settings)(sid)
    from .decision import find_snapshot
    out = CO.build_cohorts(cycles, sid, current={"strategy_version": cur},
                           recover=lambda c: find_snapshot(ctx.orchestrator, c.get("signal_id")),
                           from_ms=f.get("from_ms"), to_ms=f.get("to_ms"), configs=[x.strip() for x in configs],
                           excursions=None)
    out["ledger_note"] = None if lg is not None else "Binance Demo işlem defteri bu süreçte yok: işlem sayıları 0"
    out["available_configs"] = [{"config_hash": h.get("new_config_hash"), "at_ms": h.get("at_ms"), "kind": h.get("kind")}
                                for h in config_history(ctx, sid, 500).get("records", []) if h.get("new_config_hash")]
    return 200, out


def strategy_detail(ctx, sid, t, diag_wait=True):
    ag = _suite(ctx)
    if ag is None:
        return strategies_list(ctx, t)
    if sid not in CLASSES:
        return 404, {"error": "bilinmeyen strateji"}
    item = next(x for x in ag.strategy_view(t) if x["strategy_id"] == sid)
    evs, sigs, acts = _strategy_records(ag, sid)
    pos = {}
    for s in ag.ss:
        p = ag.position(s)
        if p and p.get("strategy_id") == sid:
            pos[s] = p
    return 200, {**describe(sid), **item, "recent_evaluations": evs, "recent_signals": sigs, "recent_actions": acts,
                 "open_positions": pos, "settings_version": ctx.settings.version, "proof_latest": _proof_latest(ctx, sid, item),
                 "diagnostics": diagnostics_for(ctx, sid, t, wait=diag_wait),
                 "config_history": config_history(ctx, sid),
                 "backtest_override": (ctx.backtest.strategy_override_view(sid) if ctx.backtest else
                                       {"status": "UNRATED", "reasons": ["BACKTEST_SERVICE_MISSING"]}),
                 "symbol_choices": symbol_choices(ctx, item["settings"]["symbols"], t),
                 "effective_note": "Kaydedilen ayarlar bir sonraki kapanan 15m mumdan itibaren uygulanır. Mum aralığı "
                                   "veya parametre değişirse göstergeler kayıtlı geçmişten yeniden hesaplanır (sinyal "
                                   "üretmeden). Açık pozisyonun stop/hedefi değişmez.",
                 "stop_note": "Durdurma yeni sinyalleri durdurur; açık pozisyonu kapatmaz. Açık pozisyonun stop/hedef "
                              "ve strateji çıkış yönetimi sürer."}


def symbol_choices(ctx, selected, t):
    """Coins a strategy may select: core (always) + the VERIFIED top-100 list (never invented)."""
    core = [s for s in ("BTCUSDT", "ETHUSDT") if s in ctx.cfg.symbols]
    mv = ctx.market.view() if ctx.market is not None else {"state": "ERROR", "rows": []}
    rows = [{"symbol": r["symbol"], "rank": r.get("rank"), "quote_volume_24h_usdt": r.get("quote_volume_24h_usdt"),
             "last_price": r.get("last_price"), "price_change_pct_24h": r.get("price_change_pct_24h"), "base_asset": r.get("base_asset"), "core": r["symbol"] in core}
            for r in mv.get("rows") or []]
    have = {r["symbol"] for r in rows}
    scan = ctx.scan.view(t) if getattr(ctx, "scan", None) is not None else None
    status = {}
    if scan:
        for r in scan["scanned"]:
            status[r["symbol"]] = {"state": "SCANNING", "quality": r["quality"], "backfill": (r["backfill"] or {}).get("state")}
        for r in scan["excluded"]:
            status[r["symbol"]] = {"state": "NOT_SCANNED", "reason": r["reason"]}
    for s in core:
        status[s] = {"state": "CORE"}
    sc = getattr(ctx.cfg, "scanner", None)
    return {"core": core, "universe": rows, "universe_state": mv.get("state"),
            "universe_fetched_at_ms": mv.get("fetched_at_ms"), "universe_error": mv.get("last_error"),
            "saved_not_in_universe": [s for s in selected if s not in have and s not in core],
            "status": status, "scanner_enabled": bool(sc is not None and getattr(sc, "enabled", False)),
            "max_scanned": getattr(sc, "max_symbols", None) if sc is not None else None,
            "scanned_total": scan["count"] if scan else 0,
            "note": ("BTCUSDT / ETHUSDT her zaman çalışır. Diğer coinler, ilk 100 listesi doğrulanmışsa seçilebilir; "
                     "seçilen coin için gerçek Binance verisi taranır. Haber kapsamı bu coinlerde "
                     "yalnızca makro / piyasa geneli kaynaklardır.")}


def strategy_post(ctx, sid, action, body, t):
    ag = _suite(ctx)
    if ag is None:
        return strategies_list(ctx, t)
    if action == "bulk":
        if not isinstance(body, dict) or not isinstance(body.get("active"), bool) or body.get("confirm") is not True:
            return 400, {"error": "active (true/false) ve confirm: true gerekli"}
        ctx.settings.set_active_all(body["active"])
        return 200, {"ok": True, "active": body["active"], "settings_version": ctx.settings.version,
                     "note": "Durum bir sonraki kapanan mumdan itibaren geçerli; açık pozisyonlar değişmez."}
    if sid not in CLASSES:
        return 404, {"error": "bilinmeyen strateji"}
    if action == "active":
        if not isinstance(body, dict) or not isinstance(body.get("active"), bool):
            return 400, {"error": "active true/false olmalı"}
        ok, err, e = ctx.settings.update(sid, {"active": body["active"]})
    elif action == "settings":
        if not isinstance(body, dict):
            return 400, {"error": "JSON nesnesi bekleniyor"}
        patch = {k: body[k] for k in ("active", "symbols", "timeframe", "hours", "params", "opt_filters") if k in body}
        unknown = sorted(set(body) - {"active", "symbols", "timeframe", "hours", "params", "opt_filters"})
        if unknown:
            return 400, {"error": "geçersiz ayar", "errors": [f"bilinmeyen alan: {unknown}"]}
        ok, err, e = ctx.settings.update(sid, patch)
    else:
        return 404, {"error": "bilinmeyen işlem"}
    if not ok:
        return 400, {"error": "geçersiz ayar", "errors": err}
    return 200, {"ok": True, "entry": e, "settings_version": ctx.settings.version,
                 "effective": "bir sonraki kapanan 15m mumdan itibaren"}


# ---------------------------------------------------------------------- logs
AGENTS = ("data", "news", "strategy", "coordinator", "risk", "execution", "orchestrator")


def _n(v):
    return f"{v:.7g}" if isinstance(v, (int, float)) and not isinstance(v, bool) else v


def _log_item(agent, r):
    k = r.get("record_kind") or r.get("event_type")
    s = {"agent": agent, "kind": k, "symbol": r.get("symbol"), "at_ms": r.get("at_ms") or r.get("available_at_ms"),
         "record_id": r.get("record_id")}
    if agent == "strategy":
        s["text"] = {"evaluation": f"{r.get('final_result')} · {r.get('entry_permission')} · "
                                   f"{','.join(r.get('reason_codes') or []) or '—'}",
                     "signal": f"{r.get('direction')} · {r.get('owner_strategy')} · stop {_n(r.get('stop_price'))}",
                     "exit_request": f"çıkış isteği · {r.get('strategy_id')} · {r.get('reason')}",
                     "stop_update": f"stop güncelleme · {r.get('strategy_id')} · {_n(r.get('old_stop'))} → {_n(r.get('new_stop'))}",
                     "policy_transition": f"haber politikası {r.get('from_mode')} → {r.get('to_mode')}"}.get(k, k)
        s["strategy_id"] = r.get("owner_strategy") or r.get("strategy_id")
    elif agent == "risk":
        s["text"] = f"{r.get('decision') or r.get('kind') or r.get('why') or k} · " \
                    f"{','.join(r.get('reason_codes') or []) or ''}".strip(" ·")
        s["strategy_id"] = r.get("strategy_id")
    elif agent == "execution":
        det = r.get("detail")
        det_txt = "; ".join(str(x) for x in det) if isinstance(det, list) else (str(det) if det else None)
        s["text"] = " · ".join(str(x) for x in (r.get("order_kind"), r.get("from_state") and
                                                 f"{r.get('from_state')}→{r.get('to_state')}", r.get("event"),
                                                 r.get("reason"), r.get("code"), _n(r.get("price")), _n(r.get("qty")),
                                                 det_txt) if x)
        s["strategy_id"] = r.get("strategy_id")
    elif agent == "coordinator":
        s["strategy_id"] = r.get("strategy_id")
        s["text"] = {"decision": f"{r.get('decision_status')} · {r.get('intent')} · {r.get('explanation')}",
                     "decision_outcome": f"sonuç: {r.get('text')}",
                     "signal_in": f"sinyal: {(r.get('normalised') or {}).get('direction')} · {r.get('strategy_id')} · "
                                  f"{','.join((r.get('normalised') or {}).get('reason_codes') or []) or 'uygun'}",
                     "virtual_position": f"sanal pozisyon {r.get('strategy_id')} {r.get('direction')} → {r.get('state')}",
                     "score": f"puan {r.get('key')}: {r.get('status')} {r.get('score')}",
                     "policy": f"politika sürümü {r.get('policy_version')}"}.get(k, k)
    elif agent == "orchestrator":
        s["text"] = " · ".join(str(x) for x in (r.get("event"), r.get("outcome"),
                                                 ",".join(r.get("outcome_reasons") or []) or None) if x)
    return s


def logs(ctx, q, t):
    kind = (q.get("agent") or "").lower()
    sym = (q.get("symbol") or "").upper()
    sid = q.get("strategy_id") or ""
    limit = max(10, min(1000, int(q.get("limit", 300))))
    items = []
    src = {"strategy": ctx.strategy, "coordinator": ctx.coordinator, "risk": ctx.risk, "execution": ctx.execution,
           "orchestrator": ctx.orchestrator}
    for a, ag in src.items():
        if ag is None or (kind and kind != a):
            continue
        for r in list(getattr(ag, "records", []))[-20000:]:
            if a == "strategy" and r.get("record_kind") == "evaluation" and r.get("final_result") == "HOLD" \
                    and q.get("include_hold") != "1":
                continue
            items.append(_log_item(a, r))
    if (not kind or kind == "data") and ctx.storage is not None:
        for s in ([sym] if sym else ctx.cfg.symbols):
            for ev in ctx.storage.recent_quality_events(s, 60):
                items.append({"agent": "data", "kind": "quality_event", "symbol": s, "at_ms": ev.get("ts_ms"),
                              "text": f"{ev.get('state')} · {','.join(ev.get('reason_codes') or []) or '—'}"})
    if (not kind or kind == "news") and ctx.news is not None:
        for s in ctx.cfg.symbols:
            try:
                cur, _ = ctx.news.events_asof(s, t)
            except Exception:
                cur = []
            for v in cur[:60]:
                first = (v.get("items") or [{}])[0]
                items.append({"agent": "news", "kind": v.get("news_event_type"), "symbol": s,
                              "at_ms": v.get("analysis_available_at_ms") or v.get("available_at_ms"),
                              "text": f"{v.get('impact')} · {v.get('direction')} · "
                                      f"{(first.get('title') or v.get('summary_tr') or '')[:140]}"})
    if sym:
        items = [x for x in items if x.get("symbol") in (sym, None)]
    if sid:
        items = [x for x in items if x.get("strategy_id") == sid]
    seen, out = set(), []
    for x in sorted(items, key=lambda x: -(x.get("at_ms") or 0)):
        key = (x["agent"], x.get("record_id") or (x.get("kind"), x.get("at_ms"), x.get("text")))
        if key in seen:
            continue
        seen.add(key)
        out.append(x)
    counts = Counter(x["agent"] for x in out)
    return 200, {"now_ms": t, "items": out[:limit], "counts": dict(counts), "total": len(out),
                 "note": "Bellekteki son kayıtlar (ajan başına en fazla 20000 taranır). HOLD değerlendirmeleri için include_hold=1."}


# --------------------------------------------------------------- daily / risk
def daily(ctx, t):
    ex = ctx.execution
    if ex is None:
        return 503, {"error": "yürütme ajanı yok"}
    days = {}
    for p in ex.positions.values():
        if p.get("state") != "CLOSED" or not p.get("closed_ms"):
            continue
        pn = ex.pnl(p, t)
        d = datetime.fromtimestamp(p["closed_ms"] / 1000, tz=timezone.utc).astimezone(IST).strftime("%Y-%m-%d")
        x = days.setdefault(d, {"day": d, "trades": 0, "wins": 0, "after_fees_usdt": 0.0, "funding_usdt": 0.0,
                                "funding_complete": True})
        x["trades"] += 1
        af = pn.get("realized_after_fees_usdt") or 0.0
        x["after_fees_usdt"] += af
        x["wins"] += 1 if af > 0 else 0
        if pn.get("funding_usdt") is None:
            x["funding_complete"] = False
        else:
            x["funding_usdt"] += pn["funding_usdt"]
    rows = sorted(days.values(), key=lambda x: x["day"])
    for r in rows:
        if not r["funding_complete"]:
            r["funding_usdt"] = None
    return 200, {"timezone": "Europe/Istanbul", "days": rows,
                 "note": "Kapanan BINANCE DEMO pozisyonları; gün İstanbul saatine göre. Funding eksikse net değer gösterilmez."}


def risk_panel(ctx, t, env=None):
    r = ctx.risk
    if r is None:
        return 503, {"error": "risk ajanı yok"}
    v = r.view(t, with_records=False)
    ks = ctx.execution.kill_switch() if ctx.execution else None
    pos = [p for p in (ctx.execution.positions.values() if ctx.execution else []) if p.get("state") != "CLOSED"]
    lim = v["limits"]
    orch = ctx.orchestrator
    return 200, {"state": v["state"], "risk_mode": v["risk_mode"], "equity": v["equity"],
                 "daily_loss_pct": v["daily_loss_pct"], "drawdown_pct": v["drawdown_pct"], "limits": lim,
                 "reserved": v["reserved"], "locks": v["locks"], "config_ok": v["config_ok"],
                 "config_problems": v["config_problems"], "open_positions": len(pos),
                 "capacity": r.capacity(t), "limit_settings": r.limits_view(t, env),
                 "entry_guards": r.guards_view(t) if hasattr(r, "guards_view") else None,
                 "waiting_signals": orch.waiting_view(t) if orch is not None and hasattr(orch, "waiting_view") else [],
                 "execution_mode": getattr(ctx.execution, "mode", None),
                 "unprotected": [p["symbol"] for p in pos if (p.get("protection") or {}).get("state") not in
                                 (None, "PROTECTED")] if getattr(ctx.execution, "mode", None) == "BINANCE_DEMO" else [],
                 "kill_switch": ks, "entry_block_reasons": r.entry_block_reasons(t),
                 "note": "Kill-switch yalnızca yeni girişleri engeller; açık pozisyonun stop/hedef ve kapanışları sürer. "
                         "Kendiliğinden sıfırlanmaz."}


def risk_limits_post(ctx, path, body, t):
    """Risk Ayarları: preview (no change) / save (validated, hard caps, confirm for increases, audit record)."""
    r = ctx.risk
    if r is None:
        return 503, {"error": "risk ajanı yok"}
    if not _local_request(ctx):
        return 403, {"error": "risk ayarları yalnızca bu bilgisayardan (127.0.0.1) değiştirilebilir"}
    if not isinstance(body, dict):
        return 400, {"error": "JSON nesnesi gerekli"}
    if path.endswith("/preview"):
        errs, pv = r.preview_limits(body, t)
        return (400, {"error": "; ".join(errs), "errors": errs}) if errs else (200, pv)
    code, out, recs = r.apply_limits(body, t, by=str(body.get("by") or "arayüz (yerel kullanıcı)"))
    _notify_records(ctx, recs)
    return code, out


def backtest_override_post(ctx, path, body):
    """T31: Backtest ayarı (params + opt_filters of ONE strategy, separate file).  Local only; never writes the live
    SettingsStore, never starts a run."""
    if not ctx.backtest:
        return 503, {"error": "backtest servisi yok"}
    deny = _local_or_tailnet(ctx, "backtest ayarı değişikliği")
    if deny:
        return deny
    if not isinstance(body, dict) or not isinstance(body.get("strategy_id"), str):
        return 400, {"error": "strategy_id gerekli"}
    sid, rev = body["strategy_id"], body.get("base_revision")
    if path.endswith("/reset"):
        extra = sorted(set(body) - {"strategy_id", "base_revision"})
        if extra:
            return 400, {"error": "geçersiz istek", "errors": [f"bilinmeyen alan: {extra}"]}
        return ctx.backtest.reset_strategy_override(sid, rev)
    return ctx.backtest.save_strategy_override(sid, {k: v for k, v in body.items() if k != "strategy_id"}, rev)


def signal_priority(ctx, body, t):
    o = ctx.orchestrator
    if o is None or not hasattr(o, "prioritize"):
        return 503, {"error": "orkestratör yok"}
    if not _local_request(ctx):
        return 403, {"error": "yalnızca bu bilgisayardan (127.0.0.1)"}
    if not isinstance(body, dict) or not isinstance(body.get("signal_id"), str) or body.get("confirm") is not True:
        return 400, {"error": "signal_id ve confirm: true gerekli"}
    code, out, recs = o.prioritize(body["signal_id"], t, str(body.get("by") or "arayüz (yerel kullanıcı)")[:80])
    _notify_records(ctx, recs)
    return code, out


def entry_guards_post(ctx, body, t):
    r = ctx.risk
    if r is None or not hasattr(r, "guards_post"):
        return 503, {"error": "risk ajanı yok"}
    if not _local_request(ctx):
        return 403, {"error": "giriş korumaları yalnızca bu bilgisayardan (127.0.0.1) değiştirilebilir"}
    code, out, recs = r.guards_post(body, t, by=str((body or {}).get("by") or "arayüz (yerel kullanıcı)")[:80]
                                    if isinstance(body, dict) else None)
    _notify_records(ctx, recs)
    return code, out


def local_shutdown(ctx, body):
    """Clean stop requested by MEMOBOT_DURDUR.bat (token from data/.durdur_token, see data_agent.main).  Same path
    as Ctrl+C: open positions and their exchange stop / target orders are NOT closed or cancelled."""
    import hmac
    tok = getattr(ctx, "shutdown_token", None)
    fn = getattr(ctx, "request_stop", None)
    given = body.get("token") if isinstance(body, dict) else None
    if not tok or fn is None:
        return 503, {"error": "durdurma bu süreçte hazır değil"}
    if not isinstance(given, str) or not hmac.compare_digest(given, tok):
        return 403, {"error": "geçersiz durdurma anahtarı"}
    fn()
    return 200, {"ok": True, "note": "Memobot kapanıyor; açık pozisyonlar ve borsadaki stop/hedef emirleri olduğu gibi kalır"}


def kill_switch(ctx, body, t):
    ex = ctx.execution
    if ex is None:
        return 503, {"error": "yürütme ajanı yok"}
    if not isinstance(body, dict) or not isinstance(body.get("on"), bool):
        return 400, {"error": "on true/false olmalı"}
    by, note = str(body.get("by") or "").strip(), str(body.get("note") or "").strip()
    if not by or not note:
        return 400, {"error": "operatör adı (by) ve not (note) gerekli"}
    recs = ex.set_kill_switch(body["on"], by[:80], note[:300], t)
    _notify_records(ctx, recs)
    return 200, {"ok": True, "kill_switch": ex.kill_switch()}


TRADING_MODE = "BINANCE_DEMO"   # the only execution mode (PAPER order execution is off; LIVE locked)


def manual_close(ctx, body, t):
    """Operator close of one BINANCE DEMO position (reduce-only market order on the demo account; never LIVE).
    Allowed from this computer, or through Tailscale Serve for a login listed in remote_control.tailscale_logins."""
    remote = None
    if not _local_request(ctx):
        ok, login = _tailnet_user(ctx)
        if not ok:
            if login:
                return 403, {"error": f"Tailscale hesabı {login} uzaktan manuel kapatma için izinli değil. İzin vermek "
                                      f"için laptoptaki config.yaml dosyasına şunu ekleyip botu yeniden başlat:  "
                                      f"remote_control: {{tailscale_logins: [\"{login}\"]}}", "code": "REMOTE_NOT_ALLOWED"}
            return 403, {"error": "manuel kapatma yalnızca bu bilgisayardan (127.0.0.1) veya izinli bir Tailscale "
                                  "hesabından yapılabilir"}
        remote = login
    if not isinstance(body, dict) or not isinstance(body.get("position_id"), str) or body.get("confirm") is not True:
        return 400, {"error": "position_id ve confirm: true gerekli"}
    if TRADING_MODE != "BINANCE_DEMO" and getattr(ctx.execution, "mode", None) not in ("BINANCE_DEMO", "PAPER_REALTIME",
                                                                                      "TEST_FIXTURE"):
        return 409, {"error": "bu işlem modunda manuel kapatma desteklenmiyor", "code": "MODE_NOT_SUPPORTED"}
    by = str(body.get("by") or "arayüz (yerel kullanıcı)").strip()[:80]
    note = str(body.get("note") or "").strip()[:300]
    if remote:
        by = f"{by} · uzaktan (Tailscale: {remote})"[:120]
    if ctx.orchestrator is not None:
        ok, code, recs = ctx.orchestrator.manual_close(body["position_id"], t, by, note)
    elif ctx.execution is not None:
        ok, code, recs = ctx.execution.manual_close(body["position_id"], t, by, note)
    else:
        return 503, {"error": "yürütme ajanı yok"}
    _notify_records(ctx, recs)
    pos = ctx.execution.positions.get(body["position_id"]) if ctx.execution is not None else None
    ER = {"STOP": "stop", "TARGET": "hedef", "MANUAL_CLOSE": "manuel kapatma", "TRAILING_STOP": "Takip Eden Stop"}
    why = (pos or {}).get("exit_reason") or ""
    demo = getattr(ctx.execution, "mode", None) == "BINANCE_DEMO"
    msg = {"CLOSE_REQUESTED": ("reduce-only kapatma emri Binance Demo'ya gönderildi; sonuç Binance'ten doğrulanınca "
                               "pozisyon kapanmış görünür" if demo else
                               "kapatma emri simülasyona gönderildi; dolum yerel emir defterinden gelecek"),
           "POSITION_NOT_FOUND": "pozisyon bulunamadı",
           "ALREADY_CLOSING": "pozisyon zaten kapanıyor; ikinci emir oluşturulmadı",
           "POSITION_NOT_OPEN": "pozisyon siz onaylarken zaten kapanmış"
                                + (f" ({ER.get(why.split(':')[0], why)})" if why else "") + "; yeni emir oluşturulmadı",
           "CLOSE_NOT_ACCEPTED": "kapatma kabul edilmedi", "MODE_NOT_SUPPORTED":
               "bu işlem modunda manuel kapatma desteklenmiyor",
           "EXECUTION_CALL_FAILED": "yürütme ajanı yanıt vermedi; pozisyon durumu doğrulanıyor"}.get(code, code)
    state = {"position_state": (pos or {}).get("state"), "exit_reason": why or None,
             "mode": getattr(ctx.execution, "mode", None) if ctx.execution is not None else None}
    if not ok:
        return (404 if code == "POSITION_NOT_FOUND" else 409 if code in ("ALREADY_CLOSING", "POSITION_NOT_OPEN",
                                                                         "MODE_NOT_SUPPORTED")
                else 502), {"error": msg, "code": code, **state}
    return 200, {"ok": True, "code": code, "message": msg, **state,
                 "note": ("BINANCE DEMO (gerçek para değildir). " if demo else "Simülasyon: Binance'e emir gönderilmedi. ")
                 + "Stratejiler sonraki mumlarda yeni sinyal üretebilir; bunu önlemek için stratejiyi durdurun veya "
                   "kill-switch kullanın."}


# ---------------------------------------------------------------------- news
def news_summary(ctx, t):
    n = ctx.news
    if n is None:
        return 503, {"error": "haber ajanı yok"}
    from news_agent.view import status
    st = status(n, t)
    per = {}
    for s in ctx.cfg.symbols:
        try:
            cur, up = n.events_asof(s, t)
        except Exception:
            cur, up = [], []
        recent = [v for v in cur if (t - (v.get("analysis_available_at_ms") or v.get("available_at_ms") or 0)) < 86_400_000]
        per[s] = {"last_24h": len(recent), "by_direction": dict(Counter(v.get("direction") or "UNKNOWN" for v in recent)),
                  "by_impact": dict(Counter(v.get("impact") or "UNKNOWN" for v in recent)), "upcoming": len(up),
                  "quality": st["quality"].get(s)}
    return 200, {"now_ms": t, "sources_enabled": st["sources_enabled"], "sources_checked": st["sources_checked"],
                 "sources_healthy": sum(1 for x in st["sources"] if x["last_status"] in ("OK", "HEALTHY")),
                 "sources_failing": [x["source_id"] for x in st["sources"] if x["enabled"] and x["consecutive_failures"]],
                 "last_successful_check_ms": st["last_successful_check_ms"], "per_symbol": per,
                 "note": "Duyarlılık özeti olay sınıflandırmasıdır (OLASI pozitif/negatif); fiyat tahmini değildir."}


# ------------------------------------------------------------ binance link
LOOPBACK = ("127.0.0.1", "::1", "localhost")
HINTS = {"network": "Demo sunucusuna ulaşılamadı (internet, güvenlik duvarı veya bölge kısıtı). Ana ağa geçilmez.",
         "http": "Binance demo sunucusu hata döndürdü.",
         "binance": "Binance isteği reddetti; kod ve mesaj yukarıda.",
         "malformed": "Binance yanıtı beklenen biçimde değildi.",
         "config": "Ayar / anahtar sorunu."}


def _tailnet_user(ctx):
    """(allowed, login) for a request proxied by Tailscale Serve on this computer.  Serve connects from loopback and
    adds Tailscale-User-Login for a tailnet user (it removes any copy sent by the client; Funnel / tagged devices get
    none).  allowed only when that login is listed in remote_control.tailscale_logins and the Host is the tailnet
    name (*.ts.net) with a matching Origin."""
    req = ctx.__dict__.get("req") or {}
    h = req.get("headers") or {}
    login = str(h.get("tailscale-user-login") or "").strip()
    peer_ok = req.get("peer") in LOOPBACK or str(req.get("peer", "")).startswith("::ffff:127.")
    host_ok = getattr(ctx.cfg.server, "host", "") in LOOPBACK
    hh = h.get("host", "").rsplit(":", 1)[0].strip("[]").lower() if h.get("host", "").count(":") <= 1 else ""
    if not (login and peer_ok and host_ok and hh.endswith(".ts.net")):
        return False, None
    origin = h.get("origin")
    if origin is not None and origin.split("://", 1)[-1].split("/", 1)[0].rsplit(":", 1)[0].lower() != hh:
        return False, None
    allow = [str(x).strip().lower() for x in (getattr(getattr(ctx.cfg, "remote_control", None), "tailscale_logins", None) or [])]
    return login.lower() in allow, login


def _local_or_tailnet(ctx, what):
    """Bu bilgisayar YA DA remote_control.tailscale_logins listesindeki Tailscale hesabı.  Kimlik bilgisi / anahtar
    uçları bunu KULLANMAZ (yalnız _local_request).  -> None (izinli) ya da (403, hata)."""
    if _local_request(ctx):
        return None
    ok, login = _tailnet_user(ctx)
    if ok:
        return None
    if login:
        return 403, {"error": f"Tailscale hesabı {login} uzaktan {what} için izinli değil. İzin vermek için laptoptaki "
                              f"config.yaml dosyasına şunu ekleyip botu yeniden başlat:  remote_control: "
                              f"{{tailscale_logins: [\"{login}\"]}}", "code": "REMOTE_NOT_ALLOWED"}
    return 403, {"error": f"{what} yalnızca bu bilgisayardan (127.0.0.1) veya izinli bir Tailscale hesabından "
                          f"(Tailscale Serve, *.ts.net adresi) yapılabilir"}


def _local_request(ctx):
    """Credential endpoints: server bound to loopback, request from loopback, Host header loopback
    (blocks DNS-rebinding), Origin (if any) the same local host."""
    req = ctx.__dict__.get("req") or {}
    h = req.get("headers") or {}
    host_ok = (getattr(ctx.cfg.server, "host", "") in LOOPBACK)
    peer_ok = req.get("peer") in LOOPBACK or str(req.get("peer", "")).startswith("::ffff:127.")
    hh = h.get("host", "").rsplit(":", 1)[0].strip("[]")
    origin = h.get("origin")
    origin_ok = origin is None or origin.split("://", 1)[-1].rsplit(":", 1)[0].strip("[]") in LOOPBACK
    return host_ok and peer_ok and hh in LOOPBACK and origin_ok


REMOTE_BINANCE_READONLY = ("/api/binance/test", "/api/binance/testnet/orphans/scan", "/api/binance/sync/start",
                           "/api/binance/sync/stop")


async def binance(ctx, method, path, body):
    import asyncio
    from binance_link.signed import LinkError
    sv = ctx.link
    if sv is None:
        return 503, {"error": "Binance bağlantı servisi bu süreçte yok"}
    if method == "GET" and path == "/api/binance/status":
        return 200, sv.status()
    if method != "POST":
        return None
    b = body if isinstance(body, dict) else {}
    if not _local_request(ctx):
        # Uzaktan (izinli Tailscale hesabı) yalnız SALT-OKUMA işlemler: bağlantı testi (kayıtlı anahtarla; gövdeden
        # anahtar ASLA alınmaz), yetim emir taraması, hesap akışı başlat/durdur.  Anahtar kaydet/sil, ortam değiştir,
        # emir/kapatma/hizalama/LIVE açma yalnız bu bilgisayardan.
        if path not in REMOTE_BINANCE_READONLY:
            return 403, {"error": "Bu Binance işlemi (anahtar, ortam, emir, kapatma, hizalama) yalnızca bu bilgisayardan "
                                  "(127.0.0.1) yapılabilir. Uzaktan yalnız bağlantı testi, yetim tarama ve hesap akışı "
                                  "başlat/durdur açıktır."}
        deny = _local_or_tailnet(ctx, "Binance bağlantı testi")
        if deny:
            return deny
        b = {"env": b.get("env")} if path == "/api/binance/test" else \
            {k: v for k, v in b.items() if k not in ("api_key", "api_secret", "key", "secret")}
    try:
        if path == "/api/binance/environment":
            return sv.set_environment(b.get("env"))
        if path == "/api/binance/test":
            code, out = await asyncio.to_thread(sv.run_test, b)
            # TESTNET: after a successful check the READ-ONLY account stream starts (no order is sent)
            if b.get("env") == "TESTNET" and code == 200 and out.get("last_success_ms") \
                    and sv.sync["TESTNET"]["state"] == "STOPPED" and sv.store.info("TESTNET")["stored"]:
                sv.start_sync({"env": "TESTNET"})
                out["stream"] = "kullanıcı veri akışı (salt okunur) başlatıldı"
            return code, out
        if path == "/api/binance/testnet/auto":
            return sv.set_auto(b)
        if path == "/api/binance/testnet/auto-align":
            return sv.testnet.set_auto_align(b)
        if path == "/api/binance/testnet/close":
            if b.get("confirm") is not True:
                return 400, {"error": "confirm: true gerekli"}
            return await asyncio.to_thread(sv.testnet.manual_close, b.get("trade_id"))
        if path == "/api/binance/testnet/orphans/scan":
            return await asyncio.to_thread(sv.testnet.orphan_scan)
        if path == "/api/binance/testnet/orphans/cancel":
            return await asyncio.to_thread(sv.testnet.orphan_cancel, b.get("scan_id"), b.get("client_ids") or [],
                                           b.get("confirm"))
        if path == "/api/binance/testnet/align":
            return await asyncio.to_thread(sv.testnet.align_symbol, b.get("symbol"), b.get("confirm"))
        if path == "/api/binance/testnet/test-plan":
            return await asyncio.to_thread(sv.testnet.test_plan, b.get("symbol") or "BTCUSDT", b.get("kind"))
        if path == "/api/binance/testnet/test-run":
            return await asyncio.to_thread(sv.testnet.test_run, b.get("plan_id"), b.get("confirm"))
        if path == "/api/binance/testnet/group-test-plan":   # OPT-003.1 C8: Demo grup emir testi (plan → onay → koş)
            return await asyncio.to_thread(sv.testnet.group_test_plan, b.get("symbols") or [],
                                           b.get("limits"), b.get("params"))
        if path == "/api/binance/testnet/group-test-run":
            return await asyncio.to_thread(sv.testnet.group_test_run, b.get("plan_id"), b.get("confirm"))
        if path == "/api/binance/save":
            return sv.save(b)
        if path == "/api/binance/delete":
            return sv.delete(b)
        if path == "/api/binance/order-test":
            return await asyncio.to_thread(sv.testnet_order_test, b)
        if path == "/api/binance/sync/start":
            return sv.start_sync(b)
        if path == "/api/binance/sync/stop":
            return sv.stop_sync(b.get("env"))
        if path == "/api/binance/live/enable":
            return sv.live_enable(b)
    except LinkError as e:                    # built without URL / headers / key / secret: safe to show
        hint = HINTS.get(e.stage, "")
        if "kayıtlı anahtar yok" in str(e):
            hint = ("Test emri, kullanıcı veri akışı ve otomatik işlem yalnızca 'Güvenli Kaydet' ile kaydedilmiş "
                    "anahtarı kullanır. Anahtarı formdan kontrol ettiyseniz önce kaydedin.")
        return (409 if e.stage == "config" else 502), {"error": f"Binance demo bağlantısı: {e}", "hint": hint,
                                                       "link_error": e.to_dict()}
    except Exception as e:                    # never echo the request body (it may contain the secret)
        return 500, {"error": f"iç hata ({type(e).__name__}); ayrıntı güvenlik nedeniyle gösterilmiyor"}
    finally:
        b.pop("api_secret", None)
        b.pop("api_key", None)
    return 404, {"error": "bilinmeyen Binance bağlantı uç noktası"}


# -------------------------------------------------------------------- router
async def notify(ctx, method, path, body):
    """Telegram notification settings (send-only bot).  The token is accepted here, stored encrypted and never
    returned; every answer carries only the masked form."""
    import asyncio
    sv = getattr(ctx, "notify", None)
    if sv is None:
        return 503, {"error": "bildirim servisi bu süreçte yok"}
    if method == "GET" and path == "/api/notify":
        return 200, sv.view()
    if method != "POST":
        return None
    if not _local_request(ctx):
        return 403, {"error": "bildirim ayarları yalnızca bu bilgisayardan (127.0.0.1) değiştirilebilir"}
    b = body if isinstance(body, dict) else {}
    if path == "/api/notify/token":
        return sv.save_token(b)
    if path == "/api/notify/token/delete":
        return sv.delete_token()
    if path == "/api/notify/settings":
        return sv.update_settings(b)
    if path == "/api/notify/test":
        return await asyncio.to_thread(sv.test_connection)
    if path == "/api/notify/find-chats":
        return await asyncio.to_thread(sv.find_chats)
    return 404, {"error": "bilinmeyen bildirim işlemi"}


async def newshub(ctx, method, path, q, body):
    """Haberler: market-wide + per-coin events, transfers, provider health / coverage, keys (masked only)."""
    hub = getattr(ctx, "news_hub", None)
    if hub is None:
        return 503, {"error": "haber merkezi bu süreçte çalışmıyor"}

    def one(k):
        v = q.get(k)
        return v[0] if isinstance(v, list) else v
    if method == "GET":
        if path == "/api/news/sentiment":
            rn = getattr(ctx, "runner", None)
            se = getattr(rn, "sentiment", None)
            if se is None:
                return 503, {"error": "haber duygu analizi çalışmıyor",
                             "reason": getattr(rn, "sentiment_error", None) or "haber ajanı kapalı ya da henüz başlamadı"}
            return 200, se.view()
        if path == "/api/news/feed":
            try:
                lim = max(1, min(300, int(one("limit") or 100)))
            except ValueError:
                return 400, {"error": "limit sayı olmalı"}
            return 200, {"items": hub.feed(one("asset"), one("provider"), one("type"), lim), "view": hub.view()}
        if path == "/api/news/sources":
            return 200, {"sources": hub.sources(), "view": hub.view()}
        if path == "/api/news/coverage":
            return 200, {"coverage": hub.coverage(), "view": hub.view()}
        if path == "/api/news/transfers":
            return 200, {"items": hub.store.transfers(0, one("asset"), 100)}
        if path == "/api/news/registry":
            return 200, {"entries": hub.entries, "error": hub.registry.load_error}
        return None
    if method != "POST":
        return None
    if not _local_request(ctx):
        return 403, {"error": "haber ayarları yalnızca bu bilgisayardan (127.0.0.1) değiştirilebilir"}
    b = body if isinstance(body, dict) else {}
    if path == "/api/news/settings":
        return hub.update_settings(b)
    if path == "/api/news/key":
        from binance_link.secret_store import SecretStoreError
        name = b.get("name")
        if name not in ("CRYPTOPANIC_API_KEY", "WHALE_ALERT_API_KEY"):
            return 400, {"error": "bilinmeyen anahtar adı"}
        try:
            if b.get("delete"):
                hub.keys.delete(name)
                return 200, {"ok": True, "key": {k: v for k, v in hub.keys.info(name).items()}}
            info = hub.keys.save(name, b.get("value"))
            return 200, {"ok": True, "key": info}
        except SecretStoreError as e:
            return 400, {"error": str(e)}
        finally:
            b.pop("value", None)
    if path == "/api/news/registry":
        base = str(b.get("base_asset") or "").upper()
        if not base:
            return 400, {"error": "base_asset gerekli"}
        err = hub.registry.save_user(base, {k: v for k, v in b.items() if k != "base_asset"})
        if err:
            return 400, {"error": "; ".join(err)}
        act = dict(hub.active)
        hub.active = {}
        hub.set_active(act)
        return 200, {"ok": True, "entry": hub.entries.get(base)}
    return 404, {"error": "bilinmeyen haber işlemi"}


def _notify_records(ctx, recs):
    n = getattr(ctx, "notify", None)
    if n is not None and recs:
        n.on_records(recs)                           # read-only tap; never raises


def strategy_perf_view(ctx, f, t):
    """Strateji Performansı (shared by the page, the Raporlar cards and the daily report)."""
    from . import strategy_perf as SP
    lg = getattr(ctx.link, "ledger", None) if ctx.link is not None else None
    cycles, note = [], None
    if lg is None:
        note = "Binance Demo işlem defteri bu süreçte yok (bağlantı kurulmamış): işlem sayıları 0, skor üretilmez"
    else:
        cycles = lg.db.cycles(lg.env)
    strategies = SP.strategies_from_registry(ctx.settings, SP.version_key_fn(ctx.orchestrator, ctx.settings))
    from .decision import find_snapshot

    def recover(c):
        return find_snapshot(ctx.orchestrator, c.get("signal_id"))
    lv = None
    if lg is not None:
        try:
            lv = {k: v for k, v in lg.view().items() if k in ("last_sync_ms", "last_error", "income_synced_to_ms")}
        except Exception as e:                       # noqa: BLE001
            lv = {"last_error": f"{type(e).__name__}"}
    out = SP.performance(cycles, strategies, f, t, note, recover=recover, ledger_view=lv)
    rs = getattr(ctx, "reports", None)
    rej = None
    if rs is not None:
        try:
            rej = rs.rejected_counts()
        except Exception:                            # noqa: BLE001 - counts are informative only
            rej = None
    for c in out.get("cards", []):
        oc = (rej or {}).get(c["strategy_id"]) if rej is not None else None
        c["rejected"] = None if rej is None else {
            "risk_rejected": (oc or {}).get("RISK_REJECTED", 0) + (oc or {}).get("RISK_HALT", 0),
            "blocked": (oc or {}).get("BLOCKED", 0),
            "note": "orkestratörün seçtiği adaylardan risk / engel nedeniyle açılmayanlar (tüm sürümler, tüm zaman)"}
    return out


def snapshot_store_view(ctx) -> dict:
    """T31 (read only): refused overwrite attempts of the decision-record store of THIS process (list is capped at
    50 and resets on restart).  No orchestrator store -> UNRATED, never 0."""
    st = getattr(getattr(ctx, "orchestrator", None), "store", None)
    if st is None or not hasattr(st, "immutable_conflicts"):
        return {"status": "UNRATED", "reasons": ["ORCHESTRATOR_STORE_MISSING"], "conflicts_total": None,
                "last5": [], "note": "orkestratör kayıt deposu okunamadı"}
    conf = [c for c in list(st.immutable_conflicts or []) if hasattr(c, "get")]
    return {"status": "OK", "reasons": [], "conflicts_total": len(conf), "last5": conf[-5:],
            "note": "yalnız bu süreçteki reddedilen üzerine yazma denemeleri (en çok 50, yeniden başlayınca sıfırlanır)"}


async def reports_api(ctx, method, path, q, body, t):
    import asyncio
    rs = getattr(ctx, "reports", None)
    if rs is None:
        return 503, {"error": "rapor servisi bu süreçte çalışmıyor"}
    if method == "GET":
        if path == "/api/reports":
            return 200, {**rs.view(), "snapshot_store": snapshot_store_view(ctx)}
        if path == "/api/reports/item":
            r = rs.store.get(q.get("id") or "")
            if r is None:
                return 404, {"error": "rapor bulunamadı"}
            if r["kind"] == "DAILY":
                r["sends"] = rs.store.sends(r["period_key"])
            return 200, r
        return None
    if method != "POST":
        return None
    b = body if isinstance(body, dict) else {}
    try:
        if path == "/api/reports/diagnostic":
            from reports.daily import day_bounds
            from datetime import date
            hours = b.get("hours")
            if b.get("day"):
                fr, to = day_bounds(date.fromisoformat(str(b["day"])))
            else:
                h = float(hours if hours is not None else 24)
                if not 0 < h <= 24 * 31:
                    return 400, {"error": "dönem 1 saat – 31 gün"}
                to, fr = t, t - int(h * 3_600_000)
            r = await asyncio.to_thread(rs.generate_diagnostic, fr, to, b.get("symbol") or None, b.get("error_class") or "ALL")
            return 200, r
        if path == "/api/reports/daily/run":
            from datetime import date
            d = date.fromisoformat(str(b.get("day") or ""))
            from reports.daily import local_day
            if d >= local_day(t):
                return 400, {"error": "yalnızca bitmiş bir gün için (bugün henüz bitmedi)"}
            r = await asyncio.to_thread(rs.generate_daily, d, "MANUAL")
            return 200, {k: v for k, v in r.items() if k != "json"}
        if path == "/api/reports/send":
            r = await asyncio.to_thread(rs.send, str(b.get("report_id") or ""), "MANUAL", bool(b.get("confirm_resend")))
            return 200, r
        if path in ("/api/reports/email/settings", "/api/reports/email/forget"):
            if not _local_request(ctx):
                return 403, {"error": "e-posta kimlik bilgileri yalnızca bu bilgisayardan (127.0.0.1) değiştirilebilir"}
            if path.endswith("forget"):
                return 200, rs.forget_password()
            return 200, rs.update_settings(b)
        if path == "/api/reports/email/test":
            return 200, await asyncio.to_thread(rs.test_email)
    except KeyError as e:
        return 404, {"error": str(e).strip("'")}
    except ValueError as e:
        return 400, {"error": str(e)}
    except Exception as e:                           # noqa: BLE001
        from reports.redact import redact_text
        return 500, {"error": redact_text(f"{type(e).__name__}: {str(e)[:200]}")}
    return 404, {"error": "bilinmeyen rapor uç noktası"}


def stats_api(ctx, method, path, body):
    """İstatistiksel Model Kütüphanesi (MEMOBOT-OPT-003 P).  Reading is allowed like every other panel; changing
    settings, profiles and running a model test only from this computer (127.0.0.1)."""
    e = getattr(ctx, "statlib", None)
    if e is None:
        return 503, {"error": "istatistik motoru bu süreçte yok"}
    if method == "GET" and path == "/api/stats/models":
        return 200, {**e.view(), "audit": e.audit_tail(30)}
    if method != "POST":
        return 405, {"error": "yöntem desteklenmiyor"}
    if not _local_request(ctx):
        return 403, {"error": "model ayarları yalnızca bu bilgisayardan (127.0.0.1) değiştirilebilir"}
    b = body if isinstance(body, dict) else {}
    by = str(b.get("by") or "arayüz (yerel kullanıcı)")[:80]
    if path == "/api/stats/models":
        return e.apply(b, by=by)
    if path == "/api/stats/test":
        mid = b.get("model_id")
        if not isinstance(mid, str):
            return 400, {"error": "model_id gerekli"}
        return 200, e.test(mid)
    if path == "/api/stats/profile/save":
        return e.save_profile(b.get("name"), by=by)
    if path == "/api/stats/profile/load":
        if b.get("confirm") is not True:
            return 400, {"error": "confirm: true gerekli"}
        return e.load_profile(b.get("name"), by=by)
    return 404, {"error": "bilinmeyen istatistik uç noktası"}


def research_api(ctx, method, path, body):
    """MQTP RES-008 Araştırma Laboratuvarı.  research.panel_enabled kapalıysa yalnız {enabled: false}.  Okuma her
    panel gibi; değişiklik (istatistik ayar geri alma, model emekliliği, yaşam döngüsü geçişi) yalnız bu bilgisayardan
    (127.0.0.1), confirm: true ile.  Araştırma canlıya hiçbir şey uygulamaz."""
    rc = getattr(getattr(ctx, "cfg", None), "research", None)
    if rc is None or not getattr(rc, "panel_enabled", False):
        if method == "GET" and path == "/api/research/summary":
            return 200, {"enabled": False, "note": "config.yaml research.panel_enabled: false (varsayılan kapalı)"}
        return 403, {"error": "Araştırma Laboratuvarı kapalı (config.yaml research.panel_enabled)"}
    import os as _os

    from research import lifecycle as RL
    from research import report as RS
    data = ctx.cfg.storage.dir
    e = getattr(ctx, "statlib", None)
    reg_dir = _os.path.join(data, "research", "lifecycle")
    if method == "GET" and path == "/api/research/summary":
        return 200, {"enabled": True, **RS.summary(data, e)}
    if method != "POST":
        return 405, {"error": "yöntem desteklenmiyor"}
    if not _local_request(ctx):
        return 403, {"error": "araştırma değişiklikleri yalnızca bu bilgisayardan (127.0.0.1) yapılabilir"}
    b = body if isinstance(body, dict) else {}
    if b.get("confirm") is not True:
        return 400, {"error": "confirm: true gerekli"}
    by = str(b.get("by") or "arayüz (yerel kullanıcı)")[:80]
    if path.startswith("/api/research/stat/") and e is None:
        return 503, {"error": "istatistik motoru bu süreçte yok"}
    if path == "/api/research/stat/rollback":
        return e.rollback(str(b.get("version") or ""), by=by, confirm=True)
    if path == "/api/research/stat/retire":
        return RL.retire_model(e, RL.Registry(reg_dir), str(b.get("model_id") or ""), str(b.get("reason") or ""),
                               by=by, confirm=True, evidence=b.get("evidence"), cascade=bool(b.get("cascade")))
    if path == "/api/research/stat/unretire":
        mid = str(b.get("model_id") or "")
        code, out = e.apply({"confirm": True, "unretire": [mid]}, by=by)
        if code == 200:
            reg = RL.Registry(reg_dir)
            iid = next((i for i, x in reg.items.items() if x["kind"] == "model" and x["ref"] == mid
                        and x["state"] == "RETIRED"), None)
            if iid:
                reg.transition(iid, "reopen", by=by)
        return code, out
    if path == "/api/research/lifecycle/transition":
        return RL.Registry(reg_dir).transition(str(b.get("item_id") or ""), str(b.get("action") or ""), by=by,
                                               confirm=True, reason=str(b.get("reason") or ""),
                                               evidence=b.get("evidence"))
    return 404, {"error": "bilinmeyen araştırma uç noktası"}


async def handle(ctx, method, path, q, body, t):
    if path.startswith("/api/stats/"):
        return stats_api(ctx, method, path, body)
    if path.startswith("/api/research/"):
        return research_api(ctx, method, path, body)
    if path == "/api/reports" or path.startswith("/api/reports/"):
        r = await reports_api(ctx, method, path, q, body, t)
        if r is not None:
            return r
    if path.startswith("/api/news/"):
        r = await newshub(ctx, method, path, q, body)
        if r is not None:
            return r
    if path.startswith("/api/binance/"):
        return await binance(ctx, method, path, body)
    if path == "/api/notify" or path.startswith("/api/notify/"):
        r = await notify(ctx, method, path, body)
        if r is not None:
            return r
    parts = [p for p in path.split("/") if p]          # api, x, ...
    if method == "GET":
        if path == "/api/strategies":
            return strategies_list(ctx, t)
        if len(parts) == 4 and parts[1] == "strategies" and parts[3] == "cohorts":
            try:
                return strategy_cohorts(ctx, parts[2], q, t)
            except ValueError as e:
                return 400, {"error": str(e)}
        if len(parts) == 3 and parts[1] == "strategies":
            return strategy_detail(ctx, parts[2], t, diag_wait=False)      # T26: never blocks the event loop
        if path == "/api/market/universe":
            return (200, ctx.market.view()) if ctx.market else (503, {"error": "grafik listesi servisi yok"})
        if path == "/api/market/klines":
            if not ctx.market:
                return 503, {"error": "grafik servisi yok"}
            try:
                lim = int(q.get("limit", 300))
            except ValueError:
                return 400, {"error": "limit sayı olmalı"}
            return await ctx.market.klines(q.get("symbol", ""), q.get("interval", "15m"), lim)
        if path == "/api/backtest/config":
            return (200, ctx.backtest.config_view()) if ctx.backtest else (503, {"error": "backtest servisi yok"})
        if path == "/api/backtest/status":
            return (200, ctx.backtest.status_view()) if ctx.backtest else (503, {"error": "backtest servisi yok"})
        if path == "/api/backtest/list":
            return (200, ctx.backtest.list_results()) if ctx.backtest else (503, {"error": "backtest servisi yok"})
        if path == "/api/backtest/multileg":
            return (200, ctx.backtest.multileg_view()) if ctx.backtest else (503, {"error": "backtest servisi yok"})
        if path == "/api/backtest/result":
            if not ctx.backtest:
                return 503, {"error": "backtest servisi yok"}
            r = ctx.backtest.result(q.get("id"))
            return (200, r) if r else (404, {"error": "sonuç bulunamadı"})
        if path == "/api/logs":
            return logs(ctx, q, t)
        if path == "/api/execution/daily":
            return daily(ctx, t)
        if path == "/api/risk/panel":
            env = q.get("env")
            return risk_panel(ctx, t, env[0] if isinstance(env, list) else env)
        if path in ("/api/testnet/positions", "/api/testnet/trades", "/api/portfolio"):
            from . import portfolio as PF
            lg = getattr(ctx.link, "ledger", None) if ctx.link is not None else None
            if path == "/api/testnet/positions":
                return 200, PF.positions_view(ctx.link, t)
            try:
                f = PF.parse_filters(q)
            except ValueError as e:
                return 400, {"error": str(e)}
            if path == "/api/testnet/trades":
                return 200, PF.trades_view(lg, f, limit=int(q.get("limit") or 500))
            return 200, PF.portfolio_view(lg, f, t)
        if path == "/api/multileg":                          # OPT-003.1 C8: read-only group engine state
            tn = getattr(ctx.link, "testnet", None) if ctx.link is not None else None
            if tn is None or not hasattr(tn, "group_view"):
                return 200, {"attached": False, "groups": [], "blocked_new_entries": False,
                             "note": "Binance Demo bağlantısı yok"}
            v = tn.group_view()
            strat = getattr(ctx, "strategy", None)
            if strat is not None and hasattr(strat, "group_view"):
                try:
                    v["strategy"] = strat.group_view()
                except Exception as e:                       # noqa: BLE001 - the view must never break the page
                    v["strategy"] = {"error": f"{type(e).__name__}: {e}"}
            return 200, v
        if path == "/api/strategy-performance":
            from . import strategy_perf as SP
            try:
                f = SP.parse_filters(q)
            except ValueError as e:
                return 400, {"error": str(e)}
            return 200, strategy_perf_view(ctx, f, t)
        if path == "/api/risk/limits":
            if ctx.risk is None:
                return 503, {"error": "risk ajanı yok"}
            env = (q.get("env") or [None])[0] if isinstance(q.get("env"), list) else q.get("env")
            return 200, ctx.risk.limits_view(t, env)
        if path == "/api/signals/waiting":
            o = ctx.orchestrator
            return (200, {"now_ms": t, "signals": o.waiting_view(t)}) if o is not None else (503, {"error": "orkestratör yok"})
        if path == "/api/news/summary":
            return news_summary(ctx, t)
        if path == "/api/app":
            return 200, app_info(ctx, t)
        if path == "/api/trades":
            from memobot.trades import view as trades_view
            unc = getattr(ctx.orchestrator, "exec_uncertain", None) if ctx.orchestrator is not None else None
            return trades_view(ctx.execution, q, t, unc, getattr(ctx, "paper_archive", None))
        if path == "/api/metrics":
            from memobot.metrics_view import system_metrics
            return 200, system_metrics(ctx, t)
        if path == "/api/health":                       # DATA-012: tek bakışta sağlık (salt okunur)
            from memobot.health import health
            from memobot.metrics_view import system_metrics
            return 200, health(system_metrics(ctx, t), ctx.engine, ctx.cfg)
        if path == "/api/data/pipeline":
            from memobot.pipeline_view import pipeline_view
            return 200, pipeline_view(ctx, t)
        if path == "/api/s11":
            sv = getattr(ctx, "s11", None)
            if sv is None:
                return 503, {"error": "Strateji 11 servisi bu süreçte çalışmıyor (SUITE10 + Orkestratör gerekli)"}
            return 200, sv.view()
        if path == "/api/scan":
            sc = getattr(ctx, "scan", None)
            if sc is None:
                return 503, {"error": "Top-100 tarayıcı bu süreçte çalışmıyor (SUITE10 + orkestratör gerekli)"}
            return 200, sc.view(t)
        if path == "/api/trailing":
            from memobot.trailing_api import view as trailing_view
            return trailing_view(ctx, t)
        if path == "/api/tuning/history":
            tu = getattr(ctx, "tuner", None)
            return (200, tu.history_view(q.get("strategy") or None)) if tu is not None else \
                (503, {"error": "otomatik ayar döngüsü yok"})
        if path == "/api/tuning/status":
            tu = getattr(ctx, "tuner", None)
            return (200, tu.status_view()) if tu is not None else (503, {"error": "otomatik ayar döngüsü yok"})
        if path == "/api/update/status":
            u = getattr(ctx, "updater", None)
            return (200, u.status_view()) if u is not None else (503, {"error": "güncelleme servisi yok"})
        if path == "/api/cloud/status":
            from memobot.cloud_api import status as cl_status
            return cl_status(ctx, t)
        if path == "/api/optimizer/status":
            from memobot.optimizer_api import status as opt_status
            return opt_status(ctx, t)
        if path == "/api/optimizer/list":
            from memobot.optimizer_api import list_results as opt_list
            return opt_list(ctx, t)
        if path == "/api/optimizer/options":
            from memobot.optimizer_api import options as opt_options
            return opt_options(ctx, t)
        if path == "/api/optimizer/result":
            from memobot.optimizer_api import result as opt_result
            return opt_result(ctx, q.get("id"), t)
        if path == "/api/trades/decision":
            from memobot.decision import explain as decision_explain
            tid = (q.get("trade_id") or "").strip()
            if not tid:
                return 400, {"error": "trade_id gerekli"}
            return decision_explain(ctx.execution, ctx.orchestrator, tid, t)
        if path == "/api/trades/candles":
            from memobot.trades import candles as trade_candles
            sym = (q.get("symbol") or "").upper()
            known = set(ctx.cfg.symbols) | set(getattr(ctx.engine, "syms", {}) or {})
            if ctx.execution is not None:
                known |= {p["symbol"] for p in ctx.execution.positions.values()}
            if sym not in known:
                return 404, {"error": "yalnızca işlem yapılan / taranan semboller için"}
            rest = getattr(ctx.market, "rest", None) if ctx.market is not None else None
            return await trade_candles(ctx.storage, rest, q, t)
        if path == "/api/coordinator":
            co = ctx.coordinator
            if co is None:
                return 503, {"error": "Strateji Koordinatörü bu süreçte çalışmıyor (SUITE10 + coordinator.enabled gerekli)"}
            try:
                lim = max(10, min(400, int(q.get("limit", 150))))
            except ValueError:
                lim = 150
            return 200, co.view(t, lim)
        return None
    if method == "POST":
        if len(parts) == 4 and parts[1] == "strategies":
            return strategy_post(ctx, parts[2], parts[3], body, t)
        if path == "/api/strategies/bulk":
            return strategy_post(ctx, None, "bulk", body, t)
        if path == "/api/backtest/run":
            return ctx.backtest.start(body) if ctx.backtest else (503, {"error": "backtest servisi yok"})
        if path == "/api/backtest/multileg":
            if not ctx.backtest:
                return 503, {"error": "backtest servisi yok"}
            deny = _local_or_tailnet(ctx, "backtest başlatma")
            if deny:
                return deny
            return ctx.backtest.start_multileg(body)
        if path in ("/api/backtest/strategy-settings", "/api/backtest/strategy-settings/reset"):
            return backtest_override_post(ctx, path, body)
        if path == "/api/backtest/settings":
            return ctx.backtest.save_settings(body) if ctx.backtest else (503, {"error": "backtest servisi yok"})
        if path == "/api/control/kill-switch":
            return kill_switch(ctx, body, t)
        if path == "/api/risk/entry-guards":
            return entry_guards_post(ctx, body, t)
        if path == "/api/control/shutdown":
            return local_shutdown(ctx, body)
        if path == "/api/positions/close":
            return manual_close(ctx, body, t)
        if path in ("/api/risk/limits", "/api/risk/limits/preview"):
            return risk_limits_post(ctx, path, body, t)
        if path == "/api/signals/priority":
            return signal_priority(ctx, body, t)
        if path == "/api/trailing":
            from memobot.trailing_api import update as trailing_update
            return trailing_update(ctx, body, t)
        if path == "/api/optimizer/settings":
            from memobot.optimizer_api import save_settings as opt_save
            return opt_save(ctx, body, t)
        if path == "/api/optimizer/start":
            from memobot.optimizer_api import start as opt_start
            return opt_start(ctx, body, t)
        if path == "/api/optimizer/stop":
            from memobot.optimizer_api import stop as opt_stop
            return opt_stop(ctx, body, t)
        if path in ("/api/tuning/gates", "/api/tuning/approve", "/api/tuning/reject", "/api/tuning/process"):
            tu = getattr(ctx, "tuner", None)
            if tu is None:
                return 503, {"error": "otomatik ayar döngüsü yok"}
            b = body if isinstance(body, dict) else {}
            if path == "/api/tuning/gates":
                return tu.save_gates(b)
            if path == "/api/tuning/process":
                o = getattr(ctx, "optimizer", None)
                doc = o.result(str(b.get("id") or "")) if o is not None else None
                if doc is None:
                    return 404, {"error": "sonuç bulunamadı"}
                import asyncio
                return 200, {"decisions": await asyncio.to_thread(tu.process, doc), "status": tu.status_view()}
            fn = tu.approve if path == "/api/tuning/approve" else tu.reject
            return fn(str(b.get("strategy_id") or ""), b.get("version"), b.get("confirm"))
        if path in ("/api/update/apply", "/api/update/settings", "/api/update/check"):
            u = getattr(ctx, "updater", None)
            if u is None:
                return 503, {"error": "güncelleme servisi yok"}
            if path == "/api/update/apply":
                return u.apply((body or {}).get("confirm"))
            if path == "/api/update/settings":
                return u.save_settings(body)
            import asyncio
            await asyncio.to_thread(u.check)
            return 200, u.status_view()
        if path in ("/api/cloud/settings", "/api/cloud/token", "/api/cloud/key/generate", "/api/cloud/key/reveal",
                    "/api/cloud/plan", "/api/cloud/sync"):
            from memobot import cloud_api as CA
            fn = {"/api/cloud/settings": CA.save_settings, "/api/cloud/token": CA.save_token,
                  "/api/cloud/key/generate": CA.generate_key, "/api/cloud/key/reveal": CA.reveal_key,
                  "/api/cloud/plan": CA.save_plan}.get(path)
            return fn(ctx, body, t) if fn else await CA.sync_now(ctx, body, t)
        if path in ("/api/coordinator/policy", "/api/coordinator/refresh-scores"):
            co = ctx.coordinator
            if co is None:
                return 503, {"error": "Strateji Koordinatörü bu süreçte çalışmıyor"}
            if path.endswith("refresh-scores"):
                co.refresh_scores(t)
                return 200, {"ok": True, "score_meta": co.score_meta}
            ok, err, new = co.update_policy(body if isinstance(body, dict) else None, t)
            if not ok:
                return 400, {"error": "geçersiz politika", "errors": err}
            return 200, {"ok": True, "policy": new, "policy_version": co.policy.version,
                         "effective": "bir sonraki kapanan 15m mumdaki kararlardan itibaren"}
        return 404, {"error": "bilinmeyen POST uç noktası"}
    return None


def app_info(ctx, t):
    eng = getattr(getattr(ctx.cfg, "strategy", None), "engine", None)
    return {"product": "Memobot", "now_ms": t, "trading_mode": TRADING_MODE,
            "modes": [{"id": "BINANCE_DEMO", "enabled": True, "label": "BINANCE DEMO",
                       "reason": "Tek emir yürütme modu: Binance Demo hesabı (gerçek para değildir)."},
                      {"id": "PAPER", "enabled": False, "label": "PAPER",
                       "reason": "PAPER emir yürütmesi kaldırıldı; simülasyon yalnızca Backtest ekranında. Eski PAPER "
                                 "işlemleri geçmiş kayıt olarak görülebilir."},
                      {"id": "LIVE", "enabled": False, "label": "LIVE",
                       "reason": "Canlı işlem devre dışı ve kilitli: üretim hostlarına emir gönderilmez."}],
            "symbols_trading": list(ctx.cfg.symbols), "strategy_engine": eng,
            "symbols_scanned": [r["symbol"] for r in ctx.scan.view(t)["scanned"]] if getattr(ctx, "scan", None) else [],
            "orchestrator_mode": getattr(ctx.orchestrator, "mode", None),
            "services": {"market": ctx.market is not None, "backtest": ctx.backtest is not None,
                         "strategy_suite": _suite(ctx) is not None, "news": ctx.news is not None,
                         "risk": ctx.risk is not None, "execution": ctx.execution is not None,
                         "optimizer": getattr(ctx, "optimizer", None) is not None, "cloud": getattr(ctx, "cloud", None) is not None},
            "paper_archive": {"available": getattr(ctx, "paper_archive", None) is not None,
                              "positions": getattr(getattr(getattr(ctx, "paper_archive", None), "archive", None),
                                                   "positions", 0)},
            "note": "Emirler yalnızca Binance Demo hesabına gider (gerçek para değildir). LIVE kilitli."}


__all__ = ["handle", "Ctx", "ORDER", "copy"]
