"""Higher time frames built from VERIFIED closed 15m candles (UTC-aligned buckets).
A bucket is emitted only when every 15m bar of it is present; no candle is synthesised.
A missing 15m bar resets the aggregation (the caller resets the strategies as well)."""
from __future__ import annotations

from dataclasses import dataclass

IV = 900_000
TF_MS = {"15m": IV, "30m": 2 * IV, "1h": 4 * IV, "2h": 8 * IV, "4h": 16 * IV, "1d": 96 * IV}
TF_LABEL = {"1m": "1 dakika", "15m": "15 dakika", "30m": "30 dakika", "1h": "1 saat", "2h": "2 saat", "4h": "4 saat", "1d": "1 gün"}


@dataclass
class XBar:
    open_ms: int
    tf_ms: int
    o: float
    h: float
    l: float
    c: float
    v: float | None = None          # base volume
    q: float | None = None          # quote volume (USDT)
    tbb: float | None = None        # taker buy base volume
    n: int = 1                      # 15m bars inside

    @property
    def close_ms(self):
        return self.open_ms + self.tf_ms

    @property
    def vwap(self):                 # exact bar VWAP = quote / base (Binance kline fields)
        return None if not self.v or self.q is None else self.q / self.v

    @property
    def delta(self):                # taker-buy minus taker-sell base volume
        return None if self.tbb is None or self.v is None else 2 * self.tbb - self.v


def xbar_from_candle(c) -> XBar:
    d = c.to_dict() if hasattr(c, "to_dict") else c
    f = (lambda k: None if d.get(k) is None else float(d[k]))
    return XBar(int(d["open_time_ms"]), IV, float(d["open"]), float(d["high"]), float(d["low"]), float(d["close"]),
                f("volume_base"), f("volume_quote_usdt"), f("taker_buy_base"))


class Agg:
    def __init__(self, tf):
        self.tf, self.ms = tf, TF_MS[tf]
        self.cur: XBar | None = None

    def reset(self):
        self.cur = None

    def add(self, b: XBar) -> XBar | None:
        if self.ms == IV:
            return b
        start = b.open_ms - b.open_ms % self.ms
        if self.cur is None or self.cur.open_ms != start:
            if b.open_ms != start:          # joined mid-bucket (after start / reset): skip this bucket
                self.cur = None
                return None
            self.cur = XBar(start, self.ms, b.o, b.h, b.l, b.c, b.v, b.q, b.tbb, 1)
        else:
            x = self.cur
            x.h, x.l, x.c, x.n = max(x.h, b.h), min(x.l, b.l), b.c, x.n + 1
            x.v = None if x.v is None or b.v is None else x.v + b.v
            x.q = None if x.q is None or b.q is None else x.q + b.q
            x.tbb = None if x.tbb is None or b.tbb is None else x.tbb + b.tbb
        if b.open_ms + IV == start + self.ms:
            done, self.cur = self.cur, None
            return done if done.n == self.ms // IV else None
        return None
