"""MQTP DATA-005: 1m kapanmış mumlardan üst zaman dilimleri (5m, 15m, 30m, 1h, 2h, 4h, 1d), UTC sınırlarında.

Kurallar (veri doğruluğu önce):
  * Kova UTC'ye hizalıdır: açılış = t - t % TF (1d = 00:00 UTC; Binance kline'larıyla aynı).
  * Kova YALNIZ içindeki her 1m bar varsa üretilir.  Eksik dakika varsa kova üretilmez ve `gaps` listesine
    (kova açılışı, eksik dakika sayısı) yazılır - doldurma / tahmin / sentez yok.
  * Birleştirme kesin (Decimal): o = ilk açılış, h = en yüksek, l = en düşük, c = son kapanış; hacim, USDT hacmi,
    işlem sayısı ve taker alış hacimleri TOPLAM.  Sonuç Binance'in aynı aralıktaki kline'ıyla BİREBİR eşleşmeli
    (compare(); hedef PC'de gerçek arşivle doğrulanır: tools/data005_check.py).
  * Aynı dakika iki kez gelirse içerik aynıysa tekrar sayılır, farklıysa hata (iki farklı gerçek olamaz).

Akışlı kullanım: Resampler(tf).add(c) -> tamamlanan kova ya da None (sıralı 1m girdisi; geriye giden dakika hata).
"""
from __future__ import annotations

from .features import Candle, validate_candle

MIN = 60_000
TF_MS = {"1m": MIN, "3m": 3 * MIN, "5m": 5 * MIN, "15m": 15 * MIN, "30m": 30 * MIN, "1h": 60 * MIN,
         "2h": 120 * MIN, "4h": 240 * MIN, "6h": 360 * MIN, "8h": 480 * MIN, "12h": 720 * MIN, "1d": 1440 * MIN}
DERIVED = ("5m", "15m", "30m", "1h", "2h", "4h", "1d")
FIELDS = ("o", "h", "l", "c", "v_base", "v_quote", "trades", "taker_buy_base", "taker_buy_quote")


class ResampleError(ValueError):
    pass


def _merge(bars: list[Candle], start: int, tf_ms: int) -> Candle:
    f = bars[0]
    out = Candle(start, start + tf_ms - 1, f.o, max(b.h for b in bars), min(b.l for b in bars), bars[-1].c,
                 sum((b.v_base for b in bars[1:]), f.v_base), sum((b.v_quote for b in bars[1:]), f.v_quote),
                 sum(b.trades for b in bars), sum((b.taker_buy_base for b in bars[1:]), f.taker_buy_base),
                 sum((b.taker_buy_quote for b in bars[1:]), f.taker_buy_quote), closed=True, source="resample_1m")
    bad = validate_candle(out, tf_ms)
    if bad:
        raise ResampleError(f"türetilen {start} kovası tutarsız: {bad}")
    return out


def _check_minute(c: Candle) -> None:
    if not c.closed:
        raise ResampleError(f"kapanmamış 1m bar: {c.open_time_ms}")
    if c.open_time_ms % MIN or c.close_time_ms != c.open_time_ms + MIN - 1:
        raise ResampleError(f"1m bar değil: {c.open_time_ms}-{c.close_time_ms}")


def resample(minutes, tf: str) -> tuple[list[Candle], list[tuple[int, int]]]:
    """(tamamlanan kovalar, gaps=[(kova açılışı, eksik dakika)]) - sıralı olmayan girdi de kabul edilir."""
    tf_ms = TF_MS[tf]
    by: dict[int, Candle] = {}
    for c in minutes:
        _check_minute(c)
        old = by.get(c.open_time_ms)
        if old is not None and old.key() != c.key():
            raise ResampleError(f"aynı dakika için iki farklı bar: {c.open_time_ms}")
        by[c.open_time_ms] = c
    buckets: dict[int, list[int]] = {}
    for t in by:
        buckets.setdefault(t - t % tf_ms, []).append(t)
    out, gaps = [], []
    need = tf_ms // MIN
    for start in sorted(buckets):
        ts = sorted(buckets[start])
        if len(ts) != need:
            gaps.append((start, need - len(ts)))
            continue
        out.append(_merge([by[t] for t in ts], start, tf_ms))
    return out, gaps


class Resampler:
    """Canlı / sıralı akış için: add(1m bar) -> tamamlanan kova ya da None.  Eksik dakikalı kova düşer (gaps)."""

    def __init__(self, tf: str):
        self.tf, self.tf_ms = tf, TF_MS[tf]
        self.need = self.tf_ms // MIN
        self.start = None
        self.bars: list[Candle] = []
        self.last = None
        self.gaps: list[tuple[int, int]] = []

    def add(self, c: Candle) -> Candle | None:
        _check_minute(c)
        if self.last is not None and c.open_time_ms <= self.last:
            if c.open_time_ms == self.last and self.bars and self.bars[-1].key() == c.key():
                return None                                   # aynı dakika tekrar geldi
            raise ResampleError(f"geriye giden dakika: {c.open_time_ms} <= {self.last}")
        self.last = c.open_time_ms
        start = c.open_time_ms - c.open_time_ms % self.tf_ms
        if start != self.start:
            if self.start is not None and self.bars:
                self.gaps.append((self.start, self.need - len(self.bars)))     # önceki kova yarım kaldı
            self.start, self.bars = start, []
        self.bars.append(c)
        if len(self.bars) == self.need:
            if self.bars[0].open_time_ms != start:                # yarım başladıysa buraya gelinmez, yine de koru
                raise ResampleError("kova hizası bozuk")
            done = _merge(self.bars, start, self.tf_ms)
            self.start, self.bars = None, []
            return done
        if c.open_time_ms + MIN == start + self.tf_ms:            # kovanın son dakikası geldi ama eksik var
            self.gaps.append((start, self.need - len(self.bars)))
            self.start, self.bars = None, []
        return None


def compare(derived: list[Candle], reference: list[Candle]) -> dict:
    """Türetilen ile Binance'in aynı aralık kline'larını alan alan karşılaştır (birebir eşleşme beklenir)."""
    ref = {c.open_time_ms: c for c in reference}
    mism, matched, only_derived = [], 0, []
    for d in derived:
        r = ref.get(d.open_time_ms)
        if r is None:
            only_derived.append(d.open_time_ms)
            continue
        diff = {f: (str(getattr(d, f)), str(getattr(r, f))) for f in FIELDS if getattr(d, f) != getattr(r, f)}
        if diff:
            mism.append({"open_ms": d.open_time_ms, "diff": diff})
        else:
            matched += 1
    dset = {d.open_time_ms for d in derived}
    only_ref = [t for t in sorted(ref) if t not in dset]
    return {"matched": matched, "mismatched": len(mism), "mismatches": mism[:20],
            "only_derived": only_derived[:20], "only_reference": len(only_ref), "only_reference_first": only_ref[:20]}
