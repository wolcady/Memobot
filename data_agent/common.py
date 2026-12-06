"""Shared constants, time helpers and JSON helpers for the Data Agent.

All timestamps are integer milliseconds since the UTC epoch and every field
that holds one is suffixed ``_ms``.  Human readable ISO strings are derived
only for display (``iso``).
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, timezone
from decimal import Decimal

SCHEMA_VERSION = "1.0.0"
FEATURE_VERSION = "1.0.0"
VENUE = "binance"
MARKET = "usdm_perp"
INTERVAL = "15m"
INTERVAL_MS = 15 * 60 * 1000

# --- quality states -------------------------------------------------------
WARMING_UP = "WARMING_UP"
READY = "READY"
DEGRADED = "DEGRADED"
STALE = "STALE"
INVALID = "INVALID"

# --- reason codes ---------------------------------------------------------
KLINE_GAP = "KLINE_GAP"
BOOK_SEQUENCE_GAP = "BOOK_SEQUENCE_GAP"
BOOK_STALE = "BOOK_STALE"
BOOK_SYNCING = "BOOK_SYNCING"
BOOK_COVERAGE = "BOOK_COVERAGE"
CROSSED_BOOK = "CROSSED_BOOK"
QUOTE_STALE = "QUOTE_STALE"
MARK_STALE = "MARK_STALE"
OI_STALE = "OI_STALE"
OI_HIST_UNAVAILABLE = "OI_HIST_UNAVAILABLE"
INSUFFICIENT_HISTORY = "INSUFFICIENT_HISTORY"
PARTIAL_INTERVAL = "PARTIAL_INTERVAL"
CLOCK_SKEW = "CLOCK_SKEW"
RATE_LIMITED = "RATE_LIMITED"
SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
STORAGE_FAILURE = "STORAGE_FAILURE"
OHLC_INVALID = "OHLC_INVALID"
MALFORMED_PAYLOAD = "MALFORMED_PAYLOAD"
ZERO_DENOMINATOR = "ZERO_DENOMINATOR"
NOT_OBSERVED = "NOT_OBSERVED"
FUNDING_HISTORY_PENDING = "FUNDING_HISTORY_PENDING"
KLINE_STREAM_STALE = "KLINE_STREAM_STALE"
SYMBOL_NOT_TRADING = "SYMBOL_NOT_TRADING"
CONTRACT_MISMATCH = "CONTRACT_MISMATCH"
HISTORICAL_NOT_LIVE = "HISTORICAL_NOT_LIVE"
BUFFER_OVERFLOW = "BUFFER_OVERFLOW"
SOURCE_MISMATCH = "SOURCE_MISMATCH"
LATE_CORRECTION = "LATE_CORRECTION"
NOT_IN_ENVIRONMENT = "NOT_IN_ENVIRONMENT"        # symbol absent from the data environment's exchangeInfo
INVALID_SYMBOL = "INVALID_SYMBOL"                # Binance -1121 Invalid symbol for a request of this symbol
BACKFILL_FAILED = "BACKFILL_FAILED"              # history load failed (its own error shown per symbol)
LOCAL_PROCESSING_LAG = "LOCAL_PROCESSING_LAG"    # this process is behind its own received messages (not the source)

# --- per-symbol DATA STATUS (one code per symbol, shown in UI / records / logs).  Derived from the quality state
# above + environment coverage; it never relaxes the quality state that the risk rules use.
DS_READY = "READY"
DS_DEGRADED = "DEGRADED"
DS_STALE = "STALE"
DS_SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
DS_UNSUPPORTED = "UNSUPPORTED_IN_ENVIRONMENT"
DS_INSUFFICIENT_HISTORY = "INSUFFICIENT_HISTORY"
DATA_STATUSES = (DS_READY, DS_DEGRADED, DS_STALE, DS_SOURCE_UNAVAILABLE, DS_UNSUPPORTED, DS_INSUFFICIENT_HISTORY)

STATES = (WARMING_UP, READY, DEGRADED, STALE, INVALID)
REASON_CODES = tuple(sorted({
    KLINE_GAP, BOOK_SEQUENCE_GAP, BOOK_STALE, BOOK_SYNCING, BOOK_COVERAGE, CROSSED_BOOK, QUOTE_STALE,
    MARK_STALE, OI_STALE, OI_HIST_UNAVAILABLE, INSUFFICIENT_HISTORY, PARTIAL_INTERVAL, CLOCK_SKEW,
    RATE_LIMITED, SOURCE_UNAVAILABLE, STORAGE_FAILURE, OHLC_INVALID, MALFORMED_PAYLOAD, ZERO_DENOMINATOR,
    NOT_OBSERVED, FUNDING_HISTORY_PENDING, KLINE_STREAM_STALE, SYMBOL_NOT_TRADING, CONTRACT_MISMATCH,
    HISTORICAL_NOT_LIVE, BUFFER_OVERFLOW, SOURCE_MISMATCH, LATE_CORRECTION, NOT_IN_ENVIRONMENT, INVALID_SYMBOL,
    BACKFILL_FAILED, LOCAL_PROCESSING_LAG}))
assert not set(STATES) & set(REASON_CODES), "a state name must never double as a reason code"

INVALID_CODES = {OHLC_INVALID, MALFORMED_PAYLOAD, CROSSED_BOOK, STORAGE_FAILURE,
                 SYMBOL_NOT_TRADING, CONTRACT_MISMATCH, NOT_IN_ENVIRONMENT, INVALID_SYMBOL}
STALE_CODES = {BOOK_STALE, MARK_STALE, OI_STALE, QUOTE_STALE, KLINE_STREAM_STALE,
               SOURCE_UNAVAILABLE, LOCAL_PROCESSING_LAG}
WARMING_CODES = {BOOK_SYNCING, FUNDING_HISTORY_PENDING}


def align_bar_open(ts_ms: int, interval_ms: int = INTERVAL_MS) -> int:
    """Start of the UTC-aligned bar (00/15/30/45 minutes) containing ts_ms."""
    return ts_ms - (ts_ms % interval_ms)


def iso(ms: int | None) -> str | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def jsonable(obj):
    """Make an object JSON safe: Decimal -> str, NaN/inf -> None."""
    if isinstance(obj, Decimal):
        return format(obj, "f") if obj.is_finite() else None
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [jsonable(v) for v in obj]
    if hasattr(obj, "to_dict"):
        return jsonable(obj.to_dict())
    return obj


def _json_default(o):
    if isinstance(o, Decimal):
        if not o.is_finite():
            raise _Slow()
        return format(o, "f")
    if isinstance(o, (set, frozenset)):
        return list(o)
    if hasattr(o, "to_dict"):
        return o.to_dict()
    raise TypeError(type(o).__name__)


class _Slow(Exception):
    pass


def dumps(obj) -> str:
    """Canonical JSON.  Fast path: the C encoder with a default hook (Decimal -> plain string, objects
    -> to_dict()).  Anything the fast path cannot represent identically (NaN / inf floats, non-finite
    Decimals, bool / None dict keys) goes through jsonable() - the output is the same either way."""
    try:
        return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False, default=_json_default)
    except (_Slow, ValueError, TypeError):
        return json.dumps(jsonable(obj), sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha_id(*parts) -> str:
    h = hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()
    return h[:24]


def D(x) -> Decimal | None:
    """Parse a numeric string to Decimal without float conversion."""
    if x is None:
        return None
    try:
        d = Decimal(str(x))
    except Exception:
        return None
    return d if d.is_finite() else None
