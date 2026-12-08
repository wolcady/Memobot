"""OPT-004 T31 - Rapor özeti API alanları, genel strateji formu şeması, Backtest ayarı (override) katmanı.

Tüm kayıtlar / ayarlar TEST FİKSTÜRÜDÜR (tmp dizin + sahte nesne).  Backtest koşusu BAŞLATILMAZ, ağa çıkılmaz, canlı
SettingsStore dosyasına yazılmaz (yalnız tmp kopyası), emir yok."""
import ast
import asyncio
import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import date
from types import SimpleNamespace

import pytest

from memobot import api as A
from memobot import backtest_service as BS
from memobot.backtest_service import BacktestService
from reports import daily as D
from reports import eod_snapshot as ES
from reports.store import ReportStore
from strategy_agent.store import StrategyStore
from strategy_agent.suite import optfilters as OF
from strategy_agent.suite.settings import SettingsStore, describe
from strategy_agent.suite.strategies import CLASSES, ORDER

from .test_execution import C
from .test_opt004_t07_t08 import eod_args, snap

S01, S11, S14, S17 = "S01_ALPHATREND", "S11_CROSS_CRYPTO_LEAD_LAG", "S14_SUPPLY_DEMAND_RETEST", "S17_COINTEGRATION_PAIRS"
SYMS = ["BTCUSDT", "ETHUSDT"]
NOW = 1_760_000_000_000
UI = os.path.join(os.path.dirname(__file__), "..", "ui", "index.html")


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


# ---------------------------------------------------------------------------------------- A) report store / service
def _put(st, day, **over):
    s = ES.build(**eod_args(day=day, **over))
    assert st.put_eod_snapshot(day, s) is True
    return s


def test_eod_snapshots_order_limit_and_empty():
    st = ReportStore()
    assert st.eod_snapshots(14) == []
    for d in ("2026-11-26", "2026-11-28", "2026-11-27"):
        _put(st, d)
    rows = st.eod_snapshots(14)
    assert [d for d, _ in rows] == ["2026-11-28", "2026-11-27", "2026-11-26"]            # newest first
    assert [d for d, _ in st.eod_snapshots(2)] == ["2026-11-28", "2026-11-27"]
    assert st.eod_snapshots(0) == []


def test_eod_snapshots_default_limit_is_14_and_bad_rows_are_flagged_not_repaired():
    st = ReportStore()
    for i in range(1, 20):
        _put(st, f"2026-11-{i:02d}")
    assert len(st.eod_snapshots()) == 14
    # tampered body (hash no longer matches) and an unparsable body
    s = st.eod_snapshot("2026-11-19")
    s["equity_usdt"] = 1.0
    st.db.execute("UPDATE eod_snapshots SET body=? WHERE day=?", (json.dumps(s), "2026-11-19"))
    st.db.execute("UPDATE eod_snapshots SET body=? WHERE day=?", ("{not json", "2026-11-18"))
    from tests.test_reports import svc
    h = svc().eod_history.__func__(SimpleNamespace(store=st), 14)
    assert h["status"] == "OK" and h["rows"][0]["day"] == "2026-11-19" and h["rows"][0]["status"] == "MISMATCH"
    assert "CONTENT_HASH_MISMATCH" in h["rows"][0]["reasons"]
    bad = h["rows"][1]
    assert bad["day"] == "2026-11-18" and bad["status"] == "NOT_RECORDED" and bad["reasons"] == ["EOD_SNAPSHOT_MISSING"]


def test_service_view_has_eod_history_without_position_lists():
    from tests.test_reports import svc
    s = svc()
    v = s.view()
    assert v["eod_history"] == {"status": "UNRATED", "reasons": ["NO_EOD_SNAPSHOT_YET"], "rows": []}     # empty table
    _put(s.store, "2026-11-27")
    _put(s.store, "2026-11-28", account=None)
    v = s.view()
    rows = v["eod_history"]["rows"]
    assert [r["day"] for r in rows] == ["2026-11-28", "2026-11-27"] and rows[0]["status"] == "UNRATED" and rows[1]["status"] == "OK"
    assert all("positions" not in r for r in rows) and rows[1]["positions_count"] == 1
    assert "positions" not in json.dumps(v["eod_history"]) or '"positions_count"' in json.dumps(v["eod_history"])
    assert all(set(r) == set(ES.report_view(None)) for r in rows)


def test_service_view_eod_history_unreadable_store_is_unrated():
    from tests.test_reports import svc
    s = svc()

    def boom(limit=14):
        raise RuntimeError("db")
    s.store.eod_snapshots = boom
    assert s.view()["eod_history"] == {"status": "UNRATED", "reasons": ["EOD_HISTORY_NOT_READ"], "rows": []}


def _rctx(orch, svc_):
    c = SimpleNamespace(reports=svc_, orchestrator=orch, cfg=SimpleNamespace(server=SimpleNamespace(host="127.0.0.1")))
    c.req = {"headers": {"host": "127.0.0.1:8787"}, "peer": "127.0.0.1"}
    return c


def test_api_reports_snapshot_store_conflicts_none_and_missing_orchestrator():
    from tests.test_reports import svc
    s = svc()
    st = StrategyStore()
    rec = snap("sig1")
    st.put("decision_snapshot", rec, run_id="r1")
    code, out = run(A.handle(_rctx(SimpleNamespace(store=st), s), "GET", "/api/reports", {}, None, NOW))
    assert code == 200 and out["snapshot_store"]["status"] == "OK" and out["snapshot_store"]["conflicts_total"] == 0
    assert out["snapshot_store"]["last5"] == [] and out["snapshot_store"]["note"] and "eod_history" in out
    for i in range(7):
        st.put("decision_snapshot", dict(rec, scores={"signal_score": 70 + i}), run_id="r1")
    code, out = run(A.handle(_rctx(SimpleNamespace(store=st), s), "GET", "/api/reports", {}, None, NOW))
    ss = out["snapshot_store"]
    assert ss["conflicts_total"] == 7 and len(ss["last5"]) == 5
    code, out = run(A.handle(_rctx(None, s), "GET", "/api/reports", {}, None, NOW))
    assert out["snapshot_store"]["status"] == "UNRATED" and out["snapshot_store"]["reasons"] == ["ORCHESTRATOR_STORE_MISSING"]
    assert out["snapshot_store"]["conflicts_total"] is None                       # not zero
    code, out = run(A.handle(_rctx(SimpleNamespace(store=SimpleNamespace()), s), "GET", "/api/reports", {}, None, NOW))
    assert out["snapshot_store"]["reasons"] == ["ORCHESTRATOR_STORE_MISSING"]


def _store_with_settings(tmp_path):
    return SettingsStore(str(tmp_path / "strategy_settings.json"), SYMS)


def test_strategies_list_has_adaptive_regime_observe_and_not_used_in_score(tmp_path):
    from statlib.core import AdaptiveRegime
    ar = AdaptiveRegime()
    for i in range(10):
        ar.update(100 + i)
    ag = SimpleNamespace(strategy_view=lambda t: [{"strategy_id": S01, "settings": {}}], ss={
        "BTCUSDT": SimpleNamespace(regime=SimpleNamespace(adaptive=ar)),
        "BROKEN": SimpleNamespace(regime=None)})
    ctx = SimpleNamespace(strategy=ag, settings=_store_with_settings(tmp_path), orchestrator=None, link=None)
    code, out = A.strategies_list(ctx, NOW)
    r = out["adaptive_regime"]
    assert code == 200 and r["H01_MODE"] == "OBSERVE" and r["used_in_score"] is False and r["status"] == "OK"
    b = r["symbols"]["BTCUSDT"]
    assert b["mode"] == "OBSERVE" and b["status"] == "INSUFFICIENT_HISTORY" and b["bars"] == 10 and b["market_regime"] is None
    assert r["symbols"]["BROKEN"]["status"] == "UNRATED" and r["symbols"]["BROKEN"]["reasons"][0].startswith("ADAPTIVE_NOT_READ")


def test_adaptive_regime_view_without_agent_is_unrated():
    r = A.adaptive_regime_view(None)
    assert r["status"] == "UNRATED" and r["reasons"] == ["STRATEGY_AGENT_MISSING"] and r["used_in_score"] is False
    assert r["H01_MODE"] == "OBSERVE" and r["symbols"] == {}
    assert A.adaptive_regime_view(SimpleNamespace())["reasons"] == ["STRATEGY_AGENT_MISSING"]
    assert A.adaptive_regime_view(SimpleNamespace(ss={}))["reasons"] == ["NO_SYMBOL_STATE"]


# ---------------------------------------------------------------------------------------- B) describe() schema
def test_describe_opt_filters_has_modifiers_and_ui_presets_and_defaults_all_off():
    for sid in ORDER:
        o = describe(sid)["opt_filters"]
        assert o["modifiers"] == list(OF.MODIFIERS) == ["confirm", "stop_mult"]
        assert o["ui_presets"] == {"htf_trend.htf_minutes": sorted(OF.HTF_TF_LABEL)} == {"htf_trend.htf_minutes": [30, 60, 120, 240, 1440]}
        assert o["available"] == bool(getattr(CLASSES[sid], "bar_driven", True))
    assert all(v["enabled"] is False for v in OF.defaults().values())
    assert all(v["enabled"] is False for v in describe(S01)["opt_filters"]["defaults"].values())


# ---------------------------------------------------------------------------------------- live /settings unchanged
def _ctx_live(tmp_path, bt=None):
    st = _store_with_settings(tmp_path)
    ag = SimpleNamespace(strategy_view=lambda t: [], ss={}, records=[], position=lambda s: None)
    return SimpleNamespace(strategy=ag, settings=st, backtest=bt, orchestrator=None, link=None), st


def test_live_settings_endpoint_behaviour_is_unchanged(tmp_path):
    ctx, st = _ctx_live(tmp_path)
    code, out = A.strategy_post(ctx, S01, "settings", {"params": {"ap": 15}, "base_revision": "x"}, NOW)
    assert code == 400 and "bilinmeyen alan" in out["errors"][0] and st.get(S01)["params"]["ap"] == 14      # no base_revision field
    code, out = A.strategy_post(ctx, S01, "settings", {"params": {"ap": 15}, "backtest_override": {}}, NOW)
    assert code == 400
    code, out = A.strategy_post(ctx, S01, "settings", {"params": {"ap": 15}, "opt_filters": {"adx_min": {"enabled": False}}}, NOW)
    assert code == 200 and st.get(S01)["params"]["ap"] == 15 and out["settings_version"] == st.version
    code, out = A.strategy_post(ctx, S01, "settings", {"params": {"ap": 1000}}, NOW)
    assert code == 400 and st.get(S01)["params"]["ap"] == 15
    assert not (tmp_path / BS.OVERRIDE_FILE).exists()                                  # live save never writes an override


# ---------------------------------------------------------------------------------------- C) override layer
def _svc(tmp_path, st=None):
    st = st or _store_with_settings(tmp_path)
    return BacktestService(C(), None, None, None, st, str(tmp_path), clock=lambda: NOW, use_process=False), st


def _rev(svc, sid=S01):
    return svc.strategy_override_view(sid)["revision"]


def _snapshot_live(tmp_path, st):
    hist = tmp_path / "strategy_settings_history.jsonl"
    return (st.version, (tmp_path / "strategy_settings.json").read_bytes() if (tmp_path / "strategy_settings.json").exists() else None,
            len(hist.read_text(encoding="utf-8").splitlines()) if hist.exists() else 0, copy.deepcopy(st.all()))


def test_override_save_does_not_touch_the_live_store(tmp_path):
    svc, st = _svc(tmp_path)
    st.update(S01, {"params": {"coeff": 1.5}})                                     # creates the live file + history
    before = _snapshot_live(tmp_path, st)
    code, out = svc.save_strategy_override(S01, {"params": {"ap": 20},
                                                  "opt_filters": {"adx_min": {"enabled": True, "min": 25}}}, _rev(svc))
    assert code == 200 and out["ok"] and out["differs"] is True
    assert _snapshot_live(tmp_path, st) == before                                  # version, bytes, history lines, entries
    assert st.get(S01)["params"]["ap"] == 14
    assert out["effective"]["params"]["ap"] == 20 and out["live"]["params"]["ap"] == 14
    assert out["override"] == {"params": {"ap": 20}, "opt_filters": {"adx_min": {"enabled": True, "min": 25}}}
    saved = json.loads((tmp_path / BS.OVERRIDE_FILE).read_text(encoding="utf-8"))
    assert saved["version"] >= 1 and saved["updated_at_ms"] == NOW and set(saved["strategies"][S01]) == {"params", "opt_filters", "updated_at_ms"}
    assert not list(tmp_path.glob("*.tmp"))                                       # atomic: no leftover tmp file


def test_save_settings_and_start_leave_the_override_file_alone(tmp_path):
    svc, st = _svc(tmp_path)
    assert svc.save_strategy_override(S01, {"params": {"ap": 20}}, _rev(svc))[0] == 200
    p = tmp_path / BS.OVERRIDE_FILE
    before = p.read_bytes()
    code, _ = svc.save_settings({"symbols": ["BTCUSDT"], "start": "2025-09-01", "end": "2025-09-05", "strategies": [S01],
                                 "capital": 1000, "fee_bps": 5, "slippage_bps": 2, "include_fees": True,
                                 "include_slippage": True, "include_funding": False})
    assert code == 200 and (tmp_path / "backtest_settings.json").exists() and p.read_bytes() == before
    saved = json.loads((tmp_path / "backtest_settings.json").read_text(encoding="utf-8"))
    assert "params" not in saved and "opt_filters" not in saved                    # the override is NOT put into the run form file
    assert svc.start({})[0] == 400 and p.read_bytes() == before                    # rejected start does not touch it either
    assert svc.job is None                                                         # no run was started


def test_only_differences_are_stored_and_live_changes_are_followed(tmp_path):
    svc, st = _svc(tmp_path)
    code, out = svc.save_strategy_override(S01, {"params": {"ap": 20, "coeff": 1.0, "use_mfi": True},
                                                  "opt_filters": {"adx_min": {"enabled": False, "min": 20.0}}}, _rev(svc))
    assert code == 200 and out["override"] == {"params": {"ap": 20}} and out["differs"] is True       # equal-to-live fields not stored
    st.update(S01, {"params": {"coeff": 2.0}})                                    # live changes a field the override does not own
    v = svc.strategy_override_view(S01)
    assert v["effective"]["params"] == {"ap": 20, "coeff": 2.0, "use_mfi": True} and v["override"] == {"params": {"ap": 20}}
    st.update(S01, {"params": {"ap": 30}})                                        # live changes the overridden field: override wins
    assert svc.strategy_override_view(S01)["effective"]["params"]["ap"] == 20
    # setting the field back to the live value removes it from the override
    code, out = svc.save_strategy_override(S01, {"params": {"ap": 30}}, _rev(svc))
    assert code == 200 and out["override"] == {} and out["differs"] is False
    assert json.loads((tmp_path / BS.OVERRIDE_FILE).read_text(encoding="utf-8"))["strategies"] == {}


def test_override_validation_errors_are_400_and_nothing_is_written(tmp_path):
    svc, st = _svc(tmp_path)
    p = tmp_path / BS.OVERRIDE_FILE
    bad = [{"params": {"ap": "x"}}, {"params": {"ap": 1000}}, {"params": {"ap": 2.5}}, {"params": {"nope": 1}},
           {"params": {"use_mfi": 1}}, {"opt_filters": {"adx_min": {"enabled": True, "min": 500}}},
           {"opt_filters": {"nope": {"enabled": True}}}, {"opt_filters": {"liquidity": {"enabled": True}}},
           {"opt_filters": {"confirm": {"enabled": True, "type": "X"}}}, {"params": []}, {"timeframe": "4h"},
           {"symbols": ["BTCUSDT"]}, {"hours": {}}, {"active": False}]
    for body in bad:
        code, out = svc.save_strategy_override(S01, body, _rev(svc))
        assert code == 400 and out["errors"], body
        assert not p.exists(), body
    assert svc.strategy_override_view(S01)["differs"] is False
    assert svc.save_strategy_override(S01, {"params": {"ap": 20}}, "")[0] == 400           # base_revision required
    assert svc.save_strategy_override("NOPE", {"params": {}}, "x")[0] == 404


def test_override_revision_conflict_is_409(tmp_path):
    svc, st = _svc(tmp_path)
    r0 = _rev(svc)
    assert svc.save_strategy_override(S01, {"params": {"ap": 20}}, r0)[0] == 200
    code, out = svc.save_strategy_override(S01, {"params": {"ap": 21}}, r0)               # stale revision
    assert code == 409 and out["errors"] == ["REVISION_MISMATCH"] and out["revision"] == _rev(svc)
    assert svc.strategy_override_view(S01)["effective"]["params"]["ap"] == 20
    assert svc.reset_strategy_override(S01, r0)[0] == 409
    assert svc.strategy_override_view(S01)["differs"] is True
    r1 = _rev(svc)
    st.update(S01, {"params": {"coeff": 2.0}})                                            # live changed under the editor
    assert svc.save_strategy_override(S01, {"params": {"ap": 22}}, r1)[0] == 409
    assert svc.save_strategy_override(S01, {"params": {"ap": 22}}, _rev(svc))[0] == 200


def test_override_reset_deletes_it(tmp_path):
    svc, st = _svc(tmp_path)
    svc.save_strategy_override(S01, {"params": {"ap": 20}}, _rev(svc))
    svc.save_strategy_override("S02_EMA_TREND", {"params": {"ema_fast": 21}}, _rev(svc, "S02_EMA_TREND"))
    code, out = svc.reset_strategy_override(S01, _rev(svc))
    assert code == 200 and out["differs"] is False and out["effective"]["params"] == st.get(S01)["params"]
    assert svc.strategy_override_view("S02_EMA_TREND")["differs"] is True                   # other strategies untouched
    assert svc.reset_strategy_override(S01, "")[0] == 400


def test_override_unavailable_and_not_bar_driven(tmp_path):
    svc, st = _svc(tmp_path)
    code, out = svc.save_strategy_override(S17, {"params": {"universe_size": 20}}, "x")
    assert code == 400 and out["errors"] == ["STRATEGY_NOT_AVAILABLE"] and not (tmp_path / BS.OVERRIDE_FILE).exists()
    assert svc.reset_strategy_override(S17, "x")[0] == 400
    assert getattr(CLASSES[S11], "bar_driven", True) is False and CLASSES[S11].available
    code, out = svc.save_strategy_override(S11, {"opt_filters": {"adx_min": {"enabled": True}}}, _rev(svc, S11))
    assert code == 400 and not (tmp_path / BS.OVERRIDE_FILE).exists()
    code, out = svc.save_strategy_override(S11, {"params": {"refit_minutes": 20}}, _rev(svc, S11))   # params are fine
    assert code == 200 and out["effective"]["params"]["refit_minutes"] == 20


def _raw(strats=(S01,), **over):
    r = {"symbols": ["BTCUSDT"], "start": "2025-09-01", "end": "2025-09-05", "strategies": list(strats), "capital": 1000,
         "fee_bps": 5, "slippage_bps": 2, "include_fees": True, "include_slippage": True, "include_funding": False}
    r.update(over)
    return r


def test_validate_params_without_override_is_identical(tmp_path):
    svc, st = _svc(tmp_path)
    cfg = svc.cfg
    base, e0 = BS.validate_params(_raw(), cfg, st, NOW)
    same, e1 = BS.validate_params(_raw(), cfg, st, NOW, overrides={})
    other, e2 = BS.validate_params(_raw(), cfg, st, NOW, overrides={"S02_EMA_TREND": {"params": {"ema_fast": 21}}})
    assert not (e0 or e1 or e2) and base == same == other                                 # no override for the chosen strategy
    assert base["entries"][S01] == st.get(S01) and set(base) == {"p", "entries", "per_strategy", "settings_version"}
    assert base["per_strategy"][S01]["params"] == st.get(S01)["params"]


def test_validate_params_merges_override_and_revalidates_at_run_time(tmp_path):
    svc, st = _svc(tmp_path)
    assert svc.save_strategy_override(S01, {"params": {"ap": 20}, "opt_filters": {"adx_min": {"enabled": True, "min": 25}}}, _rev(svc))[0] == 200
    ovs, err = BS.read_overrides(svc.override_path)
    assert err is None
    v, errs = BS.validate_params(_raw(), svc.cfg, st, NOW, overrides=ovs)
    assert not errs
    e = v["entries"][S01]
    live = st.get(S01)
    assert e["params"] == {**live["params"], "ap": 20} and e["opt_filters"]["adx_min"]["enabled"] is True
    assert e["opt_filters"]["adx_min"]["min"] == 25 and e["timeframe"] == live["timeframe"] and e["symbols"] == live["symbols"]
    assert v["per_strategy"][S01]["params"]["ap"] == 20 and v["live_entries"][S01] == live and S01 in v["overrides"]
    assert st.get(S01)["params"]["ap"] == 14                                              # live untouched
    # the live range later makes the combination invalid (stored override no longer valid) -> 400, never silent live
    ovs[S01]["params"]["ap"] = 1000
    v, errs = BS.validate_params(_raw(), svc.cfg, st, NOW, overrides=ovs)
    assert v is None and errs[0] == f"BACKTEST_OVERRIDE_INVALID:{S01}"
    svc2 = svc
    p = tmp_path / BS.OVERRIDE_FILE
    d = json.loads(p.read_text(encoding="utf-8"))
    d["strategies"][S01]["params"]["ap"] = 1000
    p.write_text(json.dumps(d), encoding="utf-8")
    code, out = svc2.start(_raw())
    assert code == 400 and out["errors"][0] == f"BACKTEST_OVERRIDE_INVALID:{S01}" and svc2.job is None
    p.write_text("{broken", encoding="utf-8")                                             # unreadable layer: no silent fallback
    code, out = svc2.start(_raw())
    assert code == 400 and "OVERRIDE_FILE_UNREADABLE" in out["errors"][0] and svc2.job is None


def test_run_snapshot_records_settings_source_override_and_versions(tmp_path):
    svc, st = _svc(tmp_path)
    svc.save_strategy_override(S01, {"params": {"ap": 20}, "opt_filters": {"adx_min": {"enabled": True, "min": 25}}}, _rev(svc))
    ovs, _ = BS.read_overrides(svc.override_path)
    raw = _raw(strats=(S01, "S02_EMA_TREND"))
    v, errs = BS.validate_params(raw, svc.cfg, st, NOW, overrides=ovs)
    assert not errs
    run_ = BS.build_run_snapshot(svc.cfg, v, "20251009-000000-abcdef", NOW, None)
    by = {s["strategy_id"]: s for s in run_["strategies"]}
    a, b = by[S01], by["S02_EMA_TREND"]
    from coordinator.scoring import config_version
    assert a["settings_source"] == "BACKTEST_OVERRIDE" and a["params"]["ap"] == 20
    assert a["override"] == {"params": {"ap": 20}, "opt_filters": {"adx_min": {"enabled": True, "min": 25}}}
    assert a["live_config_version"] == config_version(st.get(S01)) != a["config_version"]
    assert a["config_version"] == config_version(v["entries"][S01]) and a["opt_filters"]["adx_min"]["min"] == 25
    assert b["settings_source"] == "LIVE_SAVED" and b["override"] is None and b["live_config_version"] == b["config_version"]
    # no override anywhere -> every strategy says LIVE_SAVED
    v0, _ = BS.validate_params(raw, svc.cfg, st, NOW)
    r0 = BS.build_run_snapshot(svc.cfg, v0, "20251009-000000-abcdeg", NOW, None)
    assert {s["settings_source"] for s in r0["strategies"]} == {"LIVE_SAVED"} and all(s["override"] is None for s in r0["strategies"])


def test_config_view_has_override_flag_and_strategy_detail_carries_it(tmp_path):
    class Stor:
        def candle_range(self, s):
            return None
    svc, st = _svc(tmp_path)
    svc.storage = Stor()
    assert all(x["has_override"] is False for x in svc.config_view()["strategies"])
    svc.save_strategy_override(S01, {"params": {"ap": 20}}, _rev(svc))
    cv = svc.config_view()
    assert {x["strategy_id"]: x["has_override"] for x in cv["strategies"]}[S01] is True and cv["override_error"] is None
    item = {"strategy_id": S01, "settings": {"symbols": ["BTCUSDT"]}}
    ag = SimpleNamespace(strategy_view=lambda t: [item], ss={}, position=lambda s: None, records=[])
    ctx = SimpleNamespace(strategy=ag, settings=st, orchestrator=None, backtest=svc,
                          cfg=SimpleNamespace(symbols=["BTCUSDT"], scanner=None), market=None, scan=None, link=None)
    code, out = A.strategy_detail(ctx, S01, NOW)
    assert code == 200 and out["backtest_override"]["differs"] is True and out["backtest_override"]["revision"]
    ctx.backtest = None
    assert A.strategy_detail(ctx, S01, NOW)[1]["backtest_override"]["status"] == "UNRATED"


def _bctx(svc, local=True):
    c = SimpleNamespace(backtest=svc, cfg=SimpleNamespace(server=SimpleNamespace(host="127.0.0.1")))
    c.req = {"headers": {"host": "127.0.0.1:8787"}, "peer": "127.0.0.1" if local else "192.168.1.20"}
    return c


def test_override_posts_are_local_only_and_never_touch_live(tmp_path):
    svc, st = _svc(tmp_path)
    before = _snapshot_live(tmp_path, st)
    body = {"strategy_id": S01, "params": {"ap": 20}, "base_revision": _rev(svc)}
    for path in ("/api/backtest/strategy-settings", "/api/backtest/strategy-settings/reset"):
        code, out = run(A.handle(_bctx(svc, local=False), "POST", path, {}, dict(body), NOW))
        assert code == 403 and not (tmp_path / BS.OVERRIDE_FILE).exists()
    code, out = run(A.handle(_bctx(svc), "POST", "/api/backtest/strategy-settings", {}, dict(body), NOW))
    assert code == 200 and out["effective"]["params"]["ap"] == 20
    assert run(A.handle(_bctx(svc), "POST", "/api/backtest/strategy-settings", {}, {"params": {}}, NOW))[0] == 400    # strategy_id
    assert run(A.handle(_bctx(svc), "POST", "/api/backtest/strategy-settings", {}, dict(body), NOW))[0] == 409          # stale revision
    code, out = run(A.handle(_bctx(svc), "POST", "/api/backtest/strategy-settings/reset", {},
                             {"strategy_id": S01, "base_revision": _rev(svc), "params": {}}, NOW))
    assert code == 400                                                                    # reset accepts no other fields
    code, out = run(A.handle(_bctx(svc), "POST", "/api/backtest/strategy-settings/reset", {},
                             {"strategy_id": S01, "base_revision": _rev(svc)}, NOW))
    assert code == 200 and out["differs"] is False
    assert _snapshot_live(tmp_path, st) == before
    nobt = SimpleNamespace(backtest=None, cfg=SimpleNamespace(server=SimpleNamespace(host="127.0.0.1")))
    nobt.req = {"headers": {"host": "127.0.0.1:8787"}, "peer": "127.0.0.1"}
    assert run(A.handle(nobt, "POST", "/api/backtest/strategy-settings", {}, dict(body), NOW))[0] == 503


# ---------------------------------------------------------------------------------------- invariants
def test_s01_s16_class_sources_and_chart_spec_unchanged():
    import strategy_agent.suite.chart_spec as CS
    import strategy_agent.suite.strategies as ST
    src = open(ST.__file__, encoding="utf-8").read()
    seg = {n.name: ast.get_source_segment(src, n) for n in ast.parse(src).body if isinstance(n, ast.ClassDef) and n.name.startswith("S")}
    core = {k: v for k, v in seg.items() if k in {c.__name__ for c in (ST.CLASSES[s] for s in ST.ORDER[:10])}}
    assert len(core) == 10
    assert hashlib.sha256("".join(core[k] for k in sorted(core)).encode()).hexdigest() == \
        "7e07b54c2b150a79407e153c43306d9cdc72f4dccf49155bd0e58f16fd0b0f6f"            # same constant as test_opt004_t26
    assert hashlib.sha256(open(CS.__file__, "rb").read()).hexdigest() == \
        "b58e24d20305a76975e4f5bff8969499bcf968c7ce75be0e32bb58c04b6c60ba"            # chart_spec.py: S20/S21 boş seri kaydı eklendikçe güncellendi (2026-12-07)
    import inspect
    s11_16 = "".join(inspect.getsource(CLASSES[s]) for s in ORDER[10:16])               # measured before the T31 edits (no older constant)
    assert hashlib.sha256(s11_16.encode()).hexdigest() == "5ca97d6c029dae409e025ea6a6da0828c6947fe388cfe2072e9a014d15849505"


def test_optfilters_source_is_not_touched():
    # optfilters.py: no T31 change - version string and defaults are the T18 ones
    # OPT-005 T01 bumped it to 1.3.0 (need()/WARMUP etiketi; filtre mantığı ve varsayılanlar aynı)
    assert OF.VERSION == "optfilters-1.3.0" and OF.MODIFIERS == ("confirm", "stop_mult")


# ---------------------------------------------------------------------------------------- UI (static + node)
def _ui():
    return open(UI, encoding="utf-8").read()


SISTEM_SHA = "b1a9adcdf1201f4dce45f381f422ca741d02222b617b17ee637e24bd980ff08c"          # measured BEFORE the T31 edit
VERI_PANEL_SHA = "90e5240309b8401a1bfe3fc8b71ac3b51c739eeab81f985d42f0323fdc17a2b5"


def test_ui_static_contract():
    t = _ui()
    assert "S01_ALPHATREND" not in t and "S01_" not in t                                 # no strategy-bound code
    for needle in ('data-k="tf"', 'data-of=', "ui_presets", "modifiers", "renderReportSummary", "LIVE_EQUIVALENT_NOT_IMPLEMENTED",
                   "stratFormHtml", "FILTERS_NOT_CONNECTED", "NOT_CONNECTED", "BT override", "H01 rejim: ", "puana/girişe girmez",
                   "/api/backtest/strategy-settings", "parametre yok", "özel ", "canlıdan farklı", "canlıya dön",
                   "Override\\'ı sil", "Strateji ayarı", "Backtest ayarı", "Temel parametreler", "Giriş değiştiricileri"):
        assert needle in t, needle
    assert "optfHtml" not in t and "function renderDForm" in t and t.count("function stratFormHtml(") == 1
    assert t.count("setInterval(") <= 5                                                  # no new polling
    assert "dBtRun" not in t and "'/api/backtest/run'" not in t.split("function renderDBt")[1].split("function condHtml")[0]
    a = t.index('<section id="p-sistem"')
    assert hashlib.sha256(t[a:t.index("</section>", a) + 10].encode()).hexdigest() == SISTEM_SHA
    i = t.index('<div class="panel">\n          <div class="ph"><span class="ttl" style="--c:var(--c-veri)"><i></i>Veri Ajan')
    assert hashlib.sha256(t[i:t.index("</div>\n    </div>", i)].encode()).hexdigest() == VERI_PANEL_SHA
    assert "api_key" not in t.split("function renderReportSummary")[1].split("function loadRpAr")[0]


@pytest.mark.skipif(shutil.which("node") is None, reason="node yok")
def test_ui_script_syntax_check(tmp_path):
    blocks = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", _ui(), re.S)
    assert blocks
    for i, b in enumerate(blocks):
        f = tmp_path / f"b{i}.js"
        f.write_text(b, encoding="utf-8")
        r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True, encoding="utf-8")
        assert r.returncode == 0, r.stderr[:500]


HARNESS = r"""
const fs=require('fs');
const data=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));
function unesc(s){return s.replace(/&quot;/g,'"').replace(/&#39;/g,"'").replace(/&lt;/g,'<').replace(/&gt;/g,'>').replace(/&amp;/g,'&')}
function parse(html){const out=[],re=/<(input|button|select)\b([^>]*)>/g;let m;
  while((m=re.exec(html))){const tag=m[1],at={};const ar=/([\w-]+)(?:="([^"]*)")?/g;let a;while((a=ar.exec(m[2]))){at[a[1]]=a[2]===undefined?true:unesc(a[2])}
    if(!(at['data-k']==='tf'||at['data-k']==='p'||at['data-of']!==undefined))continue;
    const g=at['data-k']==='tf'?'tf':(at['data-of']!==undefined?'of':'p');
    const k=g==='of'?at['data-ok']:(g==='p'?at['data-p']:'tf');
    let kind,on=null,v=null;
    if(tag==='input'&&at.type==='checkbox'){kind='check';on=at.checked===true}
    else if(tag==='button'){kind='chip';on=at['aria-pressed']==='true';v=at['data-v']}
    else if(tag==='select'){kind='val';const rest=html.slice(re.lastIndex),end=rest.indexOf('</select>'),body=rest.slice(0,end);
      const s=/<option value="([^"]*)" selected>/.exec(body);v=s?unesc(s[1]):null}
    else{kind='val';v=at.value===undefined?'':at.value}
    out.push({g:g,id:at['data-of']!==undefined?at['data-of']:null,k:k,t:at['data-t']||null,kind:kind,on:on,v:v})}
  return out}
const res={};
for(const sid of Object.keys(data.schemas)){const d=data.schemas[sid],cases=data.entries[sid],r={};
  r.cases=cases.map(function(e){const base=sfCanon(d,e),html=stratFormHtml(d,e,'live'),m=sfFromControls(d,base,parse(html));
    const html2=stratFormHtml(d,e,'bt',base);
    return {round:JSON.stringify(m)===JSON.stringify(base),cnt:sfCntText(d,base),html_len:html.length,
      has_range:html.indexOf('type="range"')>=0,not_connected:html.indexOf('NOT_CONNECTED')>=0,no_params:html.indexOf('parametre yok')>=0,
      tf_chips:(html.match(/data-k="tf"/g)||[]).length,tf_disabled:(html.match(/data-k="tf"[^>]*disabled/g)||[]).length,
      htf_chips:(html.match(/data-ok="htf_minutes"/g)||[]).length,custom:(html.match(/özel \d+ dk/g)||[]),
      bt_tf_disabled:(html2.match(/data-k="tf"[^>]*disabled/g)||[]).length,bt_has_diff:html2.indexOf('canlıdan farklı')>=0,
      counts:sfCounts(d,base),mods:html.indexOf('Giriş değiştiricileri')>=0,sugg_first:html.indexOf('ÖNERİLEN')>=0,
      details:html.indexOf('<details>')>=0}});
  res[sid]=r}
// mutation: a changed control produces a different model; revert path / diff
const d1=data.schemas[data.mut.sid],e1=data.entries[data.mut.sid][0],b1=sfCanon(d1,e1),c1=parse(stratFormHtml(d1,e1,'live'));
const pi=c1.findIndex(function(c){return c.g==='p'&&c.kind==='val'&&c.t==='int'});c1[pi].v=String(parseInt(c1[pi].v,10)+1);
const m1=sfFromControls(d1,b1,c1);
res.mut={changed:JSON.stringify(m1)!==JSON.stringify(b1),key:c1[pi].k,after:m1.params[c1[pi].k],before:b1.params[c1[pi].k],
  diff:sfDiff(d1,b1,m1).map(function(x){return x.path}),bt_html_diff:stratFormHtml(d1,m1,'bt',b1).indexOf('canlıya dön')>=0};
const fi=c1.findIndex(function(c){return c.g==='of'&&c.k==='enabled'});c1[pi].v=String(b1.params[c1[pi].k]);c1[fi].on=true;
const m2=sfFromControls(d1,b1,c1);res.mut.count_on=sfCntText(d1,m2);res.mut.str_to_num=typeof m1.params[c1[pi].k];
// preset custom value stays untouched
const dh=data.schemas[data.preset.sid],eh=data.preset.entry,bh=sfCanon(dh,eh),hh=stratFormHtml(dh,eh,'live');
res.preset={round:JSON.stringify(sfFromControls(dh,bh,parse(hh)))===JSON.stringify(bh),custom:(hh.match(/özel \d+ dk/g)||[]),val:bh.opt_filters.htf_trend.htf_minutes};
console.log(JSON.stringify(res));
"""


def _js_region():
    t = _ui()
    esc_fn = re.search(r"^function esc\(s\)\{.*\}$", t, re.M).group(0)
    a = t.index("const SF_LBL=")
    b = t.index("/* ---- live tab ---- */")
    return esc_fn + "\n" + t[a:b]


@pytest.mark.skipif(shutil.which("node") is None, reason="node yok")
def test_generic_form_roundtrip_is_not_dirty_for_every_strategy_and_counts(tmp_path):
    region = _js_region()
    assert "S01_" not in region and not re.search(r"S\d\d_", region)                      # not keyed to a strategy id
    st = SettingsStore(None, SYMS)
    schemas, entries = {}, {}
    for sid in ORDER:
        schemas[sid] = json.loads(json.dumps(describe(sid), default=str))
        e0 = st.get(sid)
        e1 = copy.deepcopy(e0)                                                           # partial saved filter (like the real file)
        e1["opt_filters"] = {"adx_min": {"enabled": True, "min": 25, "period": 14}, "regression": {"enabled": True}}
        entries[sid] = [e0, e1]
    entry_h = copy.deepcopy(st.get(S01))
    entry_h["opt_filters"] = {"htf_trend": {"enabled": True, "htf_minutes": 90}}
    data = {"schemas": schemas, "entries": entries, "mut": {"sid": S01}, "preset": {"sid": S01, "entry": entry_h}}
    jf, df = tmp_path / "h.js", tmp_path / "d.json"
    jf.write_text(region + "\n" + HARNESS, encoding="utf-8")
    df.write_text(json.dumps(data), encoding="utf-8")
    r = subprocess.run(["node", str(jf), str(df)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr[:800]
    res = json.loads(r.stdout)
    for sid in ORDER:
        c0, c1 = res[sid]["cases"]
        assert c0["round"] and c1["round"], sid                                          # untouched form == orig (dirty=false)
        assert c0["tf_chips"] == len(describe(sid)["timeframes"]) and c0["mods"]
        if CLASSES[sid].PARAMS == {}:
            assert c0["no_params"], sid
        if len(CLASSES[sid].tfs) == 1:
            assert c0["tf_disabled"] == 1 and c0["tf_chips"] == 1, sid                    # one passive chip, nothing invented
        assert c0["bt_tf_disabled"] == c0["tf_chips"]                                    # bt tab: time frame locked
        if getattr(CLASSES[sid], "bar_driven", True):
            assert c0["cnt"] == f"Aktif: 0 / {len(OF.CATALOG) - 2} filtre · değiştirici 0 / 2", (sid, c0["cnt"])
            assert c0["counts"]["N"] == len(OF.CATALOG) - 2 and c0["counts"]["M"] == 2
            assert c1["counts"]["n"] == 2 and c1["cnt"].startswith("Aktif: 2 / ")
            assert not c0["not_connected"] and c0["details"]
        else:
            assert c0["not_connected"] and "UNRATED: FILTERS_NOT_CONNECTED" in c0["cnt"] and c0["counts"] is None
    assert res[S01]["cases"][0]["has_range"] and res[S01]["cases"][0]["sugg_first"]
    m = res["mut"]
    assert m["changed"] and m["after"] == m["before"] + 1 and m["diff"] == ["params." + m["key"]] and m["bt_html_diff"]
    assert m["count_on"].startswith("Aktif: 1 / ") and m["str_to_num"] == "number"          # slider/number string -> number
    assert res["preset"]["round"] and res["preset"]["custom"] == ["özel 90 dk"] * 1 and res["preset"]["val"] == 90


def test_override_allowed_through_tailscale_for_listed_login_only(tmp_path):
    svc, st = _svc(tmp_path)
    ts = {"host": "laptop.tail1234.ts.net", "origin": "https://laptop.tail1234.ts.net",
          "tailscale-user-login": "memo@gmail.com"}

    def tctx(logins):
        c = SimpleNamespace(backtest=svc, cfg=SimpleNamespace(server=SimpleNamespace(host="127.0.0.1"),
                                                              remote_control=SimpleNamespace(tailscale_logins=logins)))
        c.req = {"headers": dict(ts), "peer": "127.0.0.1"}
        return c
    body = {"strategy_id": S01, "params": {"ap": 21}, "base_revision": _rev(svc)}
    code, out = run(A.handle(tctx([]), "POST", "/api/backtest/strategy-settings", {}, dict(body), NOW))
    assert code == 403 and out["code"] == "REMOTE_NOT_ALLOWED" and "memo@gmail.com" in out["error"]
    code, out = run(A.handle(tctx(["memo@gmail.com"]), "POST", "/api/backtest/strategy-settings", {}, dict(body), NOW))
    assert code == 200 and out["effective"]["params"]["ap"] == 21
