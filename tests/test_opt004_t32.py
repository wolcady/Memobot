"""OPT-004 T32 - backtest integration: OFF parity, shared algorithms, UNRATED handling.
Synthetic data only (labelled); no network, no order, no heavy backtest."""
import copy
import json
import os
from types import SimpleNamespace

import pytest

from backtest import engine as E
from backtest import ledger as LG
from backtest import multileg_bt as M
from backtest import opt004 as OPT
from backtest import proof as PF
from memobot import backtest_service as BS

from .test_opt0031_multileg_backtest import H, T0, _bars
from .test_opt004_t31 import NOW, S01, _raw, _svc

DAY = 86_400_000
BASE_P = {"symbols": ["BTCUSDT"], "capital": 1000, "fee_bps": 5.0, "slippage_bps": 2.0, "include_fees": True,
          "include_slippage": True, "include_funding": False}


def _cfg():
    r = SimpleNamespace(bot_capital_usdt=1.0, stop_trigger="MARK_PRICE", max_positions=3,
                        costs=SimpleNamespace(taker_fee_bps=0, entry_slippage_bps=0, stop_slippage_bps=0),
                        normal=SimpleNamespace(risk_per_trade_pct=1.0, total_reserved_risk_pct=3.0))
    x = SimpleNamespace(taker_fee_rate=0, fee_rate_source="", trigger_price_source="",
                        candle=SimpleNamespace(slippage_bps=0, entry_fill="x"))
    return SimpleNamespace(symbols=[], risk=r, execution=x)


# ------------------------------------------------------------------------------------------------ costs
def test_spread_off_is_identical_and_on_adds_half_once():
    assert OPT.eff_slip_bps(BASE_P) == 2.0 and OPT.half_spread_bps(BASE_P) == 0.0
    p = {**BASE_P, "include_spread": True, "spread_bps": 4.0}
    assert OPT.eff_slip_bps(p) == 4.0                                # 2 slippage + HALF of 4 = 4 (one crossing)
    assert OPT.eff_slip_bps({**p, "include_slippage": False}) == 2.0
    assert OPT.eff_slip_bps({**p, "include_spread": False}) == 2.0
    ca = OPT.cost_assumptions(p)
    assert ca["half_spread_bps"] == 2.0 and ca["effective_adverse_bps_per_side"] == 4.0 and "double_counting" in ca


def test_bt_config_off_parity_and_spread_reaches_every_cost_field_once():
    a = E.bt_config(_cfg(), {**BASE_P, "symbols": ["BTCUSDT"]})
    assert a.risk.costs.entry_slippage_bps == a.risk.costs.stop_slippage_bps == a.execution.candle.slippage_bps == 2.0
    assert a.execution.candle.entry_fill == "NEXT_BAR_OPEN"
    b = E.bt_config(_cfg(), {**BASE_P, "include_spread": True, "spread_bps": 4.0, "entry_fill": "NEXT_BAR_CLOSE"})
    assert b.risk.costs.entry_slippage_bps == b.risk.costs.stop_slippage_bps == b.execution.candle.slippage_bps == 4.0
    assert b.execution.candle.entry_fill == "NEXT_BAR_CLOSE" and b.execution.taker_fee_rate == pytest.approx(0.0005)


def test_validate_params_new_fields_optional_and_checked(tmp_path):
    svc, st = _svc(tmp_path)
    base, e = BS.validate_params(_raw(), svc.cfg, st, NOW)
    assert not e and not ({"spread_bps", "include_spread", "opt004_report", "entry_fill"} & set(base["p"]))   # OFF parity
    ok, e = BS.validate_params(_raw(spread_bps=3, include_spread=True, opt004_report=True, entry_fill="NEXT_BAR_CLOSE"),
                               svc.cfg, st, NOW)
    assert not e and ok["p"]["spread_bps"] == 3.0 and ok["p"]["include_spread"] is True and ok["p"]["entry_fill"] == "NEXT_BAR_CLOSE"
    for bad in ({"spread_bps": -1}, {"spread_bps": 51}, {"spread_bps": True}, {"include_spread": "yes"},
                {"opt004_report": 1}, {"entry_fill": "NOW"}):
        assert BS.validate_params(_raw(**bad), svc.cfg, st, NOW)[1], bad


def test_run_snapshot_carries_opt004_meta_and_hash_ignores_period(tmp_path):
    svc, st = _svc(tmp_path)
    v, e = BS.validate_params(_raw(), svc.cfg, st, NOW)
    v = {**v, "run": None}
    v["live_entries"], v["overrides"] = {}, {}
    s1 = BS.build_run_snapshot(svc.cfg, v, "j1", NOW)
    m = s1["opt004"]
    assert set(m["strategy_versions"]) == {S01} and m["strategy_versions"][S01]["config_version"]
    assert m["data_period"]["start"] == "2025-09-01" and m["cost_assumptions"]["fee_bps_taker"] == 5.0
    assert m["h04_mode"] == "SHADOW" and "NOT_SIMULATED_IN_CANDLE_MODE" in m["not_simulated"]["PARTIAL_TP"]
    v2 = copy.deepcopy(v)
    v2["p"]["start_ms"] += DAY
    assert BS.build_run_snapshot(svc.cfg, v2, "j1", NOW)["opt004"]["config_hash"] == m["config_hash"]   # period is not config
    v3 = copy.deepcopy(v)
    v3["p"]["slippage_bps"] = 9.0
    assert BS.build_run_snapshot(svc.cfg, v3, "j1", NOW)["opt004"]["config_hash"] != m["config_hash"]


def test_model_compat_never_an_entry_filter_and_unimplemented_unrated():
    mc = OPT.model_compat()
    assert len(mc["models"]) == 35 and mc["default_mode"] == "DISABLED"
    for mid, r in mc["models"].items():
        assert not ({"ENTRY_FILTER", "SCORE_MODIFIER", "EXIT_ASSIST"} & set(r["backtest_modes"])), mid
        assert r["economic_validation"] == "NOT_EVALUATED"
        if not r["backtest_modes"]:
            assert r["reason"] == "NOT_IMPLEMENTED"
    assert "ENTRY_NOT_AFFECTED" in mc["ablation"]


# ------------------------------------------------------------------------------------------------ universe
def _archive(tmp_path, rows):
    d = tmp_path / "universe_archive"
    d.mkdir()
    with open(d / "2025-01-01.jsonl", "w", encoding="utf-8") as fh:
        for t, mem in rows:
            fh.write(json.dumps({"fetched_at_ms": t, "members": mem}) + "\n")
    return str(tmp_path)


def test_universe_coverage_unrated_partial_ok(tmp_path):
    t0 = 1_750_000_000_000 // DAY * DAY
    assert OPT.universe_coverage(None, t0, t0 + 3 * DAY, ["A"])["reason"] == "NO_DATA_DIR"
    assert OPT.universe_coverage(str(tmp_path), t0, t0 + 3 * DAY, ["A"])["status"] == "UNRATED"      # no archive at all
    d = _archive(tmp_path, [(t0 + DAY, ["AUSDT", "BUSDT"])])
    cov = OPT.universe_coverage(d, t0, t0 + 3 * DAY, ["AUSDT", "ZUSDT"])
    assert cov["status"] == "PARTIAL" and cov["missing_days"] == 1 and cov["reason"] == "ARCHIVE_STARTS_AFTER_PERIOD_START"
    assert cov["symbols_not_members_days"] == {"ZUSDT": 2}                                      # counted, not zero-filled
    full = OPT.universe_coverage(d, t0 + DAY, t0 + 3 * DAY, ["AUSDT"])
    assert full["status"] == "OK" and full["missing_days"] == 0
    fn = OPT.members_fn(d)
    assert fn(t0) is None and fn(t0 + DAY + 5) == frozenset({"AUSDT", "BUSDT"})                 # never today's list


def test_s19_refuses_rebalance_without_membership_and_matches_old_run_with_full_membership():
    b = _bars()
    p = {"min_universe": 5, "universe_size": 8, "max_long": 2, "max_short": 2, "min_history_bars": 200,
         "min_quote_volume_usdt": 1e6}
    old = M.run_s19(b, T0 + 300 * H, T0 + 1000 * H, p)
    same = M.run_s19(b, T0 + 300 * H, T0 + 1000 * H, p, members_fn=lambda t: set(b))
    assert [x["net_usdt"] for x in old["trades"]] == [x["net_usdt"] for x in same["trades"]] and old["metrics"]["trades"] > 0
    none = M.run_s19(b, T0 + 300 * H, T0 + 1000 * H, p, members_fn=lambda t: None)
    assert none["trades"] == [] and none["evaluations"]["UNIVERSE_HISTORY_MISSING"] > 0 and not none["evaluations"].get("OK")


def test_s17_discovery_unrated_without_membership_and_group_fields():
    b = _bars()
    pp = {"universe_size": 6, "training_days": 30, "max_active_pairs": 2}
    none = M.run_s17(b, T0 + 760 * H, T0 + 1000 * H, pp, members_fn=lambda t: None)
    assert none["trades"] == [] and all(d["status"] == "UNIVERSE_HISTORY_MISSING" for d in none["discovery"])
    old = M.run_s17(b, T0 + 760 * H, T0 + 1000 * H, pp)
    same = M.run_s17(b, T0 + 760 * H, T0 + 1000 * H, pp, members_fn=lambda t: set(b))
    assert [x["net_usdt"] for x in old["trades"]] == [x["net_usdt"] for x in same["trades"]]
    assert old["trades"]
    for x in old["trades"]:
        assert x["group_id"].startswith("S17:") and len(x["legs"]) == 2
        assert sum(l["cost_usdt"] for l in x["legs"]) == pytest.approx(x["cost_usdt"], abs=2e-4)     # legs sum, no double count
        assert sum(l["gross_usdt"] for l in x["legs"]) == pytest.approx(x["gross_usdt"], abs=2e-4)
    g = M.group_report(old["trades"])
    assert g["cost_identity_ok"] and g["groups"] == len(old["trades"]) and g["legs"] == 2 * len(old["trades"])


def test_s19_basket_group_report_and_leg_stop_recovery_marker():
    b = _bars()
    r = M.run_s19(b, T0 + 300 * H, T0 + 1000 * H, {"min_universe": 5, "universe_size": 8, "max_long": 2, "max_short": 2,
                                                   "min_history_bars": 200, "min_quote_volume_usdt": 1e6})
    assert all(x["group_id"].startswith("S19:") for x in r["trades"])
    g = M.group_report(r["trades"])
    assert g["cost_identity_ok"] and g["groups"] <= len(r["trades"]) and g["net_usdt"] == pytest.approx(r["metrics"]["net_usdt"], abs=0.05)
    o = {"model": {"a": "A", "b": "B", "beta": 1.0}, "qty": {"A": 1, "B": 1}, "entry": {"A": 10, "B": 10}, "sides": {"A": 1, "B": -1},
         "side": "LONG_SPREAD", "entry_ms": 0, "z_entry": 1.0, "bars_held": 1, "risk_usdt": 1.0}
    x = M._close_pair(o, {"A": 9, "B": 10}, H, "CATASTROPHIC_LEG_STOP", 0.0001, None, "A")
    assert x["recovery"]["trigger_leg"] == "A" and x["funding_included"] is False and x["funding_usdt"] is None   # no history -> UNRATED
    assert M.group_report([x])["unwound_groups"] == 1 and M.group_report([x])["groups_funding_missing"] == 1


def test_multileg_run_reports_universe_mode(tmp_path):
    b = _bars(500)
    out = M.run(None, b, {}, T0, T0 + 500 * H, None, {"universe_size": 6, "training_days": 5}, {"min_universe": 5})
    assert out["universe"]["mode"] == "TODAY_LIST_SURVIVORSHIP" and out["universe"]["coverage"]["status"] == "UNRATED"
    assert any("survivorship" in x for x in out["limitations"]) and out["version"] == M.VERSION
    assert set(out["groups"]) == {"S17", "S19"} and "double" not in json.dumps(out["cost_model"]).lower()


# ------------------------------------------------------------------------------------------------ per-trade metrics
def _candle(t, o, h, l, c):
    return SimpleNamespace(open_time_ms=t, o=o, h=h, l=l, c=c)


def _trade(**kw):
    t = {"status": "CLOSED", "symbol": "XUSDT", "direction": "LONG", "strategy_id": S01, "entry_ms": T0 + 1000,
         "exit_ms": T0 + 3 * 900_000 + 5000, "entry_price": 100.0, "qty": 1.0, "initial_stop": 99.0, "risk_usdt": 1.0,
         "funding_status": "COMPLETE", "funding_usdt": 0.0, "entry_fill_ids": ["e"], "exit_fill_ids": ["x"],
         "net_usdt": 1.5, "r_multiple": 1.5, "exit_reason": "TRAILING_STOP", "gap": False, "target": 103.0}
    t.update(kw)
    return t


def _fills():
    return {"e": {"qty": 1.0, "price": 100.0, "at_ms": T0 + 1000, "fee_usdt": 0.05},
            "x": {"qty": 1.0, "price": 101.5, "at_ms": T0 + 3 * 900_000 + 5000, "fee_usdt": 0.05}}


def _bars15():
    px = [(100, 101, 99.8, 100.5), (100.5, 102.5, 100.2, 102), (102, 102.4, 101, 101.5), (101.5, 102, 101.2, 101.5)]
    return {"XUSDT": [_candle(T0 + i * 900_000, *x) for i, x in enumerate(px)]}


def test_trade_extras_uses_shared_excursions_and_breakeven():
    t = _trade()
    s = OPT.trade_extras([t], _fills(), _bars15(), BASE_P, 0.0005)
    ex, be = t["opt004"]["excursion"], t["opt004"]["breakeven"]
    assert s["excursion_rated"] == 1 and ex["mfe_r"] is not None and ex["mfe_r"] >= 1.0 and "INTRABAR_ORDER_UNKNOWN" in ex["flags"]
    assert be["status"] == "OK" and be["remaining_position_breakeven"] > 100.0        # fees + slippage buffer lift the level


def test_trade_extras_missing_inputs_are_unrated_not_zero():
    t = _trade(funding_status="INCOMPLETE", funding_usdt=None, initial_stop=None)
    OPT.trade_extras([t], _fills(), {}, BASE_P, 0.0005)
    assert t["opt004"]["excursion"]["mfe_r"] is None and t["opt004"]["excursion"]["reasons"]
    assert t["opt004"]["breakeven"]["status"] == "UNRATED" and "FUNDING_PAID_UNKNOWN" in t["opt004"]["breakeven"]["reasons"]
    t2 = _trade(entry_fill_ids=["gone"])
    OPT.trade_extras([t2], _fills(), _bars15(), BASE_P, None)
    assert t2["opt004"]["breakeven"]["status"] == "UNRATED"                          # no entry fee / fee rate
    r = OPT.profit_protection([t, t2])
    assert r["unrated_no_mfe"] == 2 and r["high_mfe_trades"] == 0 and r["capture_median"] is None


def test_profit_protection_cohorts_ambiguity_and_h04_are_additive_reports():
    good, loser = _trade(), _trade(net_usdt=-0.3, r_multiple=-0.3, exit_reason="TRAILING_STOP")
    OPT.trade_extras([good, loser], _fills(), _bars15(), BASE_P, 0.0005)
    pp = OPT.profit_protection([good, loser])
    assert pp["high_mfe_trades"] == 2 and pp["trailing_exit_net_negative"] == 1 and pp["capture_n"] == 2
    ents = {S01: {"timeframe": "15m", "params": {}, "hours": {}, "opt_filters": {}}}
    co = OPT.cohorts([good, loser], ents)[S01]
    assert co["n"] == 2 and co["status"] == "INSUFFICIENT_SAMPLE" and co["key"].endswith("BINANCE_USDM_PERP")
    am = OPT.ambiguity([good, loser])
    assert am["policy"] == "STOP_FIRST" and am["stop_exits"] == 2 and am["flag"] == "INTRABAR_ORDER_UNKNOWN"
    h4 = OPT.econ_whatif([good, _trade(target=None)], BASE_P, 0.0005)
    assert h4["blocks"] is False and h4["scored"] == 1 and h4["unrated"] == 1 and h4["unrated_reasons"]
    assert OPT.econ_whatif([good], {**BASE_P, "include_fees": False, "include_slippage": False}, 0.0)["unrated"] == 1  # no cost model


def test_extras_has_every_section_and_empty_run_is_safe():
    ents = {S01: {"timeframe": "15m", "params": {}, "hours": {}}}
    r = OPT.extras([_trade()], _fills(), _bars15(), BASE_P, ents, 0.0005)
    assert {"breakeven", "excursions", "profit_protection", "cohorts", "h04_whatif", "ambiguity", "s18",
            "cost_assumptions"} <= set(r)
    assert r["s18"] is None                                                         # no S18 trade -> no S18 block
    e = OPT.extras([], {}, {}, BASE_P, ents, 0.0)
    assert e["breakeven"]["rated"] == 0 and e["profit_protection"]["capture_median"] is None


# ------------------------------------------------------------------------------------------------ S18 sub-modes
def test_s18_submodes_separate_and_unknown_is_unrated():
    S18 = "S18_INTRADAY_MOMENTUM"
    a = _trade(strategy_id=S18, sub_mode="S18_MOMENTUM", net_usdt=2.0)
    b = _trade(strategy_id=S18, sub_mode="S18_REVERSAL", net_usdt=-1.0, r_multiple=-1.0)
    c = _trade(strategy_id=S18, net_usdt=5.0)                                        # no tag: never guessed
    r = OPT.s18_split([a, b, c, _trade()])
    assert r["unrated_no_sub_mode"] == 1 and r["reason"] == "SUB_MODE_NOT_ON_TRADE"
    assert r["by_sub_mode"]["S18_MOMENTUM"]["net_pnl"] == 2.0 and r["by_sub_mode"]["S18_REVERSAL"]["net_pnl"] == -1.0
    assert r["by_sub_mode"]["S18_LEGACY"] == {"trade_count": 0}


def test_ledger_reads_sub_mode_from_the_strategy_plan_and_tags_trades():
    assert LG.sub_mode_of({"plan": {"frozen": {"sub_mode": "S18_REVERSAL"}}}) == "S18_REVERSAL"
    assert LG.sub_mode_of({"plan": {"setup": "S18_MOMENTUM:123"}}) == "S18_MOMENTUM"
    assert LG.sub_mode_of({"plan": {"setup": "S01:1"}}) is None and LG.sub_mode_of({}) is None and LG.sub_mode_of(None) is None
    led = LG.RunLedger(1000, SimpleNamespace(), None, {LG.S18})
    bar = T0
    led._strat("evaluation", {"symbol": "XUSDT", "bar_open_ms": bar,
                              "raw_technical_results": {LG.S18: {"result": "LONG", "status": "EVALUATED",
                                                                 "plan": {"frozen": {"sub_mode": "S18_MOMENTUM"}}}}})
    t1 = {"strategy_id": LG.S18, "symbol": "XUSDT", "entry_ms": bar + 900_000 + 250}
    t2 = {"strategy_id": LG.S18, "symbol": "YUSDT", "entry_ms": bar + 900_000 + 250}
    t3 = {"strategy_id": "S01_ALPHATREND", "symbol": "XUSDT", "entry_ms": bar + 900_000 + 250}
    led.tag_sub_modes([t1, t2, t3])
    assert t1["sub_mode"] == "S18_MOMENTUM" and "sub_mode" not in t2 and "sub_mode" not in t3
    assert led.signals_by_strategy[LG.S18] == 1                                      # the old counters are unchanged


# ------------------------------------------------------------------------------------------------ proof / ablation
def test_filter_ablation_jobs_only_with_enabled_filters_and_variant_turns_them_off():
    S = "S01_ALPHATREND"
    p = {"proof_desk": True, "strategies": [S], "start_ms": 0, "end_ms": 30 * DAY}
    plain = {S: {"timeframe": "15m", "params": {}, "hours": {}, "opt_filters": {"adx_min": {"enabled": False}}}}
    assert not [lab for lab, _ in PF.jobs(p, plain, 500) if "|FABL|" in lab]           # OFF parity: nothing new planned
    on = copy.deepcopy(plain)
    on[S]["opt_filters"] = {"adx_min": {"enabled": True, "min": 20}, "regression": {"enabled": True}}
    labs = [lab for lab, _ in PF.jobs(p, on, 500) if "|FABL|" in lab]
    assert sorted(x.split("|")[3] for x in labs) == ["*", "adx_min", "regression"]
    p2, e2 = PF.variant(p, on, f"{PF.PREFIX}{S}|FABL|adx_min|off")
    assert e2[S]["opt_filters"]["adx_min"]["enabled"] is False and e2[S]["opt_filters"]["regression"]["enabled"] is True
    assert on[S]["opt_filters"]["adx_min"]["enabled"] is True                         # the input entry is not mutated
    _, e3 = PF.variant(p, on, f"{PF.PREFIX}{S}|FABL|*|off")
    assert not any(v["enabled"] for v in e3[S]["opt_filters"].values())
    with pytest.raises(ValueError):
        PF.variant(p, plain, f"{PF.PREFIX}{S}|FABL|*|off")
    with pytest.raises(ValueError):
        PF.variant(p, on, f"{PF.PREFIX}{S}|FABL|nope|off")


# ------------------------------------------------------------------------------------------------ service summary
def test_service_opt004_summary_and_not_requested(tmp_path):
    svc, st = _svc(tmp_path)
    bt = tmp_path / "backtests"
    bt.mkdir(exist_ok=True)
    svc.dir = str(bt)
    p = {"start_ms": 1_750_000_000_000, "end_ms": 1_750_000_000_000 + 3 * DAY, "symbols": ["BTCUSDT"], "proof_desk": False}
    s = svc._opt004_summary(p, {"opt004": {"config_hash": "abc"}}, {"portfolio": {"opt004": {"x": 1}}})
    assert s["universe"]["status"] == "UNRATED" and s["report"]["status"] == "NOT_REQUESTED" and s["meta"]["config_hash"] == "abc"
    assert len(s["model_compat"]["models"]) == 35
    s2 = svc._opt004_summary({**p, "opt004_report": True}, {}, {"portfolio": {"opt004": {"x": 1}}})
    assert s2["report"] == {"x": 1}


def test_ui_has_the_new_backtest_fields_and_opt4_panel():
    ui = open(os.path.join(os.path.dirname(__file__), "..", "ui", "index.html"), encoding="utf-8").read()
    for k in ("btSpread", "btSpreadOn", "btFill", "btOpt4", "spread_bps", "include_spread", "entry_fill", "opt004_report",
              "function renderOpt4"):
        assert k in ui, k


def test_strategy_sources_unchanged_by_t32():
    """S01-S10 class sources + chart_spec.py are byte-stable: T32 touches no strategy file."""
    import ast
    import hashlib
    import strategy_agent.suite.chart_spec as CS
    import strategy_agent.suite.strategies as ST
    src = open(ST.__file__, encoding="utf-8").read()
    seg = {n.name: ast.get_source_segment(src, n) for n in ast.parse(src).body
           if isinstance(n, ast.ClassDef) and n.name.startswith("S")}
    core = {k: v for k, v in seg.items() if k in {c.__name__ for c in (ST.CLASSES[s] for s in ST.ORDER[:10])}}
    assert len(core) == 10
    assert hashlib.sha256("".join(core[k] for k in sorted(core)).encode()).hexdigest() == \
        "7e07b54c2b150a79407e153c43306d9cdc72f4dccf49155bd0e58f16fd0b0f6f"
    assert hashlib.sha256(open(CS.__file__, "rb").read()).hexdigest() == \
        "b58e24d20305a76975e4f5bff8969499bcf968c7ce75be0e32bb58c04b6c60ba"            # chart_spec.py: S20/S21 boş seri kaydı eklendikçe güncellendi (2026-12-07)
