"""MQTP DATA-006: katmanlar (sıcak -> soğuk, yedek, tek kopya kalmaz), REPLAY iki kökü okur, Parquet göl + sınırlı
DuckDB."""
import gzip
import hashlib
import os
import sqlite3
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from data_agent import tiering as T

NOW = datetime(2026, 12, 13, 12, tzinfo=timezone.utc)


def _raw(root, day, name, body=b"x"):
    d = os.path.join(root, day)
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, name)
    with gzip.open(p, "wb") as f:
        f.write(body)
    return p


def test_move_cold_keeps_recent_and_verifies(tmp_path):
    hot, cold = str(tmp_path / "hot"), str(tmp_path / "cold")
    old = _raw(hot, "20261101", "s-0001.jsonl.gz", b"old")
    new = _raw(hot, "20261212", "s-0001.jsonl.gz", b"new")
    r = T.move_cold(hot, cold, 14, NOW)
    assert r["moved_files"] == 1 and r["days"] == ["20261101"] and not os.path.exists(old)
    assert os.path.isfile(os.path.join(cold, "20261101", "s-0001.jsonl.gz")) and os.path.exists(new)
    assert T.raw_files(hot, cold) == [os.path.join(cold, "20261101", "s-0001.jsonl.gz"), new]


def test_hot_days_minimum_two(tmp_path):
    hot, cold = str(tmp_path / "hot"), str(tmp_path / "cold")
    y = _raw(hot, "20261212", "a.jsonl.gz")
    assert T.move_cold(hot, cold, 0, NOW)["moved_files"] == 0 and os.path.exists(y)    # yesterday never moved


def test_no_single_copy_on_old_disk_without_backup(tmp_path):
    hot, cold, bak = str(tmp_path / "hot"), str(tmp_path / "cold"), str(tmp_path / "bak")
    p = _raw(hot, "20261101", "a.jsonl.gz")
    r = T.move_cold(hot, cold, 14, NOW, backup=bak)
    assert r["held_no_backup"] == 1 and os.path.exists(p)
    _raw(hot, "20261213", "z.jsonl.gz")                   # newest day (still writing): not backed up
    b = T.backup_raw(hot, bak)
    assert b["copied"] == 1 and not os.path.exists(os.path.join(bak, "raw", "20261213"))
    assert T.backup_raw(hot, bak)["copied"] == 0          # incremental
    r = T.move_cold(hot, cold, 14, NOW, backup=bak)
    assert r["moved_files"] == 1 and not os.path.exists(p)


def test_copy_verification_failure_keeps_source(tmp_path, monkeypatch):
    hot, cold = str(tmp_path / "hot"), str(tmp_path / "cold")
    p = _raw(hot, "20261101", "a.jsonl.gz")
    real = T.sha256_file
    calls = []

    def flaky(path):
        calls.append(path)
        return real(path) if not path.endswith(".part") else "0" * 64
    monkeypatch.setattr(T, "sha256_file", flaky)
    r = T.move_cold(hot, cold, 14, NOW)
    assert r["moved_files"] == 0 and r["errors"] and os.path.exists(p)
    assert not os.listdir(os.path.join(cold, "20261101"))


def test_backup_databases_consistent_snapshot_and_prune(tmp_path):
    data, bak = str(tmp_path / "data"), str(tmp_path / "bak")
    os.makedirs(data)
    con = sqlite3.connect(os.path.join(data, "agent.db"))
    con.execute("CREATE TABLE t(x)")
    con.executemany("INSERT INTO t VALUES(?)", [(i,) for i in range(100)])
    con.commit()
    r = T.backup_databases(data, bak, "20261213")
    con.close()
    assert r["dbs"] == ["agent.db"] and not r["errors"]
    c2 = sqlite3.connect(os.path.join(bak, "db", "20261213", "agent.db"))
    assert c2.execute("SELECT count(*) FROM t").fetchone()[0] == 100
    c2.close()
    for s in ("20261201", "20261202"):
        os.makedirs(os.path.join(bak, "db", s))
    assert T.prune_db_backups(bak, 2) == ["20261201"]


def test_run_once_skips_missing_usb(tmp_path):
    data = str(tmp_path / "data")
    _raw(os.path.join(data, "raw"), "20261101", "a.jsonl.gz")
    bad = str(tmp_path / "nofile")
    open(bad, "w").write("x")                              # a FILE where the folder should be -> not writable
    cfg = SimpleNamespace(storage=SimpleNamespace(dir=data, raw_cold_dir=str(tmp_path / "cold"),
                                                  backup_dir=os.path.join(bad, "sub"), raw_hot_days=14))
    rep = T.run_once(cfg, NOW)
    assert "skipped" in rep["backup"] and rep["cold"]["moved_files"] == 0 and rep["cold"]["held_no_backup"] == 1


# ------------------------------------------------------------------ lake
def test_lake_build_incremental_and_bounded_duckdb(tmp_path):
    pytest.importorskip("duckdb")
    pytest.importorskip("pyarrow")
    from data_agent import bulk as B
    from data_agent import lake as L
    from .test_mqtp_data005 import _zip_csv, minutes, T0, _put
    arch, lake = str(tmp_path / "arch"), str(tmp_path / "lake")
    ms = minutes(1440)
    _put(arch, B.rel_path("daily", "klines", "1m", "BTCUSDT", "2026-11-01"), _zip_csv("BTCUSDT-1m-2026-11-01.zip", ms))
    now = T0 + 3 * 86_400_000
    r = L.build_klines(arch, lake, "BTCUSDT", "1m", T0, T0 + 2 * 86_400_000, now)
    assert r["written"] == 1 and r["rows"] == 1440 and r["not_in_archive"] == 1
    assert L.build_klines(arch, lake, "BTCUSDT", "1m", T0, T0 + 86_400_000, now)["skipped_same_source"] == 1
    con = L.connect(lake, memory_limit_gb=1, threads=2)
    s = L.settings(con)
    assert s["threads"] == 2 and s["memory_limit"] in ("1.0 GiB", "1024.0 MiB")
    rows = L.klines(con, lake, "BTCUSDT", "1m", T0 + 60_000, T0 + 61 * 60_000)
    assert len(rows) == 60 and rows[0][0] == T0 + 60_000 and rows[0][5] == float(ms[1].c)
    assert L.klines(con, lake, "ETHUSDT", "1m", T0, T0 + 1) == []
