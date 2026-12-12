"""MQTP DATA-004: toplu indirme yalnız doğrulanmış dosyayı yazar; yeniden çalıştırma atlar; bozuk/eksik açıkça
kayıtlı; archive.load_range yerel doğrulanmış arşivi önce okur."""
import hashlib
import io
import json
import os
import zipfile
from types import SimpleNamespace

import pytest

from data_agent import archive as A
from data_agent import bulk as B

NOW = 1_796_000_000_000            # 2026-11-30


def _zip(name, csv_text):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr(name[:-4] + ".csv", csv_text)
    return b.getvalue()


class Server:
    """Sahte data.binance.vision: url -> (status, body).  Kaç istek geldiğini sayar."""
    def __init__(self):
        self.files, self.calls = {}, []

    def add(self, rel, body, bad_sum=False, no_sum=False):
        name = rel.rsplit("/", 1)[1]
        h = hashlib.sha256(body).hexdigest() if not bad_sum else "0" * 64
        self.files["https://data.binance.vision/" + rel] = (200, body)
        if not no_sum:
            self.files["https://data.binance.vision/" + rel + ".CHECKSUM"] = (200, f"{h}  {name}\n".encode())

    def __call__(self, url):
        self.calls.append(url)
        st, body = self.files.get(url, (404, b"<Error>NoSuchKey</Error>"))
        return st, {}, body


def _kl_csv(day_ms, n=2):
    rows = [f"{day_ms + i * 900_000},100,101,99,100.5,10,{day_ms + (i + 1) * 900_000 - 1},1000,5,4,400,0"
            for i in range(n)]
    return "\n".join(rows)


def test_parse_type_and_paths():
    assert B.parse_type("klines:1m") == ("klines", "1m")
    assert B.parse_type("metrics") == ("metrics", None)
    for bad in ("klines", "klines:7m", "aggTrades:1m", "nope"):
        with pytest.raises(ValueError):
            B.parse_type(bad)
    assert B.rel_path("monthly", "klines", "1m", "BTCUSDT", "2025-01") == \
        "data/futures/um/monthly/klines/BTCUSDT/1m/BTCUSDT-1m-2025-01.zip"
    assert B.rel_path("monthly", "fundingRate", None, "BTCUSDT", "2025-01") == \
        "data/futures/um/monthly/fundingRate/BTCUSDT/BTCUSDT-fundingRate-2025-01.zip"


def test_daily_only_and_monthly_only_planning():
    s, e = B._day_ms("2026-10-01"), B._day_ms("2026-11-03")
    d = B.periods_for("metrics", s, e, NOW)
    assert d[0] == ("daily", "2026-10-01") and all(k == "daily" for k, _ in d) and len(d) == 33
    m = B.periods_for("fundingRate", s, e, NOW)
    assert m == [("monthly", "2026-10")]                  # 2026-11 not published before the first Monday of Dec
    jobs = B.build_jobs(["BTCUSDT"], ["klines:1m", "fundingRate", "bookDepth"], s, e, NOW)
    assert any("/monthly/klines/BTCUSDT/1m/BTCUSDT-1m-2026-10.zip" in j for j in jobs)
    assert not any("/daily/fundingRate/" in j or "/monthly/bookDepth/" in j for j in jobs)


def test_download_verifies_skips_and_reports(tmp_path):
    srv = Server()
    good = "data/futures/um/daily/klines/BTCUSDT/1m/BTCUSDT-1m-2026-11-01.zip"
    bad = "data/futures/um/daily/klines/BTCUSDT/1m/BTCUSDT-1m-2026-11-02.zip"
    nos = "data/futures/um/daily/klines/BTCUSDT/1m/BTCUSDT-1m-2026-11-03.zip"
    srv.add(good, _zip(good.rsplit("/", 1)[1], _kl_csv(B._day_ms("2026-11-01"))))
    srv.add(bad, _zip(bad.rsplit("/", 1)[1], "x"), bad_sum=True)
    srv.add(nos, _zip(nos.rsplit("/", 1)[1], "x"), no_sum=True)
    d = str(tmp_path)
    s = B.run(d, ["BTCUSDT"], ["klines:1m"], B._day_ms("2026-11-01"), B._day_ms("2026-11-05"), now_ms=NOW,
              fetch=srv, min_free_gb=0, workers=2)
    assert s["counts"] == {"OK": 1, A.CHECKSUM_MISMATCH: 1, A.CHECKSUM_MISSING: 1, "NOT_PUBLISHED": 1}
    assert os.path.isfile(os.path.join(d, *good.split("/")))
    assert not os.path.exists(os.path.join(d, *bad.split("/")))          # unverified -> never written
    assert not os.path.exists(os.path.join(d, *nos.split("/")))
    lines = open(os.path.join(d, "_manifest", "bulk.jsonl"), encoding="utf-8").read().splitlines()
    assert len(lines) == 4 and all("status" in json.loads(x) for x in lines)
    n = len(srv.calls)
    s2 = B.run(d, ["BTCUSDT"], ["klines:1m"], B._day_ms("2026-11-01"), B._day_ms("2026-11-02"), now_ms=NOW,
               fetch=srv, min_free_gb=0)
    assert s2["counts"] == {"ALREADY_VERIFIED": 1} and len(srv.calls) == n           # no network for it
    open(os.path.join(d, *good.split("/")), "ab").write(b"x")                         # local corruption
    v = B.run(d, ["BTCUSDT"], ["klines:1m"], B._day_ms("2026-11-01"), B._day_ms("2026-11-02"), now_ms=NOW,
              fetch=srv, min_free_gb=0, verify_only=True)
    assert v["counts"] == {A.CHECKSUM_MISMATCH: 1}


def test_network_failure_stops_run(tmp_path):
    def down(url):
        raise A.ArchiveError(A.FETCH_FAILED, "dns", stage="dns")
    s = B.run(str(tmp_path), ["BTCUSDT"], ["metrics"], B._day_ms("2026-11-01"), B._day_ms("2026-11-20"), now_ms=NOW,
              fetch=down, min_free_gb=0, workers=1)
    assert s["stopped"] and "dns" in s["stopped"] and sum(s["counts"].values()) == 1      # one worker: stops at once


def test_disk_space_guard(tmp_path):
    s = B.run(str(tmp_path), ["BTCUSDT"], ["metrics"], B._day_ms("2026-11-01"), B._day_ms("2026-11-03"), now_ms=NOW,
              fetch=Server(), min_free_gb=10 ** 9)
    assert "boş yer" in s["stopped"] and s["counts"] == {}


def test_load_range_reads_verified_local_archive_first(tmp_path):
    rel = "data/futures/um/daily/klines/BTCUSDT/15m/BTCUSDT-15m-2026-11-01.zip"
    srv = Server()
    srv.add(rel, _zip(rel.rsplit("/", 1)[1], _kl_csv(B._day_ms("2026-11-01"), 96)))
    d = str(tmp_path)
    assert B.download_one("https://data.binance.vision", d, rel, srv)["status"] == "OK"

    def offline(url):
        raise AssertionError(f"network used: {url}")
    cfg = SimpleNamespace(archive=SimpleNamespace(base_url="https://data.binance.vision", monthly_template=A.MONTHLY_TPL,
                                                  daily_template=A.DAILY_TPL, cache_dir=d))
    out = A.load_range(cfg, "BTCUSDT", B._day_ms("2026-11-01"), B._day_ms("2026-11-02"), now_ms=NOW, fetch=offline)
    assert len(out["candles"]) == 96 and out["rest_ranges"] == []
    assert out["manifest"][0]["ok"] is True
