"""Incremental indicators on CLOSED bars (floats, deterministic).  A value is None until the
indicator has enough history.  Conventions follow the common TradingView built-ins:
  EMA      alpha 2/(n+1), seeded with the SMA of the first n values
  RMA      Wilder: alpha 1/n, seeded with the SMA of the first n values (ta.rma)
  TR       max(h-l, |h-prev_c|, |l-prev_c|); first bar (no previous close) is skipped
  ATR(n)   RMA of TR (ta.atr);  ATR_SMA(n) = SMA of TR (used by AlphaTrend)
  RSI(n)   RMA of gains / losses (ta.rsi); avg_loss == 0 -> 100
  MFI(n)   on hlc3; positive / negative money flow by the sign of the hlc3 change (ta.mfi)
  ADX(n)   Wilder DMI / ADX (same rules as strategy_agent.indicators)
  BB(n,k)  SMA +- k * population stdev (ta.stdev default)
  KC(n,m)  EMA(n) +- m * ATR(n)
  Donchian highest high / lowest low of the PREVIOUS n bars (current bar excluded)
"""
from __future__ import annotations

import math
from collections import deque


class EMA:
    def __init__(self, n):
        self.n, self.a, self.buf, self.v = n, 2.0 / (n + 1), [], None

    def update(self, x):
        if self.v is None:
            self.buf.append(x)
            if len(self.buf) == self.n:
                self.v, self.buf = sum(self.buf) / self.n, []
        else:
            self.v = self.a * x + (1 - self.a) * self.v
        return self.v


class RMA(EMA):
    def __init__(self, n):
        super().__init__(n)
        self.a = 1.0 / n


class SMA:
    def __init__(self, n):
        self.n, self.q, self.s, self.s2 = n, deque(), 0.0, 0.0

    def update(self, x):
        self.q.append(x)
        self.s += x
        self.s2 += x * x
        if len(self.q) > self.n:
            y = self.q.popleft()
            self.s -= y
            self.s2 -= y * y
        return self.value

    @property
    def value(self):
        return self.s / self.n if len(self.q) == self.n else None

    @property
    def stdev(self):
        if len(self.q) < self.n:
            return None
        m = self.s / self.n
        return math.sqrt(max(0.0, self.s2 / self.n - m * m))


class Window:
    """Last n values (for highest / lowest / median of PREVIOUS bars: read before update)."""

    def __init__(self, n):
        self.q = deque(maxlen=n)
        self.n = n

    def full(self):
        return len(self.q) == self.n

    def max(self):
        return max(self.q) if self.full() else None

    def min(self):
        return min(self.q) if self.full() else None

    def median(self):
        if not self.full():
            return None
        s = sorted(self.q)
        k = len(s) // 2
        return s[k] if len(s) % 2 else (s[k - 1] + s[k]) / 2

    def add(self, x):
        self.q.append(x)


class TR:
    def __init__(self):
        self.pc = None

    def update(self, h, l, c):
        tr = None if self.pc is None else max(h - l, abs(h - self.pc), abs(l - self.pc))
        self.pc = c
        return tr


class ATR:
    def __init__(self, n, smooth="RMA"):
        self.tr, self.m = TR(), (RMA(n) if smooth == "RMA" else SMA(n))
        self.v = None

    def update(self, h, l, c):
        t = self.tr.update(h, l, c)
        if t is not None:
            r = self.m.update(t)
            self.v = r if not isinstance(self.m, SMA) else self.m.value
        return self.v


class RSI:
    def __init__(self, n):
        self.g, self.l, self.pc, self.v = RMA(n), RMA(n), None, None

    def update(self, c):
        if self.pc is not None:
            ch = c - self.pc
            g, l = self.g.update(max(ch, 0.0)), self.l.update(max(-ch, 0.0))
            if g is not None and l is not None:
                self.v = 100.0 if l == 0 else 100.0 - 100.0 / (1.0 + g / l)
        self.pc = c
        return self.v


class MFI:
    def __init__(self, n):
        self.n, self.pos, self.neg, self.ptp, self.v = n, deque(maxlen=n), deque(maxlen=n), None, None

    def update(self, h, l, c, vol):
        tp = (h + l + c) / 3.0
        if self.ptp is not None:
            ch = tp - self.ptp
            self.pos.append(vol * tp if ch > 0 else 0.0)
            self.neg.append(vol * tp if ch < 0 else 0.0)
            if len(self.pos) == self.n:
                up, dn = sum(self.pos), sum(self.neg)
                self.v = 100.0 if dn == 0 else 100.0 - 100.0 / (1.0 + up / dn)
        self.ptp = tp
        return self.v


class ADX:
    def __init__(self, n=14):
        self.n, self.ph, self.pl, self.pc = n, None, None, None
        self.trs, self.pdm, self.mdm, self.dxs = [], [], [], []
        self.str_ = self.sp = self.sm = None
        self.v = None

    def update(self, h, l, c):
        n = self.n
        if self.pc is not None:
            tr = max(h - l, abs(h - self.pc), abs(l - self.pc))
            up, dn = h - self.ph, self.pl - l
            pdm = up if (up > dn and up > 0) else 0.0
            mdm = dn if (dn > up and dn > 0) else 0.0
            if self.str_ is None:
                self.trs.append(tr), self.pdm.append(pdm), self.mdm.append(mdm)
                if len(self.trs) == n:
                    self.str_, self.sp, self.sm = sum(self.trs), sum(self.pdm), sum(self.mdm)
            else:
                self.str_ = self.str_ - self.str_ / n + tr
                self.sp = self.sp - self.sp / n + pdm
                self.sm = self.sm - self.sm / n + mdm
            if self.str_ is not None:
                pdi = 0.0 if self.str_ == 0 else 100 * self.sp / self.str_
                mdi = 0.0 if self.str_ == 0 else 100 * self.sm / self.str_
                dx = 0.0 if pdi + mdi == 0 else 100 * abs(pdi - mdi) / (pdi + mdi)
                if self.v is None:
                    self.dxs.append(dx)
                    if len(self.dxs) == n:
                        self.v = sum(self.dxs) / n
                else:
                    self.v = ((n - 1) * self.v + dx) / n
        self.ph, self.pl, self.pc = h, l, c
        return self.v
