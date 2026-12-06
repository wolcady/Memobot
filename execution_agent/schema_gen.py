"""JSON schemas of execution records (schema/execution_fill.schema.json,
schema/execution_order_event.schema.json).   python -m execution_agent.schema_gen"""
from __future__ import annotations

import json
import os

from .constants import MODES, ORDER_STATES, REASONS

NUM = {"type": "number"}
NNUM = {"type": ["number", "null"]}
STR = {"type": "string"}
NSTR = {"type": ["string", "null"]}
COMMON = {"record_id": STR, "run_id": STR, "symbol": NSTR, "at_ms": {"type": "integer"},
          "execution_mode": {"enum": list(MODES)}, "simulated": {"const": True}, "test_fixture": {"type": "boolean"}}


def fill_schema() -> dict:
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "title": "execution_fill (simulated)",
            "type": "object",
            "required": ["fill_id", "order_id", "order_kind", "candidate_id", "position_id", "risk_approval_id",
                         "direction", "side", "qty", "price", "levels", "liquidity", "fee_rate", "fee_usdt",
                         "spread_bps", "slippage_bps_vs_touch", "book_update_id", "data_event_time_ms",
                         "data_available_at_ms", "latency_assumption_ms", "fill_model", *COMMON],
            "properties": {**COMMON, "event_type": {"const": "execution_fill"}, "fill_id": STR, "order_id": STR,
                           "order_kind": {"enum": ["ENTRY", "STOP", "TARGET"]}, "candidate_id": NSTR,
                           "position_id": STR, "risk_approval_id": NSTR, "direction": {"enum": ["LONG", "SHORT"]},
                           "side": {"enum": ["BUY", "SELL"]}, "qty": {"type": "number", "exclusiveMinimum": 0},
                           "price": {"type": "number", "exclusiveMinimum": 0},
                           "levels": {"type": "array", "minItems": 1, "items": {
                               "type": "object", "required": ["price", "qty"],
                               "properties": {"price": NUM, "qty": NUM, "level_qty_seen": NUM}}},
                           "liquidity": {"const": "TAKER"}, "fee_rate": NUM, "fee_usdt": NUM, "spread_bps": NNUM,
                           "slippage_bps_vs_touch": NNUM,
                           "fill_model": {"enum": ["ORDER_BOOK_WALK_TAKER", "NEXT_BAR_CLOSE_APPROX",
                                                   "OHLC_STOP_FIRST_APPROX"]},
                           "latency_assumption_ms": {"type": "integer"}}}


def order_event_schema() -> dict:
    st = {"enum": list(ORDER_STATES)}
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "title": "execution_order_event (simulated)",
            "type": "object", "required": ["order_id", "from_state", "to_state", "accepted", *COMMON],
            "properties": {**COMMON, "event_type": {"const": "execution_order_event"}, "order_id": STR,
                           "order_kind": {"enum": ["ENTRY", "STOP", "TARGET"]},
                           "from_state": {"anyOf": [st, {"type": "null"}]}, "to_state": st, "accepted": {"type": "boolean"},
                           "reason": {"anyOf": [{"enum": list(REASONS) + ["RESIZED"]}, {"type": "null"}]},
                           "order": {"type": "object", "required": [
                               "order_id", "kind", "symbol", "direction", "side", "state", "order_type", "liquidity",
                               "reduce_only", "latency_assumption_ms", "requested_qty", "max_qty", "filled_qty",
                               "unfilled_qty", "avg_fill_price", "fees_usdt", "execution_mode"]}}}


def main():
    root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "schema")
    for name, s in (("execution_fill", fill_schema()), ("execution_order_event", order_event_schema())):
        with open(os.path.join(root, name + ".schema.json"), "w", encoding="utf-8") as fh:
            json.dump(s, fh, indent=2)
            fh.write("\n")


if __name__ == "__main__":
    main()
