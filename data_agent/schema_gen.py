"""Builds schema/data_packet.schema.json from the code's own constants, so the
state enum and reason-code enum in the schema are exactly those the engine uses.

    python -m data_agent.schema_gen > schema/data_packet.schema.json
"""
from __future__ import annotations

import json
import sys

from . import common as C

FULL = ["schema_version", "feature_version", "venue", "market", "symbol", "interval", "data_mode",
        "event_type", "snapshot_id", "bar_open_time_ms", "bar_end_time_exclusive_ms",
        "decision_cutoff_at_ms", "available_at_ms", "candle", "features", "feature_validity",
        "quality", "book_sync", "coverage", "raw_refs"]
BASE = ["schema_version", "feature_version", "venue", "market", "symbol", "interval", "data_mode",
        "event_type", "snapshot_id", "available_at_ms", "quality"]


def build() -> dict:
    quality = {
        "type": "object", "required": ["state", "reason_codes"],
        "properties": {
            "state": {"enum": list(C.STATES),
                      "description": "Quality STATE only. Never a reason code."},
            "reason_codes": {"type": "array", "uniqueItems": True,
                             "items": {"enum": list(C.REASON_CODES)},
                             "description": "Reason codes only. Never a state name."},
            "scope": {"enum": ["live", "historical_kline_only"]},
            "missing_required": {"type": "array", "items": {"type": "string"}},
            "data_status": {
                "type": "object", "required": ["code", "why"],
                "description": "Per-symbol DATA STATUS (separate field: derived from state + reason codes + "
                               "environment coverage; it never replaces the quality state).",
                "properties": {"code": {"enum": list(C.DATA_STATUSES)},
                               "why": {"type": "array", "items": {"type": "string"}},
                               "quality_state": {"enum": list(C.STATES)},
                               "data_env": {"type": "string"}, "order_env": {"type": "object"}}},
        },
    }
    feature = {"type": "object", "required": ["valid"], "properties": {
        "valid": {"type": "boolean"},
        "reason": {"anyOf": [{"type": "null"}, {"enum": list(C.REASON_CODES)}]}}}
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "data_packet.schema.json",
        "title": "Veri Ajanı packet",
        "description": (f"schema_version {C.SCHEMA_VERSION}. Decision packets (bar_closed) and history "
                        "(historical_backfill) carry the full body; data_correction, source_inconsistency and "
                        "health_update are side records. No trading signal, confidence or score fields."),
        "type": "object",
        "required": BASE,
        "properties": {
            "schema_version": {"const": C.SCHEMA_VERSION},
            "feature_version": {"const": C.FEATURE_VERSION},
            "venue": {"const": C.VENUE}, "market": {"const": C.MARKET},
            "symbol": {"type": "string", "pattern": "^[A-Z0-9]+USDT$"},
            "interval": {"const": C.INTERVAL},
            "data_mode": {"enum": ["LIVE", "REPLAY"]},
            "event_type": {"enum": ["bar_closed", "historical_backfill", "data_correction",
                                    "source_inconsistency", "health_update"]},
            "snapshot_id": {"type": "string"},
            "bar_open_time_ms": {"type": "integer"},
            "decision_cutoff_at_ms": {"type": "integer",
                                      "description": "exclusive upper bound on record recv_ms"},
            "available_at_ms": {"type": "integer"},
            "features": {"type": "object", "additionalProperties": feature},
            "feature_validity": {"type": "object"},
            "quality": quality,
            "book_sync": {"type": "object"}, "coverage": {"type": "object"},
            "raw_refs": {"type": "object"}, "review_flags": {"type": "array"},
            "corrects_snapshot_id": {"type": "string"}, "corrected_fields": {"type": "object"},
        },
        "allOf": [{"if": {"properties": {"event_type": {"enum": ["bar_closed", "historical_backfill"]}}},
                   "then": {"required": FULL}}],
        "not": {"anyOf": [{"required": [k]} for k in ("signal", "side", "confidence", "score", "action",
                                                       "order", "leverage", "position_size")]},
    }


if __name__ == "__main__":
    json.dump(build(), sys.stdout, indent=2)
    sys.stdout.write("\n")
