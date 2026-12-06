"""Risk Ajanı → Risk Ayarları: editable existing limits, per-environment profiles, save-first, new entries only.
Market / exchange are TEST FIXTURES (tests/test_execution.Mkt, tests/test_testnet_exec.FakeDemo)."""
import json
import os

import pytest

from risk_agent.manager import RiskManager

from .test_binance_demo import T, demo, open_long
from .test_execution import NORMAL, cand


def test_defaults_come_from_config_and_max_positions_is_1_to_50(tmp_path):
    fake, sv, tn, m, rm, ex, o = demo(stores={"limits": str(tmp_path / "risk_limits.json")})
    v = rm.limits_view(T)
    assert v["effective"] == v["config"] and v["config"]["max_positions"] == 2 and v["active_env"] == "BINANCE_DEMO"
    assert [g["title"] for g in v["groups"]] == ["İşlem başı risk", "Günlük zarar", "Toplam maruziyet", "Pozisyon sayısı",
                                                 "Düşüş kilidi", "Kaldıraç"]
    assert all(set(f) >= {"measures", "unit", "blocks"} for f in v["fields"].values())       # Turkish explanations
    assert "İstanbul" in v["fields"]["daily_loss_limit_pct"]["measures"] and v["daily_loss"]["timezone"] == "Europe/Istanbul"
    assert "artırmak diğerlerini artırmaz" in v["independent_note"]
    for good in (1, 50):
        assert rm.preview_limits({"max_positions": good}, T)[0] == []
    for bad in (0, 51, 2.5, "3", True):
        assert rm.apply_limits({"max_positions": bad, "confirm": True}, T)[0] == 400
    assert rm.limits()["max_positions"] == 2                                      # nothing changed
    u = rm.usage(T)
    assert u["max_positions"] == {"used": 0, "limit": 2, "detail": "0 açık + 0 bekleyen giriş"}


def test_save_failure_applies_nothing_and_says_so(tmp_path):
    bad = str(tmp_path / "missing-dir" / "risk_limits.json")
    fake, sv, tn, m, rm, ex, o = demo(stores={"limits": bad})
    code, out, recs = rm.apply_limits({"max_positions": 1}, T)
    assert code == 500 and out["applied"] is False and "UYGULANMADI" in out["error"] and recs == []
    assert rm.limits()["max_positions"] == 2 and rm.limits_view(T)["history"] == []


def test_environments_are_separate_and_live_is_locked(tmp_path):
    path = str(tmp_path / "risk_limits.json")
    fake, sv, tn, m, rm, ex, o = demo(stores={"limits": path})
    code, out, _ = rm.apply_limits({"env": "BACKTEST", "max_positions": 7, "daily_loss_limit_pct": 3.0, "confirm": True},
                                   T, by="ayse")
    assert code == 200 and out["env"] == "BACKTEST"
    assert rm.limits()["max_positions"] == 2 and rm.limits()["daily_loss_limit_pct"] == 1.5   # active env untouched
    assert rm.limits_view(T, "BACKTEST")["effective"]["max_positions"] == 7
    assert rm.limits_view(T, "BACKTEST")["capacity"] is None                    # usage only for the running account
    assert rm.apply_limits({"env": "LIVE", "max_positions": 1}, T)[1]["code"] == "LIVE_LOCKED"
    assert rm.apply_limits({"max_positions": 1}, T)[0] == 200                   # BINANCE_DEMO decrease
    raw = json.load(open(path, encoding="utf-8"))
    assert raw["profiles"]["BACKTEST"]["limits"]["max_positions"] == 7 and raw["profiles"]["BINANCE_DEMO"]["limits"] == \
        {"max_positions": 1}
    a = raw["profiles"]["BACKTEST"]["history"][-1]
    assert a["env"] == "BACKTEST" and a["by"] == "ayse" and a["at_ms"] == T and \
        {(c["field"], c["old"], c["new"]) for c in a["changes"]} == {("max_positions", 2, 7), ("daily_loss_limit_pct", 1.5, 3.0)}
    # restart: each environment reads its own profile
    rm2 = RiskManager(ex.cfg, "LIVE", run_id="r2", data=m, limits_path=path, exec_mode="BINANCE_DEMO")
    rb = RiskManager(ex.cfg, "REPLAY", run_id="rb", data=m, limits_path=path)
    assert rm2.limits()["max_positions"] == 1 and rb.limits()["max_positions"] == 7 and rb.active_env == "BACKTEST"


def test_old_single_profile_file_is_read_as_binance_demo(tmp_path):
    path = tmp_path / "risk_limits.json"
    path.write_text(json.dumps({"limits": {"max_positions": 4}, "version": 3, "history": []}), encoding="utf-8")
    fake, sv, tn, m, rm, ex, o = demo(stores={"limits": str(path)})
    assert rm.limits()["max_positions"] == 4 and rm.limits_view(T)["info"]["version"] == 3


def test_lowering_max_positions_never_closes_and_blocks_with_reason(tmp_path):
    fake, sv, tn, m, rm, ex, o = demo(stores={"limits": str(tmp_path / "r.json")})
    rm.apply_limits({"max_positions": 3, "confirm": True}, T)
    pos, _ = open_long(fake, sv, tn, m, rm, ex, o)
    q0, stop0 = pos["qty"], pos["stop"]
    pv = rm.preview_limits({"max_positions": 1}, T)[1]
    assert pv["effect"]["free_slots_new"] == 0
    assert rm.apply_limits({"max_positions": 1}, T)[0] == 200
    assert pos["state"] == "OPEN" and pos["qty"] == q0 and pos["stop"] == stop0          # nothing closed / changed
    m.fresh(T + 1000)
    ok, d, _ = rm.on_candidate(cand(sym="ETHUSDT", sid="s2", t=T + 1000), NORMAL, T + 1000)
    assert not ok and "POSITION_LIMIT" in d["reason_codes"]


def test_slot_reservation_counts_pending_entries_atomically(tmp_path):
    fake, sv, tn, m, rm, ex, o = demo(stores={"limits": str(tmp_path / "r.json")})
    rm.apply_limits({"max_positions": 1}, T)
    tn.reconcile()
    m.fresh(T)
    ok1, d1, _ = rm.on_candidate(cand(sid="a", t=T), NORMAL, T)               # approved, not yet filled -> slot taken
    ok2, d2, _ = rm.on_candidate(cand(sym="ETHUSDT", sid="b", t=T), NORMAL, T)
    assert ok1 and not ok2 and "POSITION_LIMIT" in d2["reason_codes"]
    assert rm.capacity(T)["slots_used"] == 1 and rm.capacity(T)["pending_entries"] == 1


def test_daily_loss_and_drawdown_limits_use_saved_values_and_never_reset_counters(tmp_path):
    fake, sv, tn, m, rm, ex, o = demo(stores={"limits": str(tmp_path / "r.json")})
    rm.update(T + 5, force=True)
    start, peak = rm.day_start, rm.peak
    eq = rm.equity(T + 5)[0]
    # simulate an intraday loss of 0.8 % (fixture: the realized ledger) -> below 1.5 %, above a new 0.5 % limit
    rm.realized -= eq * 0.008
    rm.update(T + 2000, force=True)
    assert rm.daily_lock_day is None
    assert rm.apply_limits({"daily_loss_limit_pct": 0.5}, T + 3000)[0] == 200
    assert rm.day_start == start and rm.peak == peak                            # counters not reset by the change
    rm.update(T + 4000, force=True)
    assert rm.daily_lock_day == rm.day_key and "DAILY_LOSS_LIMIT" in rm.entry_block_reasons(T + 4000)
    # raising the limit again does not lift today's lock
    assert rm.apply_limits({"daily_loss_limit_pct": 2.0, "confirm": True}, T + 5000)[0] == 200
    rm.update(T + 6000, force=True)
    assert rm.daily_lock_day == rm.day_key
    # drawdown lock threshold from the saved profile; raising it does not unlock
    assert rm.apply_limits({"drawdown_lock_pct": 0.5}, T + 7000)[0] == 200
    rm.update(T + 8000, force=True)
    assert rm.dd_lock is not None
    assert rm.apply_limits({"drawdown_lock_pct": 10.0, "confirm": True}, T + 9000)[0] == 200
    rm.update(T + 10_000, force=True)
    assert rm.dd_lock is not None


def test_no_limit_change_touches_the_kill_switch(tmp_path):
    fake, sv, tn, m, rm, ex, o = demo(stores={"limits": str(tmp_path / "r.json")})
    ex.set_kill_switch(True, "op", "test", T)
    for body in ({"max_positions": 50, "confirm": True}, {"risk_per_trade_pct": 0.5, "total_reserved_risk_pct": 5.0,
                                                          "confirm": True}, {"max_gross_notional_x_equity": 5.0, "confirm": True}):
        assert rm.apply_limits(body, T)[0] == 200
    assert ex.kill_switch() is not None


def test_backtest_runs_use_the_backtest_profile_frozen_in_the_snapshot(tmp_path):
    from backtest.engine import bt_config, risk_snapshot
    from .test_execution import C
    p = {"symbols": ["BTCUSDT"], "capital": 1000, "fee_bps": 5, "slippage_bps": 2, "include_fees": True,
         "include_slippage": True, "risk_limits": {"max_positions": 9, "daily_loss_limit_pct": 2.5,
                                                    "risk_per_trade_pct": 0.1, "drawdown_lock_pct": 8.0}}
    bc = bt_config(C(), p)
    rs = risk_snapshot(bc)["values"]
    assert rs["max_positions"] == 9 and rs["daily_loss_limit_pct"] == 2.5 and rs["drawdown_lock_pct"] == 8.0
    assert rs["normal"]["risk_per_trade_pct"] == 0.1
    assert RiskManager(bc, "REPLAY", run_id="x").limits()["max_positions"] == 9
    assert C().risk.max_positions == 2                                         # base config untouched


def test_per_trade_margin_cap_is_user_set_and_off_by_default(tmp_path):
    fake, sv, tn, m, rm, ex, o = demo(stores={"limits": str(tmp_path / "r.json")})
    assert rm.limits()["max_margin_per_trade_usdt"] == 0.0                     # off unless the user sets it
    m.fresh(T)
    ok0, d0, _ = rm.on_candidate(cand(sid="a0", t=T), NORMAL, T)
    assert ok0 and "margin_per_trade" not in d0["sizing"]["caps_notional"]
    rm.on_cancel("a0", T) if hasattr(rm, "on_cancel") else rm.pending.pop("a0", None)
    for bad in (-1, "200", True):
        assert rm.apply_limits({"max_margin_per_trade_usdt": bad, "confirm": True}, T)[0] == 400
    assert rm.apply_limits({"max_margin_per_trade_usdt": 50, "confirm": True}, T)[0] == 200
    lev = rm.r.leverage
    m.fresh(T + 1000)
    ok, d, _ = rm.on_candidate(cand(sid="a1", t=T + 1000), NORMAL, T + 1000)
    assert ok and d["sizing"]["caps_notional"]["margin_per_trade"] == 50 * lev
    assert d["notional"] <= 50 * lev + 1e-9 and d["margin"] <= 50 + 1e-9 and d["sizing"]["binding"] == "margin_per_trade"
    assert "nominal" in rm.usage(T)["max_margin_per_trade_usdt"]["detail"]
    assert rm.preview_limits({"max_margin_per_trade_usdt": 80}, T)[1]["increase"] is True     # 50 -> 80 looser
    assert rm.preview_limits({"max_margin_per_trade_usdt": 0}, T)[1]["increase"] is True      # 50 -> off looser
    assert rm.preview_limits({"max_margin_per_trade_usdt": 20}, T)[1]["increase"] is False    # tighter
    assert rm.apply_limits({"max_margin_per_trade_usdt": 0, "confirm": True}, T)[0] == 200    # back to off


def test_leverage_is_editable_1_to_20_and_drives_margin_and_demo_alignment(tmp_path):
    fake, sv, tn, m, rm, ex, o = demo(stores={"limits": str(tmp_path / "r.json")})
    assert rm.limits()["leverage"] == 3.0 and rm.limits_view(T)["fields"]["leverage"]["max"] == 20
    for bad in (0, 21, 2.5, "10"):
        assert rm.apply_limits({"leverage": bad, "confirm": True}, T)[0] == 400
    pv = rm.preview_limits({"leverage": 10}, T)[1]
    assert pv["increase"] is True                                              # higher leverage needs confirmation
    assert rm.apply_limits({"leverage": 10, "max_margin_per_trade_usdt": 200, "confirm": True}, T)[0] == 200
    tn.leverage_fn = rm.leverage_now
    assert tn.want_leverage() == 10.0
    m.fresh(T + 1000)
    ok, d, _ = rm.on_candidate(cand(sid="L1", t=T + 1000), NORMAL, T + 1000)
    assert ok and abs(d["margin"] - d["notional"] / 10) < 1e-9
    assert d["sizing"]["caps_notional"]["margin_per_trade"] == 2000.0            # 200 USDT x 10x
