"""Protection latency: time from the entry fill to an ACTIVE protective stop on Binance Demo (MEMOBOT-OPT-003 A1).

Root cause of '92 / 113 initial stops recorded > 60 s after the open' (01.12 report): the 60 s re-verification of
the stop overwrote the stop record's `verified_ms`, and the report read that field as the stop's creation time.
Measured on the real demo records (330 trades, data/testnet_exec.db, 02.12): fill -> stop accepted median 4.2 s,
p95 4.5 s, max 6.1 s, none > 60 s.

Per trade, the latency is taken from the most reliable source the record has:
  TIMELINE        timeline.protection_active_at - timeline.first_fill_at (records written from OPT-003 on)
  VERIFIED_FIRST  version-1 stop first_verified_ms / verified_ms (when the record separates last_verified_ms)
  ACCEPTED_LEGACY version-1 stop accepted_ms - opened_ms (older records: verified_ms may have been overwritten)
A trade closed because no stop could be placed (PROTECTION_FAILED) is an OPERATIONAL SAFETY event and is counted
separately, never as a strategy result.  Read-only: computes from records, sends nothing.
"""
from __future__ import annotations

MS_60S = 60_000
# OPT-003.1 A1: the timestamps a protected entry should carry (presence is audited per trade)
TIMELINE_FIELDS = ("signal_created_at", "decision_created_at", "order_submitted_at", "exchange_acknowledged_at",
                   "first_fill_at", "final_fill_at", "protection_requested_at", "protection_acknowledged_at",
                   "protection_active_at", "stop_updated_at", "position_closed_at")


def _v1_stop(tr):
    for x in [tr.get("stop")] + list(tr.get("stop_history") or []):
        if x and (x.get("version") or 1) == 1:
            return x
    return None


def trade_latency(tr) -> tuple[int | None, str | None]:
    tl = tr.get("timeline") or {}
    start = tl.get("first_fill_at") or tr.get("opened_ms")
    if tl.get("protection_active_at") and start:
        return int(tl["protection_active_at"] - start), "TIMELINE"
    st = _v1_stop(tr)
    if not st or not start:
        return None, None
    if st.get("first_verified_ms"):
        return int(st["first_verified_ms"] - start), "VERIFIED_FIRST"
    if st.get("last_verified_ms") and st.get("verified_ms"):
        return int(st["verified_ms"] - start), "VERIFIED_FIRST"
    if st.get("accepted_ms"):
        return int(st["accepted_ms"] - start), "ACCEPTED_LEGACY"
    return None, None


def _pct(sorted_vals, p):
    if not sorted_vals:
        return None
    k = max(0, min(len(sorted_vals) - 1, int(round(p * (len(sorted_vals) - 1)))))
    return sorted_vals[k]


def is_protection_failure(tr) -> bool:
    return bool(tr.get("protection_failure")) or tr.get("exit_reason") == "PROTECTION_FAILED"


METHODS = ("TIMELINE", "VERIFIED_FIRST", "ACCEPTED_LEGACY")
SEGMENTS = ("fill_to_request", "request_to_ack", "ack_to_active", "fill_to_active")


def _stats(vals) -> dict:
    s = sorted(vals)
    return {"count": len(s), "min_ms": s[0] if s else None, "median_ms": _pct(s, 0.5),
            "p95_ms": _pct(s, 0.95), "max_ms": s[-1] if s else None}


def rate_trade(tr) -> dict:
    """Clock-corrected, UNCLIPPED view of one trade.  fill times are Binance (exchange) clock, every other timestamp
    is local wall-clock; clock_offset_ms = exchange - local, so a fill moved to local time is fill - offset.
    Missing input is never 0: the record is UNRATED with a reason (NO_FILL_TIME / NO_ACTIVE_TIME /
    CLOCK_OFFSET_MISSING)."""
    tl = tr.get("timeline") or {}
    fill = tl.get("first_fill_at") or tr.get("opened_ms")
    st = _v1_stop(tr) or {}
    if tl.get("protection_active_at"):
        how, active = "TIMELINE", tl["protection_active_at"]
    elif st.get("first_verified_ms"):
        how, active = "VERIFIED_FIRST", st["first_verified_ms"]
    elif st.get("last_verified_ms") and st.get("verified_ms"):
        how, active = "VERIFIED_FIRST", st["verified_ms"]
    elif st.get("accepted_ms"):
        how, active = "ACCEPTED_LEGACY", st["accepted_ms"]
    else:
        how, active = None, None
    reasons = []
    if not fill:
        reasons.append("NO_FILL_TIME")
    if not active:
        reasons.append("NO_ACTIVE_TIME")
    off = tl.get("clock_offset_ms")
    if fill and active and off is None:
        reasons.append("CLOCK_OFFSET_MISSING")
    if reasons:
        return {"rated": False, "reasons": reasons, "method": how}
    fill_local = fill - off
    out = {"rated": True, "method": how, "reasons": [], "offset_ms": off, "fill_to_active": int(active - fill_local)}
    if how == "TIMELINE":
        req, ack = tl.get("protection_requested_at"), tl.get("protection_acknowledged_at")
        if req:
            out["fill_to_request"] = int(req - fill_local)
        if req and ack:
            out["request_to_ack"] = int(ack - req)
        if ack:
            out["ack_to_active"] = int(active - ack)
    return out


STOP_EXIT_REASONS = ("STOP", "TRAILING_STOP")
STOP_FILL_UNRATED = ("NO_STOP_EXITS", "STOP_PRICE_MISSING", "EXIT_FILL_MISSING", "SLIPPAGE_NOT_COMPUTED")
SYMBOL_TOP = 5


def stop_fill_report(trades, t0=None, t1=None) -> dict:
    """OPT-004 T13: how far from the stop trigger price the STOP / TRAILING_STOP exits actually filled (bps, a
    MEASUREMENT of past fills - not an estimate, not a result claim).  The per-trade value is the already stored
    `exit_slippage_bps` (testnet_exec._slippage: positive = against the position, LONG sells below / SHORT buys back
    above the trigger); it is never recomputed here.  A trade whose value is missing is UNRATED with a reason
    (STOP_PRICE_MISSING / EXIT_FILL_MISSING / SLIPPAGE_NOT_COMPUTED), never 0.  Window [t0, t1) is on the close time."""
    rows = list(trades.values()) if isinstance(trades, dict) else list(trades or [])
    vals, per, unrated, reasons, n_stop = [], {}, [], {}, 0
    for tr in rows:
        if tr.get("test") or tr.get("state") != "CLOSED" or tr.get("exit_reason") not in STOP_EXIT_REASONS:
            continue
        c = tr.get("closed_ms")
        if t0 is not None and (c is None or c < t0):
            continue
        if t1 is not None and (c is None or c >= t1):
            continue
        n_stop += 1
        v = tr.get("exit_slippage_bps")
        if v is None:
            if (tr.get("stop") or {}).get("price") in (None, 0, "", "0"):
                rs = "STOP_PRICE_MISSING"
            elif not tr.get("exit_avg"):
                rs = "EXIT_FILL_MISSING"
            else:
                rs = "SLIPPAGE_NOT_COMPUTED"
            reasons[rs] = reasons.get(rs, 0) + 1
            unrated.append({"trade_id": tr.get("trade_id"), "symbol": tr.get("symbol"), "reason": rs})
            continue
        v = float(v)
        vals.append(v)
        per.setdefault(tr.get("symbol"), []).append(v)
    s = sorted(vals)
    out = {"measurement": True, "unit": "bps (+ = pozisyon aleyhine)", "stop_exits": n_stop, "n": len(s),
           "median_bps": _pct(s, 0.5), "p90_bps": _pct(s, 0.9), "worst_bps": s[-1] if s else None,
           "adverse_n": sum(1 for x in s if x > 0), "unrated_n": len(unrated), "unrated_reasons": reasons,
           "unrated_items": unrated[:20]}
    top = sorted(({"symbol": k, "n": len(v), "median_bps": _pct(sorted(v), 0.5), "worst_bps": max(v),
                   "adverse_n": sum(1 for x in v if x > 0)} for k, v in per.items()),
                 key=lambda r: (-r["worst_bps"], str(r["symbol"])))[:SYMBOL_TOP]
    out["by_symbol_top"] = top
    if n_stop == 0:
        out.update({"status": "UNRATED", "reasons": ["NO_STOP_EXITS"]})
    elif not s:
        out.update({"status": "UNRATED", "reasons": sorted(reasons)})
    else:
        out.update({"status": "OK", "reasons": sorted(reasons)})
    return out


def latency_report(trades, t0=None, t1=None) -> dict:
    """trades: Binance Demo adapter trade records (dict or iterable).  Optional [t0, t1) filter on the open time."""
    rows = list(trades.values()) if isinstance(trades, dict) else list(trades or [])
    lat, methods, fails, per = [], {}, [], []
    field_missing, unknown = {k: 0 for k in TIMELINE_FIELDS}, 0
    clipped, by_m, unrated, unrated_reasons = [], {}, [], {}
    seg_v = {k: [] for k in SEGMENTS}
    for tr in rows:
        if tr.get("test") or tr.get("state") not in ("OPEN", "CLOSING", "CLOSED"):
            continue
        o = tr.get("opened_ms")
        if t0 is not None and (o is None or o < t0):
            continue
        if t1 is not None and (o is None or o >= t1):
            continue
        if is_protection_failure(tr):
            pf = tr.get("protection_failure") or {}
            end = tr.get("closed_ms")
            fails.append({"trade_id": tr.get("trade_id"), "symbol": tr.get("symbol"), "strategy_id": tr.get("strategy_id"),
                          "stage": pf.get("stage") or "INITIAL_STOP", "binance_code": pf.get("binance_code"),
                          "detail": pf.get("detail") or next((a.get("detail") for a in tr.get("alarms") or []
                                                              if a.get("what") == "STOP_NOT_PLACED"), None),
                          "unprotected_ms": (end - o) if (end and o) else None, "category": "OPERATIONAL_SAFETY"})
            continue
        tl = tr.get("timeline") or {}
        for k in TIMELINE_FIELDS:
            if not tl.get(k) and not (k == "position_closed_at" and tr.get("state") != "CLOSED") \
                    and not (k == "stop_updated_at"):            # optional: only when the stop moved
                field_missing[k] += 1
        rt = rate_trade(tr)
        if rt["rated"]:
            by_m.setdefault(rt["method"], []).append(rt["fill_to_active"])
            if rt["method"] == "TIMELINE":
                for sg in SEGMENTS:
                    if sg in rt:
                        seg_v[sg].append(rt[sg])
        else:
            unrated.append({"trade_id": tr.get("trade_id"), "symbol": tr.get("symbol"), "reasons": rt["reasons"]})
            for rs in rt["reasons"]:
                unrated_reasons[rs] = unrated_reasons.get(rs, 0) + 1
        ms, how = trade_latency(tr)
        if ms is None:
            unknown += 1                                         # no usable timestamp: not counted as 0
            continue
        if ms < 0:
            clipped.append(ms)                                   # kept visible: negative = clock skew / ordering
        ms = max(0, ms)                                          # stop active BEFORE the fill: unprotected 0 ms
        lat.append(ms)
        methods[how] = methods.get(how, 0) + 1
        per.append({"trade_id": tr.get("trade_id"), "symbol": tr.get("symbol"), "latency_ms": ms, "method": how})
    s = sorted(lat)
    unprot = sum(lat) + sum(f["unprotected_ms"] or 0 for f in fails)
    return {"status": "OK" if s else "INSUFFICIENT_SAMPLE", "count": len(s),
            "min_ms": s[0] if s else None, "mean_ms": round(sum(s) / len(s), 1) if s else None,
            "median_ms": _pct(s, 0.5), "p95_ms": _pct(s, 0.95), "p99_ms": _pct(s, 0.99), "max_ms": s[-1] if s else None,
            "over_60s": sum(1 for x in s if x > MS_60S), "unprotected_positions": sum(1 for x in s if x > 0) + len(fails),
            "latency_unknown_trades": unknown, "missing_timestamp_count": sum(field_missing.values()),
            "missing_by_field": field_missing, "unprotected_total_ms": unprot if (s or fails) else None,
            "protection_failures": len(fails), "failures": fails, "methods": methods,
            "slowest": sorted(per, key=lambda r: -r["latency_ms"])[:5],
            # T09: clock-corrected (exchange - local offset), unclipped, per method; missing input = UNRATED, not 0
            "by_method": {m: _stats(by_m.get(m, [])) for m in METHODS},
            "segments": {k: _stats(seg_v[k]) for k in SEGMENTS},
            "segments_method": "TIMELINE",
            "unrated": {"count": len(unrated), "items": unrated[:20]}, "unrated_reasons": unrated_reasons,
            "clipped_negative_count": len(clipped), "clipped_negative_min_ms": min(clipped) if clipped else None,
            "definition": "ilk dolum → Binance'te AÇIK olarak doğrulanan ilk koruyucu stop (ms)",
            "note": "PROTECTION_FAILED operasyonel güvenlik olayıdır; strateji sonucu olarak sayılmaz"}
