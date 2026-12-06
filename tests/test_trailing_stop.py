"""Common trailing stop (Risk Manager policy + mode adapters).  Every price, candle and position here is a
SYNTHETIC TEST FIXTURE; nothing is sent to any exchange."""
import json

import pytest

from execution_agent.stop_adapters import ExchangeStopAdapter, PaperStopAdapter, adapter_for
from risk_agent import trailing as TS

IV = 900_000
P = {"enabled": True, "activation_r": 0.5, "atr_mult": 1.0, "atr_period": 14, "atr_timeframe": "15m",
     "management_interval": "15m"}


def _pos(side=1, entry=100.0, stop=98.0, opened=0):
    return {"side": side, "avg_entry": entry, "stop": stop, "opened_ms": opened, "trigger_source": "MARK_PRICE"}


def _st(pos, initial=None, late=False, params=None):
    return TS.new_state(dict(P, **(params or {})), pos, pos["stop"] if initial is None else initial, 0, late)


def atr_const(v):
    return lambda close_ms: (v, {"timeframe": "15m", "period": 14, "tf_bar_open_ms": close_ms - IV, "bars_used": 30})


# ------------------------------------------------------------------ pure policy (trailing-2)
P2 = {"enabled": True, "activation_r": 0.5, "atr_mult": 0.75, "atr_period": 14}
C_OK = TS.cost_inputs(0.05, "OK", 0.0, "OK", 0.0005, 0.0005)          # entry fee 0.05 USDT, taker 5 bps, slip 5 bps


def _d(side=1, entry=100.0, stop0=98.0, cur=None, mark=100.0, best=None, atr=1.0, tick=0.01, costs=C_OK, qty=1.0):
    return TS.decide(P2, side, entry, qty, stop0, stop0 if cur is None else cur, mark, mark if best is None else best,
                     atr, tick, costs)


def test_breakeven_is_cost_adjusted_and_exact_inverse_of_net_pnl():
    be = TS.breakeven_level(1, 100.0, 1.0, 0.05, 0.0, 0.0005, 0.0005)
    assert be == pytest.approx(100.05 / 0.999) and be != 100.0                  # not the entry price
    assert TS.net_upnl(1, 100.0, 1.0, be, 0.05, 0.0, 0.0005, 0.0005) == pytest.approx(0.0, abs=1e-12)
    bs = TS.breakeven_level(-1, 100.0, 2.0, 0.1, -0.02, 0.0005, 0.0005)         # funding paid raises the bar
    assert TS.net_upnl(-1, 100.0, 2.0, bs, 0.1, -0.02, 0.0005, 0.0005) == pytest.approx(0.0, abs=1e-12) and bs < 100


def test_long_breakeven_when_net_positive_then_atr_after_half_r():
    d = _d(mark=100.1)                                                          # net < 0 after costs
    assert d["status"] == "WAITING_NET_PROFIT" and d["proposal"] is None and d["net_upnl"] < 0
    d = _d(mark=100.5)                                                          # net > 0, MFE 0.25R: BE only
    assert d["net_upnl"] > 0 and not d["activated"] and d["kind"] == "BREAKEVEN"
    assert d["proposal"] == pytest.approx(100.16) and d["proposal"] >= d["breakeven"]  # tick-rounded UP (protective)
    d = _d(mark=101.2)                                                          # MFE 0.6R: ATR 101.2 - 0.75
    assert d["activated"] and d["kind"] == "ATR_TRAILING" and d["proposal"] == pytest.approx(100.45)
    d = _d(mark=101.2, atr=2.0)                                                 # ATR candidate worse than BE -> BE kept
    assert d["kind"] == "BREAKEVEN" and d["proposal"] == pytest.approx(100.16) and "başabaş korunur" in d["rule"]


def test_tightens_only_by_at_least_one_tick_and_never_triggers_at_once():
    assert _d(mark=101.2, cur=100.45)["status"] == "HOLD_NO_TICK_IMPROVEMENT"      # same level
    assert _d(mark=101.199, best=101.199, cur=100.45)["status"] == "HOLD_NO_TICK_IMPROVEMENT"
    assert _d(mark=101.2, cur=100.5)["status"] == "HOLD_NO_TICK_IMPROVEMENT"       # never loosened
    d = _d(mark=100.165)                                                          # BE 100.16 vs mark: < 1 tick away
    assert d["status"] == "WAIT_PRICE_WOULD_TRIGGER" and d["proposal"] is None
    assert _d(mark=101.2, tick=None)["status"] == "TICK_SIZE_UNKNOWN"


def test_short_mirror():
    d = _d(side=-1, entry=100.0, stop0=102.0, mark=99.5)
    assert d["kind"] == "BREAKEVEN" and d["proposal"] <= d["breakeven"] and d["proposal"] == pytest.approx(99.85)
    d = _d(side=-1, entry=100.0, stop0=102.0, mark=98.8)                         # MFE 0.6R: 98.8 + 0.75
    assert d["kind"] == "ATR_TRAILING" and d["proposal"] == pytest.approx(99.55)
    assert _d(side=-1, entry=100.0, stop0=102.0, mark=98.8, cur=99.4)["status"] == "HOLD_NO_TICK_IMPROVEMENT"


def test_incomplete_costs_never_read_as_zero():
    c = TS.cost_inputs(None, "NON_USDT:BNB", 0.0, "OK", 0.0005, 0.0005)
    d = _d(mark=100.5, costs=c)
    assert d["breakeven"] is None and d["breakeven_status"].startswith("INCOMPLETE") and d["proposal"] is None
    d = _d(mark=101.2, costs=c)                                                 # ATR rule still protects
    assert d["kind"] == "ATR_TRAILING" and d["proposal"] == pytest.approx(100.45)
    assert TS.cost_inputs(0.05, "OK", None, "UNAVAILABLE", 0.0005, 0.0005)["missing"]


def test_mark_state_persists_best_and_ignores_old_updates():
    pos = {"side": 1, "avg_entry": 100.0, "stop": 98.0, "qty": 1.0, "opened_ms": 0}
    st = TS.new_state(dict(P2, atr_timeframe="15m"), pos, 98.0, 0, False)
    atr = atr_const(1.0)
    st, u = TS.step_mark(st, pos, 101.2, 10, atr, C_OK, 0.01)
    assert u["new_stop"] == pytest.approx(100.45) and st["best_price"] == 101.2 and st["mfe_r"] == pytest.approx(0.6)
    st2, u2 = TS.step_mark(st, pos, 105.0, 5, atr, C_OK, 0.01)                   # older update: ignored
    assert st2 == st and u2 is None
    st, u = TS.step_mark(st, pos, 100.9, 20, atr, C_OK, 0.01)                   # mark falls: best kept
    assert st["best_price"] == 101.2 and u["new_stop"] == pytest.approx(100.45)


def test_no_initial_stop_or_zero_r_is_an_error_and_never_moves_the_stop():
    pos = _pos()
    st = TS.new_state(P, pos, None, 0, False)
    assert st["status"] == "ERROR_NO_INITIAL_STOP" and st["notes"]
    st2, u = TS.step(st, pos, (0, 110.0, 100.0, 109.0), atr_const(1.0))
    assert u is None and st2["status"] == "ERROR_NO_INITIAL_STOP"
    assert TS.new_state(P, pos, 100.0, 0, False)["status"] == "ERROR_NO_INITIAL_STOP"   # R = 0
    assert TS.new_state(dict(P, enabled=False), pos, 98.0, 0, False)["status"] == "DISABLED"


def test_backtest_bar_step_uses_close_as_mark_and_applies_next_bar():
    pos = dict(_pos(), qty=1.0)
    st = _st(pos, params={"atr_mult": 0.75})
    st, u = TS.step(st, pos, (0, 101.3, 99.8, 101.0), atr_const(1.0), C_OK, 0.01)
    assert u["kind"] == "ATR_TRAILING" and u["new_stop"] == pytest.approx(100.55)   # 101.3 - 0.75, below close
    assert u["applies_from_ms"] == IV                                             # bar close: from the NEXT bar


def test_entry_bar_before_fill_and_repeated_bars_are_ignored():
    pos = _pos(opened=IV + 300)                       # filled 300 ms after the bar opened
    st = _st(pos)
    st, u = TS.step(st, pos, (IV, 105.0, 99.0, 104.0), atr_const(1.0))
    assert st["best_price"] is None                   # the part of the entry bar before the fill is unknown
    st, _ = TS.step(st, pos, (2 * IV, 100.6, 99.9, 100.4), atr_const(1.0))
    assert st["best_price"] == 100.6
    st2, u = TS.step(st, pos, (2 * IV, 120.0, 99.0, 119.0), atr_const(1.0))
    assert st2 == st and u is None                    # same bar twice: idempotent


def test_late_start_only_tracks_from_now():
    pos = _pos(opened=0)
    st = TS.new_state(P, pos, 98.0, 10 * IV, True)
    assert st["started_late"] and st["track_from_ms"] == 10 * IV and "TRAIL_STARTED_LATE" in st["notes"][0]
    st, _ = TS.step(st, pos, (5 * IV, 130.0, 99.0, 129.0), atr_const(1.0))
    assert st["best_price"] is None                   # unknown past moves are never assumed


# ------------------------------------------------------------------ ATR source
def test_atr_uses_complete_closed_buckets_only_and_no_future_bars():
    bars = [(i * IV, 101.0, 99.0, 100.0) for i in range(4 * 20)]
    v, info = TS.atr_value(bars, "1h", 14, 4 * 20 * IV)
    assert v == pytest.approx(2.0) and info["bars_used"] == 20
    v2, info2 = TS.atr_value(bars, "1h", 14, 4 * 16 * IV - 1)                      # cut before bucket 16 closes
    assert info2["bars_used"] == 15
    gap = [b for b in bars if b[0] != 30 * IV]                                    # a missing 15m bar
    v3, info3 = TS.atr_value(gap, "1h", 14, 4 * 20 * IV)
    assert v3 is None and "INSUFFICIENT" in info3                                 # never bridged
    assert TS.atr_value(bars[:20], "1h", 14, 10 ** 13)[0] is None


# ------------------------------------------------------------------ settings
def test_settings_general_strategy_override_and_persistence(tmp_path):
    path = str(tmp_path / "ts.json")
    s = TS.TrailingSettings({"activation_r": 0.5, "atr_mult": 1.0}, path)
    e = s.effective("S02_EMA_TREND", "1h")
    assert e["enabled"] and e["activation_r"] == 0.5 and e["atr_timeframe"] == "1h" and e["source"] == "GENERAL"
    ok, err, _ = s.update(strategies={"S02_EMA_TREND": {"mode": "CUSTOM", "activation_r": 0.75, "atr_mult": 1.25,
                                                        "atr_timeframe": "4h"},
                                      "S03_FVG": {"mode": "OFF"}})
    assert ok, err
    assert s.effective("S02_EMA_TREND", "1h")["atr_mult"] == 1.25
    assert s.effective("S02_EMA_TREND", "1h")["atr_timeframe"] == "4h"
    assert s.effective("S03_FVG", "15m")["enabled"] is False
    assert s.effective("S01_ALPHATREND", "15m")["enabled"] is True                 # all others: default on
    s2 = TS.TrailingSettings({}, path)
    assert s2.version == s.version and s2.effective("S03_FVG", "15m")["enabled"] is False
    for bad in ({"general": {"activation_r": -1}}, {"general": {"management_interval": "1h"}},
                {"strategies": {"S01_ALPHATREND": {"mode": "CUSTOM"}}}):
        ok, err, _ = s.update(bad.get("general"), bad.get("strategies"))
        assert not ok and err
    (tmp_path / "ts.json").write_text(json.dumps({"general": {"atr_mult": "x"}}), encoding="utf-8")
    assert TS.TrailingSettings({}, path).problems()                               # invalid file: visible


# ------------------------------------------------------------------ adapters
def test_exchange_adapter_is_not_connected_and_changes_nothing():
    pos = {"symbol": "BTCUSDT", "stop": 98.0, "position_id": "p"}
    a = adapter_for("LIVE", None)
    assert isinstance(a, ExchangeStopAdapter) and not a.connected
    r = a.replace_stop(pos, 99.0, 0, "TRAILING_STOP", {})
    assert r["status"] == "NOT_CONNECTED" and pos["stop"] == 98.0
    assert isinstance(adapter_for("TESTNET", None), ExchangeStopAdapter)
    assert isinstance(adapter_for("PAPER_REALTIME", object()), PaperStopAdapter)


# ------------------------------------------------------------------ PAPER through the real agents
def _open(stores=None):
    from .test_execution import IV as XIV, T0
    from .test_orchestrator import arrive, bar, stack
    S = stack(stores=stores or {})
    bar(S)
    arrive(S)
    S.st.direction["BTCUSDT"] = None                  # no new signals: only position management
    S.rm.trailing.warm("BTCUSDT", [{"open_time_ms": T0 - (30 - i) * XIV, "high": 100.5, "low": 99.5, "close": 100.0}
                                    for i in range(30)])
    return S, list(S.ex.positions.values())[0], T0


def _bar(S, bo, o, h, l, c):
    from .test_orchestrator import bar, packet
    p = packet(bo=bo)
    p.update(decision_cutoff_at_ms=bo + IV + 1, available_at_ms=bo + IV + 1, snapshot_id=f"d-BTCUSDT-{bo}")
    p["candle"] = {"open_time_ms": bo, "open": o, "high": h, "low": l, "close": c, "closed": True}
    now = bo + IV + 1000
    S.m.fresh(now, "BTCUSDT", c)
    return bar(S, p, now=now)


def test_paper_trailing_stop_moves_the_simulated_stop_and_closes_once_as_trailing_stop():
    S, pos, T0 = _open()
    assert pos["initial_stop"] == 98.0 and pos["stop_source"] == "INITIAL"
    _bar(S, T0, 100.2, 100.6, 100.0, 100.5)                  # entry bar (filled after its open): not used
    assert pos["trail"]["best_price"] is None
    _bar(S, T0 + IV, 100.5, 101.6, 100.4, 101.3)
    tr = pos["trail"]
    assert tr["activated"] and tr["status"] == "PROPOSE" and pos["stop_source"] == "TRAILING_STOP"
    assert pos["stop"] > 98.0 and tr["updates"][-1]["kind"] in ("BREAKEVEN", "ATR_TRAILING")
    so = S.ex.orders[pos["stop_order_id"]]
    assert so["trigger_price"] == pos["stop"]                # the simulated reduce-only stop moved
    assert pos["level_history"][-1]["why"] == "TRAILING_STOP"
    assert pos["level_history"][-1]["at_ms"] > T0 + 2 * IV   # applied after the bar it was computed from
    assert pos["target"] is not None and S.ex.orders[pos["target_order_id"]]["state"] == "SUBMITTED_SIMULATED"
    # live price stream crosses the new stop -> the existing paper exit path
    t = T0 + 2 * IV + 5000
    S.m.fresh(t, "BTCUSDT", pos["stop"] - 0.05)
    S.o.before(t)
    S.o.after(t)
    t2 = t + 1000
    S.m.fresh(t2, "BTCUSDT", pos["stop"] - 0.05)
    S.o.before(t2)
    S.o.after(t2)
    assert pos["state"] == "CLOSED" and pos["exit_reason"] == "TRAILING_STOP"
    assert S.ex.orders[pos["target_order_id"]]["state"] == "CANCELED"        # OCO: closed exactly once
    assert len([p for p in S.ex.positions.values() if p["symbol"] == "BTCUSDT"]) == 1   # never reversed


def test_restart_continues_the_trailing_state(tmp_path):
    from execution_agent.agent import ExecutionAgent
    from execution_agent.store import ExecutionStore
    st = ExecutionStore(str(tmp_path / "exec.db"))
    S, pos, T0 = _open({"exec": st})
    _bar(S, T0 + IV, 100.5, 101.6, 100.4, 101.3)
    before = json.loads(json.dumps(pos["trail"]))
    ex2 = ExecutionAgent(S.c, "TEST_FIXTURE", run_id="x-o", data=S.m, risk=S.rm, store=st, restore_ms=T0 + 3 * IV)
    p2 = ex2.positions[pos["position_id"]]
    assert p2["trail"] == before and p2["stop"] == pos["stop"] and p2["stop_source"] == "TRAILING_STOP"


def test_position_without_trail_state_starts_late_and_is_reported():
    S, pos, T0 = _open()
    pos.pop("initial_stop")                                   # as written by a version without this feature
    pos.pop("trail", None)
    out = _bar(S, T0 + IV, 100.5, 101.6, 100.4, 101.3)
    ev = [r for r in out if r.get("event") == "TRAILING_STOP_STARTED"]
    assert ev and ev[0]["started_late"] is True
    assert pos["trail"]["started_late"] and pos["trail"]["best_price"] is None   # tracking starts now
    assert pos["trail"]["initial_stop"] == 98.0                                   # from the entry order record


def test_manual_close_is_unchanged_with_trailing_active():
    S, pos, T0 = _open()
    _bar(S, T0 + IV, 100.5, 101.6, 100.4, 101.3)
    t = T0 + 2 * IV + 5000
    S.m.fresh(t, "BTCUSDT", 101.0)
    ok, code, _ = S.ex.manual_close(pos["position_id"], t, "test", "fixture")
    assert ok and pos["exit_reason"] == "MANUAL_CLOSE"


# ------------------------------------------------------------------ backtest: same policy, next bar only
def test_backtest_trailing_never_retroactive_never_loosens_and_off_changes_nothing(monkeypatch):
    from backtest import engine as BE
    from execution_agent.agent import ExecutionAgent as EA
    from .test_coordinator import _bt
    ups, exits = [], []
    ou, oc = EA.update_stop, EA._candle_exit

    def us(self, sym, new, t, strategy_id=None, source=None, trail_state=None):
        p = self._pos_for(sym)
        old = p["stop"]
        r = ou(self, sym, new, t, strategy_id, source, trail_state)
        if source == "TRAILING_STOP":
            ups.append((p["side"], old, p["stop"], trail_state["updates"][-1]))
        return r

    def ce(self, pos, hit, bar, t, slip):
        if pos.get("stop_source") == "TRAILING_STOP" and hit[0] == "STOP":
            exits.append((bar.open_ms, pos["trail"]["updates"][-1]["computed_at_ms"]))
        return oc(self, pos, hit, bar, t, slip)
    monkeypatch.setattr(EA, "update_stop", us)
    monkeypatch.setattr(EA, "_candle_exit", ce)
    r = _bt()
    assert ups and exits
    for side, old, new, u in ups:
        assert (new > old) if side == 1 else (new < old)
        if u["kind"] == "BREAKEVEN":                                # BE level only when the cost data was complete
            assert u["breakeven"] is not None and ((new >= u["breakeven"]) if side == 1 else (new <= u["breakeven"]))
        assert u["kind"] in ("BREAKEVEN", "ATR_TRAILING")
        assert u["applied_ms"] > u["computed_at_ms"] - 1
    assert all(bo >= computed for bo, computed in exits)           # stop hit only in bars after it was set
    assert any(t["exit_reason"] == "TRAILING_STOP" for t in r["trades"])
    monkeypatch.setattr(EA, "update_stop", ou)
    monkeypatch.setattr(EA, "_candle_exit", oc)
    orig = BE.run_one

    def off(base, p, *a, **k):
        p = dict(p, trailing={"version": 1, "general": dict(TS.DEFAULTS, enabled=False), "strategies": {}})
        return orig(base, p, *a, **k)
    monkeypatch.setattr(BE, "run_one", off)
    r_off = _bt()
    assert not any(t["exit_reason"] == "TRAILING_STOP" for t in r_off["trades"])


def test_comparison_grid_jobs_variants_and_no_ranking():
    from backtest import trailing_compare as TC
    p = {"strategies": ["S02_EMA_TREND", "S07_SQUEEZE"], "trailing_compare": True, "start_ms": 0, "end_ms": 4 * IV,
         "trailing": {"version": 3, "general": dict(TS.DEFAULTS), "strategies": {"S07_SQUEEZE": {"mode": "OFF"}}}}
    jobs = TC.jobs(p)
    assert len(jobs) == 2 * 13 and all(a == [lbl.split("|")[1]] for lbl, a in jobs)
    q = TC.variant_params(p, "TSCMP|S02_EMA_TREND|0.75|1.25")
    assert q["trailing"]["strategies"]["S02_EMA_TREND"] == {"mode": "CUSTOM", "activation_r": 0.75, "atr_mult": 1.25}
    assert q["trailing"]["strategies"]["S07_SQUEEZE"] == {"mode": "OFF"} and q["trailing_compare"] is False
    assert TC.variant_params(p, "TSCMP|S07_SQUEEZE|OFF")["trailing"]["strategies"]["S07_SQUEEZE"] == {"mode": "OFF"}
    assert p["trailing"]["strategies"] == {"S07_SQUEEZE": {"mode": "OFF"}}        # the run's own snapshot untouched

    def tr(net, k):
        return {"status": "CLOSED", "net_usdt": net, "gross_usdt": net + 1, "exit_ms": k * IV + 10, "entry_ms": k * IV,
                "symbol": "BTCUSDT", "qty": 1.0, "entry_price": 100.0, "direction": "LONG", "fees_usdt": 1.0,
                "funding_usdt": 0.0, "slippage_effect_usdt": 0.0, "exit_reason": "TRAILING_STOP"}
    res = {lbl: {"trades": [tr(1.0 if "0.5" in lbl else -1.0, k) for k in range(4)], "integrity": []}
           for lbl, _ in jobs if lbl.startswith("TSCMP|S02")}
    out = TC.build(p, {"BTCUSDT": []}, res, {"S02_EMA_TREND": {"timeframe": "1h"}})
    rows = out["strategies"]["S02_EMA_TREND"]["rows"]
    assert list(rows)[0] == "OFF" and "0.5|0.75" in rows                       # grid order, not sorted
    assert rows["0.5|1.0"]["positive_windows"] == 4 and rows["0.75|1.0"]["positive_windows"] == 0
    assert 0 < rows["0.5|1.0"]["neighbour_sign_agreement"] < 1
    assert any("otomatik" in n for n in out["notes"])
    assert not any("best" in k for k in rows)


def test_api_view_and_update():
    from types import SimpleNamespace
    from memobot import trailing_api as TA
    from strategy_agent.suite.settings import SettingsStore
    s = TS.TrailingSettings()
    ctx = SimpleNamespace(risk=SimpleNamespace(trailing=SimpleNamespace(settings=s)), settings=SettingsStore(None),
                          execution=None)
    code, v = TA.view(ctx, 0)
    assert code == 200 and len(v["strategies"]) == 19 and all(r["effective"]["enabled"] for r in v["strategies"])
    assert {a["mode"]: a["available"] for a in v["adapters"]} == {"BINANCE DEMO": True, "Backtest": True, "LIVE": False}
    assert "doğrulanır" in [a for a in v["adapters"] if a["mode"] == "BINANCE DEMO"][0]["detail"]
    assert TA.update(ctx, {"general": {"activation_r": 0}}, 0)[0] == 400
    assert TA.update(ctx, {"strategies": {"NOPE": {"mode": "OFF"}}}, 0)[0] == 400
    code, r = TA.update(ctx, {"general": {"activation_r": 0.75}}, 0)
    assert code == 200 and s.general["activation_r"] == 0.75
    assert TA.view(SimpleNamespace(risk=None), 0)[0] == 503
