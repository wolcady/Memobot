"""Multi-leg (pair / basket) execution safety layer - MEMOBOT-OPT-003 U1 / E10 / H2.

Pure logic, no network: a group state machine with explicit allowed transitions, hedge-ratio quantity sizing on
exchange step sizes, hedge-error check, and the recovery plan when one leg fills and another does not.

Status: the order-sending side for multi-leg groups is NOT connected to Binance Demo.  The Orchestrator refuses a
PAIR / BASKET signal with MULTI_LEG_EXECUTION_NOT_ENABLED unless `multileg.enabled` is explicitly switched on AND an
executor that implements `submit_group` is attached (none exists yet).  Single-symbol trading is unchanged.
Two orders on two symbols are never assumed to be atomic.
"""
from __future__ import annotations

import math
from decimal import ROUND_DOWN, Decimal

STATES = ("PAIR_CREATED", "RISK_RESERVED", "LEG_A_SUBMITTED", "LEG_B_SUBMITTED", "PARTIALLY_HEDGED", "FULLY_HEDGED",
          "ACTIVE", "EXIT_REQUESTED", "PARTIALLY_CLOSED", "CLOSED", "RECOVERY_REQUIRED", "FAILED")

ALLOWED = {
    "PAIR_CREATED": {"RISK_RESERVED", "FAILED"},
    "RISK_RESERVED": {"LEG_A_SUBMITTED", "FAILED"},
    "LEG_A_SUBMITTED": {"LEG_B_SUBMITTED", "PARTIALLY_HEDGED", "RECOVERY_REQUIRED", "FAILED"},
    "LEG_B_SUBMITTED": {"PARTIALLY_HEDGED", "FULLY_HEDGED", "RECOVERY_REQUIRED", "FAILED"},
    "PARTIALLY_HEDGED": {"FULLY_HEDGED", "RECOVERY_REQUIRED", "EXIT_REQUESTED"},
    "FULLY_HEDGED": {"ACTIVE", "EXIT_REQUESTED"},
    "ACTIVE": {"EXIT_REQUESTED", "RECOVERY_REQUIRED", "PARTIALLY_CLOSED"},
    "EXIT_REQUESTED": {"PARTIALLY_CLOSED", "CLOSED", "RECOVERY_REQUIRED"},
    "PARTIALLY_CLOSED": {"CLOSED", "RECOVERY_REQUIRED", "EXIT_REQUESTED"},
    "RECOVERY_REQUIRED": {"FULLY_HEDGED", "EXIT_REQUESTED", "CLOSED", "FAILED"},
    "CLOSED": set(),
    "FAILED": set(),
}

DEFAULTS = {"enabled": False, "max_leg_execution_delay_ms": 3000, "max_leg_price_deviation_bps": 30.0,
            "max_hedge_error_pct": 5.0, "max_partial_fill_duration_ms": 10_000, "max_recovery_attempts": 2}


class TransitionError(ValueError):
    pass


class Group:
    """One logical multi-leg trade.  Physical legs are separate exchange positions (each needs its own catastrophic
    stop); profit management is done on the group's net PnL."""

    def __init__(self, group_id, kind, legs, created_ms, params=None):
        self.group_id, self.kind = group_id, kind            # kind: PAIR | BASKET
        self.params = {**DEFAULTS, **(params or {})}
        self.legs = [dict(x, filled_qty=0.0, state="PLANNED") for x in legs]
        self.state = "PAIR_CREATED"
        self.history = [{"state": self.state, "at_ms": created_ms}]
        self.recovery_attempts = 0

    def to(self, state, at_ms, **info):
        if state not in ALLOWED.get(self.state, set()):
            raise TransitionError(f"{self.group_id}: {self.state} -> {state} izin verilmez")
        self.state = state
        self.history.append({"state": state, "at_ms": at_ms, **info})
        return self

    # ------------------------------------------------------------------ fills
    def on_fill(self, leg_idx, qty, at_ms):
        lg = self.legs[leg_idx]
        lg["filled_qty"] = float(qty)
        lg["state"] = "FILLED" if qty >= lg["qty"] - 1e-12 else ("PARTIAL" if qty > 0 else "UNFILLED")
        lg["filled_ms"] = at_ms
        return lg["state"]

    def hedge_status(self) -> str:
        st = [lg["state"] for lg in self.legs]
        if all(s == "FILLED" for s in st):
            return "FULLY_HEDGED"
        if any(s in ("FILLED", "PARTIAL") for s in st):
            return "PARTIALLY_HEDGED"
        return "UNFILLED"

    def recovery_plan(self, now_ms, can_complete_hedge: bool) -> dict:
        """One leg filled, another not / partially: never resend blindly.  1) the caller reconciles the real filled
        quantities first; 2) complete the hedge only inside the time / attempt limits; 3) else reduce-only close of
        what is open; the event is recorded as a failed group execution (Telegram notification)."""
        first = min((lg.get("filled_ms") or now_ms) for lg in self.legs if lg["filled_qty"] > 0) \
            if any(lg["filled_qty"] > 0 for lg in self.legs) else now_ms
        unhedged_ms = now_ms - first
        within = unhedged_ms <= self.params["max_partial_fill_duration_ms"] and \
            self.recovery_attempts < self.params["max_recovery_attempts"]
        if can_complete_hedge and within:
            self.recovery_attempts += 1
            return {"action": "COMPLETE_HEDGE", "unhedged_ms": unhedged_ms, "attempt": self.recovery_attempts,
                    "legs": [{"symbol": lg["symbol"], "missing_qty": max(0.0, lg["qty"] - lg["filled_qty"])}
                             for lg in self.legs if lg["state"] != "FILLED"],
                    "requires": "fill reconciliation by client order id before any new order"}
        return {"action": "CLOSE_OPEN_LEGS_REDUCE_ONLY", "unhedged_ms": unhedged_ms,
                "legs": [{"symbol": lg["symbol"], "close_qty": lg["filled_qty"], "side": lg["side"]}
                         for lg in self.legs if lg["filled_qty"] > 0],
                "record": "FAILED_GROUP_EXECUTION", "notify": True}

    def view(self) -> dict:
        return {"group_id": self.group_id, "kind": self.kind, "state": self.state, "legs": self.legs,
                "history": self.history, "recovery_attempts": self.recovery_attempts, "params": self.params}


# ---------------------------------------------------------------------------------------------- sizing
def pair_weights(beta: float) -> tuple[float, float]:
    """Notional weights from the log-price hedge ratio (E8).  Beta is NOT applied to coin quantities directly."""
    b = abs(beta)
    return 1.0 / (1.0 + b), b / (1.0 + b)


def _floor_step(q, step):
    s = Decimal(str(step))
    return float((Decimal(str(q)) / s).to_integral_value(rounding=ROUND_DOWN) * s)


def pair_quantities(gross_notional, beta, price_a, price_b, step_a, step_b, min_qty_a, min_qty_b,
                    max_hedge_error_pct=5.0) -> dict:
    wa, wb = pair_weights(beta)
    na, nb = gross_notional * wa, gross_notional * wb
    qa, qb = _floor_step(na / price_a, step_a), _floor_step(nb / price_b, step_b)
    out = {"weight_a": wa, "weight_b": wb, "qty_a": qa, "qty_b": qb, "notional_a": qa * price_a,
           "notional_b": qb * price_b, "ok": True, "reasons": []}
    if qa < float(min_qty_a) or qb < float(min_qty_b):
        out["ok"] = False
        out["reasons"].append("MIN_QTY_BREAKS_HEDGE")
    if out["notional_a"] <= 0 or abs(beta) <= 0:
        out["ok"] = False
        out["reasons"].append("ZERO_NOTIONAL_OR_BETA")
        out["hedge_error_pct"] = None
        return out
    he = abs(out["notional_b"] / out["notional_a"] - abs(beta)) / abs(beta) * 100.0
    out["hedge_error_pct"] = he
    if not math.isfinite(he) or he > max_hedge_error_pct:
        out["ok"] = False
        out["reasons"].append("HEDGE_ERROR_ABOVE_LIMIT")
    return out


def group_gate(signal: dict, settings: dict | None, executor) -> list[str]:
    """Reasons a PAIR / BASKET signal may NOT be executed.  Empty only when explicitly enabled AND a group executor
    exists.  Single-symbol signals always pass (unchanged behaviour)."""
    if (signal or {}).get("signal_type", "SINGLE_SYMBOL") == "SINGLE_SYMBOL":
        return []
    s = {**DEFAULTS, **(settings or {})}
    r = []
    if not s.get("enabled"):
        r.append("MULTI_LEG_EXECUTION_NOT_ENABLED")
    if executor is None or not hasattr(executor, "submit_group"):
        r.append("MULTI_LEG_EXECUTOR_MISSING")
    legs = signal.get("legs") or []
    if len(legs) < 2:
        r.append("MULTI_LEG_SIGNAL_INCOMPLETE")
    if any(not lg.get("stop_price") for lg in legs):
        r.append("LEG_CATASTROPHIC_STOP_MISSING")
    return r
