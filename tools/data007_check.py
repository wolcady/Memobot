"""MQTP DATA-007 çevrimdışı kontrol: Binance'in KENDİ aggTrades arşivi, kendi 15m kline'larıyla birebir tutuyor mu?

Canlı mutabakat (engine._reconcile) hedef PC'de %94 çıktı.  Bu araç aynı karşılaştırmayı canlı akış OLMADAN,
Binance arşiv dosyalarından yapar.  Sonuç ikiye ayırır:
  * arşivde de aynı farklar varsa   -> fark Binance'in tanımında (ör. kline'ın saymadığı işlem türleri); canlı
    mutabakat kuralı buna göre düzeltilir, veri kaybı yok;
  * arşiv birebirse                 -> fark canlı ölçümde (geç gelen işlem, bağlantılar arası yarış, kayıp) ->
    canlı tarafta aranır.

    python -m data_agent.bulk --dest D --symbols BTCUSDT --types aggTrades,klines:15m --start 2026-12-18 --end 2026-12-20
    python -m tools.data007_check --dest D --symbol BTCUSDT --day 2026-12-18 [--day 2026-12-19]

Yalnız yerelde sağlama toplamıyla DOĞRULANMIŞ dosya okunur.  Akışla okur (büyük aggTrades dosyası belleğe alınmaz).
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import time
import zipfile
from decimal import Decimal

from data_agent import archive as A
from data_agent import bulk as B

IV_MS = 900_000
AGG_HEADER = ["agg_trade_id", "price", "quantity", "first_trade_id", "last_trade_id", "transact_time", "is_buyer_maker"]


def _open_csv(dest: str, rel: str):
    ok, _ = B.verify_local(dest, rel)
    if not ok:
        return None
    z = zipfile.ZipFile(B.local_paths(dest, rel)[0])
    return z, z.open(z.namelist()[0])


def agg_buckets(rows) -> tuple[dict, dict]:
    """aggTrade satırları -> 15m kova başına [hacim, işlem sayısı (l-f+1), taker alış hacmi]; id sürekliliği."""
    b: dict[int, list] = {}
    st = {"rows": 0, "agg_id_gaps": 0, "trade_id_gaps": 0, "trade_id_overlaps": 0, "first_ms": None, "last_ms": None}
    prev_a = prev_l = None
    for r in rows:
        if not r or not r[0].strip().isdigit():
            continue                                    # header / empty
        a, q, f, l, t, m = int(r[0]), Decimal(r[2]), int(r[3]), int(r[4]), int(r[5]), r[6].strip().lower()
        if t >= 10 ** 14:
            t //= 1000                                  # µs -> ms
        if prev_a is not None and a != prev_a + 1:
            st["agg_id_gaps"] += 1
        if prev_l is not None:
            if f > prev_l + 1:
                st["trade_id_gaps"] += 1
            elif f <= prev_l:
                st["trade_id_overlaps"] += 1
        prev_a, prev_l = a, l
        k = t - t % IV_MS
        acc = b.get(k)
        if acc is None:
            acc = b[k] = [Decimal("0"), 0, Decimal("0")]
        acc[0] += q
        acc[1] += l - f + 1
        if m in ("false", "0"):
            acc[2] += q
        st["rows"] += 1
        st["first_ms"] = t if st["first_ms"] is None else st["first_ms"]
        st["last_ms"] = t
    return b, st


def check_day(dest: str, symbol: str, day: str) -> dict:
    lo = B._day_ms(day)
    hi = lo + 86_400_000
    rel_a = B.rel_path("daily", "aggTrades", None, symbol, day)
    rel_k = B.rel_path("daily", "klines", "15m", symbol, day)
    rep = {"symbol": symbol, "day": day, "agg_file": rel_a, "kline_file": rel_k}
    fa, fk = _open_csv(dest, rel_a), _open_csv(dest, rel_k)
    if fa is None or fk is None:
        rep["error"] = "dosya yerelde yok ya da doğrulanmadı (bulk ile indirin)"
        return rep
    z, fh = fa
    with z, fh:
        buckets, st = agg_buckets(csv.reader(io.TextIOWrapper(fh, encoding="utf-8")))
    zk, fhk = fk
    with zk, fhk:
        candles, _u, _d = A.parse_csv(fhk.read(), lo, hi, IV_MS)
    rep["agg_stats"] = st
    matched, mism = 0, []
    for c in candles:
        acc = buckets.get(c.open_time_ms) or [Decimal("0"), 0, Decimal("0")]
        diff = {k: [str(a), str(b)] for k, a, b in (("volume", acc[0], c.v_base), ("trades", acc[1], c.trades),
                                                    ("taker_buy", acc[2], c.taker_buy_base)) if a != b}
        if diff:
            mism.append({"open_ms": c.open_time_ms, "diff_agg_vs_kline": diff})
        else:
            matched += 1
    # sınır kayması: bar sınırına denk gelen aggTrade'in bir kısmı kline'da sonraki bara yazılır -> fark bir sonraki
    # barda TERS işaretle kapanır.  Birikimli fark (agg - kline) her bar sonunda izlenir.
    carry_v = carry_tb = Decimal("0")
    open_after, max_carry = 0, Decimal("0")
    tot_a = [Decimal("0"), 0, Decimal("0")]
    tot_k = [Decimal("0"), 0, Decimal("0")]
    for c in candles:
        acc = buckets.get(c.open_time_ms) or [Decimal("0"), 0, Decimal("0")]
        carry_v += acc[0] - c.v_base
        carry_tb += acc[2] - c.taker_buy_base
        if carry_v != 0 or carry_tb != 0:
            open_after += 1
        max_carry = max(max_carry, abs(carry_v))
        for i, (a_, k_) in enumerate(((acc[0], c.v_base), (acc[1], c.trades), (acc[2], c.taker_buy_base))):
            tot_a[i] += a_
            tot_k[i] += k_
    rep["cumulative"] = {"volume_agg": str(tot_a[0]), "volume_kline": str(tot_k[0]),
                         "taker_buy_agg": str(tot_a[2]), "taker_buy_kline": str(tot_k[2]),
                         "trades_agg_l_minus_f_plus_1": tot_a[1], "trades_kline": tot_k[1],
                         "bars_with_open_carry": open_after, "max_abs_volume_carry": str(max_carry),
                         "final_volume_carry": str(carry_v), "final_taker_buy_carry": str(carry_tb)}
    rep.update({"bars": len(candles), "matched": matched, "mismatched": len(mism), "mismatches": mism[:50],
                "verdict": "BİREBİR" if candles and not mism else "FARK VAR - ayrıntıya bak"})
    if mism:
        dn = [int(m["diff_agg_vs_kline"]["trades"][0]) - int(m["diff_agg_vs_kline"]["trades"][1])
              for m in mism if "trades" in m["diff_agg_vs_kline"]]
        rep["trades_diff_agg_minus_kline"] = {"n": len(dn), "min": min(dn, default=None), "max": max(dn, default=None),
                                              "positive": sum(1 for x in dn if x > 0), "negative": sum(1 for x in dn if x < 0)}
    return rep


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="tools.data007_check")
    ap.add_argument("--dest", required=True)
    ap.add_argument("--symbol", required=True)
    ap.add_argument("--day", action="append", required=True, help="YYYY-MM-DD (birden çok verilebilir)")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    reps = [check_day(a.dest, a.symbol.upper(), d) for d in a.day]
    out = a.out or f"MQTP_DATA007_{a.symbol.upper()}_{time.strftime('%Y%m%d_%H%M')}.json"
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(reps, fh, ensure_ascii=False, indent=1)
    for r in reps:
        print(f"{r['day']}  {r.get('error') or ''}bar {r.get('bars', '-')}  birebir {r.get('matched', '-')}  "
              f"fark {r.get('mismatched', '-')}  -> {r.get('verdict', '')}")
    print("->", out)
    return 0 if all(r.get("verdict") == "BİREBİR" for r in reps) else 1


if __name__ == "__main__":
    raise SystemExit(main())
