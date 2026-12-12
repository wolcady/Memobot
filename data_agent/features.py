"""Deterministic feature formulas (FEATURE_VERSION 1.0.0).

Every function is pure.  A feature is returned as a dict::

    {"value": ..., "valid": bool, "reason": code|None, ...metadata}

Formulas
--------
log_return_k      = ln(close[t] / close[t-k])           k in {1,4,16,96}, unitless
window_vol_N      = sqrt(sum_{i=0..N-1} r_i^2)           r_i = 1-bar log return,
                    N in {16,96}; a *window* volatility, NOT annualised
volume_ratio      = quote_volume[t] / median(quote_volume[t-96..t-1])
                    the current bar is excluded from the reference window
taker_imbalance   = (taker_buy_quote - taker_sell_quote) / total_quote,
                    taker_sell_quote = total_quote - taker_buy_quote
mid               = (bid + ask) / 2
spread_bps        = 10000 * (ask - bid) / mid
book_imbalance_b  = (bid_notional - ask_notional) / (bid_notional + ask_notional)
                    notional = sum(price * qty) in USDT inside mid*(1 -/+ b/10000)
mark_index_basis  = 10000 * (mark - index) / index      (bps)

None / invalid is produced for zero denominators, short or non contiguous
history, and book bands the snapshot does not fully cover.  These are
descriptive measurements, not validated predictive signals.
"""
from __future__ import annotations

import math
import statistics
from decimal import Decimal

from . import common as C


def feat(value=None, valid=False, reason=None, **meta) -> dict:
    d = {"value": value, "valid": bool(valid), "reason": reason}
    d.update(meta)
    return d


# ---------------------------------------------------------------- candles
class Candle:
    __slots__ = ("open_time_ms", "close_time_ms", "o", "h", "l", "c", "v_base", "v_quote",
                 "trades", "taker_buy_base", "taker_buy_quote", "closed", "source", "flags",
                 "_lr_prev", "_lr_cur", "_lr_x")           # cached 1-bar log return (see _lr)

    def __init__(self, open_time_ms, close_time_ms, o, h, l, c, v_base, v_quote, trades,
                 taker_buy_base, taker_buy_quote, closed=True, source="ws", flags=None):
        self.open_time_ms, self.close_time_ms = open_time_ms, close_time_ms
        self.o, self.h, self.l, self.c = o, h, l, c
        self.v_base, self.v_quote, self.trades = v_base, v_quote, trades
        self.taker_buy_base, self.taker_buy_quote = taker_buy_base, taker_buy_quote
        self.closed, self.source = closed, source
        self.flags = list(flags or [])
        self._lr_prev = self._lr_cur = self._lr_x = None

    def to_dict(self) -> dict:
        return {
            "open_time_ms": self.open_time_ms, "close_time_ms": self.close_time_ms,
            "bar_end_time_exclusive_ms": self.open_time_ms + C.INTERVAL_MS,
            "open": self.o, "high": self.h, "low": self.l, "close": self.c,
            "volume_base": self.v_base, "volume_quote_usdt": self.v_quote,
            "exchange_trade_count": self.trades,
            "taker_buy_base": self.taker_buy_base, "taker_buy_quote": self.taker_buy_quote,
            "closed": self.closed, "source": self.source,
        }

    def key(self):
        return (self.open_time_ms, self.o, self.h, self.l, self.c, self.v_base, self.v_quote,
                self.trades, self.taker_buy_base, self.taker_buy_quote)


def validate_candle(c: Candle, interval_ms: int = C.INTERVAL_MS) -> list[str]:
    """Return reason codes for an inconsistent candle (does not drop it)."""
    bad = []
    if c.open_time_ms % interval_ms != 0:
        bad.append(C.OHLC_INVALID)
    if c.h < max(c.o, c.c) or c.l > min(c.o, c.c) or c.l > c.h or min(c.o, c.h, c.l, c.c) <= 0:
        bad.append(C.OHLC_INVALID)
    if c.v_base < 0 or c.v_quote < 0 or c.taker_buy_base < 0 or c.taker_buy_quote < 0 or c.trades < 0:
        bad.append(C.OHLC_INVALID)
    if c.taker_buy_quote > c.v_quote or c.taker_buy_base > c.v_base:
        bad.append(C.OHLC_INVALID)
    return sorted(set(bad))


def contiguous(candles: dict, last_open: int, count: int):
    """`count` consecutive closed candles ending at last_open, oldest first, or None."""
    return window(candles, last_open, count)[0]


def window(candles: dict, last_open: int, count: int):
    """(candles, reason).  reason is None when the window is complete; KLINE_GAP when a bar
    inside the window is missing although an older closed candle exists (a hole);
    INSUFFICIENT_HISTORY when history simply does not reach back far enough yet."""
    out, missing = [], []
    for i in range(count - 1, -1, -1):
        bo = last_open - i * C.INTERVAL_MS
        c = candles.get(bo)
        if c is None or not c.closed:
            missing.append(bo)
        else:
            out.append(c)
    if not missing:
        return out, None
    oldest = min(candles) if candles else None
    hole = oldest is not None and any(m > oldest for m in missing)
    return None, (C.KLINE_GAP if hole else C.INSUFFICIENT_HISTORY)


# ------------------------------------------------------------- kline features
def _first_reason(sub: dict):
    """KLINE_GAP outranks INSUFFICIENT_HISTORY when sub-features disagree."""
    rs = [v["reason"] for v in sub.values() if not v["valid"]]
    if not rs:
        return None
    return C.KLINE_GAP if C.KLINE_GAP in rs else rs[0]


def _lr(prev, cur) -> float:
    """1-bar log return ln(cur.c / prev.c), cached ON the candle (lives and dies with it: no global
    table, nothing kept alive, no extra containers for the garbage collector).  The cache answers only
    for the very same close objects it was computed from, so a corrected candle is always recomputed;
    results are bit-identical."""
    if cur._lr_prev is prev.c and cur._lr_cur is cur.c:
        return cur._lr_x
    x = math.log(float(cur.c / prev.c))
    cur._lr_prev, cur._lr_cur, cur._lr_x = prev.c, cur.c, x
    return x


def kline_features(candles: dict, bar_open: int, large_move: float = 0.03) -> dict:
    cur = candles.get(bar_open)
    out: dict = {}
    if cur is None:
        return {"ohlcv": feat(reason=C.KLINE_GAP)}
    out["ohlcv"] = feat({"open": cur.o, "high": cur.h, "low": cur.l, "close": cur.c,
                         "volume_base": cur.v_base, "volume_quote_usdt": cur.v_quote,
                         "exchange_trade_count": cur.trades,
                         "taker_buy_base": cur.taker_buy_base,
                         "taker_buy_quote": cur.taker_buy_quote},
                        not validate_candle(cur), (validate_candle(cur) or [None])[0],
                        unit={"price": "USDT", "volume_base": "base asset", "volume_quote": "USDT"})
    # one 97-bar window serves every return / volatility window below (each is a suffix of it);
    # only when it is incomplete are the shorter windows checked one by one (same reasons as before)
    full, _ = window(candles, bar_open, 97)

    def win(n):
        if full is not None:
            return full[-n:], None
        return window(candles, bar_open, n)
    rets = {}
    for k in (1, 4, 16, 96):
        w, why = win(k + 1)
        if w is None:
            rets[f"log_return_{k}"] = feat(reason=why, window_bars=k, required_closes=k + 1, unit="ln")
        else:
            rets[f"log_return_{k}"] = feat(math.log(float(w[-1].c / w[0].c)), True,
                                           window_bars=k, unit="ln")
    out["returns"] = feat(rets, all(v["valid"] for v in rets.values()), _first_reason(rets))
    vols = {}
    for n in (16, 96):
        w, why = win(n + 1)
        if w is None:
            vols[f"window_vol_{n}"] = feat(reason=why, window_bars=n, required_closes=n + 1)
        else:
            r = [_lr(w[i], w[i + 1]) for i in range(n)]
            vols[f"window_vol_{n}"] = feat(math.sqrt(sum(x * x for x in r)), True, window_bars=n,
                                           unit="ln, window (not annualised)")
    out["volatility"] = feat(vols, all(v["valid"] for v in vols.values()), _first_reason(vols))
    ref, why = (full[:-1], None) if full is not None else window(candles, bar_open - C.INTERVAL_MS, 96)
    if ref is None:
        out["volume_ratio"] = feat(reason=why, reference_bars=96)
    else:
        med = statistics.median([float(x.v_quote) for x in ref])
        if med == 0:
            out["volume_ratio"] = feat(reason=C.ZERO_DENOMINATOR, reference_bars=96)
        else:
            out["volume_ratio"] = feat(float(cur.v_quote) / med, True, reference_bars=96,
                                       reference_median_quote_usdt=med)
    if cur.v_quote == 0:
        out["taker_imbalance"] = feat(reason=C.ZERO_DENOMINATOR)
    else:
        sell = cur.v_quote - cur.taker_buy_quote
        out["taker_imbalance"] = feat(float((cur.taker_buy_quote - sell) / cur.v_quote), True,
                                      taker_buy_quote=cur.taker_buy_quote, taker_sell_quote=sell,
                                      source="kline")
    # review flag: never delete large moves
    r1 = out["returns"]["value"]["log_return_1"]
    flags = []
    if r1["valid"] and abs(r1["value"]) >= large_move:
        flags.append("LARGE_MOVE_REVIEW")
    out["_review_flags"] = flags
    return out


# ------------------------------------------------------------ liquidity feats
def mid_spread(bid: Decimal | None, ask: Decimal | None):
    if bid is None or ask is None or bid <= 0 or ask <= 0:
        return None
    if bid > ask:
        return None
    mid = (bid + ask) / 2
    return mid, float(10000 * (ask - bid) / mid)


def book_bands(bids, asks, bands_bps) -> dict:
    """bids: [(price, qty)] descending, asks ascending (full local book)."""
    out = {}
    if not bids or not asks:
        return {str(b): feat(reason=C.BOOK_SYNCING) for b in bands_bps}
    mid = (bids[0][0] + asks[0][0]) / 2
    for b in bands_bps:
        lo = mid * (1 - Decimal(b) / 10000)
        hi = mid * (1 + Decimal(b) / 10000)
        covered = bids[-1][0] <= lo and asks[-1][0] >= hi
        if not covered:
            out[str(b)] = feat(reason=C.BOOK_COVERAGE, band_bps=b, mid=mid,
                               deepest_bid=bids[-1][0], deepest_ask=asks[-1][0])
            continue
        bn = sum((p * q for p, q in bids if p >= lo), Decimal(0))
        an = sum((p * q for p, q in asks if p <= hi), Decimal(0))
        tot = bn + an
        if tot == 0:
            out[str(b)] = feat(reason=C.ZERO_DENOMINATOR, band_bps=b)
            continue
        out[str(b)] = feat({"bid_notional_usdt": bn, "ask_notional_usdt": an,
                            "book_imbalance": float((bn - an) / tot)}, True, band_bps=b, mid=mid)
    return out


def basis_bps(mark: Decimal | None, index: Decimal | None):
    if mark is None or index is None or index <= 0:
        return None
    return float(10000 * (mark - index) / index)
