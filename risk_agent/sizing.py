"""Deterministic risk arithmetic: config validation, cost model, position size,
exchange filters, isolated-margin liquidation price.  No LLM, no wall clock.

Formulas (fractions, not percent):
  risk_budget      = equity * risk_rate
  stop_distance    = |entry - stop| / entry
  cost_ratio       = 2*taker_fee + entry_slippage + stop_slippage + funding_allowance
  max_notional     = risk_budget / (stop_distance + cost_ratio)
  quantity         = floor(max_notional / entry / step) * step
  planned_risk     = quantity * entry * (stop_distance + cost_ratio)     (reserved)
The allowed notional is the minimum of: per-trade risk, remaining total reserved risk,
remaining gross notional, and free margin * leverage.  Leverage never increases risk:
risk depends only on quantity and stop distance.

Liquidation price (one-way, isolated; Binance FAQ variables WB = isolated wallet balance,
TMM = 0, UPNL = 0, cum = maintenance amount, MMR = maintenance margin rate of the bracket):
  LP = (WB + cum - side*Q*EP) / (Q*MMR - side*Q)
The formula is published on Binance's FAQ as an image; the variable definitions were
checked in its text.  Brackets (MMR, maintenance amount per notional tier) must come from
configuration with a stated source; without them the buffer is UNKNOWN and entries are
rejected (LIQUIDATION_BUFFER_UNKNOWN).
"""
from __future__ import annotations

import math
from decimal import ROUND_DOWN, Decimal


def ns(x):
    return vars(x) if hasattr(x, "__dict__") else (x or {})


def validate_config(r) -> list[str]:
    """Returns a list of problems; any problem halts new entries (CONFIG_INVALID)."""
    p = []

    def pct(name, v, lo=0.0, hi=100.0):
        if not isinstance(v, (int, float)) or not (lo < v <= hi):
            p.append(f"{name} must be in ({lo}, {hi}], got {v!r}")
    pct("normal.risk_per_trade_pct", r.normal.risk_per_trade_pct)
    pct("normal.total_reserved_risk_pct", r.normal.total_reserved_risk_pct)
    pct("reduced.risk_per_trade_pct", r.reduced.risk_per_trade_pct)
    pct("reduced.total_reserved_risk_pct", r.reduced.total_reserved_risk_pct)
    pct("reduced.enter_drawdown_pct", r.reduced.enter_drawdown_pct)
    pct("reduced.exit_drawdown_pct", r.reduced.exit_drawdown_pct)
    pct("daily_loss_limit_pct", r.daily_loss_limit_pct)
    pct("drawdown_lock_pct", r.drawdown_lock_pct)
    if not p:
        if r.normal.risk_per_trade_pct > r.normal.total_reserved_risk_pct:
            p.append("normal per-trade risk exceeds total reserved risk")
        if r.reduced.risk_per_trade_pct > r.reduced.total_reserved_risk_pct:
            p.append("reduced per-trade risk exceeds total reserved risk")
        if r.reduced.risk_per_trade_pct > r.normal.risk_per_trade_pct:
            p.append("reduced risk must not exceed normal risk")
        if r.reduced.exit_drawdown_pct >= r.reduced.enter_drawdown_pct:
            p.append("reduced.exit_drawdown_pct must be below enter_drawdown_pct (hysteresis)")
        if r.reduced.enter_drawdown_pct >= r.drawdown_lock_pct:
            p.append("reduced mode must start before the drawdown lock")
    if not isinstance(r.max_positions, int) or r.max_positions < 1:
        p.append("max_positions must be a positive integer")
    if not isinstance(r.max_per_symbol, int) or r.max_per_symbol != 1:
        p.append("max_per_symbol must be 1 in this version")
    if not (isinstance(r.max_gross_notional_x_equity, (int, float)) and r.max_gross_notional_x_equity > 0):
        p.append("max_gross_notional_x_equity must be > 0")
    if r.margin_mode != "ISOLATED":
        p.append("only ISOLATED margin is simulated")
    if not (isinstance(r.max_leverage, (int, float)) and 0 < r.max_leverage):
        p.append("max_leverage must be > 0")
    elif not (isinstance(r.leverage, (int, float)) and 0 < r.leverage <= r.max_leverage):
        p.append(f"leverage {r.leverage!r} must be in (0, max_leverage={r.max_leverage}]")
    if r.stop_trigger not in ("MARK_PRICE", "CONTRACT_PRICE"):
        p.append("stop_trigger must be set explicitly to MARK_PRICE or CONTRACT_PRICE")
    if r.valuation_price not in ("MARK_PRICE", "CONTRACT_PRICE"):
        p.append("valuation_price must be MARK_PRICE or CONTRACT_PRICE")
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(r.day_timezone)
    except Exception:
        p.append(f"day_timezone {r.day_timezone!r} is not a valid IANA zone")
    return p


def cost_model(r) -> tuple[dict | None, str]:
    """(costs, source).  Missing configured values fall back to the configured conservative
    defaults; if those are missing too, there is no cost model (never zero)."""
    keys = ("taker_fee_bps", "entry_slippage_bps", "stop_slippage_bps", "funding_allowance_bps")
    c = ns(r.costs)
    cons = ns(c.get("conservative_defaults"))
    out, src = {}, "configured"
    for k in keys:
        v = c.get(k)
        if not isinstance(v, (int, float)) or v < 0:
            v = cons.get(k)
            src = "conservative_default"
            if not isinstance(v, (int, float)) or v < 0:
                return None, f"missing {k} and no conservative default"
        out[k] = float(v)
    out["cost_ratio"] = (2 * out["taker_fee_bps"] + out["entry_slippage_bps"] + out["stop_slippage_bps"]
                         + out["funding_allowance_bps"]) / 10000
    return out, src


def round_down(qty: float, step: str | None) -> float | None:
    if step is None:
        return None
    s = Decimal(str(step))
    if s <= 0:
        return None
    return float((Decimal(str(qty)) / s).to_integral_value(rounding=ROUND_DOWN) * s)


def filters_for(info: dict | None) -> dict | None:
    """MARKET orders use MARKET_LOT_SIZE when present, else LOT_SIZE (exchangeInfo)."""
    if not info:
        return None
    step = info.get("market_step_size") or info.get("step_size")
    mq = info.get("market_min_qty") or info.get("min_qty")
    if step is None or mq is None:
        return None
    return {"step_size": step, "min_qty": float(mq), "min_notional": float(info["min_notional"])
            if info.get("min_notional") is not None else None,
            "max_qty": float(info.get("market_max_qty") or info.get("max_qty") or math.inf)}


def bracket_for(brackets: list, notional: float):
    for b in sorted(brackets, key=lambda x: ns(x)["notional_cap"]):
        b = ns(b)
        if notional <= float(b["notional_cap"]):
            return b
    return None


def liquidation_price(side: int, qty: float, entry: float, wallet: float, mmr: float, cum: float) -> float | None:
    den = qty * mmr - side * qty
    if den == 0:
        return None
    lp = (wallet + cum - side * qty * entry) / den
    return lp if lp > 0 else 0.0
