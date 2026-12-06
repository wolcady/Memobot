"""Immutable decision snapshot of one trade entry (İşlem Analizi → İşlem Karar Açıklaması).

Written ONCE by the Orchestrator at the moment a simulated entry order is submitted - and, with
outcome RISK_REJECTED / RISK_HALT, when the Risk Manager rejects a forwarded signal - from the values
the agents produced for that decision - nothing is recomputed, estimated or filled in later.  The
record is append-only (records table, INSERT OR IGNORE) and carries a content hash so a later
change can be detected.  It is display-only: building it never changes a signal, a coordinator
choice, a risk decision or an order (any failure here is recorded and ignored by the flow).
"""
from __future__ import annotations

import copy
import hashlib
import json

from data_agent import common as DC

SCHEMA = "decision_snapshot-1"
_NEWS_EVENTS_MAX = 12


_HASH_SKIP = ("content_hash", "record_kind", "event_type", "orchestrator_run_id", "mode", "simulated_only", "run_id")


def content_hash(snap: dict) -> str:
    """Hash of the STORED form (OPT-003 fix): the body is canonicalised through one JSON round-trip first, so
    non-string dict keys (e.g. the news score scale {0: .., 25: .., 100: ..}) sort the same before and after the
    record is written.  For bodies without such keys the value is identical to the original hash."""
    body = {k: v for k, v in snap.items() if k not in _HASH_SKIP}
    return hashlib.sha256(DC.dumps(json.loads(DC.dumps(body))).encode()).hexdigest()


def _legacy_hash(snap: dict) -> str:
    """Hash as written before 2026-12-02: int keys were sorted numerically, then stored as strings.  Restores
    all-numeric keys to numbers - a deterministic re-encoding, nothing is estimated or changed."""
    def num(k):
        try:
            return int(k)
        except ValueError:
            return float(k)

    def fix(x):
        if isinstance(x, dict):
            if x and all(isinstance(k, str) and k.lstrip("-").replace(".", "", 1).isdigit() for k in x):
                return {num(k): fix(v) for k, v in x.items()}
            return {k: fix(v) for k, v in x.items()}
        if isinstance(x, list):
            return [fix(v) for v in x]
        return x
    body = {k: v for k, v in snap.items() if k not in _HASH_SKIP}
    return hashlib.sha256(DC.dumps(fix(body)).encode()).hexdigest()


def verify(snap: dict) -> tuple[bool, str | None]:
    """(verified, method): CANONICAL, or LEGACY_NUMERIC_KEYS for records hashed before the fix."""
    h = (snap or {}).get("content_hash")
    if not h:
        return False, None
    if h == content_hash(snap):
        return True, "CANONICAL"
    if h == _legacy_hash(snap):
        return True, "LEGACY_NUMERIC_KEYS"
    return False, None


INTEGRITY_SAMPLE = 5


def integrity(snaps, sample=INTEGRITY_SAMPLE) -> dict:
    """OPT-004 T07: read-only audit of stored decision snapshots - is every record still the one that was written?

    Nothing is rewritten, re-hashed, repaired or filled in: a record without a hash is REPORTED, not hashed now.
    Two records for the same signal with different content mean one of them was written over something else, which
    this surfaces instead of hiding.  Missing records are UNRATED with a reason - never counted as "all good".
    """
    out = {"status": "UNRATED", "total": 0, "canonical": 0, "legacy": 0, "hash_missing": 0, "mismatch": 0,
           "not_mapping": 0, "mismatch_ids": [], "hash_missing_ids": [], "duplicate_signals": [], "reasons": []}
    if snaps is None:
        out["reasons"].append("SNAPSHOT_RECORDS_NOT_READ")
        return out
    by_ref = {}
    for sn in snaps:
        if not hasattr(sn, "get"):
            out["not_mapping"] += 1
            continue
        out["total"] += 1
        ok, method = verify(sn)
        if ok:
            out["legacy" if method == "LEGACY_NUMERIC_KEYS" else "canonical"] += 1
        elif not sn.get("content_hash"):
            out["hash_missing"] += 1
            if len(out["hash_missing_ids"]) < sample:
                out["hash_missing_ids"].append(sn.get("record_id"))
        else:
            out["mismatch"] += 1
            if len(out["mismatch_ids"]) < sample:
                out["mismatch_ids"].append(sn.get("record_id"))
        ref = sn.get("ref_id")
        if ref is not None:
            by_ref.setdefault(ref, []).append((sn.get("record_id"), sn.get("content_hash")))
    for ref, rows in sorted(by_ref.items(), key=lambda kv: str(kv[0])):
        if len(rows) > 1 and len({h for _, h in rows}) > 1 and len(out["duplicate_signals"]) < sample:
            out["duplicate_signals"].append({"ref_id": ref, "record_ids": [r for r, _ in rows]})
    if out["not_mapping"]:
        out["reasons"].append("NON_MAPPING_RECORD")
    if out["hash_missing"]:
        out["reasons"].append("CONTENT_HASH_MISSING")
    if out["mismatch"]:
        out["reasons"].append("CONTENT_HASH_MISMATCH")
    if out["duplicate_signals"]:
        out["reasons"].append("DIFFERENT_SNAPSHOTS_FOR_ONE_SIGNAL")
    if out["total"] == 0:
        out["reasons"].append("NO_SNAPSHOT_IN_PERIOD")
        return out
    out["status"] = "MISMATCH" if out["reasons"] else "OK"
    return out


def _news(run_news, ctx, policy, rechecks):
    if ctx is None:
        return {"status": (run_news or {}).get("status") or "NOT_RECORDED", "run": run_news, "policy": policy,
                "policy_rechecks": rechecks, "events": [], "upcoming": []}

    def ev(v):
        it = (v.get("items") or [{}])[0]
        return {"event_id": v.get("event_id"), "event_version": v.get("event_version"),
                "summary_tr": v.get("summary_tr"), "title": it.get("title"), "publisher": it.get("publisher"),
                "impact": v.get("impact"), "direction": v.get("direction"), "lifecycle": v.get("lifecycle"),
                "news_event_type": v.get("news_event_type"), "available_at_ms": v.get("available_at_ms"),
                "event_time": v.get("event_time")}
    evs, ups = ctx.get("events") or [], ctx.get("upcoming") or []
    return {"status": "RECORDED", "news_snapshot_id": ctx.get("news_snapshot_id"),
            "decision_cutoff_at_ms": ctx.get("decision_cutoff_at_ms"),
            "cutoff_semantics": ctx.get("cutoff_semantics"),
            "quality": ctx.get("quality"), "counts": ctx.get("counts"),
            "required_missing": (ctx.get("coverage") or {}).get("required_missing"),
            "no_news_is_known": (ctx.get("coverage") or {}).get("no_news_is_known"),
            "events": [ev(v) for v in evs[:_NEWS_EVENTS_MAX]], "events_total": len(evs),
            "upcoming": [ev(v) for v in ups[:_NEWS_EVENTS_MAX]], "upcoming_total": len(ups),
            "policy": policy, "policy_rechecks": rechecks, "run": run_news}


def _coordinator(dec, full_score, scoring_explain):
    if dec is None:
        return None
    sel = dec.get("selected") or {}
    return {"decision_id": dec.get("decision_id"), "decision_status": dec.get("decision_status"),
            "intent": dec.get("intent"), "strategy_id": dec.get("strategy_id"),
            "reason_codes": dec.get("reason_codes"), "explanation": dec.get("explanation"),
            "score_used": sel.get("score"),                     # exactly what decide_pure ranked with
            "score_record": full_score,                         # components / metrics behind that score
            "scoring_explain": scoring_explain,                 # configured weights / bounds at that moment
            "selected_checks": sel.get("checks"), "selected_reason_codes": sel.get("reason_codes"),
            "candidates": [{"strategy_id": s.get("strategy_id"), "strategy_name": s.get("strategy_name"),
                            "direction": s.get("direction"), "timeframe": s.get("timeframe"),
                            "reason_codes": s.get("reason_codes"), "score": s.get("score")}
                           for s in dec.get("candidates") or []],
            "rejected": dec.get("rejected"), "conflicting_strategy_ids": dec.get("conflicting_strategy_ids"),
            "score_margin": dec.get("score_margin"), "policy": dec.get("policy"),
            "policy_version": dec.get("policy_version"), "scoring_version": dec.get("scoring_version"),
            "strategy_config_version": dec.get("strategy_config_version"), "llm": dec.get("llm")}


_RISK_KEYS = ("record_id", "decision", "reason_codes", "phase", "risk_mode", "quantity", "notional", "margin",
              "effective_leverage", "planned_risk_usdt", "planned_risk_pct_equity", "stop_price",
              "entry_reference_price", "target_r", "equity", "limits", "reserved_before", "reserved_after",
              "locks", "approval_valid_until_ms", "price_basis", "loss_note", "at_ms")


def _risk(dec):
    if not isinstance(dec, dict):
        return None
    r = {k: copy.deepcopy(dec.get(k)) for k in _RISK_KEYS if k in dec}
    sz = dec.get("sizing") or {}
    r["sizing"] = {k: sz.get(k) for k in ("entry", "stop", "stop_distance", "cost_ratio", "risk_budget",
                                          "caps_notional", "binding") if k in sz}
    liq = dec.get("liquidation") or {}
    r["liquidation"] = {k: liq.get(k) for k in ("price", "buffer_pct", "source", "note") if k in liq}
    return r


def build(*, orch_run_id, mode, run, cand, ev, data, news_run, news_ctx, coord_dec, coord_full_score,
          scoring_explain, risk_dec, order, t, outcome="SIMULATED_ORDER_SUBMITTED", trailing=None) -> dict:
    raw = (ev or {}).get("raw_technical_results") or {}
    owner = cand.get("owner_strategy")
    cut = (run or {}).get("decision_cutoff_at_ms")
    avail = (data or {}).get("available_at_ms")
    policy = {"news_policy_snapshot_id": (ev or {}).get("news_policy_snapshot_id"),
              "mode": (ev or {}).get("news_policy_mode"), "allowed_directions": (ev or {}).get("allowed_directions"),
              "reason_codes": ((ev or {}).get("policy") or {}).get("reason_codes"),
              "coverage": (ev or {}).get("news_coverage")}
    snap = {
        "record_id": DC.sha_id("dsnap", cand["signal_id"]), "ref_id": cand["signal_id"], "schema": SCHEMA,
        "symbol": cand.get("symbol"), "at_ms": t, "at_utc": DC.iso(t),
        "note": "karar anındaki değiştirilemez kayıt; sonradan güncellenmez, kapanış sonucu eklenmez",
        "decision": {"direction": cand.get("direction"), "strategy_id": owner, "strategy_name": cand.get("strategy_name"),
                     "timeframe": cand.get("timeframe"), "tf_bar_open_ms": cand.get("tf_bar_open_ms"),
                     "bar_open_ms": cand.get("bar_open_ms"), "decision_cutoff_at_ms": cut,
                     "decision_cutoff_at_utc": DC.iso(cut) if cut is not None else None,
                     "orchestrator_run_id": (run or {}).get("run_id"), "reverse_of": cand.get("reverse_of"),
                     "replace_of": cand.get("replace_of")},
        "signal": {k: copy.deepcopy(cand.get(k)) for k in (
            "signal_id", "evaluation_id", "data_snapshot_id", "entry_reference_price", "stop_price", "target_price",
            "target_r", "stop_rule", "setup_id", "frozen", "supporting_strategies", "created_ms", "valid_until_ms",
            "settings_version", "coordinator_decision_id", "strategy_config_version")},
        # frozen at the decision: later trades / news never change these
        "scores": {"signal_score": cand.get("signal_score"), "signal_score_detail": copy.deepcopy(cand.get("signal_score_detail")),
                   "strategy_confidence": cand.get("strategy_confidence"),
                   "strategy_confidence_detail": copy.deepcopy(cand.get("strategy_confidence_detail")),
                   "strategy_version_key": cand.get("strategy_version_key")},
        "strategy_result": copy.deepcopy(raw.get(owner)),
        "other_strategy_results": {sid: {k: r.get(k) for k in ("status", "result", "timeframe", "reason_codes")}
                                   for sid, r in sorted(raw.items()) if sid != owner and r.get("result") in ("LONG", "SHORT")},
        "evaluation": {"final_result": (ev or {}).get("final_result"), "entry_permission": (ev or {}).get("entry_permission"),
                       "reason_codes": (ev or {}).get("reason_codes"), "strategy_versions": (ev or {}).get("strategy_versions"),
                       "config_hash": (ev or {}).get("config_hash")},
        "data": {**copy.deepcopy(data or {}), "decision_cutoff_at_ms": cut,
                 "delay_after_cutoff_ms": (avail - cut) if (avail is not None and cut is not None) else None}
        if data else None,
        "news": _news(news_run, news_ctx, policy, (run or {}).get("policy_rechecks")),
        "coordinator": _coordinator(coord_dec, coord_full_score, scoring_explain),
        "risk": _risk(risk_dec),
        "execution": None if order is None else {k: order.get(k) for k in (
            "order_id", "state", "submit_ms", "requested_qty", "stop_price", "target_price", "target_r")},
        "outcome": outcome,
        "trailing_stop_config": copy.deepcopy(trailing) if trailing is not None else {"status": "NOT_RECORDED"},
        "strategy_version": ((ev or {}).get("strategy_versions") or {}).get(owner),
        "probability": {"status": "NOT_CALIBRATED",
                        "note": "Memobot'ta kâr olasılığı için kalibre edilmiş bir model yok; yüzde üretilmez."},
        "versions": copy.deepcopy((run or {}).get("versions")), "mode": mode, "orchestrator_run_id": orch_run_id,
        # OPT-003.1 B2: the remaining required fields, frozen here; a field the decision did not have stays null
        "ids": {"signal_id": cand.get("signal_id"), "decision_id": (coord_dec or {}).get("decision_id")
                or cand.get("coordinator_decision_id"), "risk_decision_id": (risk_dec or {}).get("record_id"),
                "execution_cycle_id": cand.get("execution_cycle_id"),
                "execution_cycle_note": "tek bacaklı işlemde ledger döngüsü signal_id ile bağlanır"},
        "strategy_config_hash": cand.get("strategy_config_version") or (ev or {}).get("config_hash"),
        "statistics": {"model_versions": copy.deepcopy(cand.get("model_versions")),
                       "model_config_hashes": copy.deepcopy(cand.get("model_config_hashes")),
                       "features": copy.deepcopy(cand.get("statistical_features")),
                       "market_regime": ((cand.get("market_context") or {}).get("market_regime")),
                       "volatility_regime": ((cand.get("market_context") or {}).get("volatility_regime")),
                       "market_context": copy.deepcopy(cand.get("market_context"))},
        # OPT-004 T15 / H01: separate field (the statistics.market_regime field above is NOT filled from it).  Old records
        # have no such key; the hash covers whatever keys the stored body has, so they still verify.
        "adaptive_regime": copy.deepcopy(((ev or {}).get("market_context") or {}).get("adaptive_regime")
                                         or (cand.get("market_context") or {}).get("adaptive_regime")
                                         or cand.get("adaptive_regime") or {"status": "NOT_RECORDED"}),
        "data_status": (data or {}).get("quality_state") or ((data or {}).get("quality") or {}).get("state"),
        "news_status": policy.get("mode"),
        "risk_decision": (risk_dec or {}).get("decision"),
        "initial": {"stop": cand.get("stop_price"), "target": cand.get("target_price"), "target_r": cand.get("target_r"),
                    "risk_usdt": (risk_dec or {}).get("planned_risk_usdt"),
                    "expected_costs": copy.deepcopy((risk_dec or {}).get("expected_costs"))
                    if (risk_dec or {}).get("expected_costs") is not None
                    else ({"cost_ratio": ((risk_dec or {}).get("sizing") or {}).get("cost_ratio")}
                          if ((risk_dec or {}).get("sizing") or {}).get("cost_ratio") is not None else None)},
    }
    snap["content_hash"] = content_hash(snap)
    return snap
