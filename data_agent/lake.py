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


def parquet_path(lake: str, interval: str, symbol: str, period: str) -> str:
    return os.path.join(lake, "klines", interval, symbol, f"{period}.parquet")


def build_klines(archive_dir: str, lake: str, symbol: str, interval: str, start_ms: int, end_ms: int,
                 now_ms: int) -> dict:
    """Arşivdeki doğrulanmış klines zip'lerinden Parquet üret (artımlı).  Doğrulanmamış zip atlanır ve raporlanır."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    tf_ms = TF_MS[interval]
    rep = {"written": 0, "skipped_same_source": 0, "not_in_archive": 0, "errors": [], "rows": 0}
    for kind, period in B.periods_for("klines", start_ms, end_ms, now_ms):
        rel = B.rel_path(kind, "klines", interval, symbol, period)
        ok, sha = B.verify_local(archive_dir, rel)
        if not ok:
            rep["not_in_archive"] += 1
            continue
        out = parquet_path(lake, interval, symbol, period)
        if os.path.isfile(out):
            md = pq.read_metadata(out).metadata or {}
            if md.get(b"source_sha256", b"").decode() == sha:
                rep["skipped_same_source"] += 1
                continue
        z = zipfile.ZipFile(io.BytesIO(open(B.local_paths(archive_dir, rel)[0], "rb").read()))
        lo, hi = _period_bounds(kind, period)
        try:
            cs, _u, _d = A.parse_csv(z.read(z.namelist()[0]), lo, hi, tf_ms)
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


def klines(con, lake: str, symbol: str, interval: str, start_ms: int, end_ms: int) -> list[tuple]:
    """[start_ms, end_ms) aralığındaki barlar, open_ms sırasıyla; aynı bar hem aylık hem günlük dosyada varsa bir kez."""
    files = glob.glob(os.path.join(lake, "klines", interval, symbol, "*.parquet"))
    if not files:
        return []
    return con.execute(
        "SELECT DISTINCT ON (open_ms) " + ", ".join(COLS) + " FROM read_parquet(?) "
        "WHERE open_ms >= ? AND open_ms < ? ORDER BY open_ms", [files, start_ms, end_ms]).fetchall()


def settings(con) -> dict:
    return {k: con.execute(f"SELECT current_setting('{k}')").fetchone()[0] for k in ("memory_limit", "threads")}
