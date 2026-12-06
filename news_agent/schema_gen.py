"""Builds schema/news_context.schema.json and schema/news_event.schema.json from constants.

    python -m news_agent.schema_gen
"""
from __future__ import annotations

import json
from pathlib import Path

from . import constants as K

ROOT = Path(__file__).resolve().parent.parent
MS = {"type": ["integer", "null"]}
TIME = {"type": ["object", "null"], "properties": {"ms": MS, "precision": {"enum": ["second", "minute", "day", "none"]}}}


def event_schema() -> dict:
    claim = {"type": "object", "required": ["claim_id", "text", "verification", "verification_scope"],
             "properties": {"verification": {"enum": list(K.VERIFICATION)}, "verification_scope": {"type": "string"},
                            "independent_origins": {"type": "array", "items": {"type": "string"}}}}
    item = {"type": "object",
            "required": ["item_id", "version", "source_id", "url", "published_at_ms", "source_updated_at_ms",
                         "first_seen_at_ms", "analysis_available_at_ms", "ingest_sequence", "history_load"],
            "properties": {"published_at_ms": MS, "source_updated_at_ms": MS, "first_seen_at_ms": {"type": "integer"},
                           "analysis_available_at_ms": {"type": "integer"}, "ingest_sequence": {"type": "integer"},
                           "content_labels": {"type": "array", "items": {"enum": list(K.CONTENT_LABELS)}}}}
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema", "$id": "news_event.schema.json",
        "title": "Haber Ajanı event version", "type": "object",
        "required": ["schema_version", "analysis_version", "event_id", "event_version", "symbols", "news_event_type",
                     "verification", "claims", "lifecycle", "impact", "direction", "rationale", "uncertainties",
                     "items", "event_time", "available_at_ms", "first_seen_at_ms", "history_load", "summary_tr",
                     "summary_method", "data_mode"],
        "properties": {
            "schema_version": {"const": K.NEWS_SCHEMA_VERSION}, "data_mode": {"enum": ["LIVE", "REPLAY"]},
            "symbols": {"type": "object", "minProperties": 1, "propertyNames": {"enum": list(K.SYMBOLS)},
                        "additionalProperties": {"type": "string"}},
            "news_event_type": {"enum": list(K.EVENT_TYPES)}, "verification": {"enum": list(K.VERIFICATION)},
            "lifecycle": {"enum": list(K.LIFECYCLE)}, "impact": {"enum": list(K.IMPACT)},
            "direction": {"enum": list(K.DIRECTION)}, "claims": {"type": "array", "minItems": 1, "items": claim},
            "items": {"type": "array", "items": item}, "event_time": TIME,
            "rationale": {"type": "array", "items": {"type": "object", "required": ["field", "rationale", "source_ref"]}},
            "uncertainties": {"type": "array", "items": {"type": "string"}},
            "unknown_fields": {"type": "object", "additionalProperties": {"const": K.ANALYSIS_UNAVAILABLE}},
            "macro": {"type": ["object", "null"], "properties": {
                "expectation": {}, "surprise": {}}},
            "summary_method": {"enum": ["llm", "template_no_semantic_analysis"]},
        },
        "allOf": [{"if": {"properties": {"macro": {"type": "object", "properties": {"expectation": {"type": "null"}}}},
                          "required": ["macro"]},
                   "then": {"properties": {"macro": {"properties": {"surprise": {"type": "null"}}}}}}],
        "not": {"anyOf": [{"required": [k]} for k in ("confidence", "score", "signal", "price_target", "side",
                                                       "position_size", "leverage", "order")]},
    }


def context_schema() -> dict:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema", "$id": "news_context.schema.json",
        "title": "Haber Ajanı news context (per bar_closed)", "type": "object",
        "required": ["schema_version", "analysis_version", "news_snapshot_id", "data_snapshot_id", "symbol", "interval",
                     "decision_cutoff_at_ms", "available_at_ms", "data_mode", "events", "upcoming", "coverage",
                     "quality"],
        "properties": {
            "schema_version": {"const": K.NEWS_SCHEMA_VERSION}, "symbol": {"enum": list(K.SYMBOLS)},
            "interval": {"const": "15m"}, "data_mode": {"enum": ["LIVE", "REPLAY"]},
            "decision_cutoff_at_ms": {"type": "integer"}, "available_at_ms": {"type": "integer"},
            "events": {"type": "array", "items": {"$ref": "news_event.schema.json"}},
            "upcoming": {"type": "array", "items": {"$ref": "news_event.schema.json"}},
            "coverage": {"type": "object", "required": ["sources", "required_missing", "no_news_is_known"]},
            "quality": {"type": "object", "required": ["state", "reason_codes"], "properties": {
                "state": {"enum": list(K.STATES)},
                "reason_codes": {"type": "array", "uniqueItems": True, "items": {"enum": list(K.REASON_CODES)}}}},
        },
        "not": {"anyOf": [{"required": [k]} for k in ("confidence", "score", "signal", "news_weight",
                                                       "data_weight", "side", "order")]},
    }


def write() -> None:
    (ROOT / "schema" / "news_event.schema.json").write_text(json.dumps(event_schema(), indent=2) + "\n")
    (ROOT / "schema" / "news_context.schema.json").write_text(json.dumps(context_schema(), indent=2) + "\n")


def validator():
    """A jsonschema validator for news_context that resolves the event $ref locally."""
    import jsonschema
    from referencing import Registry, Resource
    reg = Registry().with_resource("news_event.schema.json", Resource.from_contents(event_schema()))
    return jsonschema.Draft202012Validator(context_schema(), registry=reg), \
        jsonschema.Draft202012Validator(event_schema())


if __name__ == "__main__":
    write()
    print("written schema/news_event.schema.json, schema/news_context.schema.json")
