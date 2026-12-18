"""MQTP RES-002: girdi / çıktı / parametre / sürüm kayıtları (statlib/runlog.py, registry.code_hash, sürüm defteri)."""
import importlib.util
import json
import os

import numpy as np
import pytest

from statlib import registry as R
from statlib import runlog as RL
from statlib.engine import StatEngine
from tools import model_versions as MV

T0 = 1_766_102_400_000                                     # 2025-12-19 00:00 UTC (sabit saat)


def _on(e, **rl):
    code, out = e.apply({"confirm": True, "global_enabled": True, "models": {"SM13": {"enabled": True}},
                         "run_log": {"enabled": True, **rl}})
    assert code == 200, out


# ------------------------------------------------------------------ sürüm defteri
def test_ledger_matches_code():
    """CI kapısı: her modelin (sürüm, kod izi) çifti defterde; kod değiştiyse sürüm de değişmiş olmalı."""
    errors, missing = MV.check(MV.load())
    assert errors == [] and missing == [], (errors, missing)


def test_code_change_without_version_bump_is_caught(monkeypatch):
    monkeypatch.setattr(R, "_CODE_HASH", {})
    monkeypatch.setitem(R.BY_ID["SM13"], "fn", lambda x, **k: {"status": "OK"})
    errors, _ = MV.check(MV.load())
    assert len(errors) == 1 and errors[0].startswith("SM13 1.0.0: kod değişti")
    monkeypatch.setitem(R.BY_ID["SM13"], "version", "1.0.1")        # sürüm yükseltilince: hata değil, eksik satır
    errors, missing = MV.check(MV.load())
    assert errors == [] and [m[:2] for m in missing] == [("SM13", "1.0.1")]


def _load_mod(tmp_path, name, src):
    p = tmp_path / f"{name}.py"
    p.write_text(src, encoding="utf-8")
    spec = importlib.util.spec_from_file_location(name, p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_code_hash_ignores_comments_docstrings_but_sees_helpers(tmp_path, monkeypatch):
    base = "def _h(x):\n    return x + 1\n\ndef f(x):\n    return {'status': 'OK', 'v': _h(x)}\n"
    a = _load_mod(tmp_path, "ma", base)
    b = _load_mod(tmp_path, "mb", base.replace("def f(x):\n", "def f(x):\n    '''açıklama'''\n    # yorum\n")
                  .replace("\n", "\r\n"))
    c = _load_mod(tmp_path, "mc", base.replace("x + 1", "x + 2"))          # yalnız yardımcı değişti

    def h(fn):
        monkeypatch.setattr(R, "_CODE_HASH", {})
        monkeypatch.setitem(R.BY_ID["SM13"], "fn", fn)
        return R.code_hash("SM13")
    assert h(a.f) == h(b.f) != h(c.f)
    assert [f.__qualname__ for f in R._closure(R.BY_ID["SM01"]["fn"])] == ["_arr", "_check", "_f", "rolling_mean_std"]


def test_run_output_carries_code_hash():
    r = StatEngine().run("SM13", list(range(1, 150)), force=True)
    assert r["code_hash"] == R.code_hash("SM13") == MV.load()["SM13"][r["model_version"]]


# ------------------------------------------------------------------ çalıştırma kaydı
def test_run_log_off_by_default(tmp_path):
    e = StatEngine(str(tmp_path), clock=lambda: T0)
    assert e.cfg["run_log"]["enabled"] is False
    e.run("SM13", list(range(1, 150)), force=True)
    assert not (tmp_path / "stat_runs").exists() and e.view()["run_log"]["written"] == 0


def test_run_log_record_fields_no_raw_input(tmp_path):
    e = StatEngine(str(tmp_path), clock=lambda: T0)
    _on(e)
    x = np.linspace(100, 101.2345678, 150)
    e.run("SM13", x, cache_key=("BTCUSDT", "15m", 123, "v1"))
    e.run("SM13", x, cache_key=("BTCUSDT", "15m", 123, "v1"))          # önbellekten: yeniden kaydedilmez
    e.run("SM13", x * 1.01, cache_key=("BTCUSDT", "15m", 124, "v1"))
    e.test("SM13")
    recs = e.runlog.read("20251219")
    assert len(recs) == 3
    r0 = recs[0]
    for k in ("schema", "at_ms", "source", "model_id", "model_version", "code_hash", "config_hash", "mode",
              "latency_ms", "contract", "strategy", "params", "input_ref", "inputs", "input_hash", "status",
              "headline_field", "headline", "sample_size", "minimum_sample_size", "output_hash"):
        assert k in r0, k
    assert r0["source"] == "run" and recs[2]["source"] == "test"
    assert r0["input_ref"] == ["BTCUSDT", "15m", 123, "v1"] and r0["params"] == {"window": 96}
    assert r0["inputs"] == [{"type": "array", "shape": [150], "dtype": "float64"}] and r0["sample_size"] == 150
    assert r0["input_hash"] != recs[1]["input_hash"] and r0["output_hash"] != recs[1]["output_hash"]
    assert r0["code_hash"] == R.code_hash("SM13") and "output" not in r0
    raw = (tmp_path / "stat_runs" / "stat_runs_20251219.jsonl").read_text(encoding="utf-8")
    assert "101.2345678" not in raw and "100.0," not in raw                # ham girdi yazılmaz


def test_input_hash_deterministic_and_type_aware():
    a = RL.describe_inputs((np.arange(5.0), 3, {"B": 1.0, "A": 2.0}))
    b = RL.describe_inputs(([0.0, 1.0, 2.0, 3.0, 4.0], 3, {"A": 2.0, "B": 1.0}))
    c = RL.describe_inputs((np.arange(5.0), 4, {"B": 1.0, "A": 2.0}))
    assert a == b and a[1] != c[1]
    assert a[0][1] == {"type": "int", "value": 3} and a[0][2] == {"type": "dict", "len": 2}


def test_non_ok_and_full_output(tmp_path):
    e = StatEngine(str(tmp_path), clock=lambda: T0)
    _on(e, store_output="full", max_full_output_kb=1)
    e.run("SM13", [1.0, 2.0], force=True)                                  # yetersiz örneklem de kaydedilir
    e.run("SM13", list(range(1, 150)), force=True)
    e.run("SM28", np.abs(np.random.default_rng(1).normal(0, 1, 300)), force=True)   # büyük çıktı -> kesilir
    r = e.runlog.read("20251219")
    assert r[0]["status"] == "INSUFFICIENT_SAMPLE" and r[0]["headline"] is None
    assert r[1]["output"]["vol"] == r[1]["headline"] and r[1]["output_truncated"] is False
    assert r[2]["output"] is None and r[2]["output_truncated"] is True and r[2]["headline"] is not None


def test_day_cap_and_prune(tmp_path):
    d = tmp_path / "runs"
    d.mkdir()
    for day in ("20251101", "20251118", "20251119"):
        (d / f"stat_runs_{day}.jsonl").write_text("{}\n", encoding="utf-8")
    (d / "baska.jsonl").write_text("x", encoding="utf-8")
    rl = RL.RunLog(str(d), clock=lambda: T0)
    cfg = {"enabled": True, "max_mb_per_day": 1, "keep_days": 30}
    big = {"at_ms": T0, "pad": "x" * 600_000}
    assert rl.record(cfg, big) is True and rl.record(cfg, big) is False    # ikincisi günlük tavanı aşar
    st = rl.status(cfg)
    assert st["dropped_cap"] == 1 and st["cap_reached_today"] and st["written"] == 1
    left = sorted(os.listdir(d))
    assert "stat_runs_20251101.jsonl" not in left and "stat_runs_20251119.jsonl" in left and "baska.jsonl" in left


def test_write_error_never_breaks_run(tmp_path):
    e = StatEngine(str(tmp_path), clock=lambda: T0)
    _on(e)
    (tmp_path / "stat_runs").rmdir() if (tmp_path / "stat_runs").exists() else None
    (tmp_path / "stat_runs").write_text("dosya, klasör değil", encoding="utf-8")
    assert e.run("SM13", list(range(1, 150)), force=True)["status"] == "OK"
    assert e.runlog.errors == 1


def test_run_log_settings_validated_persisted_audited(tmp_path):
    e = StatEngine(str(tmp_path), clock=lambda: T0)
    for bad in ({"enabled": "evet"}, {"keep_days": 0}, {"max_mb_per_day": 5000}, {"store_output": "raw"},
                {"bilinmeyen": 1}):
        assert e.apply({"confirm": True, "run_log": bad})[0] == 400, bad
    assert e.apply({"confirm": True, "run_log": {"enabled": True, "keep_days": 7}})[0] == 200
    e2 = StatEngine(str(tmp_path), clock=lambda: T0)
    assert e2.cfg["run_log"]["enabled"] is True and e2.cfg["run_log"]["keep_days"] == 7
    assert e2.cfg["run_log"]["store_output"] == "headline"
    assert e2.audit_tail(1)[0]["change"]["run_log"] == {"enabled": True, "keep_days": 7}


def test_inventory_has_version_and_code_hash():
    from tools.model_inventory import build
    led = MV.load()
    for m in build()["models"]:
        assert led[m["model_id"]][m["version"]] == m["code_hash"]
