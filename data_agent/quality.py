"""Quality state evaluation.

State priority: INVALID > WARMING_UP > STALE > DEGRADED > READY.
READY requires every feature in ``required_features`` to be valid and fresh;
an open WebSocket alone never produces READY.
"""
from __future__ import annotations

from . import common as C


def evaluate(required: list[str], features: dict, ctx: dict) -> dict:
    """features: name -> feat dict; ctx: situational flags (see engine._ctx)."""
    reasons: list[str] = []
    missing: list[str] = []
    warming = False
    for name in required:
        f = features.get(name)
        if f is not None and f.get("valid"):
            continue
        missing.append(name)
        code = (f or {}).get("reason") or C.NOT_OBSERVED
        if code == C.INSUFFICIENT_HISTORY:
            if not ctx.get("backfill_done"):
                warming = True
            elif ctx.get("kline_gap_seen"):
                code = C.KLINE_GAP
        elif code in (C.BOOK_SYNCING, C.BOOK_SEQUENCE_GAP) and not ctx.get("book_ever_synced"):
            code = C.BOOK_SYNCING
            warming = True
        elif code == C.FUNDING_HISTORY_PENDING:
            warming = True
        elif code == C.NOT_OBSERVED and not ctx.get("any_live_data"):
            warming = True
        reasons.append(code)
    if ctx.get("rate_limited"):
        reasons.append(C.RATE_LIMITED)
    if ctx.get("clock_skew"):
        reasons.append(C.CLOCK_SKEW)
    if ctx.get("source_unavailable"):
        reasons.append(C.SOURCE_UNAVAILABLE)
    if ctx.get("storage_failed"):
        reasons.append(C.STORAGE_FAILURE)
    if ctx.get("malformed_recent"):
        reasons.append(C.MALFORMED_PAYLOAD)
    # Local processing lag never adds a new DEGRADED state: it is named next to stale codes it explains (the
    # data is old because this process fell behind / the event loop was blocked), and on its own only when the
    # received-but-unprocessed backlog itself is older than the freshness limit (then the view IS stale).
    if ctx.get("processing_lag_stale") or (ctx.get("processing_lag") and any(r in C.STALE_CODES for r in reasons)):
        reasons.append(C.LOCAL_PROCESSING_LAG)
    reasons.extend(ctx.get("contract_problems", []))
    reasons = sorted(set(reasons))
    if any(r in C.INVALID_CODES for r in reasons):
        state = C.INVALID
    elif C.SOURCE_UNAVAILABLE in reasons:
        # Defined outage policy: a live source that cannot be reached is STALE even
        # during warm-up, so a permanent network block is never shown as "warming up".
        state = C.STALE
    elif warming:
        state = C.WARMING_UP
    elif any(r in C.STALE_CODES for r in reasons):
        state = C.STALE
    elif reasons:
        state = C.DEGRADED
    else:
        state = C.READY
    return {
        "state": state,
        "reason_codes": reasons,
        "missing_required": missing,
        "available_features": sorted(n for n, f in features.items()
                                     if not n.startswith("_") and f.get("valid")),
        "required_profile": list(required),
    }


def order_env_coverage(order_env: dict | None, symbol: str) -> dict:
    """Coverage of the ORDER environment (Binance Demo) from its own exchangeInfo.  Unknown when it could not be
    read - never assumed supported."""
    if not order_env or order_env.get("symbols") is None:
        return {"state": "UNKNOWN", "env": (order_env or {}).get("env"),
                "detail": (order_env or {}).get("error") or "emir ortamı exchangeInfo henüz okunmadı"}
    e = order_env["symbols"].get(symbol)
    if e is None:
        return {"state": "NOT_LISTED", "env": order_env.get("env"), "detail": "emir ortamının exchangeInfo listesinde yok"}
    if e.get("contract_type") != "PERPETUAL" or e.get("quote_asset") != "USDT":
        return {"state": "MARKET_TYPE_MISMATCH", "env": order_env.get("env"),
                "detail": f"contractType={e.get('contract_type')} quoteAsset={e.get('quote_asset')}"}
    if e.get("status") != "TRADING":
        return {"state": "NOT_TRADING", "env": order_env.get("env"), "detail": f"status={e.get('status')}"}
    return {"state": "SUPPORTED", "env": order_env.get("env"), "detail": "TRADING · PERPETUAL · USDT"}


def data_status(q: dict, *, info: dict | None, invalid_symbol: bool, order_cov: dict, backfill_done: bool,
                backfill_error: dict | None, data_env: str) -> dict:
    """One per-symbol code out of C.DATA_STATUSES with the reasons that produced it (first match wins):
    1 UNSUPPORTED_IN_ENVIRONMENT  symbol absent / not TRADING / not a USDT perpetual in the data environment's
                                  exchangeInfo, Binance -1121 for it, or not listed / not TRADING in the order env
    2 SOURCE_UNAVAILABLE          its own WebSocket connection down or its own REST source failing
    3 INSUFFICIENT_HISTORY        history not loaded yet / load failed / not enough bars / funding history pending
    4 STALE                       a required live feature older than its freshness limit
    5 READY                       every required feature valid and fresh
    6 DEGRADED                    anything else that is not READY (gaps, book syncing, invalid payload, ...)"""
    rs = set(q.get("reason_codes") or [])
    why: list[str] = []
    if info is not None and info.get("found") is False:
        why.append(f"{C.NOT_IN_ENVIRONMENT}:{data_env}")
    if invalid_symbol:
        why.append(f"{C.INVALID_SYMBOL}:{data_env}")
    if info is not None and info.get("found"):
        if C.CONTRACT_MISMATCH in (info.get("problems") or []):
            why.append(f"MARKET_TYPE:{info.get('contract_type')}/{info.get('quote_asset')}")
        if C.SYMBOL_NOT_TRADING in (info.get("problems") or []):
            why.append(f"CONTRACT_STATUS:{info.get('status')}")
    if order_cov.get("state") in ("NOT_LISTED", "NOT_TRADING", "MARKET_TYPE_MISMATCH"):
        why.append(f"ORDER_ENV_{order_cov['state']}:{order_cov.get('env')}")
    if why:
        code = C.DS_UNSUPPORTED
    elif C.SOURCE_UNAVAILABLE in rs:
        code, why = C.DS_SOURCE_UNAVAILABLE, sorted(rs)
    elif backfill_error is not None or not backfill_done or rs & {C.INSUFFICIENT_HISTORY, C.FUNDING_HISTORY_PENDING}:
        code = C.DS_INSUFFICIENT_HISTORY
        if backfill_error is not None:
            why.append(f"{C.BACKFILL_FAILED}:{backfill_error.get('error_class')}"
                       + (f":{backfill_error.get('http_status')}" if backfill_error.get("http_status") else "")
                       + (f":{backfill_error.get('binance_code')}" if backfill_error.get("binance_code") else ""))
        elif not backfill_done:
            why.append("HISTORY_LOADING")
        why += sorted(rs & {C.INSUFFICIENT_HISTORY, C.FUNDING_HISTORY_PENDING})
    elif q.get("state") == C.STALE:
        code, why = C.DS_STALE, sorted(rs)
    elif q.get("state") == C.READY:
        code = C.DS_READY
    else:
        code, why = C.DS_DEGRADED, [f"STATE:{q.get('state')}"] + sorted(rs)
    return {"code": code, "why": why, "quality_state": q.get("state"), "data_env": data_env,
            "order_env": order_cov}
