"""MQTP RES-001: 35 model için standart çıktı sözleşmesi + merkezi minimum örneklem zorlaması (statlib/engine.py)."""
import math

import numpy as np
import pytest

from statlib import registry as R
from statlib.engine import IDENTITY_FIELDS, OUTPUT_CONTRACT, STATUSES, StatEngine

IDS = [m["model_id"] for m in R.MODELS]


# ------------------------------------------------------------------ hata kanıtı (önce kırmızıydı)
@pytest.mark.parametrize("mid,args", [
    ("SM07", ([1.0, 2.0, 3.0], [2.0, 1.0, 4.0])),
    ("SM08", ([1.0, 2.0, 3.0], [2.0, 1.0, 4.0])),
    ("SM16", (np.random.default_rng(1).normal(0, 1, (3, 2)),)),
])
def test_run_enforces_registry_minimum_sample(mid, args):
    """Kayıttaki minimum_sample_size (10) altında, model fonksiyonu kendi daha gevşek eşiğiyle 'OK' verse bile
    motor sonuç üretmez."""
    assert R.BY_ID[mid]["minimum_sample_size"] == 10
    r = StatEngine().run(mid, *args, force=True)
    assert r["status"] == "INSUFFICIENT_SAMPLE"
    assert r["sample_size"] == 3 and r["minimum_sample_size"] == 10
    assert "r" not in r and "rho" not in r and "cov" not in r and r["headline"] is None


def test_minimum_boundary_and_param_override():
    e = StatEngine()
    rng = np.random.default_rng(3)
    x, y = rng.normal(0, 1, 10), rng.normal(0, 1, 10)
    assert e.run("SM07", x[:9], y[:9], force=True)["status"] == "INSUFFICIENT_SAMPLE"
    assert e.run("SM07", x, y, force=True)["status"] == "OK"                       # tam eşikte geçer
    # min_samples parametresi olan modelde etkin eşik ayardaki değerdir (kayıt sınırları içinde)
    s = rng.uniform(0, 1, 40)
    o = (rng.random(40) < s).astype(float)
    r = e.run("SM22", s, o, force=True)
    assert r["status"] == "INSUFFICIENT_SAMPLE" and r["minimum_sample_size"] == 60
    e.cfg["models"]["SM22"]["params"]["min_samples"] = 30
    assert e.run("SM22", s, o, force=True)["minimum_sample_size"] == 30


def test_sample_basis_special_cases():
    e = StatEngine()
    assert e.run("SM21", 0, 0, force=True)["status"] == "INSUFFICIENT_SAMPLE"     # n = 2. argüman
    assert e.run("SM21", 3, 5, force=True)["sample_size"] == 5
    assert e.run("SM24", {"A": 1.0, "B": 2.0}, force=True)["status"] == "INSUFFICIENT_SAMPLE"
    hist = np.random.default_rng(1).normal(0, 1, (5, 3))
    r = e.run("SM34", np.zeros(3), hist, force=True)                               # satır = geçmiş gözlem
    assert r["status"] == "INSUFFICIENT_SAMPLE" and r["sample_size"] == 5
    assert e.run("SM20", 0, 0, 0.5, force=True)["sample_size"] is None             # min 0: ölçülmez
    assert e.run("SM07", force=True)["status"] == "INVALID_INPUT"                  # girdi yok -> ölçülemez, sonuç yok


# ------------------------------------------------------------------ sözleşme: 35 modelin tamamı
def _check_envelope(r, mid):
    for k in IDENTITY_FIELDS:
        assert k in r, (mid, k)
    assert r["contract"] == OUTPUT_CONTRACT and r["model_id"] == mid
    assert r["status"] in STATUSES, (mid, r["status"])


def _number_free(v):
    if isinstance(v, bool) or v is None or isinstance(v, str):
        return True
    if isinstance(v, (int, float)):
        return False
    if isinstance(v, dict):
        return all(_number_free(x) for x in v.values())
    if isinstance(v, (list, tuple)):
        return all(_number_free(x) for x in v)
    return True


_KIND = {"number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v),
         "bool": lambda v: isinstance(v, bool), "label": lambda v: isinstance(v, str) and v != "",
         "list": lambda v: isinstance(v, list), "map": lambda v: isinstance(v, dict) and len(v) > 0,
         "matrix": lambda v: isinstance(v, list) and len(v) > 0 and isinstance(v[0], list)}


@pytest.mark.parametrize("mid", IDS)
def test_registry_declares_contract_fields(mid):
    m = R.BY_ID[mid]
    assert m["headline_field"] and m["headline_kind"] in _KIND
    assert m["sample_basis"] in R.SAMPLE_BASES


@pytest.mark.parametrize("mid", IDS)
def test_contract_ok_result(mid):
    """Sentetik test verisiyle (StatEngine.test) her model OK verir; kimlik alanları + tek başlık alanı dolu."""
    r = StatEngine().test(mid)["result"]
    _check_envelope(r, mid)
    assert r["status"] == "OK", (mid, r)
    m = R.BY_ID[mid]
    assert r["headline_field"] == m["headline_field"]
    assert _KIND[m["headline_kind"]](r["headline"]), (mid, r["headline"])
    assert isinstance(r["latency_ms"], float) and r["config_hash"] and r["model_version"] == m["version"]


@pytest.mark.parametrize("mid", IDS)
def test_contract_non_ok_result_has_no_numbers(mid):
    """Status OK değilse tahmin sayısı yok: yalnız durum, neden ve kimlik/örneklem tanı alanları."""
    e = StatEngine()
    for r in (e.run(mid, force=True), e.run(mid, [float("nan")] * 3, [float("nan")] * 3, force=True), e.run(mid)):
        _check_envelope(r, mid)
        if r["status"] == "OK":
            continue
        assert r["headline"] is None
        diag = set(IDENTITY_FIELDS) | {"status", "reason", "error", "note", "contract", "headline", "headline_field",
                                       "sample_size", "minimum_sample_size"}
        assert set(r) <= diag, (mid, set(r) - diag)
        assert _number_free({k: v for k, v in r.items() if k in ("reason", "error", "note")})


def test_off_and_unknown_still_carry_identity():
    e = StatEngine()
    r = e.run("SM02", [1, 2, 3, 4, 5])
    assert r["status"] == "MODEL_OFF" and r["model_version"] == "1.0.0" and r["latency_ms"] is None
    u = e.run("SM99", [1, 2])
    assert u["status"] == "UNKNOWN_MODEL" and u["model_id"] == "SM99" and u["model_version"] is None


def test_function_status_outside_contract_becomes_error(monkeypatch):
    e = StatEngine()
    monkeypatch.setitem(R.BY_ID["SM13"], "fn", lambda x, **k: {"status": "WEIRD", "vol": 1.0})
    r = e.run("SM13", list(range(1, 20)), force=True)
    assert r["status"] == "ERROR" and "vol" not in r and "WEIRD" in r["reason"]


def test_inventory_exposes_contract():
    from tools.model_inventory import build
    d = build()
    assert d["output_contract"]["version"] == OUTPUT_CONTRACT
    assert set(d["output_contract"]["statuses"]) == set(STATUSES)
    for m in d["models"]:
        assert m["headline"]["field"] and m["sample_basis"]


def test_no_eager_memobot_optimizer_cycle():
    """AUD-005 T2 (RES-001'e atanmıştı): memobot.tuner -> optimizer.gates varken optimizer modül başında memobot'a
    bağlanmaz (optimizer.runner validate_params'ı fonksiyon içinde yükler)."""
    from pathlib import Path

    from tools.system_map import scan
    cycles = scan(Path(__file__).resolve().parents[1])["package_cycles_eager"]
    assert ["memobot", "optimizer"] not in cycles and ["optimizer", "memobot"] not in cycles
