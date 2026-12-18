"""MQTP DATA-005 doğrulaması (salt okunur, ağsız): yerel Binance arşivindeki 1m mumlardan üst zaman dilimlerini
türetir ve Binance'in kendi 5m/15m/30m/1h/2h/4h/1d kline dosyalarıyla alan alan karşılaştırır.  Birebir eşleşme
beklenir; her fark, eksik dakika (kova üretilmedi) ve yalnız bir tarafta olan bar raporlanır.

Önce indir (data_agent.bulk), sonra çalıştır:
  python -m data_agent.bulk --dest E:\\memobot_arsiv --symbols BTCUSDT --types klines:1m,klines:15m,klines:1h,klines:4h,klines:1d \\
         --start 2026-10-01 --end 2026-12-01
  python -m tools.data005_check --dest E:\\memobot_arsiv --symbol BTCUSDT --start 2026-10-01 --end 2026-12-01
Çıktı: MQTP_DATA005_<sembol>_<tarih>.json
"""
from __future__ import annotations

import argparse
import io
import json
import os
import time
import zipfile

from data_agent import archive as A
from data_agent import bulk as B
from data_agent import resample as R


def load_local(dest: str, symbol: str, iv: str, start_ms: int, end_ms: int, now_ms: int) -> tuple[list, list]:
    """(mumlar, eksik/okunamayan dosyalar).  Yalnız yerelde DOĞRULANMIŞ dosya okunur."""
    tf_ms = R.TF_MS[iv]
    out, problems = {}, []
    for kind, period in B.periods_for("klines", start_ms, end_ms, now_ms):
        rel = B.rel_path(kind, "klines", iv, symbol, period)
        ok, _sha = B.verify_local(dest, rel)
        if not ok:
            problems.append({"rel": rel, "issue": "yerelde yok ya da doğrulanmadı"})
            continue
        z = zipfile.ZipFile(io.BytesIO(open(B.local_paths(dest, rel)[0], "rb").read()))
        raw = z.read(z.namelist()[0])
        lo = B._day_ms(period + "-01") if kind == "monthly" else B._day_ms(period)
        hi = B._day_ms(_next_month(period) + "-01") if kind == "monthly" else lo + 86_400_000
        try:
            cs, _u, _d = A.parse_csv(raw, lo, hi, tf_ms)
        except A.ArchiveError as e:
            problems.append({"rel": rel, "issue": f"{e.code}: {e.detail}"})
            continue
        for c in cs:
            if start_ms <= c.open_time_ms < end_ms:
                out[c.open_time_ms] = c
    return [out[k] for k in sorted(out)], problems


def _next_month(p: str) -> str:
    y, m = int(p[:4]), int(p[5:7])
    return f"{y + (m == 12):04d}-{m % 12 + 1:02d}"


# Binance'in KENDİ dosyaları arasındaki tutarsızlıklar (hedef PC ölçümü 18.12.2026, 2024-01..2026-12): 1m dosyalarının
# toplamı Binance'in 15m dosyasıyla bu bar açılışlarında uyuşmuyor; BTCUSDT ve ETHUSDT'de AYNI anlarda -> borsa geneli
# olay (bakım/olay sonrası düzeltme), bizim türetmemiz değil (diğer 103.866 bar birebir, eksik dakika yok).
# Kural: canlı ve backtest 15m için Binance'in 15m kline'ını kullanır; 1m'den türetilen değer bu anlarda referans DEĞİL.
KNOWN_EXCHANGE_ANOMALIES = {
    1730133000000,   # 2024-10-28 16:30 UTC
    1730149200000,   # 2024-10-28 21:00 UTC
    1736861400000,   # 2025-01-14 13:30 UTC
    1736866800000,   # 2025-01-14 15:00 UTC (yalnız BTC)
    1738114200000,   # 2025-01-29 01:30 UTC
    1756449000000,   # 2025-08-29 06:30 UTC
}


def verdict(tf_reports: dict) -> str:
    compared = [v for v in tf_reports.values() if v.get("reference")]
    if not compared or any(v["gap_buckets"] for v in tf_reports.values()):
        return "FARK VAR / EKSİK - ayrıntıya bak"
    bad = [m for v in compared for m in v.get("mismatches", []) if m["open_ms"] not in KNOWN_EXCHANGE_ANOMALIES]
    known = sum(1 for v in compared for m in v.get("mismatches", []) if m["open_ms"] in KNOWN_EXCHANGE_ANOMALIES)
    if bad or any(v.get("only_derived") or v.get("only_reference") for v in compared):
        return "FARK VAR / EKSİK - ayrıntıya bak"
    return "BİREBİR" if not known else f"BİREBİR (bilinen Binance arşiv istisnası hariç: {known})"


def check(dest: str, symbol: str, start_ms: int, end_ms: int, now_ms: int | None = None, tfs=R.DERIVED) -> dict:
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    minutes, p1 = load_local(dest, symbol, "1m", start_ms, end_ms, now_ms)
    rep = {"symbol": symbol, "start_ms": start_ms, "end_ms": end_ms, "minutes": len(minutes), "minute_files": p1,
           "tf": {}}
    for tf in tfs:
        derived, gaps = R.resample(minutes, tf)
        ref, p2 = load_local(dest, symbol, tf, start_ms, end_ms, now_ms)
        if ref:
            cmp = R.compare(derived, ref)
        else:                                       # bu aralık hiç indirilmemiş: dosya listesi yerine tek not
            cmp, p2 = {"note": "karşılaştırılmadı: Binance referansı indirilmemiş (bulk ile klines:" + tf + ")"}, []
        rep["tf"][tf] = {"derived": len(derived), "gap_buckets": len(gaps), "gaps_first": gaps[:10],
                         "reference": len(ref), "reference_files": p2, **cmp}
    rep["verdict"] = verdict(rep["tf"])
    return rep


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dest", required=True)
    ap.add_argument("--symbol", required=True)
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    rep = check(a.dest, a.symbol.upper(), B._day_ms(a.start), B._day_ms(a.end))
    out = a.out or f"MQTP_DATA005_{a.symbol.upper()}_{time.strftime('%Y%m%d_%H%M')}.json"
    open(out, "w", encoding="utf-8").write(json.dumps(rep, ensure_ascii=False, indent=1))
    for tf, v in rep["tf"].items():
        print(f"{tf:4} türetilen {v['derived']:6}  referans {v['reference']:6}  eşleşen {v.get('matched', '-')}  "
              f"fark {v.get('mismatched', '-')}  eksik kova {v['gap_buckets']}")
    print(rep["verdict"], "->", out)
    return 0 if rep["verdict"].startswith("BİREBİR") else 1


if __name__ == "__main__":
    raise SystemExit(main())
