"""Walking the local order book for a simulated taker order, with liquidity accounting.

BUY consumes asks from the lowest price upwards, SELL consumes bids from the highest price
downwards.  Quantities are Decimal (exchange strings), never floats, while walking.

Liquidity accounting (no infinite liquidity from one book state): every simulated fill
records, per (symbol, side, price), the level quantity it saw and how much it took.  As long
as that level still shows the same quantity (the exchange has not re-reported the level
since), the consumed part is unavailable to every other simulated order.  When a later depth
update changes the level, the exchange's new absolute quantity is used (simulation
assumption: our hypothetical order is not part of the real book).  In addition one order never
takes two fills from the same book update id.
"""
from __future__ import annotations

from decimal import Decimal


class LiquidityLedger:
    def __init__(self):
        self.used: dict[tuple, tuple[Decimal, Decimal]] = {}   # (sym, side, px) -> (level_qty_seen, consumed)

    def available(self, sym, side, px: Decimal, level_qty: Decimal) -> Decimal:
        u = self.used.get((sym, side, px))
        if u is None or u[0] != level_qty:
            return level_qty
        return max(Decimal(0), level_qty - u[1])

    def consume(self, sym, side, px: Decimal, level_qty: Decimal, q: Decimal) -> None:
        k = (sym, side, px)
        u = self.used.get(k)
        prev = u[1] if (u is not None and u[0] == level_qty) else Decimal(0)
        self.used[k] = (level_qty, prev + q)


def walk(levels, qty: Decimal, limit_px: Decimal | None, side: str, ledger: LiquidityLedger, sym: str):
    """levels: best-first list of (price, qty).  side: BUY consumes asks, SELL consumes bids.
    limit_px: worst acceptable price (None = no cap, exits).  Returns (parts, stopped_by)
    parts = [(price, qty, level_qty_seen)], stopped_by in (None, "LIMIT", "DEPTH")."""
    parts, left = [], qty
    for px, lq in levels:
        if left <= 0:
            break
        if limit_px is not None and ((side == "BUY" and px > limit_px) or (side == "SELL" and px < limit_px)):
            return parts, "LIMIT"
        avail = ledger.available(sym, "ask" if side == "BUY" else "bid", px, lq)
        if avail <= 0:
            continue
        q = min(avail, left)
        parts.append((px, q, lq))
        left -= q
    return parts, (None if left <= 0 else "DEPTH")


def vwap(parts) -> Decimal | None:
    q = sum((p[1] for p in parts), Decimal(0))
    return None if q == 0 else sum((p[0] * p[1] for p in parts), Decimal(0)) / q


def dq(x) -> Decimal:
    return x if isinstance(x, Decimal) else Decimal(str(x))
