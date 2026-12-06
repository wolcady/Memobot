"""Enumerations shared by the news agent, its schema and the UI."""
from __future__ import annotations

from data_agent import common as DC

NEWS_SCHEMA_VERSION = "1.0.0"
ANALYSIS_VERSION = "rules-1.0.0"         # deterministic rule set version
PROMPT_VERSION = "news-llm-1.0.0"        # only used when an LLM provider is configured
SYMBOLS = ("BTCUSDT", "ETHUSDT")
# Top-100 scanner: coin-specific news is NOT covered for other coins.  Only market-wide items
# (US macro / monetary policy, Binance USDⓈ-M platform maintenance, USDT, sector-wide
# regulation) apply to them - the rules mark such items for BOTH core contracts.
MARKET_WIDE_TYPES = ("MACRO_RELEASE", "MONETARY_POLICY", "EXCHANGE_MAINTENANCE", "STABLECOIN_EVENT",
                     "REGULATORY_DECISION")
SCOPE_MACRO_ONLY = "NEWS_SCOPE_MACRO_ONLY"


def affects(v: dict, symbol: str) -> bool:
    """Does this news event version apply to ``symbol``?  Core symbols: as analysed.  Scanned
    coins: market-wide items only (never coin-specific direction hints for them)."""
    syms = v.get("symbols") or {}
    if symbol in syms:
        return True
    if symbol in SYMBOLS:
        return False
    if not all(s in syms for s in SYMBOLS):
        return False
    return bool(v.get("calendar")) or v.get("news_event_type") in MARKET_WIDE_TYPES

STATES = DC.STATES                        # WARMING_UP, READY, DEGRADED, STALE, INVALID

EVENT_TYPES = ("MACRO_RELEASE", "MONETARY_POLICY", "REGULATORY_DECISION", "ETF_EVENT", "PROTOCOL_UPGRADE",
               "SECURITY_INCIDENT", "NETWORK_DISRUPTION", "EXCHANGE_MAINTENANCE", "CONTRACT_CHANGE",
               "STABLECOIN_EVENT", "MARKET_COMMENTARY", "OTHER")
VERIFICATION = ("PRIMARY_SUPPORTED", "SECONDARY_REPORTED", "UNVERIFIED", "DISPUTED", "RETRACTED")
LIFECYCLE = ("SCHEDULED", "REPORTED", "ONGOING", "RESOLVED", "CANCELLED")
IMPACT = ("LOW", "MEDIUM", "HIGH", "CRITICAL", "UNKNOWN")
DIRECTION = ("POSSIBLY_POSITIVE", "POSSIBLY_NEGATIVE", "MIXED", "UNKNOWN")
CONTENT_LABELS = ("SPONSORED", "OPINION", "PRICE_PREDICTION")

# per-source check outcome: "no news" / "could not check" / "could not analyse" are different
CHECK_STATUS = ("OK_NEW_ITEMS", "OK_NO_NEW_ITEMS", "NOT_MODIFIED", "CHECK_FAILED", "PARSE_FAILED",
                "NOT_YET_CHECKED", "DISABLED")

SOURCE_UNAVAILABLE = "SOURCE_UNAVAILABLE"
SOURCE_STALE = "SOURCE_STALE"
PARSER_ERROR = "PARSER_ERROR"
ANALYSIS_UNAVAILABLE = "ANALYSIS_UNAVAILABLE"
PARTIAL_COVERAGE = "PARTIAL_COVERAGE"
NOT_YET_CHECKED = "NOT_YET_CHECKED"
STORAGE_FAILURE = "STORAGE_FAILURE"
REASON_CODES = (SOURCE_UNAVAILABLE, SOURCE_STALE, PARSER_ERROR, ANALYSIS_UNAVAILABLE, PARTIAL_COVERAGE,
                NOT_YET_CHECKED, STORAGE_FAILURE)
assert not set(STATES) & set(REASON_CODES)
