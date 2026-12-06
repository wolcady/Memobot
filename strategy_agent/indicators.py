"""Shared indicators, computed incrementally on closed 15m bars (floats, deterministic).

Definitions (fixed; documented in README):
  EMA(n)   alpha = 2/(n+1); the first value is the SMA of the first n closes (at the n-th bar);
           then EMA_t = alpha*close_t + (1-alpha)*EMA_{t-1}.  Before n bars: invalid.
  TR       max(high-low, |high-prev_close|, |low-prev_close|); needs a previous close.
  ATR14    Wilder: first ATR = mean of the first 14 TRs (bars 1..14, i.e. 15 bars),
           then ATR_t = (13*ATR_{t-1} + TR_t)/14.
  +DM/-DM  up = high-prev_high, down = prev_low-low; +DM = up if up > down and up > 0 else 0;
           -DM = down if down > up and down > 0 else 0 (a tie gives 0 to both).
  DI       Wilder sums: first = sum of 14 values, then S_t = S_{t-1} - S_{t-1}/14 + x_t;
           +DI = 100*+DM14/TR14, -DI likewise; TR14 == 0 -> both DI = 0.
  DX       100*|+DI - -DI|/(+DI + -DI); denominator 0 -> DX = 0 (no directional movement).
  ADX14    first = mean of the first 14 DX values, then (13*ADX_{t-1} + DX_t)/14.
           First ADX needs 28 bars.  ATR measures volatility, ADX trend strength; neither
           gives direction (direction comes from the EMA rules).
  TD       td_variant SETUP_9_V1: buy count +1 if close[t] < close[t-4], sell count +1 if
           close[t] > close[t-4]; otherwise (including equality) that count resets to 0.
           Count 9 completes a setup once per uninterrupted series (no repeated events at 10,
           11, ...).  Perfected buy: low of bar 8 or 9 <= both lows of bars 6 and 7 (sell:
           symmetric with highs).  If not perfected at bar 9, a later bar whose low (high)
           reaches that level records perfection with that later bar's time; it is never
           applied backwards.  This is only TD Setup; Countdown 13 / full Sequential is NOT
           implemented.
A missing bar resets everything (no synthetic candles); warm-up then starts again.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

EMA_PERIODS = (9, 20, 21, 50, 200)
IV = 900_000


@dataclass
class Bar:
    open_ms: int
    o: float
    h: float
    l: float
    c: float

    @property
    def close_ms(self) -> int:
        return self.open_ms + IV


class EMA:
    def __init__(self, n):
        self.n, self.alpha, self.buf, self.value = n, 2.0 / (n + 1), [], None

    def update(self, x):
        if self.value is None:
            self.buf.append(x)
            if len(self.buf) == self.n:
                self.value = sum(self.buf) / self.n
                self.buf = []
        else:
            self.value = self.alpha * x + (1 - self.alpha) * self.value
        return self.value


class Wilder:
    """ATR14 and ADX14 with Wilder smoothing."""

    def __init__(self, n=14):
        self.n = n
        self.prev: Bar | None = None
        self.trs, self.pdms, self.mdms, self.dxs = [], [], [], []
        self.atr = self.tr_s = self.p_s = self.m_s = self.adx = None
        self.pdi = self.mdi = self.dx = None

    def update(self, b: Bar):
        p, n = self.prev, self.n
        self.prev = b
        if p is None:
            return
        tr = max(b.h - b.l, abs(b.h - p.c), abs(b.l - p.c))
        up, down = b.h - p.h, p.l - b.l
        pdm = up if (up > down and up > 0) else 0.0
        mdm = down if (down > up and down > 0) else 0.0
        if self.atr is None:
            self.trs.append(tr)
            self.pdms.append(pdm)
            self.mdms.append(mdm)
            if len(self.trs) == n:
                self.atr = sum(self.trs) / n
                self.tr_s, self.p_s, self.m_s = sum(self.trs), sum(self.pdms), sum(self.mdms)
                self.trs = self.pdms = self.mdms = None
            else:
                return
        else:
            self.atr = (self.atr * (n - 1) + tr) / n
            self.tr_s = self.tr_s - self.tr_s / n + tr
            self.p_s = self.p_s - self.p_s / n + pdm
            self.m_s = self.m_s - self.m_s / n + mdm
        if self.tr_s == 0:
            self.pdi = self.mdi = 0.0
        else:
            self.pdi, self.mdi = 100 * self.p_s / self.tr_s, 100 * self.m_s / self.tr_s
        s = self.pdi + self.mdi
        self.dx = 0.0 if s == 0 else 100 * abs(self.pdi - self.mdi) / s
        if self.adx is None:
            self.dxs.append(self.dx)
            if len(self.dxs) == n:
                self.adx = sum(self.dxs) / n
                self.dxs = None
        else:
            self.adx = (self.adx * (n - 1) + self.dx) / n


@dataclass
class TDSetup:
    side: str                 # buy | sell
    bars: list                # the nine Bar objects
    completed_ms: int         # close time of bar 9 (availability)
    perfected: bool
    perfected_at_ms: int | None
    level6_7: float           # min low of 6,7 (buy) / max high of 6,7 (sell)
    setup_id: str = ""

    @property
    def low(self):
        return min(b.l for b in self.bars)

    @property
    def high(self):
        return max(b.h for b in self.bars)

    def to_dict(self):
        return {"td_variant": "SETUP_9_V1", "side": self.side, "setup_id": self.setup_id,
                "start_open_ms": self.bars[0].open_ms, "end_open_ms": self.bars[-1].open_ms,
                "completed_at_ms": self.completed_ms, "setup_low": self.low, "setup_high": self.high,
                "bars": [b.open_ms for b in self.bars], "perfected": self.perfected,
                "perfected_at_ms": self.perfected_at_ms, "perfection_level": self.level6_7,
                "note": "TD Setup only; Countdown 13 / full Sequential not implemented"}


class TD:
    def __init__(self, track_bars=20):
        self.closes = deque(maxlen=5)
        self.window = deque(maxlen=9)
        self.buy = self.sell = 0
        self.buy_done = self.sell_done = False
        self.open_setups: list[tuple[TDSetup, int]] = []      # unperfected setups watched for later perfection
        self.track = track_bars

    def update(self, b: Bar, symbol=""):
        events, perf = [], []
        for s, age in list(self.open_setups):                  # later perfection (never backwards)
            hit = b.l <= s.level6_7 if s.side == "buy" else b.h >= s.level6_7
            if hit:
                s.perfected, s.perfected_at_ms = True, b.close_ms
                perf.append(s)
                self.open_setups.remove((s, age))
            elif age + 1 >= self.track:
                self.open_setups.remove((s, age))
            else:
                self.open_setups[self.open_setups.index((s, age))] = (s, age + 1)
        self.window.append(b)
        if len(self.closes) == 4 or len(self.closes) == 5:
            ref = self.closes[-4] if len(self.closes) >= 4 else None
        else:
            ref = None
        if ref is not None:
            if b.c < ref:
                self.buy += 1
            else:
                self.buy, self.buy_done = 0, False
            if b.c > ref:
                self.sell += 1
            else:
                self.sell, self.sell_done = 0, False
        self.closes.append(b.c)
        for side in ("buy", "sell"):
            cnt = self.buy if side == "buy" else self.sell
            done = self.buy_done if side == "buy" else self.sell_done
            if cnt == 9 and not done:
                bars = list(self.window)
                if side == "buy":
                    lvl = min(bars[5].l, bars[6].l)
                    pf = bars[7].l <= lvl or bars[8].l <= lvl
                    self.buy_done = True
                else:
                    lvl = max(bars[5].h, bars[6].h)
                    pf = bars[7].h >= lvl or bars[8].h >= lvl
                    self.sell_done = True
                s = TDSetup(side, bars, b.close_ms, pf, b.close_ms if pf else None, lvl,
                            f"{symbol}:td:{side}:{bars[0].open_ms}")
                events.append(s)
                if not pf:
                    self.open_setups.append((s, 0))
        return events, perf


class Indicators:
    """Per-symbol indicator state over one contiguous run of closed bars."""

    def __init__(self, symbol: str, warmup: int = 500):
        self.symbol, self.warmup = symbol, warmup
        self.reset(None)

    def reset(self, reason):
        self.emas = {n: EMA(n) for n in EMA_PERIODS}
        self.w = Wilder(14)
        self.td = TD()
        self.bars = deque(maxlen=600)
        self.adx_hist = deque(maxlen=4)
        self.ema_prev: dict | None = None
        self.count = 0
        self.last_open: int | None = None
        self.reset_reason = reason
        self.resets = getattr(self, "resets", 0) + (1 if reason else 0)

    def update(self, b: Bar) -> dict:
        gap = None
        if self.last_open is not None and b.open_ms != self.last_open + IV:
            if b.open_ms <= self.last_open:
                return {"duplicate": True}
            gap = {"expected_open_ms": self.last_open + IV, "got_open_ms": b.open_ms}
            self.reset("KLINE_GAP")
        prev_emas = {n: e.value for n, e in self.emas.items()}
        for n, e in self.emas.items():
            e.update(b.c)
        self.w.update(b)
        td_events, td_perf = self.td.update(b, self.symbol)
        self.adx_hist.append(self.w.adx)
        self.bars.append(b)
        self.count += 1
        self.last_open = b.open_ms
        vals = {f"ema{n}": e.value for n, e in self.emas.items()}
        snap = {
            "bar_open_ms": b.open_ms, "contiguous_bars": self.count, "warm": self.count >= self.warmup,
            "warmup_required": self.warmup, "gap": gap, **vals,
            "prev": {f"ema{n}": v for n, v in prev_emas.items()},
            "atr14": self.w.atr, "adx14": self.w.adx, "plus_di14": self.w.pdi, "minus_di14": self.w.mdi,
            "adx_hist": list(self.adx_hist),
            "td": {"variant": "SETUP_9_V1", "buy_count": self.td.buy, "sell_count": self.td.sell,
                   "completed": [s for s in td_events], "perfected_later": [s for s in td_perf]},
        }
        snap["valid"] = all(v is not None and math.isfinite(v) for v in (*vals.values(), self.w.atr, self.w.adx))
        return snap
