"""MQTP DATA-006: Parquet veri gölü + DuckDB sorgu (backtest / analiz için; canlı yol bunu kullanmaz).

Doğruluk kaynağı Binance'in doğrulanmış zip arşividir (DATA-004).  Göl, o zip'lerden TÜRETİLİR: her kaynak zip
bir Parquet dosyasına dönüşür ve dosyanın meta verisinde kaynak zip'in SHA-256'sı tutulur; kaynak değişirse
yeniden üretilir, değişmezse atlanır.  Göl silinse bile arşivden yeniden kurulur (WD Green'de durabilir).

Yerleşim: <lake>/klines/<aralık>/<SYM>/<dönem>.parquet
Sütunlar: open_ms, close_ms (int64, UTC ms), o, h, l, c, v (base), q (USDT), tbb, tbq (float64), trades (int64).
Fiyatlar float64'e çevrilir (backtest hızı); kesin ondalık gerekirse kaynak zip okunur (archive.parse_csv).

DuckDB her zaman SINIRLA açılır (iki bot aynı makinede; MQTP_DONANIM.md): memory_limit varsayılan 2 GB,
threads varsayılan 4, geçici dosyalar göl klasöründe.  Varsayılanı (RAM'in %80'i, tüm çekirdekler) kullanılmaz.

Gerekli paketler (isteğe bağlı; canlı bot için gerekmez): pip install -r requirements-lake.txt
"""
from __future__ import annotations

import glob
import io
import os
import zipfile

from . import archive as A
from . import bulk as B
from .resample import TF_MS

COLS = ("open_ms", "close_ms", "o", "h", "l", "c", "v", "q", "trades", "tbb", "tbq")


def _schema():
    import pyarrow as pa
    return pa.schema([("open_ms", pa.int64()), ("close_ms", pa.int64()), ("o", pa.float64()), ("h", pa.float64()),
                      ("l", pa.float64()), ("c", pa.float64()), ("v", pa.float64()), ("q", pa.float64()),
                      ("trades", pa.int64()), ("tbb", pa.float64()), ("tbq", pa.float64())])


def _period_bounds(kind: str, period: str) -> tuple[int, int]:
    if kind == "monthly":
        y, m = int(period[:4]), int(period[5:7])
        nxt = f"{y + (m == 12):04d}-{m % 12 + 1:02d}-01"
        return B._day_ms(period + "-01"), B._day_ms(nxt)
    lo = B._day_ms(period)
    return lo, lo + 86_400_000


def parquet_path(lake: str, interval: str, symbol: str, period: str, dtype: str = "klines") -> str:
    return os.path.join(lake, dtype, interval, symbol, f"{period}.parquet")


def build_klines(archive_dir: str, lake: str, symbol: str, interval: str, start_ms: int, end_ms: int,
                 now_ms: int, dtype: str = "klines") -> dict:
    """Arşivdeki doğrulanmış kline biçimli zip'lerden Parquet üret (artımlı).  dtype: klines | markPriceKlines |
    indexPriceKlines | premiumIndexKlines (DATA-009: mark / index / prim geçmişi).  Doğrulanmamış zip atlanır."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    tf_ms = TF_MS[interval]
    rep = {"written": 0, "skipped_same_source": 0, "not_in_archive": 0, "errors": [], "rows": 0}
    for kind, period in B.periods_for(dtype, start_ms, end_ms, now_ms):
        rel = B.rel_path(kind, dtype, interval, symbol, period)
        ok, sha = B.verify_local(archive_dir, rel)
        if not ok:
            rep["not_in_archive"] += 1
            continue
        out = parquet_path(lake, interval, symbol, period, dtype)
        if os.path.isfile(out):
            md = pq.read_metadata(out).metadata or {}
            if md.get(b"source_sha256", b"").decode() == sha:
                rep["skipped_same_source"] += 1
                continue
        z = zipfile.ZipFile(io.BytesIO(open(B.local_paths(archive_dir, rel)[0], "rb").read()))
        lo, hi = _period_bounds(kind, period)
        try:
            cs, _u, _d = A.parse_csv(z.read(z.namelist()[0]), lo, hi, tf_ms,
                                     positive_prices=dtype != "premiumIndexKlines")
        except A.ArchiveError as e:
            rep["errors"].append(f"{rel}: {e.code} {e.detail}")
            continue
        cols = {k: [] for k in COLS}
        for c in cs:
            for k, v in zip(COLS, (c.open_time_ms, c.close_time_ms, float(c.o), float(c.h), float(c.l), float(c.c),
                                   float(c.v_base), float(c.v_quote), int(c.trades), float(c.taker_buy_base),
                                   float(c.taker_buy_quote))):
                cols[k].append(v)
        t = pa.table(cols, schema=_schema()).replace_schema_metadata(
            {"source_sha256": sha, "source_rel": rel, "symbol": symbol, "interval": interval})
        os.makedirs(os.path.dirname(out), exist_ok=True)
        pq.write_table(t, out + ".part", compression="zstd")
        os.replace(out + ".part", out)
        rep["written"] += 1
        rep["rows"] += len(cs)
    return rep


def connect(lake: str, memory_limit_gb: float = 2.0, threads: int = 4):
    """Sınırlı DuckDB bağlantısı (bellek içi; göl dosyalarını okur)."""
    import duckdb
    con = duckdb.connect(":memory:")
    tmp = os.path.join(lake, "_duckdb_tmp")
    os.makedirs(tmp, exist_ok=True)
    con.execute(f"SET memory_limit='{float(memory_limit_gb)}GiB'")
    con.execute(f"SET threads={max(1, int(threads))}")
    con.execute(f"SET temp_directory='{tmp.replace(chr(39), chr(39) * 2)}'")
    con.execute("SET preserve_insertion_order=false")
    return con


def klines(con, lake: str, symbol: str, interval: str, start_ms: int, end_ms: int, dtype: str = "klines") -> list[tuple]:
    """[start_ms, end_ms) aralığındaki barlar, open_ms sırasıyla; aynı bar hem aylık hem günlük dosyada varsa bir kez."""
    files = glob.glob(os.path.join(lake, dtype, interval, symbol, "*.parquet"))
    if not files:
        return []
    return con.execute(
        "SELECT DISTINCT ON (open_ms) " + ", ".join(COLS) + " FROM read_parquet(?) "
        "WHERE open_ms >= ? AND open_ms < ? ORDER BY open_ms", [files, start_ms, end_ms]).fetchall()


def settings(con) -> dict:
    return {k: con.execute(f"SELECT current_setting('{k}')").fetchone()[0] for k in ("memory_limit", "threads")}


# ----------------------------------------------------------------------------------- DATA-009: funding + metrics
# Başlık sütunlarına göre okunur (sıra varsayılmaz); beklenen sütun yoksa dosya HATA olarak raporlanır, tahmin yok.
TABLES = {
    # aylık; Binance Public Data fundingRate dosyası
    "fundingRate": {"time": "calc_time", "cols": {"calc_time": "int", "funding_interval_hours": "int",
                                                  "last_funding_rate": "float"}},
    # günlük, 5 dk'lık; OI (taban ve USDT), üst trader / tüm hesap L/S oranları, taker L/S hacim oranı
    "metrics": {"time": "create_time", "cols": {"create_time": "time_str", "sum_open_interest": "float",
                                                "sum_open_interest_value": "float",
                                                "count_toptrader_long_short_ratio": "float",
                                                "sum_toptrader_long_short_ratio": "float",
                                                "count_long_short_ratio": "float",
                                                "sum_taker_long_short_vol_ratio": "float"}},
}


def _to_ms(v: str, kind: str) -> int:
    if kind == "time_str":                          # "YYYY-MM-DD HH:MM:SS" (UTC)
        from datetime import datetime, timezone
        return int(datetime.strptime(v.strip(), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp() * 1000)
    x = int(float(v))
    return x // 1000 if x > 10 ** 14 else x         # µs -> ms


def parse_table_csv(raw: bytes, dtype: str) -> list[dict]:
    import csv
    spec = TABLES[dtype]
    rows = [r for r in csv.reader(io.StringIO(raw.decode("utf-8"))) if r]
    if not rows:
        raise A.ArchiveError(A.BAD_CSV, "boş CSV")
    hdr = [h.strip().lower() for h in rows[0]]
    missing = [c for c in spec["cols"] if c not in hdr]
    if missing:
        raise A.ArchiveError(A.BAD_CSV, f"{dtype}: beklenen sütun yok {missing} (başlık {hdr})")
    ix = {c: hdr.index(c) for c in spec["cols"]}
    out = []
    for i, r in enumerate(rows[1:], 1):
        try:
            d = {}
            for c, kind in spec["cols"].items():
                v = r[ix[c]].strip()
                if c == spec["time"]:
                    d["time_ms"] = _to_ms(v, kind)
                elif v == "":
                    d[c] = None
                else:
                    d[c] = int(float(v)) if kind == "int" else float(v)
            out.append(d)
        except (ValueError, IndexError) as e:
            raise A.ArchiveError(A.BAD_CSV, f"{dtype} satır {i}: {e}") from e
    return out


def build_table(archive_dir: str, lake: str, dtype: str, symbol: str, start_ms: int, end_ms: int, now_ms: int) -> dict:
    """fundingRate / metrics zip'lerinden Parquet (artımlı, kaynak SHA-256 meta verisinde)."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    spec = TABLES[dtype]
    rep = {"written": 0, "skipped_same_source": 0, "not_in_archive": 0, "errors": [], "rows": 0}
    for kind, period in B.periods_for(dtype, start_ms, end_ms, now_ms):
        rel = B.rel_path(kind, dtype, None, symbol, period)
        ok, sha = B.verify_local(archive_dir, rel)
        if not ok:
            rep["not_in_archive"] += 1
            continue
        out = os.path.join(lake, dtype, symbol, f"{period}.parquet")
        if os.path.isfile(out) and (pq.read_metadata(out).metadata or {}).get(b"source_sha256", b"").decode() == sha:
            rep["skipped_same_source"] += 1
            continue
        z = zipfile.ZipFile(io.BytesIO(open(B.local_paths(archive_dir, rel)[0], "rb").read()))
        try:
            rows = parse_table_csv(z.read(z.namelist()[0]), dtype)
        except A.ArchiveError as e:
            rep["errors"].append(f"{rel}: {e.code} {e.detail}")
            continue
        names = ["time_ms"] + [c for c in spec["cols"] if c != spec["time"]]
        types = {"int": pa.int64(), "float": pa.float64()}
        schema = pa.schema([("time_ms", pa.int64())] + [(c, types[spec["cols"][c]]) for c in names[1:]])
        t = pa.table({n: [r.get(n) for r in rows] for n in names}, schema=schema).replace_schema_metadata(
            {"source_sha256": sha, "source_rel": rel, "symbol": symbol, "dtype": dtype})
        os.makedirs(os.path.dirname(out), exist_ok=True)
        pq.write_table(t, out + ".part", compression="zstd")
        os.replace(out + ".part", out)
        rep["written"] += 1
        rep["rows"] += len(rows)
    return rep


def table(con, lake: str, dtype: str, symbol: str, start_ms: int, end_ms: int) -> list[tuple]:
    files = glob.glob(os.path.join(lake, dtype, symbol, "*.parquet"))
    if not files:
        return []
    return con.execute("SELECT DISTINCT ON (time_ms) * FROM read_parquet(?) WHERE time_ms >= ? AND time_ms < ? "
                       "ORDER BY time_ms", [files, start_ms, end_ms]).fetchall()


def main(argv=None) -> int:
    """python -m data_agent.lake --archive E:\\memobot_arsiv --lake E:\\memobot_gol --symbols BTCUSDT,ETHUSDT
       --types klines:1m,markPriceKlines:1m,premiumIndexKlines:1m,fundingRate,metrics --start 2025-01-01 --end 2026-12-01"""
    import argparse
    import json
    import time
    ap = argparse.ArgumentParser(description="Doğrulanmış Binance arşivinden Parquet veri gölü")
    for k in ("--archive", "--lake", "--symbols", "--types", "--start", "--end"):
        ap.add_argument(k, required=True)
    a = ap.parse_args(argv)
    now = int(time.time() * 1000)
    s, e = B._day_ms(a.start), B._day_ms(a.end)
    rep = {}
    for sym in [x.strip().upper() for x in a.symbols.split(",") if x.strip()]:
        for spec in [x.strip() for x in a.types.split(",") if x.strip()]:
            t, iv = B.parse_type(spec)
            if t in TABLES:
                rep[f"{sym} {spec}"] = build_table(a.archive, a.lake, t, sym, s, e, now)
            elif iv:
                rep[f"{sym} {spec}"] = build_klines(a.archive, a.lake, sym, iv, s, e, now, dtype=t)
            else:
                rep[f"{sym} {spec}"] = {"error": "göle bu tür henüz alınmıyor (aggTrades vb. DATA-010)"}
    print(json.dumps(rep, ensure_ascii=False, indent=1))
    return 0 if not any(v.get("errors") or v.get("error") for v in rep.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
