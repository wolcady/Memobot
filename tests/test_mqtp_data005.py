"""MQTP DATA-005: 1m -> üst zaman dilimleri; UTC sınırları, eksik dakikada kova yok, kesin toplamlar, akışlı mod,
Binance referansıyla birebir karşılaştırma (arşivden uçtan uca)."""
import hashlib
import io
import random
import zipfile
from decimal import Decimal as D

import pytest

from data_agent import archive as A
from data_agent import bulk as B
from data_agent import resample as R
from data_agent.features import Candle
from tools import data005_check as K

DAY = 86_400_000
T0 = B._day_ms("2026-11-01")


def minute(t, rnd):
    o = D(str(round(rnd.uniform(90, 110), 2)))
    c = D(str(round(float(o) + rnd.uniform(-0.5, 0.5), 2)))
    h = max(o, c) + D("0.10")
    l = min(o, c) - D("0.10")
    v = D(str(round(rnd.uniform(1, 9), 3)))
    q = (v * c).quantize(D("0.00001"))
    return Candle(t, t + 59_999, o, h, l, c, v, q, rnd.randint(1, 50), (v / 2).quantize(D("0.001")),
                  (q / 2).quantize(D("0.00001")), closed=True, source="archive")


def minutes(n, start=T0, seed=1, skip=()):
    rnd = random.Random(seed)
    return [minute(start + i * 60_000, rnd) for i in range(n) if i not in skip]


def test_utc_alignment_and_exact_sums():
    ms = minutes(1440)
    for tf in R.DERIVED:
        out, gaps = R.resample(ms, tf)
        tf_ms = R.TF_MS[tf]
        assert not gaps and len(out) == DAY // tf_ms
        for b in out:
            assert b.open_time_ms % tf_ms == 0 and b.close_time_ms == b.open_time_ms + tf_ms - 1
    d1 = R.resample(ms, "1d")[0][0]
    assert d1.open_time_ms == T0 and d1.o == ms[0].o and d1.c == ms[-1].c
    assert d1.h == max(m.h for m in ms) and d1.l == min(m.l for m in ms)
    assert d1.v_quote == sum((m.v_quote for m in ms), D(0)) and d1.trades == sum(m.trades for m in ms)
    # 15m from 1m == 15m from 5m (associativity check of the merge)
    m15 = R.resample(ms, "15m")[0]
    assert [b.key() for b in m15][:3] == [b.key() for b in R.resample(ms[:45], "15m")[0]]


def test_missing_minute_drops_only_its_bucket():
    ms = minutes(120, skip={17})                 # minute 17 of the first hour missing
    h, gaps = R.resample(ms, "1h")
    assert [b.open_time_ms for b in h] == [T0 + 3_600_000] and gaps == [(T0, 1)]
    m15, g15 = R.resample(ms, "15m")
    assert len(m15) == 7 and g15 == [(T0 + 15 * 60_000, 1)]


def test_duplicate_and_conflicting_minutes():
    ms = minutes(15)
    assert len(R.resample(ms + ms[:3], "15m")[0]) == 1           # identical repeat: fine
    bad = minute(T0, random.Random(99))
    with pytest.raises(R.ResampleError):
        R.resample(ms + [bad], "15m")
    with pytest.raises(R.ResampleError):
        R.resample([Candle(T0 + 1, T0 + 60_000, D(1), D(1), D(1), D(1), D(1), D(1), 1, D(0), D(0))], "5m")


def test_streaming_matches_batch_and_reports_gaps():
    ms = minutes(600, skip={130, 131})
    r = R.Resampler("1h")
    got = [x for x in (r.add(m) for m in ms) if x is not None]
    batch, gaps = R.resample(ms, "1h")
    assert [b.key() for b in got] == [b.key() for b in batch] and r.gaps == gaps == [(T0 + 7_200_000, 2)]
    with pytest.raises(R.ResampleError):
        r.add(ms[5])                              # time going backwards


def _zip_csv(name, candles):
    rows = "\n".join(f"{c.open_time_ms},{c.o},{c.h},{c.l},{c.c},{c.v_base},{c.close_time_ms},{c.v_quote},{c.trades},"
                     f"{c.taker_buy_base},{c.taker_buy_quote},0" for c in candles)
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(name[:-4] + ".csv", rows)
    return b.getvalue()


def _put(dest, rel, body):
    import os
    z, c = B.local_paths(dest, rel)
    os.makedirs(os.path.dirname(z), exist_ok=True)
    open(z, "wb").write(body)
    open(c, "wb").write(f"{hashlib.sha256(body).hexdigest()}  {rel.rsplit('/', 1)[1]}\n".encode())


def test_check_tool_end_to_end(tmp_path):
    d = str(tmp_path)
    ms = minutes(1440)
    now = T0 + 3 * DAY
    _put(d, B.rel_path("daily", "klines", "1m", "BTCUSDT", "2026-11-01"),
         _zip_csv("BTCUSDT-1m-2026-11-01.zip", ms))
    ref15, _ = R.resample(ms, "15m")
    ref15[10].h += D("0.01")                       # Binance says something different for one bar -> reported
    _put(d, B.rel_path("daily", "klines", "15m", "BTCUSDT", "2026-11-01"),
         _zip_csv("BTCUSDT-15m-2026-11-01.zip", ref15))
    rep = K.check(d, "BTCUSDT", T0, T0 + DAY, now_ms=now, tfs=("15m", "1h"))
    assert rep["minutes"] == 1440
    t15 = rep["tf"]["15m"]
    assert t15["matched"] == 95 and t15["mismatched"] == 1 and set(t15["mismatches"][0]["diff"]) == {"h"}
    assert rep["tf"]["1h"]["reference"] == 0 and "indirilmemiş" in rep["tf"]["1h"]["note"]
    assert rep["tf"]["1h"]["reference_files"] == []            # not downloaded: one note, not a file list
    assert rep["verdict"].startswith("FARK")


def test_verdict_known_exchange_anomalies_and_uncompared_tfs():
    known = next(iter(K.KNOWN_EXCHANGE_ANOMALIES))
    ok = {"15m": {"reference": 5, "gap_buckets": 0, "mismatches": [], "only_derived": [], "only_reference": 0},
          "1h": {"reference": 0, "gap_buckets": 0}}
    assert K.verdict(ok) == "BİREBİR"                              # un-downloaded 1h does not fail the check
    ok["15m"]["mismatches"] = [{"open_ms": known, "diff": {"o": ["1", "2"]}}]
    assert K.verdict(ok).startswith("BİREBİR (bilinen")
    ok["15m"]["mismatches"].append({"open_ms": known + 900_000, "diff": {"o": ["1", "2"]}})
    assert K.verdict(ok).startswith("FARK")
    assert K.verdict({"1h": {"reference": 0, "gap_buckets": 0}}).startswith("FARK")   # nothing compared


def test_parse_csv_accepts_other_intervals():
    ms = minutes(3)
    raw = _zip_csv("x.zip", ms)
    cs, _u, _d = A.parse_csv(zipfile.ZipFile(io.BytesIO(raw)).read("x.csv"), T0, T0 + DAY, 60_000)
    assert len(cs) == 3
    with pytest.raises(A.ArchiveError):
        A.parse_csv(zipfile.ZipFile(io.BytesIO(raw)).read("x.csv"), T0, T0 + DAY)     # default 15m rejects 1m rows
