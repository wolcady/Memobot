"""Binance Public Data archive loader (USD-M futures 15m klines).

Verified against the official README of github.com/binance/binance-public-data:
  * each .zip has a ``<zip>.CHECKSUM`` file in the same folder, verified with
    ``sha256sum -c`` (so the file is "<sha256-hex>  <file name>")
  * USD-M kline columns are the same as spot: open time, open, high, low, close, volume,
    close time, quote asset volume, number of trades, taker buy base, taker buy quote, ignore
  * new daily files appear "the next day", monthly files "at the first monday of the month"
  * archived files "may be updated at a later date"
  * SPOT timestamps from 2025-01-01 are in microseconds (nothing stated for futures, so the
    unit is detected per file and recorded instead of assumed)
NOT verified from an official page reachable during development (used as configured
templates, see README): the ``data/futures/um/{monthly,daily}/klines/...`` path layout.

The loader never invents candles: a period it cannot load is returned as a gap for the
REST client; whatever REST cannot fill stays missing.
"""
from __future__ import annotations

import calendar
import csv
import hashlib
import io
import re
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from . import common as C
from .features import Candle, validate_candle
from .netdiag import classify_exception

MONTHLY_TPL = "data/futures/um/monthly/klines/{symbol}/15m/{symbol}-15m-{period}.zip"
DAILY_TPL = "data/futures/um/daily/klines/{symbol}/15m/{symbol}-15m-{period}.zip"
HEADER = ["open_time", "open", "high", "low", "close", "volume", "close_time", "quote_volume",
          "count", "taker_buy_volume", "taker_buy_quote_volume", "ignore"]
DAY_MS = 86_400_000

# issue codes (recorded in the manifest, never silently dropped)
MISSING = "ARCHIVE_MISSING"                 # 404 / file not published
CHECKSUM_MISSING = "ARCHIVE_CHECKSUM_MISSING"
CHECKSUM_MISMATCH = "ARCHIVE_CHECKSUM_MISMATCH"
CHECKSUM_FORMAT = "ARCHIVE_CHECKSUM_FORMAT"
HTML_PAGE = "ARCHIVE_HTML_ERROR_PAGE"
BAD_ZIP = "ARCHIVE_CORRUPT_ZIP"
BAD_CSV = "ARCHIVE_CSV_INVALID"
FETCH_FAILED = "ARCHIVE_FETCH_FAILED"
NETWORK_STAGES = {"proxy_connect", "dns", "tcp_connect", "tls", "timeout"}


class ArchiveError(Exception):
    def __init__(self, code: str, detail: str, **info):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail, self.info = code, detail, info


@dataclass
class FileResult:
    url: str
    period: str
    kind: str                                  # monthly | daily
    ok: bool
    candles: list = field(default_factory=list)
    issue: str | None = None
    detail: str | None = None
    sha256: str | None = None
    checksum_line: str | None = None
    size: int | None = None
    version: dict = field(default_factory=dict)   # Last-Modified / ETag of the zip
    ts_unit: str | None = None
    duplicates: int = 0
    stage: str | None = None

    def manifest(self) -> dict:
        return {"url": self.url, "period": self.period, "kind": self.kind, "ok": self.ok,
                "issue": self.issue, "detail": self.detail, "sha256": self.sha256,
                "checksum_line": self.checksum_line, "size_bytes": self.size, "version": self.version,
                "timestamp_unit": self.ts_unit, "rows": len(self.candles), "duplicates": self.duplicates,
                "stage": self.stage}


# ----------------------------------------------------------------- transport
def http_fetch(url: str, timeout: float = 30.0):
    """(status, headers, body bytes).  Network failures raise ArchiveError with a stage."""
    req = urllib.request.Request(url, headers={"User-Agent": "data-agent/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        body = e.read() if hasattr(e, "read") else b""
        return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, body
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        f = classify_exception(e)
        raise ArchiveError(FETCH_FAILED, f["detail"], stage=f["stage"], proxy_status=f["proxy_status"]) from e


# ---------------------------------------------------------------- planning
def _first_monday(y: int, m: int) -> date:
    d = date(y, m, 1)
    return d + timedelta(days=(7 - d.weekday()) % 7)


def plan(start_ms: int, end_ms: int, now_ms: int):
    """Split [start_ms, end_ms) into archive periods.

    Returns (periods, rest_ranges): periods = [(kind, 'YYYY-MM' | 'YYYY-MM-DD', lo_ms, hi_ms)];
    rest_ranges = [(lo_ms, hi_ms)] not expected in the archive yet (REST fills them).
    A month is requested monthly only when the whole month lies inside the range and its
    file is expected (the first Monday of the following month has passed); otherwise days.
    A day is requested only if it has fully ended and the next UTC day has begun.
    """
    today = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).date()
    periods, rest = [], []
    d = datetime.fromtimestamp(start_ms / 1000, tz=timezone.utc).date()
    end_day = datetime.fromtimestamp((end_ms - 1) / 1000, tz=timezone.utc).date()

    def ms(day: date) -> int:
        return calendar.timegm(day.timetuple()) * 1000

    while d <= end_day:
        last_of_month = date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])
        nm = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
        whole = d.day == 1 and ms(d) >= start_ms and ms(last_of_month) + DAY_MS <= end_ms
        if whole and today >= _first_monday(nm.year, nm.month):
            periods.append(("monthly", f"{d.year:04d}-{d.month:02d}", ms(d), ms(nm)))
            d = nm
            continue
        if d < today:                                  # finished day, next day has begun
            periods.append(("daily", d.isoformat(), max(ms(d), start_ms), min(ms(d) + DAY_MS, end_ms)))
        else:
            rest.append((max(ms(d), start_ms), min(ms(d) + DAY_MS, end_ms)))
        d += timedelta(days=1)
    return periods, _merge(rest)


def _merge(ranges):
    out = []
    for lo, hi in sorted(ranges):
        if out and lo <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], hi))
        else:
            out.append((lo, hi))
    return out


# ---------------------------------------------------------------- parsing
_SHA_LINE = re.compile(r"^([0-9a-fA-F]{64})\s+\*?(\S+)\s*$")


def looks_like_html(b: bytes) -> bool:
    head = b[:512].lstrip().lower()
    return head.startswith(b"<!doctype html") or head.startswith(b"<html") or b"<html" in head or \
        head.startswith(b"<?xml") and b"<error>" in b[:2048].lower()


def parse_checksum(text: bytes, expected_name: str) -> str:
    if looks_like_html(text):
        raise ArchiveError(HTML_PAGE, "checksum URL returned an HTML/XML page")
    try:
        line = text.decode("ascii").strip().splitlines()[0]
    except (UnicodeDecodeError, IndexError) as e:
        raise ArchiveError(CHECKSUM_FORMAT, "unreadable checksum file") from e
    m = _SHA_LINE.match(line)
    if not m:
        raise ArchiveError(CHECKSUM_FORMAT, f"unexpected checksum line: {line[:120]!r}")
    if m.group(2) != expected_name:
        raise ArchiveError(CHECKSUM_FORMAT, f"checksum is for {m.group(2)}, expected {expected_name}")
    return m.group(1).lower()


def _ts_unit(v: int) -> tuple[str, int]:
    """Detect ms vs µs by magnitude (ms ~ 1e12, µs ~ 1e15 for 2001..2286)."""
    if 10 ** 11 <= v < 10 ** 13:
        return "ms", 1
    if 10 ** 14 <= v < 10 ** 16:
        return "us", 1000
    raise ArchiveError(BAD_CSV, f"timestamp {v} is neither milliseconds nor microseconds")


def parse_csv(raw: bytes, lo_ms: int, hi_ms: int, interval_ms: int = C.INTERVAL_MS, positive_prices: bool = True):
    """Validate and parse a kline CSV (any interval; default 15m).  Returns (candles, ts_unit, duplicates)."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise ArchiveError(BAD_CSV, "not UTF-8 text") from e
    rows = [r for r in csv.reader(io.StringIO(text)) if r]
    if not rows:
        raise ArchiveError(BAD_CSV, "empty CSV")
    if not rows[0][0].strip().lstrip("-").isdigit():             # header row present
        hdr = [h.strip().lower() for h in rows[0]]
        if hdr != HEADER:
            raise ArchiveError(BAD_CSV, f"unexpected header {hdr}")
        rows = rows[1:]
    out: dict[int, Candle] = {}
    unit = div = None
    dups = 0
    prev = None
    for i, r in enumerate(rows):
        if len(r) != 12:
            raise ArchiveError(BAD_CSV, f"row {i}: {len(r)} columns, expected 12")
        try:
            ot, ct = int(r[0]), int(r[6])
            u, d = _ts_unit(ot)
            if unit is None:
                unit, div = u, d
            elif u != unit:
                raise ArchiveError(BAD_CSV, f"row {i}: mixed timestamp units")
            ot, ct = ot // div, ct // div
            c = Candle(ot, ct, C.D(r[1]), C.D(r[2]), C.D(r[3]), C.D(r[4]), C.D(r[5]), C.D(r[7]),
                       int(r[8]), C.D(r[9]), C.D(r[10]), closed=True, source="archive")
        except ArchiveError:
            raise
        except (ValueError, TypeError) as e:
            raise ArchiveError(BAD_CSV, f"row {i}: {e}") from e
        if None in (c.o, c.h, c.l, c.c, c.v_base, c.v_quote, c.taker_buy_base, c.taker_buy_quote):
            raise ArchiveError(BAD_CSV, f"row {i}: non-numeric value")
        if ot % interval_ms or ct != ot + interval_ms - 1:
            raise ArchiveError(BAD_CSV, f"row {i}: open/close time not a UTC {interval_ms // 60000}m bar ({ot}, {ct})")
        if not lo_ms <= ot < hi_ms:
            raise ArchiveError(BAD_CSV, f"row {i}: bar {C.iso(ot)} outside the file period")
        if prev is not None and ot < prev:
            raise ArchiveError(BAD_CSV, f"row {i}: rows not in ascending time order")
        prev = ot
        if positive_prices:
            bad = validate_candle(c, interval_ms)
        else:                                       # premiumIndexKlines: değerler negatif olabilir (prim)
            bad = [] if (c.l <= min(c.o, c.c) <= max(c.o, c.c) <= c.h) else [C.OHLC_INVALID]
        if bad:
            raise ArchiveError(BAD_CSV, f"row {i}: {bad}")
        if ot in out:
            if out[ot].key() != c.key():
                raise ArchiveError(BAD_CSV, f"row {i}: two different rows for bar {C.iso(ot)}")
            dups += 1
            continue
        out[ot] = c
    return [out[k] for k in sorted(out)], unit, dups


def load_file(base_url: str, tpl: str, kind: str, symbol: str, period: str, lo: int, hi: int,
              fetch=http_fetch) -> FileResult:
    rel = tpl.format(symbol=symbol, period=period)
    url = base_url.rstrip("/") + "/" + rel
    name = rel.rsplit("/", 1)[1]
    res = FileResult(url, period, kind, False)
    try:
        st, hdr, body = fetch(url)
        if st == 404:
            raise ArchiveError(MISSING, "HTTP 404 (file not published)", http_status=404)
        if st != 200:
            raise ArchiveError(FETCH_FAILED, f"HTTP {st} from archive host", http_status=st,
                               stage="source_http")
        if looks_like_html(body):
            raise ArchiveError(HTML_PAGE, "zip URL returned an HTML/XML page")
        res.size = len(body)
        res.version = {k: hdr.get(k) for k in ("last-modified", "etag") if hdr.get(k)}
        cst, _, cbody = fetch(url + ".CHECKSUM")
        if cst == 404:
            raise ArchiveError(CHECKSUM_MISSING, "no .CHECKSUM file", http_status=404)
        if cst != 200:
            raise ArchiveError(FETCH_FAILED, f"HTTP {cst} for .CHECKSUM", http_status=cst, stage="source_http")
        want = parse_checksum(cbody, name)
        res.checksum_line = cbody.decode("ascii", "replace").strip()
        got = hashlib.sha256(body).hexdigest()
        res.sha256 = got
        if got != want:
            raise ArchiveError(CHECKSUM_MISMATCH, f"sha256 {got} != {want}")
        try:
            zf = zipfile.ZipFile(io.BytesIO(body))
            names = [n for n in zf.namelist() if not n.endswith("/")]
            if names != [name[:-4] + ".csv"]:
                raise ArchiveError(BAD_ZIP, f"unexpected members {names}")
            raw = zf.read(names[0])
        except zipfile.BadZipFile as e:
            raise ArchiveError(BAD_ZIP, str(e)) from e
        res.candles, res.ts_unit, res.duplicates = parse_csv(raw, lo, hi)
        res.ok = True
    except ArchiveError as e:
        res.issue, res.detail = e.code, e.detail + (f" {e.info}" if e.info else "")
        res.stage = e.info.get("stage")
    return res


def load_range(cfg, symbol: str, start_ms: int, end_ms: int, now_ms: int | None = None, fetch=http_fetch):
    """Load closed candles for [start_ms, end_ms) from the archive.

    Returns {"candles": [...], "manifest": [...], "rest_ranges": [(lo, hi)], "fetched_at_ms": ...}.
    rest_ranges covers both not-yet-archived periods and periods whose files failed; the
    caller fills them from REST klines.  Nothing is synthesised.
    """
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    a = cfg.archive
    base = a.base_url
    cache = getattr(a, "cache_dir", None)
    if cache:                                       # DATA-004: önce toplu indirilmiş, doğrulanmış yerel arşiv
        from .bulk import cached_fetch
        fetch = cached_fetch(cache, fetch)
    mt, dt = getattr(a, "monthly_template", MONTHLY_TPL), getattr(a, "daily_template", DAILY_TPL)
    periods, rest = plan(start_ms, end_ms, now_ms)
    candles, manifest = {}, []
    unreachable = None
    for kind, period, lo, hi in periods:
        if unreachable:                              # host not reachable: do not hammer it
            rest.append((lo, hi))
            continue
        res = load_file(base, mt if kind == "monthly" else dt, kind, symbol, period, lo, hi, fetch)
        manifest.append(res.manifest())
        if res.stage in NETWORK_STAGES:
            unreachable = res.manifest()
            rest.append((lo, hi))
            continue
        if res.ok:
            for c in res.candles:
                candles.setdefault(c.open_time_ms, c)
            continue
        if kind == "monthly":                       # fall back to daily files of that month
            d = datetime.fromtimestamp(lo / 1000, tz=timezone.utc).date()
            while calendar.timegm(d.timetuple()) * 1000 < hi:
                dlo = calendar.timegm(d.timetuple()) * 1000
                r2 = load_file(base, dt, "daily", symbol, d.isoformat(), dlo, dlo + DAY_MS, fetch)
                manifest.append(r2.manifest())
                if r2.ok:
                    for c in r2.candles:
                        candles.setdefault(c.open_time_ms, c)
                else:
                    rest.append((dlo, dlo + DAY_MS))
                d += timedelta(days=1)
        else:
            rest.append((lo, hi))
    # bars inside successfully loaded files that are absent are also left for REST
    return {"candles": [candles[k] for k in sorted(candles)], "manifest": manifest,
            "rest_ranges": _merge(rest), "fetched_at_ms": now_ms, "unreachable": unreachable}


def candle_row(c: Candle) -> list:
    """Same row layout as /fapi/v1/klines (ms timestamps) for the raw record."""
    return [c.open_time_ms, format(c.o, "f"), format(c.h, "f"), format(c.l, "f"), format(c.c, "f"),
            format(c.v_base, "f"), c.close_time_ms, format(c.v_quote, "f"), c.trades,
            format(c.taker_buy_base, "f"), format(c.taker_buy_quote, "f"), "0"]
