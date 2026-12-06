"""Order lifecycle counts per strategy (MEMOBOT-OPT-003 A4) from the Binance Demo adapter's own trade records.

ORDER_SUBMITTED (handed to the adapter) is NEVER counted as an opened trade.  States, in order:
  SUBMITTED_TO_ADAPTER -> (SKIPPED_BEFORE_SEND | EXCHANGE_SENT) -> EXCHANGE_ACCEPTED -> FILLED / PARTIALLY_FILLED
SKIPPED is split into UNSUPPORTED_IN_ENVIRONMENT (the demo host cannot trade the symbol), CANCELLED_BEFORE_SEND and
OTHER_PRECHECK; NOT_OPENED = sent but Binance did not fill (REJECTED / EXPIRED / CANCELED / unknown)."""
from __future__ import annotations

from collections import Counter, defaultdict

UNSUPPORTED = ("SYMBOL_NOT_TRADING", "SYMBOL_NOT_ON_TESTNET")


def records(trades) -> list:
    """OPT-004 T01: the adapter keeps its trades in a {trade_id: record} MAPPING.

    `reports.daily.demo_trades` hands that mapping straight to `lifecycle()`, so iterating it yielded the trade-id
    STRINGS and every `tr.get(...)` raised `AttributeError: 'str' object has no attribute 'get'` - the daily report's
    whole 'Emir yaşam döngüsü' section then rendered as 'Hesaplanamadı'.  Accept a mapping, any iterable, or None,
    and drop records that are not mappings (legacy / corrupt rows) instead of raising.  No record is ever rewritten.
    """
    if trades is None:
        return []
    if isinstance(trades, dict):
        rows = list(trades.values())
    elif isinstance(trades, (list, tuple, set)):
        rows = list(trades)
    else:
        try:
            rows = list(trades)
        except TypeError:
            return []
    return [r for r in rows if hasattr(r, "get")]


def _blockers(tr) -> list:
    """Blockers are normally a list of 'CODE:detail' strings; legacy rows carried one string or dicts."""
    bl = tr.get("blockers") or []
    if isinstance(bl, str):
        bl = [bl]
    elif isinstance(bl, dict):
        bl = [bl]
    out = []
    for b in bl:
        if isinstance(b, str):
            out.append(b)
        elif hasattr(b, "get"):
            v = b.get("code") or b.get("reason") or b.get("what") or b.get("blocker")
            if v is not None:
                out.append(str(v))
        elif b is not None:
            out.append(str(b))
    return out


def classify(tr: dict) -> str:
    if not hasattr(tr, "get"):
        return "UNKNOWN"
    st = tr.get("state")
    bl = _blockers(tr)
    if st == "SKIPPED":
        if any(b.startswith(UNSUPPORTED) for b in bl):
            return "UNSUPPORTED_IN_ENVIRONMENT"
        if any(b.startswith("CANCELLED_BEFORE_SEND") for b in bl):
            return "CANCELLED_BEFORE_SEND"
        return "OTHER_PRECHECK"
    if st == "NOT_OPENED":
        r = str(tr.get("entry_result") or "UNKNOWN").upper()
        return {"REJECTED": "REJECTED", "EXPIRED": "EXPIRED", "CANCELED": "CANCELED"}.get(r, "NOT_OPENED_" + r)
    if st in ("OPEN", "CLOSING", "CLOSED") and tr.get("entry_qty"):
        return "PARTIALLY_FILLED" if tr.get("partial_entry") else "FILLED"
    if st in ("SENDING",):
        return "EXCHANGE_SENT"
    return "UNKNOWN"


ERROR_CLASSES = ("RISK_REJECT", "API_ERROR", "DATA_MISSING", "DEMO_UNSUPPORTED", "CANCELLED", "OTHER")


def error_class(tr) -> str | None:
    """OPT-004 T30: why an entry did not open, in one of ERROR_CLASSES; None for an opened trade."""
    st = classify(tr)
    if st in ("FILLED", "PARTIALLY_FILLED", "EXCHANGE_SENT"):
        return None
    if st == "UNSUPPORTED_IN_ENVIRONMENT":
        return "DEMO_UNSUPPORTED"
    if st == "CANCELLED_BEFORE_SEND":
        return "CANCELLED"
    bl = " ".join(_blockers(tr)).upper() if hasattr(tr, "get") else ""
    if "RISK" in bl or "KILL_SWITCH" in bl or "ENTRY_GUARD" in bl:
        return "RISK_REJECT"
    if any(k in bl for k in ("DATA", "QUOTE", "MARK", "STALE", "FILTER")):
        return "DATA_MISSING"
    if st in ("REJECTED", "EXPIRED") or (hasattr(tr, "get") and (tr.get("binance_code") or tr.get("last_error"))):
        return "API_ERROR"
    return "OTHER"


def lifecycle(trades, t0=None, t1=None) -> dict:
    """{strategy_id: {submitted_to_adapter, exchange_accepted, opened, <state>: n, top_skipped_symbols}}."""
    out = defaultdict(lambda: Counter())
    sym = defaultdict(Counter)
    for tr in records(trades):
        if tr.get("test"):
            continue
        t = tr.get("created_ms")
        if (t0 is not None and (t is None or t < t0)) or (t1 is not None and t is not None and t >= t1):
            continue
        sid = tr.get("strategy_id") or "?"
        c = out[sid]
        k = classify(tr)
        c["submitted_to_adapter"] += 1
        c[k] += 1
        if tr.get("entry_order_id") is not None:
            c["exchange_accepted"] += 1
        if k in ("FILLED", "PARTIALLY_FILLED"):
            c["opened"] += 1
        if k == "UNSUPPORTED_IN_ENVIRONMENT":
            sym[sid][tr.get("symbol")] += 1
        ec = error_class(tr)
        if ec is not None:
            c["error_" + ec] += 1
    return {sid: {**dict(c), "unsupported_symbols": dict(sym[sid].most_common(5))} for sid, c in sorted(out.items())}


# OPT-003.1 B3: the spec's lifecycle vocabulary.  SIGNAL_GENERATED / SELECTED live in the Orchestrator (decision
# snapshots); from RISK_APPROVED on the adapter record decides.  ORDER_SUBMITTED is never "opened".
SPEC_STATES = ("SIGNAL_GENERATED", "SELECTED", "RISK_APPROVED", "ORDER_SUBMITTED", "EXCHANGE_ACCEPTED",
               "PARTIALLY_FILLED", "FILLED", "REJECTED", "CANCELED", "EXPIRED", "UNKNOWN")
OPENED_STATES = ("PARTIALLY_FILLED", "FILLED")


def spec_state(tr: dict) -> str:
    if not hasattr(tr, "get"):
        return "UNKNOWN"
    k = classify(tr)
    if k in ("UNSUPPORTED_IN_ENVIRONMENT", "CANCELLED_BEFORE_SEND", "OTHER_PRECHECK"):
        return "RISK_APPROVED"                       # approved by risk, stopped before any exchange call
    if k == "EXCHANGE_SENT":
        return "EXCHANGE_ACCEPTED" if tr.get("entry_order_id") is not None else "ORDER_SUBMITTED"
    if k in ("FILLED", "PARTIALLY_FILLED", "REJECTED", "CANCELED", "EXPIRED"):
        return k
    return "UNKNOWN"


def duplicate_signals(trades, window_ms: int) -> list:
    """Same symbol + same strategy + same direction inside one decision window -> listed (never silently merged)."""
    seen, dup = {}, []
    for tr in sorted(records(trades), key=lambda x: x.get("created_ms") or 0):
        if tr.get("test") or tr.get("created_ms") is None:
            continue
        key = (tr.get("symbol"), tr.get("strategy_id"), tr.get("direction"), tr["created_ms"] // window_ms)
        if key in seen:
            dup.append({"first": seen[key], "second": tr.get("trade_id"), "key": list(key)})
        else:
            seen[key] = tr.get("trade_id")
    return dup
