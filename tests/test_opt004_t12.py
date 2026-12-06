"""OPT-004 T12: cost-adjusted break-even - missing inputs are UNRATED + reason (never zero), fee-rate source is
carried, report section from STOP_UPDATED events.  All prices / events are SYNTHETIC TEST FIXTURES; nothing is sent
to any exchange."""
from types import SimpleNamespace

import pytest

from risk_agent import trail_methods as TM
from risk_agent import trailing as TS

P2 = {"enabled": True, "activation_r": 0.5, "atr_mult": 0.75, "atr_period": 14}
C_OK = TS.cost_inputs(0.05, "OK", 0.0, "OK", 0.0005, 0.0005, fee_rate_source="CONFIG")


def _d(side=1, entry=100.0, stop0=98.0, mark=100.0, atr=1.0, costs=C_OK, qty=1.0, params=None):
    return TS.decide(dict(P2, **(params or {})), side, entry, qty, stop0, stop0, mark, mark, atr, 0.01, costs)


# ------------------------------------------------------------------ breakeven_level inverse of net_upnl
@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize("funding", [-0.03, 0.0, 0.04])          # paid (negative) / none / received (positive)
def test_breakeven_level_is_inverse_of_net_upnl(side, funding):
    be = TS.breakeven_level(side, 100.0, 2.0, 0.1, funding, 0.0005, 0.0003)
    assert TS.net_upnl(side, 100.0, 2.0, be, 0.1, funding, 0.0005, 0.0003) == pytest.approx(0.0, abs=1e-10)
    # paid funding moves the level in the unfavourable direction versus received funding
    paid = TS.breakeven_level(side, 100.0, 2.0, 0.1, -0.03, 0.0005, 0.0003)
    got = TS.breakeven_level(side, 100.0, 2.0, 0.1, 0.04, 0.0005, 0.0003)
    assert (paid > got) if side == 1 else (paid < got)


# ------------------------------------------------------------------ missing inputs
@pytest.mark.parametrize("args,reason", [
    ((None, "NO_FILLS", 0.0, "OK", 0.0005, 0.0005), "ENTRY_COMMISSION_NO_FILLS"),
    ((None, "NON_USDT:BNB", 0.0, "OK", 0.0005, 0.0005), "ENTRY_COMMISSION_NON_USDT:BNB"),
    ((0.05, "OK", None, "UNAVAILABLE", 0.0005, 0.0005), "FUNDING_UNAVAILABLE"),
    ((0.05, "OK", 0.0, "OK", None, 0.0005), "EXIT_FEE_RATE_UNKNOWN"),
    ((0.05, "OK", 0.0, "OK", 0.0005, None), "SLIPPAGE_ESTIMATE_UNKNOWN"),
])
def test_missing_cost_input_is_incomplete_unrated_no_be_candidate_atr_unchanged(args, reason):
    c = TS.cost_inputs(*args)
    assert reason in c["missing"]
    d = _d(mark=100.5, costs=c)                                       # net would be > 0 with full data
    assert d["breakeven"] is None and d["breakeven_status"] == "INCOMPLETE:" + ",".join(c["missing"])
    assert d["proposal"] is None and d["status"] == "BREAKEVEN_INCOMPLETE"       # runtime strings unchanged
    v = TS.breakeven_view(d)
    assert v["status"] == "UNRATED" and reason in v["reasons"]
    d = _d(mark=101.2, costs=c)                                       # ATR rule unchanged
    assert d["kind"] == "ATR_TRAILING" and d["proposal"] == pytest.approx(100.45)
    assert d["breakeven"] is None


def test_breakeven_view_passthrough_and_unknown():
    assert TS.breakeven_view({"breakeven_status": "ELIGIBLE"}) == {"status": "ELIGIBLE", "reasons": []}
    assert TS.breakeven_view({})["status"] == "UNRATED" and TS.breakeven_view(None)["reasons"]


def test_fee_rate_source_carried_to_decision_and_update():
    assert C_OK["fee_rate_source"] == "CONFIG" and TS.cost_inputs(0.05, "OK", 0.0, "OK", 0.0005, 0.0005)["fee_rate_source"] is None
    d = _d(mark=100.5)
    assert d["fee_rate_source"] == "CONFIG" and d["slip"] == 0.0005 and d["entry_fee"] == 0.05 and d["funding"] == 0.0
    st = {"best_price": 100.5, "atr": None, "atr_info": None, "params": P2}
    u = TS._upd(st, d, {"stop": 98.0}, 1, 100.5, {})
    assert u["fee_rate_source"] == "CONFIG" and u["slip"] == 0.0005 and u["breakeven_status"] == "ELIGIBLE"
    assert u["entry_fee"] == 0.05 and u["funding"] == 0.0


def test_buffer_bps_moves_breakeven_only_protectively():
    for side, stop0, mark in ((1, 98.0, 101.0), (-1, 102.0, 99.0)):
        base = _d(side=side, stop0=stop0, mark=mark)["breakeven"]
        buf = _d(side=side, stop0=stop0, mark=mark, params={"breakeven_buffer_bps": 10})["breakeven"]
        assert (buf > base) if side == 1 else (buf < base)
        assert abs(buf - base) == pytest.approx(100.0 * 10 / 10000)


# ------------------------------------------------------------------ backtest qty missing
def test_backtest_qty_missing_is_position_qty_unknown_be_skipped_atr_runs():
    pos = {"side": 1, "avg_entry": 100.0, "stop": 98.0, "opened_ms": 0}                 # no qty anywhere
    st = TS.new_state(dict(P2, atr_timeframe="15m"), pos, 98.0, 0, False)
    atr = lambda close_ms: (1.0, {"timeframe": "15m", "period": 14, "tf_bar_open_ms": close_ms - TS.IV, "bars_used": 30})
    st, u = TS.step(st, pos, (0, 101.2, 100.0, 101.2), atr, C_OK, 0.01)
    assert st["breakeven"] is None and st["breakeven_status"].startswith("INCOMPLETE")
    assert "POSITION_QTY_UNKNOWN" in st["breakeven_status"]
    v = TS.breakeven_view(st)
    assert v["status"] == "UNRATED" and "POSITION_QTY_UNKNOWN" in v["reasons"]
    assert u is not None and u["kind"] == "ATR_TRAILING" and u["new_stop"] == pytest.approx(100.45)
    assert C_OK["missing"] == []                                                         # caller's costs not mutated


# ------------------------------------------------------------------ demo_costs
def _agent(risk):
    from execution_agent.demo import DemoMixin

    class A(DemoMixin):
        pass
    a = A()
    a.x = SimpleNamespace(taker_fee_rate=0.0005)
    a.exchange = SimpleNamespace(taker_rate={"BTCUSDT": 0.0004}.get)
    a.risk = risk
    return a


POS = {"symbol": "BTCUSDT", "exchange": {"entry_commission_usdt": 0.5, "commission_status": "OK",
                                          "funding_usdt": 0.0, "funding_status": "OK"}}


@pytest.mark.parametrize("risk", [SimpleNamespace(costs={"taker_fee_bps": 5}), SimpleNamespace(costs=None),
                                  SimpleNamespace(costs={"stop_slippage_bps": None}), None])
def test_demo_costs_missing_slippage_key_is_unknown_not_exception(risk):
    c = _agent(risk).demo_costs(POS)
    assert c["slip"] is None and "SLIPPAGE_ESTIMATE_UNKNOWN" in c["missing"]
    assert c["fee_rate_source"] == "BINANCE_COMMISSION_RATE"


def test_demo_costs_with_slippage_carries_fee_source_into_update():
    c = _agent(SimpleNamespace(costs={"stop_slippage_bps": 5})).demo_costs(POS)
    assert c["missing"] == [] and c["slip"] == pytest.approx(0.0005) and c["fee_rate_source"] == "BINANCE_COMMISSION_RATE"
    d = _d(mark=100.5, costs=c)
    st = {"best_price": 100.5, "atr": None, "atr_info": None, "params": P2}
    assert TS._upd(st, d, {"stop": 98.0}, 1, 100.5, {})["fee_rate_source"] == "BINANCE_COMMISSION_RATE"


# ------------------------------------------------------------------ backtest _sim_costs
def _sim(slip_bps, fee=0.0005, entry_fees=0.05):
    from orchestrator.orchestrator import Orchestrator
    ex = SimpleNamespace(x=SimpleNamespace(taker_fee_rate=fee, candle=SimpleNamespace(slippage_bps=slip_bps)),
                         mode="CANDLE_APPROXIMATION", funding=lambda pos, t: (0.0, "COMPLETE", None, None))
    me = SimpleNamespace(execution=ex, risk=None)
    return Orchestrator._sim_costs(me, {"entry_fees": entry_fees}, 1)


def test_sim_costs_none_slippage_is_incomplete_and_source_is_config_backtest():
    c = _sim(None)
    assert c["slip"] is None and "SLIPPAGE_ESTIMATE_UNKNOWN" in c["missing"] and c["fee_rate_source"] == "CONFIG_BACKTEST"
    assert _sim(2.0)["missing"] == [] and _sim(2.0)["slip"] == pytest.approx(0.0002)
    assert "EXIT_FEE_RATE_UNKNOWN" in _sim(2.0, fee=None)["missing"]
    assert any(m.startswith("ENTRY_COMMISSION") for m in _sim(2.0, entry_fees=None)["missing"])


# ------------------------------------------------------------------ trail_methods.cost_breakeven
def test_cost_breakeven_none_input_unrated_and_matches_breakeven_level_for_valid_inputs():
    r = TM.cost_breakeven("LONG", 100.0, 2.0, None, 0.0005, 0.0, 0.0, 5)
    assert r["status"] == "UNRATED" and "ENTRY_COMMISSION_UNKNOWN" in r["reasons"]
    r = TM.cost_breakeven("SHORT", 100.0, 2.0, 0.1, 0.0005, None, 0.0, None)
    assert r["status"] == "UNRATED" and set(r["reasons"]) == {"FUNDING_PAID_UNKNOWN", "SLIPPAGE_BUFFER_BPS_UNKNOWN"}
    for side, sg in (("LONG", 1), ("SHORT", -1)):
        r = TM.cost_breakeven(side, 100.0, 2.0, 0.1, 0.0005, 0.03, 0.0, 3)
        # trailing funding sign: received positive -> paid 0.03 == -0.03
        be = TS.breakeven_level(sg, 100.0, 2.0, 0.1, -0.03, 0.0005, 0.0003)
        assert r["status"] == "OK" and r["remaining_position_breakeven"] == pytest.approx(be)
    # received funding (negative paid) is not credited: max(paid, 0)
    a = TM.cost_breakeven("LONG", 100.0, 2.0, 0.1, 0.0005, -0.5, 0.0, 3)["remaining_position_breakeven"]
    b = TM.cost_breakeven("LONG", 100.0, 2.0, 0.1, 0.0005, 0.0, 0.0, 3)["remaining_position_breakeven"]
    assert a == b


# ------------------------------------------------------------------ daily.breakeven_summary
DAY0, DAY1 = 1_000_000, 2_000_000


def _ev(pid="p1", kind="BREAKEVEN", at=1_500_000, status="ELIGIBLE", src="BINANCE_COMMISSION_RATE", tid="t1", new_stop=100.2):
    return {"event": "STOP_UPDATED", "position_id": pid, "bot_trade_id": tid, "change_kind": kind, "at_ms": at,
            "breakeven_status": status, "fee_rate_source": src, "new_stop": new_stop}


def _cyc(tid="t1", net=0.01, rec="COMPLETE", src="STOP_LOSS", closed=1_600_000, cid="c1"):
    return {"cycle_id": cid, "symbol": "XUSDT", "bot_trade_id": tid, "status": "CLOSED", "close_source": src,
            "closed_ms": closed, "reconciliation": rec, "net_pnl_usdt": net}


def test_daily_breakeven_summary_ok():
    from reports.daily import breakeven_summary
    ev = [_ev(), _ev(pid="p2", kind="PROFIT_LOCK", src="CONFIG", tid="t2", status="INCOMPLETE:FUNDING_UNAVAILABLE,SLIPPAGE_ESTIMATE_UNKNOWN"),
          _ev(pid="p3", kind="ATR_TRAILING", tid="t3")]
    r = breakeven_summary(ev, [_cyc(), _cyc(tid="t2", cid="c2", net=-0.02)], DAY0, DAY1)
    assert r["status"] == "OK" and r["be_moves"] == 2 and r["by_kind"] == {"BREAKEVEN": 1, "PROFIT_LOCK": 1}
    assert r["fee_rate_sources"] == {"BINANCE_COMMISSION_RATE": 1, "CONFIG": 1}
    assert r["incomplete_reasons"] == {"FUNDING_UNAVAILABLE": 1, "SLIPPAGE_ESTIMATE_UNKNOWN": 1}
    x = r["be_exits"]
    assert x["n"] == 2 and x["net_complete_n"] == 2 and x["net_pnl_usdt"] == pytest.approx(-0.01)
    assert x["gap_to_estimate_usdt"] == pytest.approx(-0.01)


def test_daily_breakeven_summary_last_move_must_be_be_for_be_exit():
    from reports.daily import breakeven_summary
    ev = [_ev(at=1_400_000), _ev(kind="ATR_TRAILING", at=1_450_000)]           # later ATR move: not a BE exit
    r = breakeven_summary(ev, [_cyc()], DAY0, DAY1)
    assert r["status"] == "OK" and r["be_moves"] == 1 and r["be_exits"]["n"] == 0 and r["be_exits"]["net_pnl_usdt"] is None


def test_daily_breakeven_summary_no_events_and_no_store():
    from reports.daily import breakeven_summary
    for ev in ([], [_ev(kind="ATR_TRAILING")], [_ev(at=5)]):
        r = breakeven_summary(ev, [_cyc()], DAY0, DAY1)
        assert r["status"] == "UNRATED" and r["reasons"] == ["NO_BE_EVENTS"] and r["be_exits"]["net_pnl_usdt"] is None
    r = breakeven_summary(None, [_cyc()], DAY0, DAY1)
    assert r["status"] == "UNRATED" and r["reasons"] == ["EVENT_STORE_UNAVAILABLE"] and r["be_moves"] is None


def test_daily_breakeven_summary_not_linked():
    from reports.daily import breakeven_summary
    r = breakeven_summary([_ev()], [_cyc(tid="other")], DAY0, DAY1)
    assert r["status"] == "UNRATED" and r["reasons"] == ["BE_EVENT_NOT_LINKED"] and r["be_moves"] == 1
    assert r["linked_n"] == 0 and r["unlinked_n"] == 1 and r["be_exits"]["net_pnl_usdt"] is None


def test_daily_breakeven_summary_net_incomplete_never_zero():
    from reports.daily import breakeven_summary
    r = breakeven_summary([_ev()], [_cyc(rec="INCOMPLETE", net=None)], DAY0, DAY1)
    assert r["status"] == "UNRATED" and r["reasons"] == ["NET_INCOMPLETE"]
    assert r["be_exits"]["net_pnl_usdt"] is None and r["be_exits"]["gap_to_estimate_usdt"] is None
    assert r["be_exits"]["net_incomplete_n"] == 1
    # partially incomplete: only the complete cycle is summed, the rest is counted
    ev = [_ev(), _ev(pid="p2", tid="t2")]
    r = breakeven_summary(ev, [_cyc(), _cyc(tid="t2", cid="c2", rec="INCOMPLETE", net=None)], DAY0, DAY1)
    assert r["status"] == "OK" and r["reasons"] == ["NET_INCOMPLETE_PARTIAL"]
    assert r["be_exits"]["net_complete_n"] == 1 and r["be_exits"]["net_incomplete_n"] == 1
    assert r["be_exits"]["net_pnl_usdt"] == pytest.approx(0.01)


def test_daily_render_section_lines():
    from reports.daily import _be_lines, breakeven_summary
    assert _be_lines(None) == []
    txt = "\n".join(_be_lines(breakeven_summary([], [], DAY0, DAY1)))
    assert "Maliyet dahil başabaş" in txt and "UNRATED" in txt and "NO_BE_EVENTS" in txt
    txt = "\n".join(_be_lines(breakeven_summary([_ev()], [_cyc()], DAY0, DAY1)))
    assert "BINANCE_COMMISSION_RATE" in txt and "Başabaş çıkışları: 1" in txt
