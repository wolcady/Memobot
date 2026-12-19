"""MQTP RES-008: araştırma özeti, günlük rapor bölümü, günlük gölge koşusu, API ve arayüz (hepsi varsayılan KAPALI)."""
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from research import lifecycle as L
from research import report as RS
from statlib.engine import StatEngine

ROOT = Path(__file__).resolve().parents[1]
T0 = 1_766_102_400_000


def _fill(data: Path):
    r = data / "research"
    (r / "shadow").mkdir(parents=True)
    (r / "shadow" / "shadow_summary.json").write_text(json.dumps({
        "at_utc": "2026-12-20T01:00:00+00:00", "snapshots": 40, "outcomes": 30, "shadow_records": 200,
        "policies": {"econ_filter": {"counts": {"paired": 30}, "status": "OK", "verdict": "INCONCLUSIVE",
                                     "mean_diff_r": 0.05, "reason": None}}}), encoding="utf-8")
    (r / "families").mkdir()
    (r / "families" / "families_20261220_0100.json").write_text(json.dumps({"meta": {"bars": 9000}, "recommendations": [
        {"family": "volatility", "members": ["SM13", "SM14", "SM27"], "label": "CANDIDATE_DOMINATED",
         "detail": "MCS dışında: ['SM13']"}]}), encoding="utf-8")
    (r / "ab").mkdir()
    (r / "ab" / "ab_20261220.jsonl").write_text(json.dumps({"at_ms": T0, "experiment_id": "e1", "status": "OK",
                                                           "hypothesis": "1h daha iyi", "arms": [{"name": "A"}, {"name": "B"}],
                                                           "comparison": {"challengers": {"B": {"verdict": "INCONCLUSIVE"}}}})
                                                + "\n", encoding="utf-8")
    reg = L.Registry(str(r / "lifecycle"), clock=lambda: T0)
    reg.register("shadow_policy", "econ_filter", "1.0.0")


def test_summary_empty_and_full(tmp_path):
    s = RS.summary(str(tmp_path))
    assert {s[k]["status"] for k in ("shadow", "families", "ab", "lifecycle", "engine")} == {"NO_RECORD"}
    assert RS.summary(None)["shadow"]["status"] == "NO_RECORD"
    _fill(tmp_path)
    s = RS.summary(str(tmp_path), StatEngine())
    assert all(s[k]["status"] == "OK" for k in ("shadow", "families", "ab", "lifecycle", "engine"))
    assert s["lifecycle"]["by_state"]["PROPOSED"] == 1 and s["lifecycle"]["integrity"]["ok"]
    assert s["ab"]["last"][0]["verdicts"] == {"B": "INCONCLUSIVE"}
    md = "\n".join(RS.lines(s))
    for x in ("Gölge politikalar", "econ_filter", "volatility", "CANDIDATE_DOMINATED", "e1", "Yaşam döngüsü",
              "İstatistik motoru"):
        assert x in md


def test_broken_section_isolated(tmp_path):
    _fill(tmp_path)
    (tmp_path / "research" / "families" / "families_20261221_0100.json").write_text("{bozuk", encoding="utf-8")
    s = RS.summary(str(tmp_path))
    assert s["families"]["status"] == "ERROR" and s["shadow"]["status"] == "OK" and s["ab"]["status"] == "OK"


def _ctx(tmp_path, **flags):
    rc = {"panel_enabled": False, "report_section": False, "daily_shadow": False, "shadow_days": 90, **flags}
    return SimpleNamespace(cfg=SimpleNamespace(research=SimpleNamespace(**rc), storage=SimpleNamespace(dir=str(tmp_path)),
                                               server=SimpleNamespace(host="127.0.0.1")), statlib=None)


def test_daily_report_section_off_by_default_and_on(tmp_path):
    from reports import daily as D
    _fill(tmp_path)
    d = date(2026, 12, 20)
    body, md, _, _ = D.build(_ctx(tmp_path), d, D.day_bounds(d)[1] + 1)
    assert "research" not in body and "Araştırma laboratuvarı" not in md
    body, md, _, _ = D.build(_ctx(tmp_path, report_section=True), d, D.day_bounds(d)[1] + 1)
    assert body["research"]["shadow"]["status"] == "OK" and "Araştırma laboratuvarı" in D.render(body)


def test_daily_shadow_flag(tmp_path, monkeypatch):
    from reports.service import ReportService
    calls = []
    monkeypatch.setattr(RS, "run_daily_shadow", lambda d, days: calls.append((d, days)))
    svc = ReportService.__new__(ReportService)
    svc.ctx = _ctx(tmp_path)
    svc._research_shadow()
    assert calls == []
    svc.ctx = _ctx(tmp_path, daily_shadow=True, shadow_days=30)
    svc._research_shadow()
    assert calls == [(str(tmp_path), 30)]

    def boom(*a):
        raise RuntimeError("x")
    monkeypatch.setattr(RS, "run_daily_shadow", boom)
    svc._research_shadow()                                            # hata raporu durdurmaz


def test_run_daily_shadow_reads_bot_dbs(tmp_path):
    pytest.importorskip("arch")
    from tests.test_mqtp_res004 import _book, _mkdbs
    snaps, out = _book(60)
    _mkdbs(tmp_path, snaps, out)
    s = RS.run_daily_shadow(str(tmp_path), since_days=10_000, reps=200, now_ms=1_767_000_000_000)
    assert s["snapshots"] == len(snaps) and (tmp_path / "research" / "shadow" / "shadow_summary.json").exists()
    assert RS.summary(str(tmp_path))["shadow"]["status"] == "OK"


# ------------------------------------------------------------------ API
def _api(ctx, method, path, body=None, local=True, monkeypatch=None):
    from memobot import api as A
    if monkeypatch is not None:
        monkeypatch.setattr(A, "_local_request", lambda c: local)
    return A.research_api(ctx, method, path, body or {})


def test_api_off_by_default(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path)
    code, out = _api(ctx, "GET", "/api/research/summary", monkeypatch=monkeypatch)
    assert code == 200 and out["enabled"] is False
    assert _api(ctx, "POST", "/api/research/stat/rollback", {"confirm": True}, monkeypatch=monkeypatch)[0] == 403


def test_api_on_local_confirm_and_actions(tmp_path, monkeypatch):
    ctx = _ctx(tmp_path, panel_enabled=True)
    ctx.statlib = StatEngine(str(tmp_path))
    code, out = _api(ctx, "GET", "/api/research/summary", monkeypatch=monkeypatch)
    assert code == 200 and out["enabled"] and out["engine"]["status"] == "OK"
    assert _api(ctx, "POST", "/api/research/stat/retire", {"confirm": True, "model_id": "SM14", "reason": "x"},
                local=False, monkeypatch=monkeypatch)[0] == 403                       # yalnız bu bilgisayardan
    assert _api(ctx, "POST", "/api/research/stat/retire", {"model_id": "SM14", "reason": "x"},
                monkeypatch=monkeypatch)[0] == 400                                     # confirm yok
    v0 = ctx.statlib.versions()
    code, out = _api(ctx, "POST", "/api/research/stat/retire",
                     {"confirm": True, "model_id": "SM14", "reason": "MCS dışında"}, monkeypatch=monkeypatch)
    assert code == 200 and out["item"]["state"] == "RETIRED" and ctx.statlib.view()["retired"] == ["SM14"]
    code, _ = _api(ctx, "POST", "/api/research/stat/unretire", {"confirm": True, "model_id": "SM14"},
                   monkeypatch=monkeypatch)
    assert code == 200 and ctx.statlib.view()["retired"] == []
    assert L.Registry(str(tmp_path / "research" / "lifecycle")).items["model:SM14@1.0.0"]["state"] == "PROPOSED"
    base = ctx.statlib.versions()[-1]["version"]
    assert v0 == [] and _api(ctx, "POST", "/api/research/stat/rollback", {"confirm": True, "version": base},
                             monkeypatch=monkeypatch)[0] == 409                        # emeklilik kalktı: zaten bu hal
    ctx.statlib.apply({"confirm": True, "models": {"SM13": {"enabled": True}}})
    assert _api(ctx, "POST", "/api/research/stat/rollback", {"confirm": True, "version": base},
                monkeypatch=monkeypatch)[0] == 200 and not ctx.statlib.cfg["models"]["SM13"]["enabled"]
    code, out = _api(ctx, "POST", "/api/research/lifecycle/transition",
                     {"confirm": True, "item_id": "model:SM14@1.0.0", "action": "start_shadow"}, monkeypatch=monkeypatch)
    assert code == 200 and out["item"]["state"] == "SHADOW"
    assert _api(ctx, "POST", "/api/research/yok", {"confirm": True}, monkeypatch=monkeypatch)[0] == 404


# ------------------------------------------------------------------ yapılandırma + arayüz
def test_config_defaults_off():
    from data_agent.config import DEFAULTS, load_config
    assert DEFAULTS["research"] == {"panel_enabled": False, "report_section": False, "daily_shadow": False,
                                    "shadow_days": 90}
    r = load_config(str(ROOT / "config.yaml")).research
    assert r.panel_enabled is False and r.report_section is False and r.daily_shadow is False


def test_ui_page_wired():
    h = (ROOT / "ui" / "index.html").read_text(encoding="utf-8")
    assert 'id="p-arastirma"' in h and "['arastirma','Araştırma Laboratuvarı']" in h
    assert "page==='arastirma')initResearch()" in h and "/api/research/summary" in h
