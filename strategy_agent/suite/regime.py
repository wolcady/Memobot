"""Market context of one symbol on closed 15m bars (+ closed 1h bars aggregated from them).

Read by the common signal score (orchestrator/signal_score.py) for the regime / confirmation / entry
components.  It is computed from the same closed candles the strategies see; it never decides a trade,
never feeds back into a strategy and invents nothing: a value that is not available yet is None.
"""
from __future__ import annotations

from collections import deque

from .ind import ADX, ATR, EMA
from .tf import Agg


def _med(xs):
    s = sorted(xs)
    n = len(s)
    if not n:
        return None
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


class Regime:
    VOL_N = 20

    def __init__(self):
        self.adx, self.atr = ADX(14), ATR(14)
        self.e20, self.e50, self.e200 = EMA(20), EMA(50), EMA(200)
        self.h_agg = Agg("1h")
        self.h50, self.h200 = EMA(50), EMA(200)
        self.vols: deque = deque(maxlen=self.VOL_N)
        self.last = None
        self.vol_ratio = None
        self.delta_ratio = None
        self.n = 0
        # OPT-003: ROC(10)/ATR14 and Aroon(25) for the OBSERVE-only momentum confirmation of the signal score
        from .optfilters import Aroon
        self.aroon = Aroon(25)
        self.closes: deque = deque(maxlen=11)
        self.ar = None
        # OPT-004 T15 / H01: closed-bar buffer for the OBSERVE-only adaptive regime (never used by strategies / score)
        from statlib.core import AdaptiveRegime
        self.adaptive = AdaptiveRegime()

    def update(self, b):
        from statlib import core as _sc
        if _sc.H01_MODE != "OFF":                      # OFF: nothing is fed or computed
            self.adaptive.update(b.c)
        med = _med(self.vols) if len(self.vols) == self.VOL_N else None   # median of the PREVIOUS 20 bars
        self.vol_ratio = (b.v / med) if (med and b.v is not None) else None
        d = getattr(b, "delta", None)
        self.delta_ratio = (d / b.v) if (d is not None and b.v) else None
        if b.v is not None:
            self.vols.append(b.v)
        self.adx.update(b.h, b.l, b.c)
        self.atr.update(b.h, b.l, b.c)
        self.closes.append(b.c)
        self.ar = self.aroon.update(b.h, b.l)
        for e in (self.e20, self.e50, self.e200):
            e.update(b.c)
        hb = self.h_agg.add(b)
        if hb is not None:
            self.h50.update(hb.c)
            self.h200.update(hb.c)
        self.last = b
        self.n += 1

    def view(self) -> dict:
        b = self.last
        e50, e200 = self.e50.v, self.e200.v
        h50, h200 = self.h50.v, self.h200.v
        return {"tf": "15m", "bars": self.n, "close": None if b is None else b.c,
                "bar_open_ms": None if b is None else b.open_ms,
                "adx14": self.adx.v, "atr14": self.atr.v, "ema20": self.e20.v, "ema50": e50, "ema200": e200,
                "trend_15m": None if e50 is None or e200 is None else ("UP" if e50 > e200 else "DOWN" if e50 < e200 else "FLAT"),
                "ema50_1h": h50, "ema200_1h": h200,
                "trend_1h": None if h50 is None or h200 is None else ("UP" if h50 > h200 else "DOWN" if h50 < h200 else "FLAT"),
                "volume_ratio_vs_median20": self.vol_ratio,
                "roc10_atr14": (None if len(self.closes) < 11 or not self.atr.v else
                                (self.closes[-1] - self.closes[0]) / self.atr.v),
                "aroon25_up_minus_down": None if self.ar is None else self.ar[0] - self.ar[1], "taker_delta_ratio": self.delta_ratio,
                "source": "kapanmış 15 dk mumlar (+ bunlardan toplanan kapanmış 1 s mumlar)",
                "adaptive_regime": self.adaptive.view()}      # H01 (new key; existing keys unchanged)
