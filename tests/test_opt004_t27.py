"""OPT-004 T27 - strategy config cohorts: settings change history, entry snapshot fields, memobot/cohorts.py,
strategy_perf group fields, API (config_history + /cohorts), daily report section.

ALL cycles / records below are SYNTHETIC TEST FIXTURES; nothing is read from the real database or sent anywhere."""
import ast
import copy
import hashlib
import json
from datetime import date
from types import SimpleNamespace

import pytest

from coordinator.scoring import config_version
from memobot import api as A
from memobot import cohorts as CO
from memobot import strategy_perf as SP
from reports import daily as D
from strategy_agent.suite import settings as SET
from strategy_agent.suite.settings import SettingsStore
from strategy_agent.suite.strategies import CLASSES
from tests.test_reports import cyc, ctx_with, F, T, DAY

S02 = "S02_EMA_TREND"
S04 = "S04_DONCHIAN"
SYMS = ["BTCUSDT", "ETHUSDT"]


def store(tmp_path):
    return SettingsStore(str(tmp_path / "s.json"), SYMS)


def hist_path(tmp_path):
    return tmp_path / "strategy_settings_history.jsonl"


def lines(tmp_path):
    p = hist_path(tmp_path)
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()] if p.exists() else []


# ------------------------------------------------------------------------------------------ settings: hash + history
def test_config_hash_behaviour_and_history_for_non_hash_changes(tmp_path):
    st = store(tmp_path)
    h0 = config_version(st.get(S02))
    ok, err, e = st.update(S02, {"params": {"ema_fast": 21}})
    assert ok and config_version(e) != h0                                   # param change -> new hash
    h1 = config_version(e)
    ok, _, e = st.update(S02, {"opt_filters": {"adx_min": {"enabled": False, "min": 20}}})
    assert ok and config_version(e) == h1                                   # filter OFF -> hash unchanged
    ok, _, e = st.update(S02, {"symbols": ["BTCUSDT"]})
    assert ok and config_version(e) == h1                                   # symbols not in the hash
    ok, _, e = st.update(S02, {"active": not e["active"]})
    assert ok and config_version(e) == h1                                   # active not in the hash
    recs = [r for r in st.history(S02) if r["kind"] != "BASELINE"]
    assert [r["kind"] for r in recs] == ["PARAMS", "FILTERS", "SYMBOLS", "ACTIVE"]
    assert recs[0]["old_config_hash"] == h0 and recs[0]["new_config_hash"] == h1
    for r in recs[1:]:
        assert r["old_config_hash"] == r["new_config_hash"] == h1           # recorded although the hash did not move
    ok, _, e = st.update(S02, {"opt_filters": {"adx_min": {"enabled": True, "min": 20}}})
    assert ok and config_version(e) != h1                                   # filter ON -> new hash


def test_history_record_content_chain_and_baseline_once(tmp_path):
    st = store(tmp_path)
    base = [r for r in lines(tmp_path) if r["kind"] == "BASELINE"]
    assert len(base) == len(CLASSES) and all(r["prior_history"] == "UNKNOWN" and r["changes"] == [] for r in base)
    assert base[0]["prev_record_hash"] is None
    ok, _, _ = st.update(S02, {"params": {"ema_fast": 22}, "hours": {"mode": "CUSTOM", "timezone": "Europe/Istanbul",
                                                                    "days": [0, 1], "start": "08:00", "end": "18:00"}})
    assert ok
    r = st.history(S02)[-1]
    assert r["kind"] == "MULTI" and r["sid"] == S02 and r["settings_version"] == st.version and r["code_version"] == "1.0.0"
    fields = {c["field"]: (c["old"], c["new"]) for c in r["changes"]}
    assert fields["params.ema_fast"] == (20, 22) and fields["hours.mode"] == ("24_7", "CUSTOM") and r["at_ms"] > 0
    assert SET.verify_chain(lines(tmp_path))["ok"]
    n = len(lines(tmp_path))
    store(tmp_path)                                                         # re-open: no second BASELINE
    assert len(lines(tmp_path)) == n and len([x for x in lines(tmp_path) if x["sid"] == S02 and x["kind"] == "BASELINE"]) == 1
    st2 = store(tmp_path)
    tf = next(t for t in CLASSES[S02].tfs if t != st2.get(S02)["timeframe"])
    ok, _, _ = st2.update(S02, {"timeframe": tf})
    assert ok and st2.history(S02)[-1]["kind"] == "TIMEFRAME" and st2.history(S02)[-1]["changes"][0]["new"] == tf
    assert SET.verify_chain(lines(tmp_path))["ok"]
    rows = lines(tmp_path)
    rows[len(rows) // 2]["sid"] = "TAMPERED"
    assert not SET.verify_chain(rows)["ok"]


def test_invalid_patch_writes_no_record_and_write_failure_does_not_break_save(tmp_path):
    st = store(tmp_path)
    n = len(lines(tmp_path))
    ok, err, _ = st.update(S02, {"params": {"ema_fast": 9999}})
    assert not ok and err and len(lines(tmp_path)) == n
    ok, err, _ = st.update(S02, {"symbols": ["NOPEUSDT"]})
    assert not ok and len(lines(tmp_path)) == n
    ok, _, _ = st.update(S02, {"params": {"ema_fast": 20}})                 # no change -> no record
    assert ok and len(lines(tmp_path)) == n
    st.history_path = str(tmp_path)                                         # a directory: appending must fail
    ok, _, e = st.update(S02, {"params": {"ema_fast": 33}})
    assert ok and e["params"]["ema_fast"] == 33
    assert SettingsStore(str(tmp_path / "s.json"), SYMS).get(S02)["params"]["ema_fast"] == 33     # saved on disk


def test_bulk_records_and_values_unchanged(tmp_path):
    st = store(tmp_path)
    before = {s: copy.deepcopy(e) for s, e in st.all().items()}
    st.set_active_all(False)
    after = st.all()
    changed = [s for s in before if before[s]["active"]]
    bulk = [r for r in lines(tmp_path) if r["kind"] == "BULK"]
    assert sorted(r["sid"] for r in bulk) == sorted(changed)
    for s in before:                                                        # only `active` moved
        assert {k: v for k, v in after[s].items() if k != "active"} == {k: v for k, v in before[s].items() if k != "active"}
    assert all(r["old_config_hash"] == r["new_config_hash"] for r in bulk)
    assert st.history(S02, limit=1)[-1]["sid"] == S02 and SET.verify_chain(lines(tmp_path))["ok"]


# ------------------------------------------------------------------------------------------ orchestrator snapshot (K1)
def test_strategy_config_snapshot_has_new_fields_and_no_model_fields():
    from orchestrator.orchestrator import Orchestrator
    entry = {"timeframe": "15m", "params": {"ema_fast": 20}, "hours": {"mode": "24_7"},
             "opt_filters": {"adx_min": {"enabled": True, "min": 20}, "rsi_band": {"enabled": False}}}
    fake = SimpleNamespace(strategy=SimpleNamespace(settings=SimpleNamespace(get=lambda sid: entry)), mode="BINANCE_DEMO")
    snap = Orchestrator.strategy_config_snapshot(fake, S02, "BTCUSDT")
    assert snap["snapshot_schema"] == "cfg-2" and snap["opt_filters_enabled"] == ["adx_min"]
    assert snap["config_hash"] == config_version(entry) and snap["code_version"] == "1.0.0"
    assert not any("model" in k for k in snap)                              # K1: model fields stay NOT_RECORDED
    off = SimpleNamespace(strategy=SimpleNamespace(settings=SimpleNamespace(get=lambda sid: {**entry, "opt_filters": {}})), mode="X")
    assert Orchestrator.strategy_config_snapshot(off, S02)["opt_filters_enabled"] == []


# ------------------------------------------------------------------------------------------ cohorts: fixtures
def mk_cfg(tf="15m", params=None, hours=None, schema="cfg-2", en=(), **extra):
    params = params if params is not None else {"ema_fast": 20}
    hours = hours or {"mode": "24_7"}
    h = config_version({"timeframe": tf, "params": params, "hours": hours})
    cfg = {"market": "BINANCE_USDM_PERP", "timeframe": tf, "params": params, "hours": hours, "config_hash": h,
           "code_version": "1.0.0", **extra}
    if schema:
        cfg["snapshot_schema"] = schema
        cfg["opt_filters_enabled"] = list(en)
    return cfg


def cy(i, cfg=None, net=1.0, sid=S02, **kw):
    base = dict(strategy_id=sid, net_pnl_usdt=net, realized_pnl_usdt=(net or 0) + 0.1, r_multiple=net,
                closed_ms=F + 7_200_000 + i * 1000, outcome="WIN" if (net or 0) > 0 else "LOSS",
                signed_commission_usdt=-0.1, funding_net_usdt=0.0)
    if cfg is not None:
        base["strategy_version"] = f"{cfg.get('code_version')}+{cfg['config_hash']}"
        base["entry_snapshot"] = {"signal_score": 70, "strategy_config": cfg}
    base.update(kw)
    return cyc(i, **base)


# ------------------------------------------------------------------------------------------ cohorts: provenance + hash
def test_provenance_classes_and_hash_verification():
    c = mk_cfg()
    co = CO.cohort_of(cy(1, c))
    assert (co["provenance"], co["hash_check"]) == ("FROZEN", "VERIFIED") and co["key"] == f"{S02}|1.0.0|{c['config_hash']}|BINANCE_USDM_PERP"
    # cfg-1 snapshot (no schema): a match verifies, a difference only proves nothing
    assert CO.cohort_of(cy(2, mk_cfg(schema=None)))["hash_check"] == "VERIFIED"
    old = mk_cfg(schema=None)
    old["config_hash"] = "0" * 12
    x = CO.cohort_of(cy(3, old, strategy_version="1.0.0+" + "0" * 12))
    assert x["hash_check"] == "UNVERIFIABLE" and x["hash_check_reason"] == "OPT_FILTERS_NOT_RECORDED_IN_CFG1"
    # cfg-2: tampered params -> MISMATCH, record is not corrected
    bad = mk_cfg()
    bad["params"] = {"ema_fast": 99}
    row = cy(4, bad)
    snap_before = json.dumps(row, sort_keys=True)
    assert CO.cohort_of(row)["hash_check"] == "MISMATCH" and json.dumps(row, sort_keys=True) == snap_before
    # filters enabled -> their params are not recorded -> UNVERIFIABLE
    assert CO.cohort_of(cy(5, mk_cfg(en=["adx_min"])))["hash_check"] == "UNVERIFIABLE"
    # version key disagrees with the frozen hash
    assert CO.cohort_of(cy(6, c, strategy_version="1.0.0+" + "a" * 12))["hash_check"] == "MISMATCH"
    # no frozen config, version key present -> RECOVERED
    r = CO.cohort_of(cy(7, None, strategy_version="1.0.0+" + "b" * 12))
    assert (r["provenance"], r["config_hash"], r["code_version"], r["hash_check"]) == ("RECOVERED", "b" * 12, "1.0.0", "UNVERIFIABLE")
    rd = CO.cohort_of(cy(8, None, strategy_version=None), {"strategy_version": "1.0.0+" + "c" * 12, "timeframe": "5m"})
    assert rd["provenance"] == "RECOVERED" and rd["timeframe"] == "5m"
    lg = CO.cohort_of(cy(9, None, strategy_version="1.0.0"))
    assert (lg["provenance"], lg["config_hash"]) == ("LEGACY", "LEGACY")
    un = CO.cohort_of(cy(10, None, strategy_version=None))
    assert (un["provenance"], un["config_hash"], un["code_version"]) == ("UNKNOWN", "UNKNOWN", "UNKNOWN")


def test_separate_cohorts_and_mixed_total_never_active():
    a, b, c = mk_cfg(), mk_cfg(tf="5m"), mk_cfg(params={"ema_fast": 25})
    d = mk_cfg(en=["adx_min"])                                              # filter ON -> the real hash differs
    d["config_hash"] = config_version({"timeframe": "15m", "params": {"ema_fast": 20}, "hours": {"mode": "24_7"},
                                       "opt_filters": {"adx_min": {"enabled": True, "min": 20}}})
    assert d["config_hash"] != a["config_hash"]
    rows = [cy(1, a), cy(2, a), cy(3, b), cy(4, c), cy(5, d), cy(6, None, strategy_version=None)]
    out = CO.build_cohorts(rows, S02, {"strategy_version": f"1.0.0+{a['config_hash']}"})
    keys = {x["config_hash"] for x in out["cohorts"]}
    assert keys == {a["config_hash"], b["config_hash"], c["config_hash"], d["config_hash"], "UNKNOWN"}
    by = {x["config_hash"]: x for x in out["cohorts"]}
    assert by[a["config_hash"]]["metrics"]["n"] == 2 and by[a["config_hash"]]["active_config"] and by[a["config_hash"]]["badge"] == "ACTIVE"
    assert by[b["config_hash"]]["badge"] == "OLD" and by["UNKNOWN"]["badge"] == "UNKNOWN" and not by["UNKNOWN"]["active_config"]
    assert out["mixed_total"]["title"] == "Tüm config'ler (karışık)" and out["mixed_total"]["active_config"] is False
    assert out["mixed_total"]["badge"] == "MIXED" and out["mixed_total"]["metrics"]["n"] == 6 and "aktif config performansı değildir" in out["mixed_total"]["note"]
    sel = CO.build_cohorts(rows, S02, {"strategy_version": f"1.0.0+{a['config_hash']}"}, configs=[b["config_hash"], c["config_hash"]])
    assert {x["config_hash"] for x in sel["cohorts"]} == {b["config_hash"], c["config_hash"]} and sel["mixed_total"]["metrics"]["n"] == 2
    # other strategy / manual cycles never enter
    rows2 = rows + [cy(7, a, sid=S04), cy(8, a, origin="MANUAL")]
    assert CO.build_cohorts(rows2, S02, None)["mixed_total"]["metrics"]["n"] == 6


def test_active_label_needs_reliable_provenance_and_no_mismatch():
    a = mk_cfg()
    cur = {"strategy_version": f"1.0.0+{a['config_hash']}"}
    legacy = CO.build_cohorts([cy(1, None, strategy_version="1.0.0")], S02, {"strategy_version": "1.0.0+" + "0" * 12})
    assert not legacy["cohorts"][0]["active_config"]
    bad = mk_cfg()
    bad["params"] = {"ema_fast": 98}                                        # stored hash no longer matches the fields
    o = CO.build_cohorts([cy(2, bad)], S02, {"strategy_version": f"1.0.0+{bad['config_hash']}"})["cohorts"][0]
    assert o["is_current"] and o["hash_check"] == "MISMATCH" and not o["active_config"] and o["badge"] == "HASH_MISMATCH"
    rec = CO.build_cohorts([cy(3, None, strategy_version=cur["strategy_version"])], S02, cur)["cohorts"][0]
    assert rec["provenance"] == "RECOVERED" and rec["active_config"]
    # code version is part of the key
    other = CO.build_cohorts([cy(4, a)], S02, {"code_version": "2.0.0", "config_hash": a["config_hash"]})["cohorts"][0]
    assert not other["is_current"]


def test_trailing_and_models_are_attributes_not_key():
    a = mk_cfg()
    r1, r2 = cy(1, a), cy(2, a)
    r1["entry_snapshot"]["trailing"] = "ATR"
    r2["entry_snapshot"]["trailing"] = "PERCENT"
    out = CO.build_cohorts([r1, r2], S02, None)
    assert len(out["cohorts"]) == 1 and "MIXED_TRAILING" in out["cohorts"][0]["warnings"]
    assert out["cohorts"][0]["models"] == ["NOT_RECORDED"] and "MIXED_MODELS" not in out["cohorts"][0]["warnings"]
    r3 = cy(3, a)
    r3["entry_snapshot"]["strategy_config"] = {**a, "model_versions": {"SM13": "1.0.0"}}
    m = CO.build_cohorts([cy(4, a), r3], S02, None)["cohorts"][0]
    assert "MIXED_MODELS" in m["warnings"]


# ------------------------------------------------------------------------------------------ metrics
def test_metrics_values_incomplete_costs_duration_and_mfe_unrated():
    a = mk_cfg()
    nets = [10.0, -4.0, 2.0]
    rows = [cy(i + 1, a, net=n, closed_ms=F + 7_200_000 + i * 60_000, opened_ms=F + 3_600_000) for i, n in enumerate(nets)]
    rows.append(cy(9, a, net=None, reconciliation="PARTIAL", signed_commission_usdt=None, funding_net_usdt=None,
                   missing=["INCOME"], rating_status="UNRATED_INCOMPLETE_RECONCILIATION", r_multiple=None))
    rows.append(cy(10, a, status="OPEN", closed_ms=None, net_pnl_usdt=None))
    m = CO.cohort_metrics(rows)
    assert m["n"] == 4 and m["open_n"] == 1 and m["net_complete_n"] == 3 and m["net_incomplete_n"] == 1
    assert m["net_pnl_usdt"] == pytest.approx(8.0) and m["profit_factor"] == pytest.approx(3.0)
    assert m["expectancy_usdt"] == pytest.approx(8 / 3) and m["win_rate"] == pytest.approx(2 / 3)
    assert m["expectancy_r"] == pytest.approx(8 / 3) and m["max_drawdown_usdt"] == pytest.approx(-4.0)
    assert m["commission_usdt"] == pytest.approx(-0.3) and m["commission_missing_n"] == 1     # missing cost is not zero
    assert m["funding_usdt"] == pytest.approx(0.0) and m["funding_missing_n"] == 1
    assert 60 < m["avg_duration_min"] < 62
    assert m["mfe_mae"]["status"] == "UNRATED" and m["mfe_mae"]["reason"] == "MFE_REQUIRES_CANDLES"
    assert m["status"] == "INSUFFICIENT_SAMPLE" and m["sample"] == {"n": 4, "required": 20, "remaining": 16}
    ex = CO.cohort_metrics(rows, {"c1": {"mfe_r": 2.0, "mae_r": -0.5}, "c2": {"mfe_r": 1.0, "mae_r": -1.0}})
    assert ex["mfe_mae"]["status"] == "PARTIAL" and ex["mfe_mae"]["mfe_r"] == pytest.approx(1.5) and ex["mfe_mae"]["n"] == 2
    none = CO.cohort_metrics([], None)
    assert none["n"] == 0 and none["net_pnl_usdt"] is None and none["win_rate"] is None and none["status"] == "INSUFFICIENT_SAMPLE"


def test_sample_threshold_is_twenty():
    a = mk_cfg()
    assert CO.cohort_metrics([cy(i, a) for i in range(19)])["status"] == "INSUFFICIENT_SAMPLE"
    assert CO.cohort_metrics([cy(i, a) for i in range(20)])["status"] == "OK"


def test_config_timeline_flattens_history(tmp_path):
    st = store(tmp_path)
    st.update(S02, {"params": {"ema_fast": 24}})
    st.update(S02, {"symbols": ["BTCUSDT"]})
    tl = CO.config_timeline(st.history(S02))
    assert next(r for r in tl if r["field"] == "symbols")["hash_changed"] is False
    assert any(r["field"] == "params.ema_fast" and (r["old"], r["new"]) == (20, 24) and r["hash_changed"] for r in tl)
    assert any(r["kind"] == "BASELINE" and r["prior_history"] == "UNKNOWN" for r in tl)
    assert CO.config_timeline(st.history(S02), from_ms=2 ** 60) == []


# ------------------------------------------------------------------------------------------ strategy_perf
def _strategies(cfg):
    return [{"strategy_id": S02, "name": "EMA", "number": 2, "active": True, "version": f"1.0.0+{cfg['config_hash']}",
             "timeframe": cfg["timeframe"], "symbols": ["BTCUSDT"], "params": cfg["params"], "hours": cfg["hours"]}]


def test_strategy_perf_group_fields_and_active_label():
    a, b = mk_cfg(), mk_cfg(tf="5m")
    rows = [cy(1, a), cy(2, a), cy(3, b), cy(4, None, strategy_version="1.0.0+" + "d" * 12)]
    before = json.dumps(rows, sort_keys=True)
    out = SP.performance(rows, _strategies(a), {}, T)
    assert json.dumps(rows, sort_keys=True) == before                       # cycles not touched
    g = {x["strategy_version"]: x for x in out["cards"][0]["groups"]}
    cur = g[f"1.0.0+{a['config_hash']}"]
    assert cur["is_current"] and cur["active_config"] and (cur["cohort_provenance"], cur["config_hash_check"]) == ("FROZEN", "VERIFIED")
    assert not g[f"1.0.0+{b['config_hash']}"]["active_config"]
    rec = g["1.0.0+" + "d" * 12]
    assert rec["cohort_provenance"] == "RECOVERED" and not rec["active_config"]
    for k in ("opened_trades", "scoreable_trades", "status", "performance_score", "timeframe", "config_source"):   # old fields stay
        assert k in cur
    legacy = SP.performance([cy(5, None, strategy_version="1.0.0+" + "e" * 12)], _strategies(mk_cfg(params={"ema_fast": 40})), {}, T)
    gl = {x["strategy_version"]: x for x in legacy["cards"][0]["groups"]}
    empty = [x for x in gl.values() if x["is_current"]][0]
    assert empty["opened_trades"] == 0 and empty["active_config"] is False and empty["cohort_provenance"] is None


# ------------------------------------------------------------------------------------------ API
def _ctx(tmp_path, cycles, st=None):
    st = st or store(tmp_path)
    ctx = ctx_with(cycles, orch=False)
    ctx.settings, ctx.orchestrator = st, None
    return ctx


def test_api_cohorts_filter_and_validation(tmp_path):
    st = store(tmp_path)
    cur = config_version(st.get(S02))
    ent = st.get(S02)
    a = mk_cfg(tf=ent["timeframe"], params=ent["params"], hours=ent["hours"])
    assert a["config_hash"] == cur
    b = mk_cfg(tf="5m")
    ctx = _ctx(tmp_path, [cy(1, a), cy(2, b), cy(3, b)], st)
    code, out = A.strategy_cohorts(ctx, S02, {}, T)
    assert code == 200 and out["schema"] == "T27.v1" and len(out["cohorts"]) == 2 and out["mixed_total"]["metrics"]["n"] == 3
    assert out["cohorts"][0]["config_hash"] == cur and out["cohorts"][0]["active_config"]
    for x in out["cohorts"]:
        assert x["metrics"]["mfe_mae"]["status"] == "UNRATED" and x["metrics"]["mfe_mae"]["reason"] == "MFE_REQUIRES_CANDLES"   # K4
    _, f1 = A.strategy_cohorts(ctx, S02, {"config": [b["config_hash"]]}, T)
    assert [x["config_hash"] for x in f1["cohorts"]] == [b["config_hash"]] and f1["mixed_total"]["metrics"]["n"] == 2
    _, f2 = A.strategy_cohorts(ctx, S02, {"config": [f"{a['config_hash']},{b['config_hash']}"], "from": ["2026-11-28"], "to": ["2026-11-28"]}, T)
    assert len(f2["cohorts"]) == 2
    _, f3 = A.strategy_cohorts(ctx, S02, {"from": ["2026-11-29"]}, T)
    assert f3["cohorts"] == [] and f3["mixed_total"]["metrics"]["n"] == 0
    assert A.strategy_cohorts(ctx, S02, {"config": ["zz"]}, T)[0] == 400
    assert A.strategy_cohorts(ctx, "NOPE", {}, T)[0] == 404
    with pytest.raises(ValueError):
        A.strategy_cohorts(ctx, S02, {"from": ["bad"]}, T)
    assert out["available_configs"] and out["available_configs"][0]["config_hash"]
    noledger = SimpleNamespace(link=None, orchestrator=None, settings=st)
    assert A.strategy_cohorts(noledger, S02, {}, T)[1]["ledger_note"]


def test_api_strategy_detail_has_config_history_last_50(tmp_path):
    st = store(tmp_path)
    for i in range(60):
        st.update(S02, {"params": {"ema_fast": 20 + (i % 2) + 1}})
    item = {"strategy_id": S02, "settings": {"symbols": ["BTCUSDT"]}}
    ag = SimpleNamespace(strategy_view=lambda t: [item], ss={}, position=lambda s: None, records=[])
    ctx = SimpleNamespace(strategy=ag, settings=st, orchestrator=None, backtest=None,
                          cfg=SimpleNamespace(symbols=["BTCUSDT"], scanner=None), market=None, scan=None, link=None)
    code, out = A.strategy_detail(ctx, S02, 1_800_000_000_000)
    ch = out["config_history"]
    assert code == 200 and ch["status"] == "OK" and len(ch["records"]) == 50 and ch["total"] >= 61
    assert ch["records"][0]["at_ms"] >= ch["records"][-1]["at_ms"] and ch["timeline"]
    ctx.settings = SimpleNamespace(version=1)                                # no history support -> UNRATED, page still works
    assert A.strategy_detail(ctx, S02, 1_800_000_000_000)[1]["config_history"]["status"] == "UNRATED"


# ------------------------------------------------------------------------------------------ old records untouched
def test_old_entry_snapshot_and_decision_records_are_not_changed():
    from strategy_agent.store import StrategyStore
    old_cfg = {"market": "BINANCE_USDM_PERP", "order_env": "BINANCE_DEMO", "symbol": "BTCUSDT", "timeframe": "15m",
               "params": {"ema_fast": 20}, "hours": {"mode": "24_7"}, "config_hash": "0123456789ab", "code_version": "1.0.0"}
    rows = [cy(1, old_cfg), cy(2, None, strategy_version="1.0.0")]
    st = StrategyStore()
    st.put("decision_snapshot", {"record_id": "d1", "at_ms": F, "ref_id": "sig1", "decision": {"strategy_id": S02}, "scores": {}})
    snap_before = json.dumps(st.by_ref("decision_snapshot", "sig1", 1), sort_keys=True)
    before = json.dumps(rows, sort_keys=True)
    CO.build_cohorts(rows, S02, None, recover=lambda c: None)
    SP.performance(rows, _strategies(mk_cfg()), {}, T)
    assert json.dumps(rows, sort_keys=True) == before
    assert json.dumps(st.by_ref("decision_snapshot", "sig1", 1), sort_keys=True) == snap_before
    assert "snapshot_schema" not in rows[0]["entry_snapshot"]["strategy_config"]


# ------------------------------------------------------------------------------------------ daily
def _daily(tmp_path, cycles):
    st = store(tmp_path)
    ent = st.get(S02)
    a = mk_cfg(tf=ent["timeframe"], params=ent["params"], hours=ent["hours"])
    rows = [cy(i + 1, a, net=n) for i, n in enumerate([1.0, -0.5, 2.0])] + [cy(9, mk_cfg(tf="5m"), net=0.5)] + list(cycles)
    ctx = _ctx(tmp_path, rows, st)
    st.update(S02, {"symbols": ["BTCUSDT"]})                                 # a settings change; not today (real clock) -> see below
    strategies = SP.strategies_from_registry(st, SP.version_key_fn(None, st))
    perf = lambda: SP.performance(rows, strategies, {}, T)                    # noqa: E731
    return ctx, rows, perf, a, st


def test_daily_has_cohorts_active_config_changes_and_keeps_all_versions_window(tmp_path):
    ctx, rows, perf, a, st = _daily(tmp_path, [])
    body, md, _, _ = D.build(ctx, DAY, T + 1000, perf_fn=perf)
    s = next(x for x in body["strategies"] if x["strategy_id"] == S02)
    assert s["active_config"]["config_hash"] == a["config_hash"] and s["active_config"]["active_label"] is True
    assert s["active_config"]["provenance"] == "FROZEN" and s["active_config"]["params"] == st.get(S02)["params"]
    assert s["config_changes_today"] == []                                   # the change above happened "now", not on 2026-11-28
    c30, call = s["cohorts"]["last30"], s["cohorts"]["all_time"]
    assert len(c30["cohorts"]) == 2 and len(call["cohorts"]) == 2
    top = c30["cohorts"][0]
    assert top["config_hash"] == a["config_hash"] and top["metrics"]["n"] == 3 and top["badge"] == "ACTIVE"
    assert top["metrics"]["mfe_mae"]["status"] in ("OK", "PARTIAL", "UNRATED") and top["metrics"]["status"] == "INSUFFICIENT_SAMPLE"
    assert c30["mixed_total"]["title"] == "Tüm config'ler (karışık)"
    assert "#### Config cohort'ları" in md and "Tüm config'ler (karışık)" in md and "INSUFFICIENT_SAMPLE" in md
    assert "Pencere (tüm sürümler)" in md and "karışık config, aktif config performansı değildir" in md
    assert s["windows"][30] == D.window_stats(rows, S02, None, T - 30 * D.DAY_MS, T)           # old window unchanged
    json.dumps(body, default=str)


def test_daily_config_changes_today_and_section_failure_is_isolated(tmp_path, monkeypatch):
    ctx, rows, perf, a, st = _daily(tmp_path, [])
    now = int(__import__("time").time() * 1000)
    s0 = {"at_ms": F + 5_000, "sid": S02, "kind": "PARAMS", "old_config_hash": "aaa", "new_config_hash": "bbb",
          "changes": [{"field": "params.ema_fast", "old": 20, "new": 21}]}
    ctx.settings = SimpleNamespace(get=st.get, history=lambda sid: [{**s0, "kind": "BASELINE", "at_ms": F + 1}, s0])
    body, md, _, _ = D.build(ctx, DAY, T + 1000, perf_fn=perf)
    s = next(x for x in body["strategies"] if x["strategy_id"] == S02)
    assert [r["kind"] for r in s["config_changes_today"]] == ["PARAMS"] and "params.ema_fast 20→21" in md and now > 0

    def boom(*a, **k):
        raise RuntimeError("synthetic")
    monkeypatch.setattr(CO, "build_cohorts", boom)
    body2, md2, _, _ = D.build(ctx, DAY, T + 1000, perf_fn=perf)
    s2 = next(x for x in body2["strategies"] if x["strategy_id"] == S02)
    assert s2["cohorts"]["unrated_reason"] == "ERROR:RuntimeError" and "## 1. Günün özeti" in md2 and "Pencere (tüm sürümler)" in md2


# ------------------------------------------------------------------------------------------ invariants
def test_s01_s10_class_sources_and_chart_spec_unchanged_and_cohorts_is_read_only():
    import strategy_agent.suite.chart_spec as CS
    import strategy_agent.suite.strategies as ST
    src = open(ST.__file__, encoding="utf-8").read()
    tree = ast.parse(src)
    seg = {n.name: ast.get_source_segment(src, n) for n in tree.body if isinstance(n, ast.ClassDef) and n.name.startswith("S")}
    core = {k: v for k, v in seg.items() if k in {c.__name__ for c in (ST.CLASSES[s] for s in ST.ORDER[:10])}}
    assert len(core) == 10
    assert hashlib.sha256("".join(core[k] for k in sorted(core)).encode()).hexdigest() == \
        "7e07b54c2b150a79407e153c43306d9cdc72f4dccf49155bd0e58f16fd0b0f6f"
    assert hashlib.sha256(open(CS.__file__, "rb").read()).hexdigest() == \
        "b58e24d20305a76975e4f5bff8969499bcf968c7ce75be0e32bb58c04b6c60ba"            # chart_spec.py: S20/S21 boş seri kaydı eklendikçe güncellendi (2026-12-07)
    tree = ast.parse(open(CO.__file__, encoding="utf-8").read())
    top = {(getattr(n, "module", None) or a.name).split(".")[0] for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))
           for a in n.names} | {(getattr(n, "module", None) or "") for n in tree.body if isinstance(n, ast.ImportFrom)}
    assert top <= {"json", "re", "collections", "__future__", ""}             # no trading module imported at load time
    assert not [n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "open"]
