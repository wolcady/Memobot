"""Archive loader with local ZIP fixtures (no network).  Real downloads are not tested here."""
import calendar
import hashlib
import io
import math
import zipfile
from datetime import date

from data_agent import archive as A
from data_agent import common as C
from data_agent.archive import candle_row, load_file, load_range, parse_csv, plan
from data_agent.engine import Engine
from data_agent.pipeline import Pipeline

from .helpers import Feed, cfg

IV = C.INTERVAL_MS
SYM = "BTCUSDT"
BASE = "https://data.binance.vision"


def ms(d: date) -> int:
    return calendar.timegm(d.timetuple()) * 1000


def rows_for(lo, hi, unit="ms", g=0.0002, header=False, mutate=None):
    out = []
    if header:
        out.append(",".join(A.HEADER))
    t0 = ms(date(2026, 1, 1))
    for bo in range(lo, hi, IV):
        i = (bo - t0) // IV
        c = 40000 * math.exp(g * i)
        o = 40000 * math.exp(g * (i - 1))
        f = 1000 if unit == "us" else 1
        r = [bo * f, f"{o:.4f}", f"{max(o, c):.4f}", f"{min(o, c):.4f}", f"{c:.4f}", "10", (bo + IV - 1) * f,
             "400000", "50", "5", "200000", "0"]
        if mutate:
            r = mutate(bo, r)
        out.append(",".join(str(x) for x in r))
    return ("\n".join(out) + "\n").encode()


def zip_bytes(name, csv_bytes):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(name, csv_bytes)
    return b.getvalue()


class Server:
    """url -> (status, headers, body); unknown url -> 404."""

    def __init__(self):
        self.files = {}
        self.calls = []

    def add(self, kind, period, csv_bytes, checksum=None, zip_override=None, checksum_status=200):
        tpl = A.MONTHLY_TPL if kind == "monthly" else A.DAILY_TPL
        rel = tpl.format(symbol=SYM, period=period)
        name = rel.rsplit("/", 1)[1]
        z = zip_override if zip_override is not None else zip_bytes(name[:-4] + ".csv", csv_bytes)
        self.files[BASE + "/" + rel] = (200, {"last-modified": "Mon, 02 Feb 2026 00:00:00 GMT"}, z)
        cs = checksum if checksum is not None else f"{hashlib.sha256(z).hexdigest()}  {name}\n".encode()
        if checksum_status == 200:
            self.files[BASE + "/" + rel + ".CHECKSUM"] = (200, {}, cs)
        return BASE + "/" + rel

    def __call__(self, url):
        self.calls.append(url)
        return self.files.get(url, (404, {}, b"<?xml version='1.0'?><Error><Code>NoSuchKey</Code></Error>"))


def day(d):
    return ms(d), ms(d) + 86_400_000


def test_valid_monthly_file_with_checksum_and_version_recorded():
    lo, hi = ms(date(2026, 1, 1)), ms(date(2026, 2, 1))
    s = Server()
    s.add("monthly", "2026-01", rows_for(lo, hi))
    r = load_file(BASE, A.MONTHLY_TPL, "monthly", SYM, "2026-01", lo, hi, s)
    assert r.ok and len(r.candles) == 31 * 96 and r.ts_unit == "ms"
    m = r.manifest()
    assert len(m["sha256"]) == 64 and m["version"]["last-modified"].startswith("Mon")
    assert m["checksum_line"].endswith("BTCUSDT-15m-2026-01.zip")


def test_bad_checksum_is_rejected():
    lo, hi = day(date(2026, 3, 2))
    s = Server()
    s.add("daily", "2026-03-02", rows_for(lo, hi), checksum=b"0" * 64 + b"  BTCUSDT-15m-2026-03-02.zip\n")
    r = load_file(BASE, A.DAILY_TPL, "daily", SYM, "2026-03-02", lo, hi, s)
    assert not r.ok and r.issue == A.CHECKSUM_MISMATCH and r.candles == []


def test_corrupt_zip_with_matching_checksum_is_rejected():
    lo, hi = day(date(2026, 3, 2))
    s = Server()
    s.add("daily", "2026-03-02", b"", zip_override=b"PK\x03\x04 definitely not a zip")
    r = load_file(BASE, A.DAILY_TPL, "daily", SYM, "2026-03-02", lo, hi, s)
    assert not r.ok and r.issue == A.BAD_ZIP


def test_html_error_page_is_detected():
    lo, hi = day(date(2026, 3, 2))
    s = Server()
    url = s.add("daily", "2026-03-02", rows_for(lo, hi))
    s.files[url] = (200, {}, b"<!DOCTYPE html><html><body>Access denied</body></html>")
    r = load_file(BASE, A.DAILY_TPL, "daily", SYM, "2026-03-02", lo, hi, s)
    assert not r.ok and r.issue == A.HTML_PAGE


def test_missing_file_and_missing_checksum():
    lo, hi = day(date(2026, 3, 2))
    s = Server()
    r = load_file(BASE, A.DAILY_TPL, "daily", SYM, "2026-03-02", lo, hi, s)
    assert not r.ok and r.issue == A.MISSING
    s.add("daily", "2026-03-02", rows_for(lo, hi), checksum_status=404)
    r = load_file(BASE, A.DAILY_TPL, "daily", SYM, "2026-03-02", lo, hi, s)
    assert not r.ok and r.issue == A.CHECKSUM_MISSING


def test_csv_validation_header_units_order_and_integrity():
    lo, hi = day(date(2026, 3, 2))
    cs, unit, d = parse_csv(rows_for(lo, hi, header=True), lo, hi)
    assert len(cs) == 96 and unit == "ms"
    cs_us, unit_us, _ = parse_csv(rows_for(lo, hi, unit="us"), lo, hi)       # microseconds detected
    assert unit_us == "us" and [c.key() for c in cs_us] == [c.key() for c in cs]
    import pytest
    bad_hdr = b"time,o,h,l,c\n" + rows_for(lo, hi)
    with pytest.raises(A.ArchiveError) as e:
        parse_csv(bad_hdr, lo, hi)
    assert e.value.code == A.BAD_CSV
    rev = b"\n".join(reversed(rows_for(lo, hi).strip().split(b"\n")))
    with pytest.raises(A.ArchiveError, match="ascending"):
        parse_csv(rev, lo, hi)
    misaligned = rows_for(lo, hi, mutate=lambda bo, r: [r[0] + 60000] + r[1:6] + [r[6] + 60000] + r[7:])
    with pytest.raises(A.ArchiveError, match="UTC 15m"):
        parse_csv(misaligned, lo, hi)
    high_low = rows_for(lo, hi, mutate=lambda bo, r: r[:2] + ["1"] + r[3:])     # high below open
    with pytest.raises(A.ArchiveError):
        parse_csv(high_low, lo, hi)
    with pytest.raises(A.ArchiveError, match="outside"):
        parse_csv(rows_for(lo, hi + IV), lo, hi)
    dup = rows_for(lo, hi) + rows_for(lo, lo + IV)                               # identical duplicate
    cs2, _, ndup = parse_csv(b"\n".join(sorted(dup.strip().split(b"\n"), key=lambda x: int(x.split(b",")[0]))), lo, hi)
    assert len(cs2) == 96 and ndup == 1


def test_plan_monthly_for_complete_months_daily_for_rest_and_rest_api_for_today():
    now = ms(date(2026, 3, 10)) + 5 * 3600_000                  # 2026-03-10 05:00 UTC (Tuesday)
    start, end = ms(date(2026, 1, 15)), C.align_bar_open(now)
    periods, rest = plan(start, end, now)
    kinds = [(k, p) for k, p, _, _ in periods]
    assert ("monthly", "2026-02") in kinds                       # Feb whole + first Monday of March passed
    assert ("daily", "2026-01-15") in kinds and ("daily", "2026-01-31") in kinds
    assert ("monthly", "2026-01") not in kinds                    # partial month -> days
    assert ("daily", "2026-03-09") in kinds and ("daily", "2026-03-10") not in kinds
    assert rest == [(ms(date(2026, 3, 10)), end)]                # today only from REST
    now2 = ms(date(2026, 3, 1)) + 3600_000                        # Sunday 1 March: Feb file not yet expected
    periods2, _ = plan(ms(date(2026, 2, 1)), ms(date(2026, 3, 1)), now2)
    assert all(k == "daily" for k, *_ in periods2) and len(periods2) == 28


def test_load_range_falls_back_month_to_days_then_rest_and_never_fills_gaps():
    now = ms(date(2026, 3, 10)) + 5 * 3600_000
    start, end = ms(date(2026, 2, 1)), ms(date(2026, 3, 4))
    s = Server()
    # monthly Feb broken (bad checksum) -> daily files; one daily file missing -> REST range
    s.add("monthly", "2026-02", rows_for(start, ms(date(2026, 3, 1))), checksum=b"f" * 64 + b"  BTCUSDT-15m-2026-02.zip\n")
    for dd in range(1, 29):
        if dd == 14:
            continue
        lo, hi = day(date(2026, 2, dd))
        s.add("daily", f"2026-02-{dd:02d}", rows_for(lo, hi))
    for dd in (1, 2, 3):
        lo, hi = day(date(2026, 3, dd))
        s.add("daily", f"2026-03-{dd:02d}", rows_for(lo, hi))
    res = load_range(cfg(), SYM, start, end, now, s)
    issues = [m["issue"] for m in res["manifest"] if not m["ok"]]
    assert A.CHECKSUM_MISMATCH in issues and A.MISSING in issues
    assert res["rest_ranges"] == [day(date(2026, 2, 14))]
    opens = {c.open_time_ms for c in res["candles"]}
    assert len(opens) == (28 - 1 + 3) * 96
    assert not any(day(date(2026, 2, 14))[0] <= o < day(date(2026, 2, 14))[1] for o in opens)   # no synthetic fill


def test_archive_and_rest_same_bar_idempotent_and_mismatch_recorded():
    c = cfg(symbols=[SYM])
    eng = Engine(c, "LIVE")
    pipe = Pipeline(c, eng)
    f = Feed()
    lo, hi = day(date(2026, 3, 2))
    cs, _, _ = parse_csv(rows_for(lo, hi), lo, hi)
    rows = [candle_row(x) for x in cs]
    t = hi + 60_000
    out = pipe.handle(f.rec("archive.klines", rows, t, symbol=SYM))
    n_bf = sum(1 for p in out if p["event_type"] == "historical_backfill")
    assert n_bf == 96
    again = pipe.handle(f.rec("rest.klines", rows, t + 1, symbol=SYM))               # identical from REST
    assert again == [] and eng.syms[SYM].cross_source_confirmed == 96
    changed = list(rows[10])
    changed[4] = str(float(changed[4]) + 1.0)                                       # different close
    changed[2] = str(max(float(changed[2]), float(changed[4])))
    out = pipe.handle(f.rec("rest.klines", [changed], t + 2, symbol=SYM))
    inc = [p for p in out if p["event_type"] == "source_inconsistency"]
    assert len(inc) == 1 and inc[0]["kept_source"] == "archive" and inc[0]["rejected_source"] == "rest"
    assert C.SOURCE_MISMATCH in inc[0]["quality"]["reason_codes"]
    assert str(eng.syms[SYM].candles[cs[10].open_time_ms].c) == rows[10][4]           # not overwritten
    assert eng.syms[SYM].source_conflicts == 1


def test_unreachable_archive_host_stops_early_and_hands_everything_to_rest():
    now = ms(date(2026, 3, 10)) + 5 * 3600_000
    start, end = ms(date(2026, 1, 1)), ms(date(2026, 3, 9))
    calls = []

    def blocked(url):
        calls.append(url)
        raise A.ArchiveError(A.FETCH_FAILED, "Tunnel connection failed: 403", stage="proxy_connect",
                             proxy_status=403)
    res = load_range(cfg(), SYM, start, end, now, blocked)
    assert len(calls) == 1                                   # no hammering of a blocked host
    assert res["unreachable"]["stage"] == "proxy_connect" and res["candles"] == []
    assert res["rest_ranges"] == [(start, end)]              # whole range goes to REST, nothing invented
