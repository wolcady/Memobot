"""python -m strategy_agent.schema_gen -> schema/strategy_evaluation.schema.json, strategy_signal.schema.json"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = ["LONG", "SHORT", "NONE", "HOLD"]
MODES = ["NORMAL", "WAIT", "LONG_ONLY", "SHORT_ONLY", "HALTED"]
FORBIDDEN = ["confidence", "score", "news_weight", "data_weight", "leverage", "position_size", "order_id"]


def evaluation_schema():
    raw = {"type": "object", "required": ["strategy_id", "strategy_version", "result", "conditions"],
           "properties": {"result": {"enum": RESULTS}, "conditions": {"type": "array", "items": {
               "type": "object", "required": ["name", "passed"], "properties": {"passed": {"type": "boolean"}}}}}}
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema", "$id": "strategy_evaluation.schema.json",
        "title": "Strateji Ajanı değerlendirme kaydı (her kapanmış 15m mum)", "type": "object",
        "required": ["schema_version", "evaluation_id", "run_id", "strategy_ids", "strategy_versions", "variant_id",
                     "config_hash", "symbol", "market", "interval", "data_mode", "data_snapshot_id",
                     "news_snapshot_id", "news_policy_snapshot_id", "bar_open_ms", "decision_cutoff_at_ms",
                     "available_at_ms", "raw_technical_results", "news_policy", "news_policy_mode",
                     "allowed_directions", "final_result", "entry_permission", "reason_codes", "indicators", "policy",
                     "news_coverage", "position_context"],
        "properties": {
            "data_mode": {"enum": ["LIVE", "REPLAY"]}, "interval": {"const": "15m"},
            "symbol": {"enum": ["BTCUSDT", "ETHUSDT"]},
            "raw_technical_results": {"type": "object", "additionalProperties": raw},
            "news_policy": {"enum": ["TECHNICAL_ONLY", "CALENDAR_ONLY", "CALENDAR_DIRECTIONAL", "EVENT_GATED_V1"]},
            "news_policy_mode": {"enum": MODES},
            "allowed_directions": {"type": "array", "items": {"enum": ["LONG", "SHORT"]}},
            "final_result": {"enum": ["LONG", "SHORT", "HOLD"]},
            "entry_permission": {"enum": ["ALLOWED", "BLOCKED", "NOT_APPLICABLE"]},
            "reason_codes": {"type": "array", "items": {"type": "string"}},
        },
        "not": {"anyOf": [{"required": [k]} for k in FORBIDDEN]},
    }


def signal_schema():
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema", "$id": "strategy_signal.schema.json",
        "title": "Strateji Ajanı ortak aday (gerçekleşmemiş)", "type": "object",
        "required": ["signal_id", "evaluation_id", "run_id", "symbol", "direction", "supporting_strategies",
                     "owner_strategy", "entry_reference_price", "stop_price", "target_r", "setup_id", "created_ms",
                     "available_ms", "valid_until_ms", "permission_at_creation", "status"],
        "properties": {"direction": {"enum": ["LONG", "SHORT"]}, "target_r": {"type": "number", "exclusiveMinimum": 0},
                       "status": {"const": "PENDING"}},
        "not": {"anyOf": [{"required": [k]} for k in FORBIDDEN]},
    }


def write():
    (ROOT / "schema" / "strategy_evaluation.schema.json").write_text(json.dumps(evaluation_schema(), indent=2) + "\n")
    (ROOT / "schema" / "strategy_signal.schema.json").write_text(json.dumps(signal_schema(), indent=2) + "\n")


if __name__ == "__main__":
    write()
    print("written schema/strategy_evaluation.schema.json, schema/strategy_signal.schema.json")
