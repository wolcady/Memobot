"""MQTP DATA-004: Binance Public Data (data.binance.vision) toplu geçmiş veri indirme + SHA-256 doğrulama.

Yalnız Binance'in yayımladığı, .CHECKSUM ile doğrulanan dosyalar diske yazılır; doğrulanamayan dosya YAZILMAZ ve
kayda (manifest) nedeniyle geçer.  Hiçbir şey sentezlenmez.  Ağ: yalnız GET, anahtar yok, emir yok.

Yerel yerleşim URL ile aynıdır:  <dest>/data/futures/um/{monthly|daily}/<tür>/<SYM>/[<aralık>/]<dosya>.zip
yanında <dosya>.zip.CHECKSUM (Binance'in satırı) ve kayıt satırı <dest>/_manifest/bulk.jsonl.  Hedef PC'de <dest>
1,8 TB HDD'dir (MQTP_DONANIM.md); `archive.cache_dir` aynı klasörü gösterirse backtest / ısınma (archive.load_range)
önce buradaki doğrulanmış dosyaları okur, ağa yalnız eksikte gider.

Türler (USD-M futures; Binance Public Data):
  aralıklı : klines, markPriceKlines, indexPriceKlines, premiumIndexKlines   (aylık + günlük)
  aralıksız: aggTrades, trades, bookTicker                                   (aylık + günlük)
             fundingRate                                                     (yalnız aylık)
             metrics, bookDepth                                              (yalnız günlük)
Yayın: günlük dosya ertesi gün, aylık dosya sonraki ayın ilk pazartesisi (archive.plan ile aynı kural).

  python -m data_agent.bulk --dest E:\\memobot_arsiv --symbols BTCUSDT,ETHUSDT --types klines:1m,aggTrades \\
         --start 2024-01-01 --end 2026-12-01 [--workers 3] [--dry-run] [--verify-only]
"""
from __future__ import annotations

import argparse
import calendar
import hashlib
import json
import os
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone

from . import archive as A

INTERVAL_TYPES = ("klines", "markPriceKlines", "indexPriceKlines", "premiumIndexKlines")
PLAIN_TYPES = ("aggTrades", "trades", "bookTicker", "fundingRate", "metrics", "bookDepth")
MONTHLY_ONLY = {"fundingRate"}
DAILY_ONLY = {"metrics", "bookDepth"}
INTERVALS = ("1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "3d", "1w", "1mo")

OK, SKIPPED, MISSING = "OK", "ALREADY_VERIFIED", "NOT_PUBLISHED"     # durumlar (+ archive.* hata kodları)


def parse_type(spec: str) -> tuple[str, str | None]:
    """'klines:1m' -> ('klines', '1m');  'aggTrades' -> ('aggTrades', None).  Bilinmeyen tür / aralık: ValueError."""
    t, _, iv = spec.partition(":")
    if t in INTERVAL_TYPES:
        if iv not in INTERVALS:
            raise ValueError(f"{t} için aralık gerekli/geçersiz: {spec!r} (ör. {t}:1m)")
        return t, iv
    if t in PLAIN_TYPES:
        if iv:
            raise ValueError(f"{t} aralık almaz: {spec!r}")
        return t, None
    raise ValueError(f"bilinmeyen tür: {spec!r}")


def rel_path(kind: str, dtype: str, interval: str | None, symbol: str, period: str) -> str:
    if interval:
        return f"data/futures/um/{kind}/{dtype}/{symbol}/{interval}/{symbol}-{interval}-{period}.zip"
    return f"data/futures/um/{kind}/{dtype}/{symbol}/{symbol}-{dtype}-{period}.zip"


def _ms(d: date) -> int:
    return calendar.timegm(d.timetuple()) * 1000


def periods_for(dtype: str, start_ms: int, end_ms: int, now_ms: int) -> list[tuple[str, str]]:
    """[(kind, period)] for one data type.  Aylık + günlük türler archive.plan kuralını kullanır; yalnız-günlük türler
    biten her gün; yalnız-aylık türler yayımlanmış her ay (aralıkla kesişen)."""
    if dtype in DAILY_ONLY:
        today = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).date()
        d = datetime.fromtimestamp(start_ms / 1000, tz=timezone.utc).date()
        end = datetime.fromtimestamp((end_ms - 1) / 1000, tz=timezone.utc).date()
        out = []
        while d <= end and d < today:
            out.append(("daily", d.isoformat()))
            d += timedelta(days=1)
        return out
    if dtype in MONTHLY_ONLY:
        today = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).date()
        d = datetime.fromtimestamp(start_ms / 1000, tz=timezone.utc).date().replace(day=1)
        out = []
        while _ms(d) < end_ms:
            nm = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
            if today >= A._first_monday(nm.year, nm.month):
                out.append(("monthly", f"{d.year:04d}-{d.month:02d}"))
            d = nm
        return out
    periods, _rest = A.plan(start_ms, end_ms, now_ms)
    return [(k, p) for k, p, _lo, _hi in periods]


# ----------------------------------------------------------------------------------------------- local store
def local_paths(dest: str, rel: str) -> tuple[str, str]:
    p = os.path.join(dest, *rel.split("/"))
    return p, p + ".CHECKSUM"


def verify_local(dest: str, rel: str) -> tuple[bool, str | None]:
    """(doğrulandı mı, sha256).  Dosya + Binance CHECKSUM satırı yerelde ve özet tutuyorsa True."""
    z, c = local_paths(dest, rel)
    if not (os.path.isfile(z) and os.path.isfile(c)):
        return False, None
    try:
        want = A.parse_checksum(open(c, "rb").read(), rel.rsplit("/", 1)[1])
    except A.ArchiveError:
        return False, None
    h = hashlib.sha256()
    with open(z, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    got = h.hexdigest()
    return got == want, got


def _atomic_write(path: str, data: bytes) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.part{os.getpid()}.{threading.get_ident()}"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)                       # Windows'ta da atomik değiştirme


def download_one(base_url: str, dest: str, rel: str, fetch=A.http_fetch, retries: int = 1) -> dict:
    """Tek dosya: yerelde doğrulanmışsa atla; yoksa indir, .CHECKSUM ile doğrula, ancak o zaman yaz."""
    ok, sha = verify_local(dest, rel)
    if ok:
        return {"rel": rel, "status": SKIPPED, "sha256": sha}
    url = base_url.rstrip("/") + "/" + rel
    name = rel.rsplit("/", 1)[1]
    last = None
    for attempt in range(retries + 1):
        try:
            st, _h, body = fetch(url)
            if st == 404:
                return {"rel": rel, "status": MISSING, "detail": "HTTP 404 (yayımlanmamış: sembol o tarihte yok olabilir)"}
            if st != 200:
                raise A.ArchiveError(A.FETCH_FAILED, f"HTTP {st}", http_status=st, stage="source_http")
            if A.looks_like_html(body):
                raise A.ArchiveError(A.HTML_PAGE, "zip yerine HTML/XML sayfa döndü")
            cst, _h2, cbody = fetch(url + ".CHECKSUM")
            if cst != 200:
                raise A.ArchiveError(A.CHECKSUM_MISSING if cst == 404 else A.FETCH_FAILED, f"CHECKSUM HTTP {cst}",
                                     http_status=cst)
            want = A.parse_checksum(cbody, name)
            got = hashlib.sha256(body).hexdigest()
            if got != want:
                raise A.ArchiveError(A.CHECKSUM_MISMATCH, f"sha256 {got} != {want}")
            z, c = local_paths(dest, rel)
            _atomic_write(z, body)
            _atomic_write(c, cbody)
            return {"rel": rel, "status": OK, "sha256": got, "bytes": len(body)}
        except A.ArchiveError as e:
            last = {"rel": rel, "status": e.code, "detail": e.detail, "stage": e.info.get("stage")}
            if e.info.get("stage") in A.NETWORK_STAGES or e.code == A.CHECKSUM_FORMAT:
                break                           # ağ yok / biçim bozuk: tekrar denemek boşuna
    return last


def cached_fetch(dest: str, inner=A.http_fetch):
    """archive.load_file için: doğrulanmış yerel kopya varsa onu döndürür (ağ yok), yoksa ağa gider.  Yerel dosyalar
    yalnız download_one tarafından ve yalnız doğrulamadan sonra yazıldığı için burada yeniden yazma yok."""
    def fetch(url: str):
        i = url.find("/data/futures/")
        if i >= 0:
            rel = url[i + 1:]
            is_sum = rel.endswith(".CHECKSUM")
            z, c = local_paths(dest, rel[:-len(".CHECKSUM")] if is_sum else rel)
            if os.path.isfile(z) and os.path.isfile(c):          # ikisi birlikte = doğrulanıp yazılmış
                with open(c if is_sum else z, "rb") as f:
                    return 200, {"x-local": "1"}, f.read()
        return inner(url)
    return fetch


# ----------------------------------------------------------------------------------------------- run
def build_jobs(symbols, types, start_ms, end_ms, now_ms) -> list[str]:
    jobs = []
    for sym in symbols:
        for spec in types:
            t, iv = parse_type(spec)
            for kind, period in periods_for(t, start_ms, end_ms, now_ms):
                if kind == "monthly" and t in DAILY_ONLY or kind == "daily" and t in MONTHLY_ONLY:
                    continue
                jobs.append(rel_path(kind, t, iv, sym, period))
    return jobs


def run(dest: str, symbols, types, start_ms: int, end_ms: int, *, base_url="https://data.binance.vision",
        workers: int = 3, now_ms: int | None = None, fetch=A.http_fetch, min_free_gb: float = 20.0,
        dry_run=False, verify_only=False, log=print) -> dict:
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    jobs = build_jobs(symbols, types, start_ms, end_ms, now_ms)
    summary = {"dest": dest, "jobs": len(jobs), "counts": {}, "bytes": 0, "errors": [], "stopped": None}
    if dry_run:
        summary["plan"] = jobs[:50]
        return summary
    os.makedirs(os.path.join(dest, "_manifest"), exist_ok=True)
    man = open(os.path.join(dest, "_manifest", "bulk.jsonl"), "a", encoding="utf-8")
    lock = threading.Lock()
    stop = threading.Event()

    def one(rel):
        if stop.is_set():
            return None
        if verify_only:
            ok, sha = verify_local(dest, rel)
            return {"rel": rel, "status": "VERIFIED" if ok else ("LOCAL_MISSING" if sha is None else
                                                              A.CHECKSUM_MISMATCH), "sha256": sha}
        if shutil.disk_usage(dest).free < min_free_gb * 1024 ** 3:
            stop.set()
            summary["stopped"] = f"diskte {min_free_gb} GB'tan az boş yer: durduruldu"
            return None
        r = download_one(base_url, dest, rel, fetch)
        if r and r.get("stage") in A.NETWORK_STAGES:
            stop.set()                          # kaynak erişilemiyor: sunucuyu boşuna yorma (işçide, hemen)
            summary["stopped"] = f"kaynağa erişilemiyor ({r.get('stage')})"
        return r

    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as ex:
        futs = [ex.submit(one, rel) for rel in jobs]
        for i, f in enumerate(as_completed(futs), 1):
            r = f.result()
            if r is None:
                continue
            with lock:
                summary["counts"][r["status"]] = summary["counts"].get(r["status"], 0) + 1
                summary["bytes"] += r.get("bytes", 0)
                man.write(json.dumps({"at_ms": int(time.time() * 1000), **r}, ensure_ascii=False) + "\n")
                if r["status"] not in (OK, SKIPPED, MISSING, "VERIFIED"):
                    summary["errors"].append(r)
            if i % 200 == 0:
                log(f"{i}/{len(jobs)} {summary['counts']}")
    man.close()
    summary["errors"] = summary["errors"][:50]
    return summary


def _day_ms(s: str) -> int:
    return _ms(date.fromisoformat(s))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Binance Public Data toplu indirme (SHA-256 doğrulamalı)")
    ap.add_argument("--dest", required=True)
    ap.add_argument("--symbols", required=True, help="BTCUSDT,ETHUSDT")
    ap.add_argument("--types", required=True, help="klines:1m,aggTrades,metrics ...")
    ap.add_argument("--start", required=True, help="YYYY-MM-DD (dahil)")
    ap.add_argument("--end", required=True, help="YYYY-MM-DD (hariç)")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--min-free-gb", type=float, default=20.0)
    ap.add_argument("--base-url", default="https://data.binance.vision")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--verify-only", action="store_true", help="indirmeden yerel dosyaları yeniden doğrula")
    a = ap.parse_args(argv)
    try:
        for t in a.types.split(","):
            parse_type(t.strip())
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    s = run(a.dest, [x.strip().upper() for x in a.symbols.split(",") if x.strip()],
            [x.strip() for x in a.types.split(",") if x.strip()], _day_ms(a.start), _day_ms(a.end),
            base_url=a.base_url, workers=a.workers, min_free_gb=a.min_free_gb, dry_run=a.dry_run,
            verify_only=a.verify_only)
    print(json.dumps(s, ensure_ascii=False, indent=1))
    return 0 if not s["errors"] and not s["stopped"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
