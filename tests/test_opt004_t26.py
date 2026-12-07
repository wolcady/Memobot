"""OPT-004 T26 - inactive-signal diagnostics (reports/signal_diag.py, daily section, API strategy_detail, UI hook).

ALL run records below are SYNTHETIC TEST FIXTURES written into an in-memory StrategyStore; nothing is read from the
real database and nothing is sent anywhere."""
import ast
import hashlib
import json
from datetime import date
from types import SimpleNamespace

import pytest

from memobot import api as A
from reports import daily as D
from reports import signal_diag as SD
from strategy_agent.store import StrategyStore
from tests.test_reports import ctx_with

W0 = 1_800_000_000_000
W1 = W0 + 3_600_000
S02, S04, S06 = "S02_EMA_TREND", "S04_DONCHIAN", "S06_VWAP_RECLAIM"
_n = [0]


def res(status="EVALUATED", result="NONE", codes=(), conds=()):
    return {"status": status, "result": result, "reason_codes": list(codes),
            "conditions": [{"name": n, "passed": p, "value": None} for n, p in conds]}


def put_run(st, raw, vr=(), coord=None, risk=None, outcome="NO_TRADE", oreasons=(), news=None, t=None):
    _n[0] += 1
    t = t if t is not None else W0 + 60_000 * _n[0]
    body = {"record_id": f"syn{_n[0]}", "symbol": "BTCUSDT", "bar_open_ms": t - 900_000, "started_at_ms": t,
            "data": {"validation_reasons": list(vr)}, "outcome": outcome, "outcome_reasons": list(oreasons),
            "strategy": {"raw_technical_results": raw, "blocked_by_news": news or []}}
    if coord is not None:
        body["coordinator"] = coord
    if risk is not None:
        body["risk"] = risk
    st.put("run", body)


def diag(st, **kw):
    return SD.diagnostics(st, W0, W1, **kw)


def stage(d, sid, name):
    return d["strategies"][sid]["stages"][name]


def test_stage_classification_per_status_and_reason_class():
    st = StrategyStore()
    for s in ("PAUSED", "SYMBOL_DISABLED", "OUTSIDE_HOURS"):
        put_run(st, {S02: res(s, None)})
    put_run(st, {S02: res("DATA_INVALID", None)})
    put_run(st, {S02: res("EVALUATED", "HOLD", ["VWAP_VOLUME_DATA_MISSING"])})
    put_run(st, {S02: res("WARMUP", "HOLD", ["WARMUP"])})
    put_run(st, {S02: res("EVALUATED", "HOLD", ["HTF_WARMUP"])})
    put_run(st, {S02: res("EVALUATED", "NONE")})
    put_run(st, {S02: res("EVALUATED", "HOLD", ["TREND_FILTER_MISMATCH"])})
    sel = {"strategy_id": S02, "reason_codes": ["HIGHER_SCORE_WINS_CONFLICT"]}
    put_run(st, {S02: res("EVALUATED", "LONG")}, coord=sel, risk={"decision": "APPROVE", "reason_codes": []},
            outcome="BINANCE_DEMO_ORDER_SUBMITTED")
    put_run(st, {S02: res("EVALUATED", "LONG"), S04: res("EVALUATED", "LONG")}, coord={"strategy_id": S04, "reason_codes": []},
            risk={"decision": "REJECT", "reason_codes": ["TOTAL_RISK_LIMIT"]}, outcome="RISK_REJECTED")
    d = diag(st)
    e = stage(d, S02, "enabled")
    assert (e["in"], e["passed"], e["rejected"]) == (11, 8, 3)
    assert e["reasons"] == {"PAUSED": 1, "SYMBOL_DISABLED": 1, "OUTSIDE_HOURS": 1}
    da = stage(d, S02, "data")
    assert (da["in"], da["rejected"]) == (8, 2) and da["reasons"] == {"DATA_INVALID": 1, "VWAP_VOLUME_DATA_MISSING": 1}
    w = stage(d, S02, "warmup")
    assert (w["in"], w["rejected"]) == (6, 2) and w["reasons"] == {"WARMUP": 1, "HTF_WARMUP": 1}
    r = stage(d, S02, "raw_signal")
    assert (r["in"], r["passed"], r["rejected"]) == (4, 2, 2) and r["reasons"] == {"NO_SIGNAL": 1, "TREND_FILTER_MISMATCH": 1}
    o = stage(d, S02, "orchestrator")
    assert (o["in"], o["passed"], o["rejected"]) == (2, 1, 1) and o["reasons"] == {"NOT_SELECTED:" + S04: 1}
    rk = stage(d, S02, "risk")
    assert (rk["in"], rk["passed"]) == (1, 1) and rk["rate"] == 1.0
    assert stage(d, S04, "risk")["reasons"] == {"TOTAL_RISK_LIMIT": 1}
    for sid in (S02, S04):                                            # in == passed + rejected, every stage
        for n in SD.STAGES:
            x = stage(d, sid, n)
            assert x["in"] == x["passed"] + x["rejected"]


def test_not_due_and_unavailable_are_excluded_not_counted_as_rejects():
    st = StrategyStore()
    for _ in range(3):
        put_run(st, {S02: res("NOT_DUE", None), S06: res("UNAVAILABLE", None)})
    d = diag(st)
    for sid in (S02, S06):
        s = d["strategies"][sid]
        assert all(v["in"] == 0 and v["rate"] is None for v in s["stages"].values())
        assert s["status"] == "UNRATED" and s["unrated_reason"] == "NO_INPUT"
        assert s["stages"]["enabled"]["unrated_reason"] == "NO_INPUT"


def test_zero_denominator_is_unrated_never_zero():
    st = StrategyStore()
    put_run(st, {S02: res("WARMUP", "HOLD", ["WARMUP"])})
    d = diag(st)
    ra = stage(d, S02, "raw_signal")
    assert ra["in"] == 0 and ra["rate"] is None and ra["status"] == "UNRATED" and ra["unrated_reason"] == "NO_INPUT"
    w = stage(d, S02, "warmup")
    assert w["rate"] == 0.0 and w["status"] == "OK"                    # a real 0 of 1 is a rate; no input is not
    assert stage(d, S02, "risk")["rate"] is None


def test_unknown_code_goes_to_unclassified_bucket():
    st = StrategyStore()
    put_run(st, {S02: res("EVALUATED", "HOLD", ["BRAND_NEW_CODE_XYZ"])})
    put_run(st, {S02: res("WEIRD_STATUS", None)})
    d = diag(st)
    assert stage(d, S02, "raw_signal")["reasons"] == {"UNCLASSIFIED": 1}
    assert d["unclassified_codes"] == {"BRAND_NEW_CODE_XYZ": 1, "STATUS:WEIRD_STATUS": 1}


def test_condition_rates_cover_all_evaluated_bars_not_only_signals():
    st = StrategyStore()
    put_run(st, {S02: res("EVALUATED", "NONE", conds=[("trend_up", True), ("vol_ok", False)])})
    put_run(st, {S02: res("EVALUATED", "HOLD", conds=[("trend_up", True), ("vol_ok", False)])})
    put_run(st, {S02: res("EVALUATED", "NONE", conds=[("trend_up", False)])})
    put_run(st, {S02: res("WARMUP", "HOLD", ["WARMUP"], conds=[("trend_up", True)])})          # not EVALUATED: not counted
    c = diag(st)["strategies"][S02]["conditions"]
    assert c["trend_up"] == {"true": 2, "false": 1, "rate": round(2 / 3, 4)}
    assert c["vol_ok"] == {"true": 0, "false": 2, "rate": 0.0}


def test_store_none_and_unreadable_store_are_unrated_not_empty():
    d = SD.diagnostics(None, W0, W1)
    assert d["status"] == "UNRATED" and d["unrated_reason"] == "RUN_RECORDS_UNAVAILABLE" and d["strategies"] == {}
    assert d["runs_read"] is None and d["schema"] == "T26.v1"
    bad = SimpleNamespace(db=object(), read_query=lambda q, a=(): (_ for _ in ()).throw(RuntimeError("x")))
    d2 = SD.diagnostics(bad, W0, W1)
    assert d2["unrated_reason"] == "RUN_RECORDS_UNAVAILABLE" and d2["detail"] == "ERROR:RuntimeError"
    empty = SD.diagnostics(StrategyStore(), W0, W1)
    assert empty["status"] == "UNRATED" and empty["unrated_reason"] == "NO_RUNS_IN_WINDOW" and empty["runs_read"] == 0


def test_validation_reasons_reject_at_data_stage_but_strategies_still_evaluate():
    st = StrategyStore()
    put_run(st, {S02: res("EVALUATED", "LONG", conds=[("trend_up", True)])}, vr=["CUTOFF_IN_FUTURE"])
    put_run(st, {S02: res("EVALUATED", "LONG", conds=[("trend_up", True)])})
    d = diag(st)
    da = stage(d, S02, "data")
    assert (da["in"], da["passed"], da["rejected"]) == (2, 1, 1) and da["reasons"] == {"VALIDATION:CUTOFF_IN_FUTURE": 1}
    assert d["strategies"][S02]["conditions"]["trend_up"]["true"] == 2            # both bars were evaluated


def test_coordinator_news_optional_filters_and_group_strategies():
    st = StrategyStore()
    # coordinator record missing -> not counted, UNRATED reason
    put_run(st, {S04: res("EVALUATED", "LONG")})
    # news block
    put_run(st, {S02: res("EVALUATED", "LONG")}, coord={"strategy_id": None, "reason_codes": ["NEWS_WAIT"]},
            news=[{"direction": "LONG", "strategies": [S02], "reason": "NEWS_WAIT"}])
    # coordinator-wide rejection
    put_run(st, {S02: res("EVALUATED", "LONG")}, coord={"strategy_id": None, "reason_codes": ["SCORE_BELOW_MIN"]})
    # optional filter: blocked, pending, confirmed release
    put_run(st, {S02: res("EVALUATED", "NONE", ["OPT_FILTER_BLOCKED:adx_min,regression"],
                          conds=[("opt:adx_min", False)])})
    put_run(st, {S02: res("EVALUATED", "NONE", ["OPT_CONFIRM_PENDING"])})
    put_run(st, {S02: res("EVALUATED", "LONG", ["OPT_CONFIRM_CONFIRMED"])},
            coord={"strategy_id": S02, "reason_codes": []}, risk={"decision": "APPROVE_REDUCED"})
    put_run(st, {"S11_CROSS_CRYPTO_LEAD_LAG": res("NOT_DUE", None), "S17_COINTEGRATION_PAIRS": res("UNAVAILABLE", None)})
    d = diag(st)
    s4 = d["strategies"][S04]["stages"]["orchestrator"]
    assert s4["in"] == 0 and s4["unrated_n"] == 1 and s4["unrated_reason"] == "COORDINATOR_DETAIL_NOT_RECORDED"
    o = stage(d, S02, "orchestrator")
    assert o["reasons"] == {"NEWS_WAIT": 1, "SCORE_BELOW_MIN": 1} and o["passed"] == 1
    f = stage(d, S02, "opt_filter")
    assert f["status"] == "OK" and f["followups"] == 1 and f["in"] == 5
    assert f["reasons"] == {"OPT_FILTER_BLOCKED:adx_min": 1, "OPT_FILTER_BLOCKED:regression": 1, "OPT_CONFIRM_PENDING": 1}
    assert f["in"] == stage(d, S02, "raw_signal")["passed"] + f["followups"]
    assert stage(d, S02, "risk")["passed"] == 1
    # no optional filter ever seen -> UNRATED FILTERS_OFF (counts are a pass-through)
    assert d["strategies"][S04]["stages"]["opt_filter"]["unrated_reason"] == "FILTERS_OFF"
    assert d["strategies"][S04]["stages"]["opt_filter"]["rate"] is None
    s11 = d["strategies"]["S11_CROSS_CRYPTO_LEAD_LAG"]
    assert s11["status"] == "UNRATED" and s11["unrated_reason"] == "NOT_BAR_DRIVEN"
    assert all(v["unrated_reason"] == "NOT_BAR_DRIVEN" for v in s11["stages"].values())
    s17 = d["strategies"]["S17_COINTEGRATION_PAIRS"]
    assert s17["unrated_reason"] == "GROUP_STRATEGY" and s17["stages"]["orchestrator"]["status"] == "UNRATED"


def test_execution_stage_reuses_cycle_funnel_rows_and_is_unrated_without_them():
    st = StrategyStore()
    put_run(st, {S02: res("EVALUATED", "LONG")}, coord={"strategy_id": S02}, risk={"decision": "APPROVE"})
    assert stage(diag(st), S02, "execution")["unrated_reason"] == "EXECUTION_FUNNEL_UNAVAILABLE"
    fun = {"rows": [{"strategy_id": S02, "stopped_at": None}, {"strategy_id": S02, "stopped_at": "OPEN"},
                    {"strategy_id": S02, "stopped_at": "NOT_FILLED:REJECTED"}, {"strategy_id": S04, "stopped_at": None}],
           "rows_truncated": 0}
    x = stage(diag(st, funnel=fun), S02, "execution")
    assert (x["in"], x["passed"], x["rejected"]) == (3, 2, 1) and x["reasons"] == {"NOT_FILLED:REJECTED": 1}
    fun["rows_truncated"] = 5
    assert stage(diag(st, funnel=fun), S02, "execution")["unrated_reason"] == "FUNNEL_ROWS_TRUNCATED"
    assert stage(diag(st, funnel={"error": "boom"}), S02, "execution")["unrated_reason"] == "EXECUTION_FUNNEL_UNAVAILABLE"


def test_diagnostics_read_only_and_window_respected():
    st = StrategyStore()
    put_run(st, {S02: res("EVALUATED", "LONG")}, t=W0 + 1000)
    put_run(st, {S02: res("EVALUATED", "LONG")}, t=W1 + 1000)                    # outside the window
    put_run(st, {S02: res("EVALUATED", "LONG")}, t=W0 - 1000)
    before = st.db.execute("SELECT group_concat(body) FROM records").fetchone()[0]
    d = diag(st)
    assert d["runs_read"] == 1 and stage(d, S02, "enabled")["in"] == 1
    assert st.db.execute("SELECT group_concat(body) FROM records").fetchone()[0] == before
    assert diag(st, sid=S04)["strategies"][S04]["status"] == "UNRATED"           # asked strategy always present


# ------------------------------------------------------------------------------------------ daily report
def _daily_ctx(runs_fn):
    ctx = ctx_with([])
    st = StrategyStore()
    ctx.orchestrator = SimpleNamespace(store=st)
    runs_fn(st)
    return ctx


DAY = date(2026, 11, 28)


def _day_runs(st):
    F, _ = D.day_bounds(DAY)
    put_run(st, {S02: res("EVALUATED", "LONG", conds=[("trend_up", True)])}, coord={"strategy_id": S02},
            risk={"decision": "REJECT", "reason_codes": ["TOTAL_RISK_LIMIT"]}, outcome="RISK_REJECTED", t=F + 7_200_000)
    put_run(st, {S02: res("EVALUATED", "NONE", conds=[("trend_up", False)])}, t=F + 7_300_000)


def test_daily_build_and_render_have_the_section():
    F, T = D.day_bounds(DAY)
    body, md, _, _ = D.build(_daily_ctx(_day_runs), DAY, T + 1000)
    sd = body["signal_diagnostics"]
    assert sd["schema"] == "T26.v1" and sd["status"] == "OK" and sd["runs_read"] == 2
    assert stage(sd, S02, "raw_signal")["in"] == 2
    ex = stage(sd, S02, "execution")                                           # cycle_funnel reused: no decision snapshot -> no rows
    assert ex["in"] == 0 and ex["rate"] is None and ex["status"] == "UNRATED"
    assert "## Sinyal teşhisi" in md and S02 in md and "TOTAL_RISK_LIMIT" in md
    json.dumps(body, default=str)


def test_daily_section_without_store_is_unrated_and_exception_does_not_break_report(monkeypatch):
    F, T = D.day_bounds(DAY)
    ctx = ctx_with([], orch=False)
    body, md, _, _ = D.build(ctx, DAY, T + 1000)
    assert body["signal_diagnostics"]["unrated_reason"] == "RUN_RECORDS_UNAVAILABLE"
    assert "## Sinyal teşhisi" in md and "UNRATED" in md

    def boom(*a, **k):
        raise RuntimeError("synthetic failure")
    monkeypatch.setattr(SD, "diagnostics", boom)
    body2, md2, _, _ = D.build(_daily_ctx(_day_runs), DAY, T + 1000)
    assert body2["signal_diagnostics"]["status"] == "UNRATED"
    assert body2["signal_diagnostics"]["unrated_reason"] == "ERROR:RuntimeError"
    assert "## 1. Günün özeti" in md2 and "## Sinyal teşhisi" in md2 and "ERROR:RuntimeError" in md2


# ------------------------------------------------------------------------------------------ API
def _api_ctx(store):
    item = {"strategy_id": S02, "settings": {"symbols": ["BTCUSDT"]}}
    ag = SimpleNamespace(strategy_view=lambda t: [item], ss={}, position=lambda s: None, records=[])
    return SimpleNamespace(strategy=ag, settings=SimpleNamespace(version=3), orchestrator=SimpleNamespace(store=store),
                           backtest=None, cfg=SimpleNamespace(symbols=["BTCUSDT"], scanner=None), market=None, scan=None,
                           link=None)


@pytest.fixture(autouse=True)
def _clear_diag_cache():
    A._DIAG["cache"].clear()
    A._DIAG["latest"].clear()
    A._DIAG["inflight"].clear()
    yield


def test_api_strategy_detail_has_diagnostics_filtered_to_sid_and_cached_per_minute():
    st = StrategyStore()
    now = W0 + 3_600_000
    put_run(st, {S02: res("EVALUATED", "LONG"), S04: res("EVALUATED", "NONE")}, t=now - 3_600_000)
    code, out = A.strategy_detail(_api_ctx(st), S02, now)
    assert code == 200 and out["diagnostics"]["schema"] == "T26.v1"
    assert list(out["diagnostics"]["strategies"]) == [S02]
    assert out["diagnostics"]["window"] == {"from_ms": now - 86_400_000, "to_ms": now}
    put_run(st, {S02: res("EVALUATED", "LONG")}, t=now - 1000)
    _, again = A.strategy_detail(_api_ctx(st), S02, now + 5000)                   # same minute -> cached
    assert again["diagnostics"] is out["diagnostics"]
    _, later = A.strategy_detail(_api_ctx(st), S02, now + 61_000)                 # next minute -> recomputed
    assert stage(later["diagnostics"], S02, "enabled")["in"] == 2
    code, none = A.strategy_detail(_api_ctx(None), S02, now + 200_000)
    assert code == 200 and none["diagnostics"]["unrated_reason"] == "RUN_RECORDS_UNAVAILABLE"


def test_api_http_path_never_blocks_and_degrades_to_unrated(monkeypatch):
    st = StrategyStore()
    now = W0 + 3_600_000
    put_run(st, {S02: res("EVALUATED", "LONG")}, t=now - 1000)
    ctx = _api_ctx(st)
    gate = __import__("threading").Event()
    real = A._diag_compute

    def slow(c, s, t):
        gate.wait(5)
        return real(c, s, t)
    monkeypatch.setattr(A, "_diag_compute", slow)
    first = A.diagnostics_for(ctx, S02, now, wait=False)
    assert first["status"] == "UNRATED" and first["unrated_reason"] == "DIAGNOSTICS_COMPUTING"
    gate.set()
    for _ in range(100):
        if ("%s" % S02, now // 60_000) in A._DIAG["cache"]:
            break
        __import__("time").sleep(0.02)
    assert A.diagnostics_for(ctx, S02, now, wait=False)["status"] == "OK"

    def boom(c, s, t):
        raise ValueError("x")
    monkeypatch.setattr(A, "_diag_compute", real)
    ctx2 = SimpleNamespace(orchestrator=SimpleNamespace(store=SimpleNamespace(db=object(), read_query=boom)))
    assert A.diagnostics_for(ctx2, S04, now)["unrated_reason"] == "RUN_RECORDS_UNAVAILABLE"


# ------------------------------------------------------------------------------------------ invariants
def test_s01_s10_class_sources_and_chart_spec_unchanged_and_read_path_isolated():
    import strategy_agent.suite.chart_spec as CS
    import strategy_agent.suite.strategies as ST
    src = open(ST.__file__, encoding="utf-8").read()
    tree = ast.parse(src)
    seg = {n.name: ast.get_source_segment(src, n) for n in tree.body if isinstance(n, ast.ClassDef) and n.name.startswith("S")}
    core = {k: v for k, v in seg.items() if k in {c.__name__ for c in (ST.CLASSES[s] for s in ST.ORDER[:10])}}
    assert len(core) == 10
    assert hashlib.sha256("".join(core[k] for k in sorted(core)).encode()).hexdigest() == \
        "7e07b54c2b150a79407e153c43306d9cdc72f4dccf49155bd0e58f16fd0b0f6f"      # same constant as test_new_strategies
    assert hashlib.sha256(open(CS.__file__, "rb").read()).hexdigest() == \
        "b58e24d20305a76975e4f5bff8969499bcf968c7ce75be0e32bb58c04b6c60ba"      # chart_spec.py: S20/S21 boş seri kaydı eklendikçe güncellendi (2026-12-07)
    # the diagnostics module is a pure read path: it imports nothing from the trading modules
    imports = [n for n in ast.walk(ast.parse(open(SD.__file__, encoding="utf-8").read()))
               if isinstance(n, (ast.Import, ast.ImportFrom))]
    names = {(getattr(n, "module", None) or a.name).split(".")[0] for n in imports for a in n.names} | \
            {(getattr(n, "module", None) or "").split(".")[0] for n in imports}
    assert names <= {"json", "re", "collections", "__future__", ""}
