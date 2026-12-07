"""Execution Agent tests (scenarios 1-17 + integration).  Every book level, quote, mark price,
funding record, candle, bracket and account value here is a SYNTHETIC TEST FIXTURE: no
Binance data, no account, no API key, no exchange order.  Mode TEST_FIXTURE unless the test
drives the real Data engine in HISTORICAL_REPLAY / CANDLE_APPROXIMATION."""
import json
import sqlite3
from decimal import Decimal
from types import SimpleNamespace

import jsonschema
import pytest

from data_agent.book import LocalBook
from execution_agent.agent import ExecutionAgent
from execution_agent.candle import CandleMarket
from execution_agent.liquidity import LiquidityLedger, walk
from execution_agent.schema_gen import fill_schema, order_event_schema
from execution_agent.store import ExecutionStore
from risk_agent.manager import RiskManager
from strategy_agent.agent import StrategyAgent
from strategy_agent.indicators import Bar
from strategy_agent.store import StrategyStore

from .helpers import cfg

IV = 900_000
T0 = 1767225600000                       # 2026-01-01T00:00Z
BAR = T0 - IV
TD = T0 + 1500                           # fixture market data time
TS = T0 + 2000                           # candidate / order submit time
LAT = 250
FIX_BRACKETS = {"BTCUSDT": [{"notional_cap": 10_000_000, "mmr": 0.004, "maint_amount": 0}],
                "ETHUSDT": [{"notional_cap": 10_000_000, "mmr": 0.005, "maint_amount": 0}]}
INFO = {"status": "TRADING", "tick_size": "0.01", "step_size": "0.001", "min_qty": "0.001", "min_notional": "5",
        "market_step_size": "0.001", "market_min_qty": "0.001"}
NORMAL = {"mode": "NORMAL", "allowed_directions": ["LONG", "SHORT"], "reason_codes": [], "news_policy_snapshot_id": "fx"}
WAIT = {"mode": "WAIT", "allowed_directions": [], "reason_codes": ["SCHEDULED_EVENT"], "news_policy_snapshot_id": "fw"}
HALT = {"mode": "HALTED", "allowed_directions": [], "reason_codes": ["CRITICAL"], "news_policy_snapshot_id": "fh"}
LONG_ONLY = {"mode": "LONG_ONLY", "allowed_directions": ["LONG"], "reason_codes": [], "news_policy_snapshot_id": "fl"}
BOOK_B = [(99.99, 5), (99.98, 5), (99.90, 50)]
BOOK_A = [(100.01, 5), (100.02, 5), (100.05, 5), (100.20, 50)]


def C(brackets=True, **over):
    c = cfg(symbols=["BTCUSDT", "ETHUSDT"])
    r = c.risk
    r.bot_capital_usdt = 10_000.0
    r.stop_trigger = "MARK_PRICE"
    if brackets:
        r.liquidation.brackets = SimpleNamespace(**{k: [SimpleNamespace(**b) for b in v] for k, v in FIX_BRACKETS.items()})
        r.liquidation.brackets_source = "TEST FIXTURE"
    x = c.execution
    x.taker_fee_rate = 0.0005
    x.fee_rate_source = "TEST FIXTURE"
    x.trigger_price_source = "MARK_PRICE"
    for k, v in over.items():
        setattr(x, k, v)
    return c


def D(x):
    return Decimal(str(x))


class Mkt:
    """TEST FIXTURE market data stand-in with REAL LocalBook objects (snapshot + diffs)."""
    mode = "TEST_FIXTURE"

    def __init__(self):
        self.syms = {s: SimpleNamespace(symbol=s, book=LocalBook(), bt=None, mark=None, last_trade=None,
                                        info=dict(INFO), funding_hist={}, funding_history_ready=True,
                                        quality_state="READY") for s in ("BTCUSDT", "ETHUSDT")}

    def snap(self, sym, t, bids=BOOK_B, asks=BOOK_A, u=100):
        b = LocalBook()
        b.on_event({"E": t, "U": u, "u": u, "pu": u - 1, "b": [], "a": []}, t)
        b.on_snapshot({"lastUpdateId": u, "bids": [[str(p), str(q)] for p, q in bids],
                       "asks": [[str(p), str(q)] for p, q in asks]}, t)
        assert b.state == "SYNCED"
        self.syms[sym].book = b

    def diff(self, sym, t, bids=(), asks=()):
        b = self.syms[sym].book
        u = b.last_u + 1
        b.on_event({"E": t, "U": u, "u": u, "pu": b.last_u, "b": [[str(p), str(q)] for p, q in bids],
                    "a": [[str(p), str(q)] for p, q in asks]}, t)

    def px(self, sym, price, t, nf=T0 + 8 * 3600_000):
        s = self.syms[sym]
        b, a = s.book.best()[0], s.book.best()[2]
        s.bt = {"bid": b, "ask": a, "recv_ms": t}
        s.mark = {"mark": D(price), "recv_ms": t, "next_funding_ms": nf}
        s.last_trade = {"price": D(price), "recv_ms": t}

    def fresh(self, t, sym=None, price=None):
        for s in ([sym] if sym else list(self.syms)):
            self.diff(s, t)
            self.px(s, price if price is not None else float(self.syms[s].mark["mark"]), t,
                    self.syms[s].mark["next_funding_ms"])


class Gate:
    """Strategy gate stand-in: fixed news policy; the pre-fill rules are the REAL Strategy
    Agent code (StrategyAgent.prefill_problems)."""

    def __init__(self, c, pol=NORMAL):
        self.sc, self.pol = c.strategy, pol

    def current_policy(self, sym, t):
        return self.pol

    def prefill_problems(self, c, fill, at, model="ORDER_BOOK", pol=None):
        return StrategyAgent.prefill_problems(self, c, fill, at, model, pol)


def rig(c=None, store=None, rstore=None, run_id="x", risk=True, **over):
    c = c or C(**over)
    m = Mkt()
    for s in m.syms:
        m.snap(s, TD)
        m.px(s, 100.0, TD)
    rm = RiskManager(c, "REPLAY", run_id="r-" + run_id, data=m, store=rstore) if risk else None
    if rm is not None:
        rm.update(TD, force=True)
    ex = ExecutionAgent(c, "TEST_FIXTURE", run_id=run_id, data=m, risk=rm,
                        store=store if store is not None else ExecutionStore(), restore_ms=TD)
    g = Gate(c)
    ex.attach_strategy(g)
    return SimpleNamespace(c=c, m=m, rm=rm, ex=ex, g=g)


def cand(sym="BTCUSDT", d="LONG", entry=100.0, stop=98.0, sid="s1", t=TS, bar=BAR, **kw):
    c = {"signal_id": sid, "symbol": sym, "direction": d, "supporting_strategies": ["S2_EMA_CROSS"],
         "owner_strategy": "S2_EMA_CROSS", "evaluation_id": "e-" + sid, "created_ms": t, "available_ms": t,
         "bar_open_ms": bar, "entry_reference_price": entry, "stop_price": stop, "target_r": 2.0,
         "valid_until_ms": bar + 2 * IV, "data_snapshot_id": "d-" + sid, "frozen": {}}
    c.update(kw)
    return c


def step(r, t, change=None):
    """Pipeline order: before(t) -> market data at t applied -> after(t)."""
    out = r.ex.before(t)
    if change:
        change()
    return out + r.ex.after(t)


def order(r, sid="s1"):
    return next(o for o in r.ex.orders.values() if o.get("candidate_id") == sid and o["kind"] == "ENTRY")


def fills(r, kind=None):
    return [f for f in r.ex.fills.values() if kind is None or f["order_kind"] == kind]


def openpos(r):
    return [p for p in r.ex.positions.values() if p["state"] != "CLOSED"]


def filled_long(**over):
    r = rig(**over)
    assert r.ex.on_candidate(cand(), NORMAL, TS)[0]
    step(r, TS + LAT + 1)
    return r


# 1 ------------------------------------------------------------------------------------------
def test_01_no_risk_approval_no_order():
    r = rig(risk=False)
    ok, dec, _ = r.ex.on_candidate(cand(), NORMAL, TS)
    assert not ok and dec is None and order(r)["state"] == "REJECTED" and order(r)["reason"] == "RISK_HALT"
    r2 = rig(c=C(brackets=False))                     # the Risk Manager rejects (no brackets)
    ok, dec, _ = r2.ex.on_candidate(cand(), NORMAL, TS)
    o = order(r2)
    assert not ok and dec["decision"] == "REJECT" and "LIQUIDATION_BUFFER_UNKNOWN" in dec["reason_codes"]
    assert o["state"] == "REJECTED" and o["reason"] == "RISK_REJECTED"
    assert [t["to"] for t in o["transitions"]] == ["CREATED", "AWAITING_RISK_APPROVAL", "REJECTED"]
    step(r2, TS + 10_000)
    assert not r2.ex.fills and not openpos(r2) and not r2.rm.pending


# 2 ------------------------------------------------------------------------------------------
def test_02_expired_or_invalid_candidate_is_rejected():
    r = rig()
    ok, dec, _ = r.ex.on_candidate(cand(valid_until_ms=TS - 1), NORMAL, TS)
    assert not ok and "STALE_CANDIDATE" in dec["reason_codes"]
    # still valid at submit, expired before the simulated arrival -> EXPIRED, reservation released
    r = rig()
    assert r.ex.on_candidate(cand(valid_until_ms=TS + 100), NORMAL, TS)[0]
    assert "s1" in r.rm.pending
    step(r, TS + LAT + 1)
    o = order(r)
    assert o["state"] == "EXPIRED" and o["reason"] == "CANDIDATE_EXPIRED" and not r.ex.fills
    assert "s1" not in r.rm.pending
    # strategy pre-fill rule (real Strategy code): stop on the wrong side of the actual fill
    r = rig()
    assert r.ex.on_candidate(cand(stop=99.0), NORMAL, TS)[0]
    r.m.snap("BTCUSDT", TS + 100, bids=[(98.49, 50)], asks=[(98.51, 50)], u=200)
    r.m.px("BTCUSDT", 98.5, TS + 100)
    step(r, TS + LAT + 1)
    o = order(r)
    assert o["state"] == "REJECTED" and o["reason"] == "STRATEGY_PREFILL_REJECT"
    assert "STOP_WRONG_SIDE_AT_FILL" in o["reason_detail"] and not r.ex.fills


# 3 ------------------------------------------------------------------------------------------
def test_03_news_wait_halted_and_direction_restrictions():
    r = rig()
    ok, dec, _ = r.ex.on_candidate(cand(), WAIT, TS)
    assert not ok and "NEWS_WAIT" in dec["reason_codes"]
    r = rig()                                          # HALTED published after submit, before arrival
    assert r.ex.on_candidate(cand(), NORMAL, TS)[0]
    r.g.pol = HALT
    step(r, TS + LAT + 1)
    assert order(r)["state"] == "REJECTED" and order(r)["reason"] == "NEWS_HALTED" and not r.ex.fills
    assert not r.rm.pending
    r = rig()                                          # direction restriction
    ok, dec, _ = r.ex.on_candidate(cand(d="SHORT", stop=102.0), LONG_ONLY, TS)
    assert not ok and "NEWS_DIRECTION_BLOCK" in dec["reason_codes"]
    # working (partially filled) entry is cancelled by a new restriction; the open part is NOT closed
    r = rig(entry_remainder="WORK_UNTIL_WINDOW")
    r.m.snap("BTCUSDT", TD, asks=[(100.01, 3), (100.05, 3), (100.20, 100)], u=300)
    r.m.px("BTCUSDT", 100.0, TD)
    assert r.ex.on_candidate(cand(), NORMAL, TS)[0]
    step(r, TS + LAT + 1)
    assert order(r)["state"] == "PARTIALLY_FILLED"
    r.g.pol = WAIT
    r.ex.on_policy("BTCUSDT", WAIT, TS + 400)
    assert order(r)["state"] == "CANCEL_PENDING" and "s1" in r.rm.pending      # kept until confirmed
    step(r, TS + 400 + LAT + 1)
    assert order(r)["state"] == "CANCELED" and "s1" not in r.rm.pending
    p = openpos(r)[0]
    assert p["state"] == "OPEN" and p["qty"] == 6.0
    assert r.ex.orders[p["stop_order_id"]]["state"] == "SUBMITTED_SIMULATED"
    assert r.rm.positions["BTCUSDT"]["qty"] == pytest.approx(6.0)


# 4 ------------------------------------------------------------------------------------------
def test_04_stale_or_broken_book_never_fills():
    r = rig()                                          # fresh at submit, older than book_max_age_ms at arrival
    r.m.snap("BTCUSDT", TS - 1900, u=150)
    r.m.px("BTCUSDT", 100.0, TS)
    assert r.ex.on_candidate(cand(), NORMAL, TS)[0]
    step(r, TS + LAT + 1)
    assert order(r)["state"] == "REJECTED" and order(r)["reason"] == "ORDER_BOOK_STALE" and not r.ex.fills
    r = rig()                                          # sequence gap -> book INVALID
    assert r.ex.on_candidate(cand(), NORMAL, TS)[0]
    r.m.syms["BTCUSDT"].book.invalidate("BOOK_SEQUENCE_GAP")
    step(r, TS + LAT + 1)
    assert order(r)["reason"] == "ORDER_BOOK_NOT_SYNCED" and not r.ex.fills
    r = rig()                                          # broken book at submit: not even submitted
    r.m.syms["BTCUSDT"].book.invalidate("DISCONNECT")
    ok, _, _ = r.ex.on_candidate(cand(), NORMAL, TS)
    assert not ok and order(r)["reason"] == "ORDER_BOOK_NOT_SYNCED" and not r.rm.pending


# 5 ------------------------------------------------------------------------------------------
def test_05_buy_walks_asks_up_sell_walks_bids_down():
    r = filled_long()
    f = fills(r, "ENTRY")[0]
    px = [lv["price"] for lv in f["levels"]]
    assert px == sorted(px) and px[0] == 100.01 and f["side"] == "BUY"
    r = rig()
    assert r.ex.on_candidate(cand(d="SHORT", stop=102.0), NORMAL, TS)[0]
    step(r, TS + LAT + 1)
    f = fills(r, "ENTRY")[0]
    px = [lv["price"] for lv in f["levels"]]
    assert px == sorted(px, reverse=True) and px[0] == 99.99 and f["side"] == "SELL"
    assert sum(lv["qty"] for lv in f["levels"]) == pytest.approx(f["qty"])


# 6 ------------------------------------------------------------------------------------------
def test_06_spread_partial_fill_max_slippage_and_fee():
    r = rig(entry_remainder="CANCEL")
    r.m.snap("BTCUSDT", TD, asks=[(100.01, 3), (100.05, 3), (100.20, 100)], u=300)
    r.m.px("BTCUSDT", 100.0, TD)
    assert r.ex.on_candidate(cand(), NORMAL, TS)[0]
    step(r, TS + LAT + 1)
    o, f = order(r), fills(r, "ENTRY")[0]
    # limit = 100.01 * (1 + 10 bps) = 100.110; the 100.20 level is never used
    assert D(o["limit_price"]) == D("100.01") * (1 + D("0.001"))
    assert f["qty"] == 6.0 and f["price"] == pytest.approx(100.03)
    assert f["fee_usdt"] == pytest.approx(6 * 100.03 * 0.0005)
    assert f["spread_bps"] == pytest.approx(2.0)
    assert f["slippage_bps_vs_touch"] == pytest.approx((100.03 - 100.01) / 100.01 * 1e4)
    assert all(lv["price"] <= 100.11 for lv in f["levels"])
    assert o["state"] == "CANCEL_PENDING" and o["reason"] == "MAX_SLIPPAGE_REACHED"
    step(r, TS + 2 * LAT + 2)
    assert o["state"] == "CANCELED" and o["unfilled_qty"] == pytest.approx(o["max_qty"] - 6.0)
    assert "s1" not in r.rm.pending and r.rm.positions["BTCUSDT"]["qty"] == pytest.approx(6.0)
    assert r.rm.fees == pytest.approx(f["fee_usdt"])          # risk ledger books the actual fee once
    for rec in r.ex.records:
        if rec["record_kind"] == "fill":
            jsonschema.validate(rec, fill_schema())
        if rec["record_kind"] == "order_event":
            jsonschema.validate(rec, order_event_schema())


# 7 ------------------------------------------------------------------------------------------
def test_07_reprocessing_creates_no_second_order_or_fill():
    r = filled_long()
    n_o, n_f, n_r = len(r.ex.orders), len(r.ex.fills), len(r.ex.records)
    ok, _, recs = r.ex.on_candidate(cand(), NORMAL, TS)
    assert recs == [] and len(r.ex.orders) == n_o
    step(r, TS + LAT + 1)                              # same time / same book again
    step(r, TS + LAT + 2)
    assert len(r.ex.fills) == n_f and len(r.ex.records) == n_r
    # one book state is not infinite liquidity for two independent orders
    led = LiquidityLedger()
    lv = [(D("100.01"), D("3")), (D("100.02"), D("3"))]
    a, _ = walk(lv, D("4"), None, "BUY", led, "BTCUSDT")
    for p, q, l in a:
        led.consume("BTCUSDT", "ask", p, l, q)
    b, _ = walk(lv, D("4"), None, "BUY", led, "BTCUSDT")
    assert [(p, q) for p, q, _ in b] == [(D("100.02"), D("2"))]
    c_, why = walk(lv, D("1"), None, "BUY", led, "BTCUSDT")
    for p, q, l in b:
        led.consume("BTCUSDT", "ask", p, l, q)
    c_, why = walk(lv, D("1"), None, "BUY", led, "BTCUSDT")
    assert c_ == [] and why == "DEPTH"


# 8 + 9 --------------------------------------------------------------------------------------
def test_08_09_partial_fills_protected_and_target_from_weighted_average():
    r = rig(entry_remainder="WORK_UNTIL_WINDOW")
    r.m.snap("BTCUSDT", TD, asks=[(100.01, 3), (100.05, 3), (100.20, 100)], u=300)
    r.m.px("BTCUSDT", 100.0, TD)
    assert r.ex.on_candidate(cand(), NORMAL, TS)[0]
    step(r, TS + LAT + 1)
    o, p = order(r), openpos(r)[0]
    stop_o, tgt_o = r.ex.orders[p["stop_order_id"]], r.ex.orders[p["target_order_id"]]
    assert o["state"] == "PARTIALLY_FILLED" and p["qty"] == 6.0
    assert stop_o["max_qty"] == 6.0 and tgt_o["max_qty"] == 6.0 and stop_o["reduce_only"]
    assert stop_o["state"] == tgt_o["state"] == "SUBMITTED_SIMULATED" and stop_o["trigger_price"] == 98.0
    assert p["target"] == pytest.approx(100.03 + 2 * (100.03 - 98.0))
    rem = r.rm.pending["s1"]["qty"]
    assert rem == pytest.approx(o["max_qty"] - 6.0)               # remainder still reserved
    step(r, TS + LAT + 300)                                       # no new book update -> no second fill
    assert len(fills(r)) == 1
    t2 = TS + LAT + 400
    step(r, t2, lambda: r.m.diff("BTCUSDT", t2, asks=[(100.06, 10)]))
    assert o["state"] == "FILLED" and len(fills(r, "ENTRY")) == 2
    f2 = fills(r, "ENTRY")[1]
    assert f2["levels"][0]["price"] == 100.06 and f2["qty"] == pytest.approx(rem)  # consumed levels not reused
    avg = (6 * 100.03 + rem * 100.06) / (6 + rem)
    assert p["qty"] == pytest.approx(o["max_qty"]) and p["avg_entry"] == pytest.approx(avg)
    assert p["target"] == pytest.approx(avg + 2 * (avg - 98.0))
    assert stop_o["max_qty"] == pytest.approx(p["qty"]) and tgt_o["trigger_price"] == pytest.approx(p["target"])
    assert p["qty"] <= o["requested_qty"] and "s1" not in r.rm.pending
    assert r.rm.positions["BTCUSDT"]["qty"] == pytest.approx(p["qty"])


# 10 -----------------------------------------------------------------------------------------
def test_10_oco_stop_and_target_no_double_close_no_reverse():
    r = filled_long()
    p = openpos(r)[0]
    t = TS + 5000
    def drop():
        r.m.snap("BTCUSDT", t, bids=[(97.89, 50)], asks=[(97.91, 50)], u=500)
        r.m.px("BTCUSDT", 97.9, t)
    step(r, t, drop)
    st, tg = r.ex.orders[p["stop_order_id"]], r.ex.orders[p["target_order_id"]]
    assert st["triggered_ms"] == t and tg["state"] == "CANCELED" and tg["reason"] == "OCO_SIBLING_TRIGGERED"
    assert p["state"] == "CLOSE_PENDING"
    step(r, t + LAT + 1)
    xf = fills(r, "STOP")[0]
    assert xf["price"] == 97.89 and xf["price"] != st["trigger_value"]      # book fill, not the trigger price
    assert p["state"] == "CLOSED" and p["qty"] == 0.0 and st["state"] == "FILLED"
    assert p["gross_realized"] == pytest.approx(p["entry_qty"] * (97.89 - p["avg_entry"]))
    step(r, t + 2000, lambda: (r.m.fresh(t + 2000, "BTCUSDT", 97.0)))
    assert len(fills(r, "STOP")) == 1 and not openpos(r) and not r.ex.exposure("BTCUSDT")
    assert "BTCUSDT" not in r.rm.positions
    # target side
    r = filled_long()
    p = openpos(r)[0]
    t = TS + 5000
    tgt = p["target"]
    def up():
        r.m.snap("BTCUSDT", t, bids=[(tgt + 0.05, 50)], asks=[(tgt + 0.07, 50)], u=600)
        r.m.px("BTCUSDT", tgt + 0.06, t)
    step(r, t, up)
    step(r, t + LAT + 1)
    assert r.ex.orders[p["stop_order_id"]]["state"] == "CANCELED" and p["state"] == "CLOSED"
    assert fills(r, "TARGET")[0]["price"] == pytest.approx(tgt + 0.05)
    assert sum(f["qty"] for f in fills(r, "TARGET")) == pytest.approx(p["entry_qty"])


# 11 -----------------------------------------------------------------------------------------
def test_11_partial_close_keeps_the_rest_open():
    r = filled_long()
    p = openpos(r)[0]
    t = TS + 5000
    def drop():
        r.m.snap("BTCUSDT", t, bids=[(97.89, 4)], asks=[(97.91, 50)], u=500)
        r.m.px("BTCUSDT", 97.9, t)
    step(r, t, drop)
    step(r, t + LAT + 1)
    st = r.ex.orders[p["stop_order_id"]]
    assert st["state"] == "PARTIALLY_FILLED" and p["state"] == "CLOSE_PENDING"
    assert p["qty"] == pytest.approx(p["entry_qty"] - 4) and p["qty"] > 0
    assert r.rm.positions["BTCUSDT"]["qty"] == pytest.approx(p["qty"])
    t2 = t + LAT + 200
    step(r, t2, lambda: r.m.diff("BTCUSDT", t2, bids=[(97.85, 20)]))
    assert p["state"] == "CLOSED" and st["state"] == "FILLED"
    assert [f["price"] for f in fills(r, "STOP")] == [97.89, 97.85]
    assert "BTCUSDT" not in r.rm.positions


# 12 -----------------------------------------------------------------------------------------
def test_12_data_loss_stops_entries_and_never_shows_position_closed():
    r = filled_long()
    p = openpos(r)[0]
    step(r, TS + 20_000)                                # no market data since TS: everything stale
    v = r.ex.view(TS + 20_000)
    codes = [g["code"] for g in v["entry_gates"]]
    assert "EXIT_MONITOR_UNAVAILABLE" in codes and p["state"] == "OPEN"
    assert v["open_positions"][0]["position_id"] == p["position_id"]
    assert v["open_positions"][0]["pnl"]["unrealized_usdt"] is None
    assert any(w["code"] == "EXIT_MONITOR_UNAVAILABLE" for w in r.ex.records if w["record_kind"] == "warning")
    ok, _, _ = r.ex.on_candidate(cand(sym="ETHUSDT", sid="e1", t=TS + 20_000), NORMAL, TS + 20_000)
    assert not ok and order(r, "e1")["reason"] == "EXIT_MONITOR_UNAVAILABLE"
    # a working entry is cancelled when the book breaks (no estimated price)
    r = rig(entry_remainder="WORK_UNTIL_WINDOW")
    r.m.snap("BTCUSDT", TD, asks=[(100.01, 3), (100.20, 100)], u=300)
    r.m.px("BTCUSDT", 100.0, TD)
    assert r.ex.on_candidate(cand(), NORMAL, TS)[0]
    step(r, TS + LAT + 1)
    step(r, TS + 600, lambda: r.m.syms["BTCUSDT"].book.invalidate("DISCONNECT"))
    assert order(r)["state"] == "CANCEL_PENDING" and order(r)["reason"] == "ORDER_BOOK_NOT_SYNCED"


# 13 -----------------------------------------------------------------------------------------
def test_13_kill_switch_stops_entries_but_not_protective_exits(tmp_path):
    store = ExecutionStore(str(tmp_path / "exec.db"))
    r = rig(store=store, entry_remainder="WORK_UNTIL_WINDOW")
    r.m.snap("BTCUSDT", TD, asks=[(100.01, 3), (100.05, 3), (100.20, 100)], u=300)
    r.m.px("BTCUSDT", 100.0, TD)
    assert r.ex.on_candidate(cand(), NORMAL, TS)[0]
    step(r, TS + LAT + 1)
    p = openpos(r)[0]
    r.ex.set_kill_switch(True, "operator", "test", TS + 400)
    assert order(r)["state"] == "CANCEL_PENDING" and order(r)["reason"] == "KILL_SWITCH"
    step(r, TS + 400 + LAT + 1)
    assert order(r)["state"] == "CANCELED" and "s1" not in r.rm.pending
    ok, _, _ = r.ex.on_candidate(cand(sym="ETHUSDT", sid="e1", t=TS + 800), NORMAL, TS + 800)
    assert not ok and order(r, "e1")["reason"] == "KILL_SWITCH"
    t = TS + 5000
    def drop():
        r.m.snap("BTCUSDT", t, bids=[(97.89, 50)], asks=[(97.91, 50)], u=500)
        r.m.px("BTCUSDT", 97.9, t)
    step(r, t, drop)
    step(r, t + LAT + 1)
    assert p["state"] == "CLOSED"                       # protective close still ran
    # the agent never releases it; a restart keeps it engaged
    ex2 = ExecutionAgent(r.c, "TEST_FIXTURE", run_id="x", data=r.m, risk=r.rm, store=store, restore_ms=t + 1000)
    assert "KILL_SWITCH" in [g["code"] for g in ex2.entry_gates(t + 1000)]
    ex2.set_kill_switch(False, "operator", "reviewed", t + 2000)
    assert "KILL_SWITCH" not in [g["code"] for g in ex2.entry_gates(t + 2000)]


# 14 -----------------------------------------------------------------------------------------
def test_14_missing_funding_makes_net_pnl_incomplete():
    nf = T0 + 3600_000
    r = rig()
    for s in r.m.syms:
        r.m.px(s, 100.0, TD, nf=nf)
    assert r.ex.on_candidate(cand(), NORMAL, TS)[0]
    step(r, TS + LAT + 1)
    p = openpos(r)[0]
    t = nf + 10_000
    step(r, t, lambda: r.m.fresh(t, "BTCUSDT", 100.0))
    r.m.syms["BTCUSDT"].mark["next_funding_ms"] = nf + 8 * 3600_000
    pn = r.ex.pnl(p, t)
    assert pn["funding_status"] == "INCOMPLETE" and pn["funding_usdt"] is None
    assert pn["realized_after_funding_usdt"] is None and pn["net_pnl_status"] == "INCOMPLETE"
    assert any(x.startswith("FUNDING_RECORD_MISSING") for x in pn["funding_missing_reasons"])
    r.m.syms["BTCUSDT"].funding_hist[nf] = {"rate": D("0.0001"), "mark_price": D("100.5"), "recv_ms": nf + 5000,
                                            "funding_time_ms": nf}
    pn = r.ex.pnl(p, t)
    assert pn["funding_status"] == "COMPLETE"
    assert pn["funding_usdt"] == pytest.approx(-1 * 0.0001 * p["qty"] * 100.5)
    assert pn["gross_realized_usdt"] == 0.0 and pn["entry_fees_usdt"] > 0
    # no mark price ever seen -> the schedule itself is unknown
    p2 = dict(p, mark_seen_ms=None)
    assert r.ex.funding(p2, t)[1:3] == ("INCOMPLETE", ["FUNDING_SCHEDULE_UNKNOWN"])


# 15 -----------------------------------------------------------------------------------------
def candle_rig(funding=None):
    c = C()
    mk = CandleMarket(c.symbols, {s: dict(INFO) for s in c.symbols})
    rm = RiskManager(c, "REPLAY", run_id="cr", data=mk, price_basis="CANDLE_CLOSE_APPROX")
    ex = ExecutionAgent(c, "CANDLE_APPROXIMATION", run_id="cx", data=mk, risk=rm, funding=funding)
    ex.attach_strategy(Gate(c))
    return c, mk, rm, ex


def candle_open(mk, rm, ex, close_n=100.0, next_bar=(100.0, 100.4, 99.9, 100.2)):
    b0 = Bar(BAR, 99.5, 100.2, 99.4, close_n)
    mk.set_close("BTCUSDT", b0.c, b0.close_ms)
    rm.update(b0.close_ms + 1, force=True)
    assert ex.on_candidate(cand(t=b0.close_ms + 1), NORMAL, b0.close_ms + 1)[0]
    b1 = Bar(BAR + IV, *next_bar)
    mk.set_close("BTCUSDT", b1.c, b1.close_ms)
    rm.update(b1.close_ms, force=True)
    ex.on_candle("BTCUSDT", b1, b1.close_ms)
    return b1


def test_15_ohlc_stop_first_and_gap():
    c, mk, rm, ex = candle_rig()
    b1 = candle_open(mk, rm, ex)
    p = [x for x in ex.positions.values()][0]
    ef = ex.fills[p["entry_fill_ids"][0]]
    assert ef["fill_model"] == "NEXT_BAR_CLOSE_APPROX" and ef["price"] == pytest.approx(100.2 * 1.0002)
    assert ef["price"] != 100.0                       # never the candidate's own bar close
    tgt = p["target"]
    b2 = Bar(BAR + 2 * IV, 100.1, tgt + 1, 97.0, 99.0)  # stop AND target inside the same bar
    mk.set_close("BTCUSDT", b2.c, b2.close_ms)
    ex.on_candle("BTCUSDT", b2, b2.close_ms)
    xf = ex.fills[p["exit_fill_ids"][0]]
    assert p["exit_reason"] == "STOP" and p["state"] == "CLOSED"
    assert xf["fill_model"] == "OHLC_STOP_FIRST_APPROX" and xf["price"] == pytest.approx(98.0 * (1 - 0.0002))
    assert ex.view(b2.close_ms)["execution_mode"] == "CANDLE_APPROXIMATION"
    # gap: the bar opens below the stop -> exit from the open, labelled
    c, mk, rm, ex = candle_rig()
    candle_open(mk, rm, ex)
    p = [x for x in ex.positions.values()][0]
    b2 = Bar(BAR + 2 * IV, 96.5, 97.2, 96.0, 96.8)
    mk.set_close("BTCUSDT", b2.c, b2.close_ms)
    ex.on_candle("BTCUSDT", b2, b2.close_ms)
    xf = ex.fills[p["exit_fill_ids"][0]]
    assert xf["gap"] is True and xf["price"] == pytest.approx(96.5 * (1 - 0.0002)) and p["gap"]["label"] == "gap"
    assert ex.pnl(p, b2.close_ms)["funding_status"] == "INCOMPLETE"       # no funding records supplied


# 16 -----------------------------------------------------------------------------------------
def test_16_future_events_cannot_change_a_past_fill():
    r = rig()
    assert r.ex.on_candidate(cand(), NORMAL, TS)[0]
    tb = TS + 100                                       # before the arrival: may be used
    step(r, tb, lambda: r.m.diff("BTCUSDT", tb, asks=[(100.015, 20)]))
    tf = TS + 900                                       # after the arrival: must not be used
    out = r.ex.before(tf)
    r.m.diff("BTCUSDT", tf, asks=[(99.995, 100)])
    out += r.ex.after(tf)
    f = fills(r, "ENTRY")[0]
    assert f["at_ms"] == TS + LAT and f["data_available_at_ms"] <= TS + LAT
    assert f["levels"][0]["price"] == 100.01 and all(lv["price"] != 99.995 for lv in f["levels"])
    assert f["book_update_id"] == 101                   # the update received at tb
    before = json.dumps(f, sort_keys=True, default=str)
    r.g.pol = HALT                                      # later news: no retroactive change
    r.ex.on_policy("BTCUSDT", HALT, TS + 2000)
    assert json.dumps(f, sort_keys=True, default=str) == before and openpos(r)[0]["state"] == "OPEN"


# 17 -----------------------------------------------------------------------------------------
def scenario(store=None, rstore=None):
    r = rig(store=store, rstore=rstore, entry_remainder="WORK_UNTIL_WINDOW")
    r.m.snap("BTCUSDT", TD, asks=[(100.01, 3), (100.05, 3), (100.20, 100)], u=300)
    r.m.px("BTCUSDT", 100.0, TD)
    assert r.ex.on_candidate(cand(), NORMAL, TS)[0]
    step(r, TS + LAT + 1)
    return r


def test_17_restart_and_replay_keep_the_ledger_consistent(tmp_path):
    a, b = scenario(), scenario()                        # deterministic replay
    key = lambda r: sorted((f["fill_id"], f["qty"], f["price"]) for f in r.ex.fills.values())
    assert key(a) == key(b) and set(a.ex.orders) == set(b.ex.orders)
    xs, rs = ExecutionStore(str(tmp_path / "exec.db")), StrategyStore(str(tmp_path / "risk.db"))
    r = scenario(xs, rs)
    pid = openpos(r)[0]["position_id"]
    # restart: new Risk Manager + Execution Agent on the same stores
    rm2 = RiskManager(r.c, "REPLAY", run_id="r-x", data=r.m, store=rs)
    ex2 = ExecutionAgent(r.c, "TEST_FIXTURE", run_id="x", data=r.m, risk=rm2, store=xs, restore_ms=TS + 600)
    ex2.attach_strategy(r.g)
    assert ex2.check_consistency() == [] and ex2.inconsistent == []
    p2 = ex2.positions[pid]
    assert p2["qty"] == 6.0 and rm2.positions["BTCUSDT"]["qty"] == pytest.approx(6.0)
    assert ex2.orders[p2["stop_order_id"]]["state"] == "SUBMITTED_SIMULATED"
    eo = ex2.orders[p2["entry_order_id"]]
    assert eo["state"] == "CANCELED" and eo["reason"] == "RESTART_UNFILLED_REMAINDER"
    n = len(ex2.orders)
    ok, _, recs = ex2.on_candidate(cand(), NORMAL, TS + 700)     # same candidate replayed
    assert recs == [] and len(ex2.orders) == n
    assert len([f for f in ex2.fills.values()]) == 1
    # a damaged ledger stops new entries and keeps the position visible
    db = sqlite3.connect(str(tmp_path / "exec.db"))
    db.execute("DELETE FROM records WHERE kind='fill'")
    db.commit()
    rm3 = RiskManager(r.c, "REPLAY", run_id="r-x", data=r.m, store=rs)
    ex3 = ExecutionAgent(r.c, "TEST_FIXTURE", run_id="x", data=r.m, risk=rm3, store=xs, restore_ms=TS + 800)
    assert ex3.inconsistent and "LEDGER_INCONSISTENT" in [g["code"] for g in ex3.entry_gates(TS + 800)]
    assert ex3.positions[pid]["state"] == "OPEN" and ex3.positions[pid]["qty"] == 6.0


def test_closed_position_fill_accounting_gap_no_longer_blocks_new_entries():
    """A CLOSED position (qty 0, zero live exposure) whose historical entry/exit fill sum no longer adds up to its
    recorded qty (e.g. a BINANCE_DEMO exchange close reported as fewer/larger local fills than our own fill
    records) is forensic, not a risk signal: it must not gate new entries forever until a restart.  The SAME
    gap on a still-OPEN position (real exposure) must still gate - that part of the check is untouched."""
    r = filled_long()
    pid = openpos(r)[0]["position_id"]
    pos = r.ex.positions[pid]
    entry_qty = pos["qty"]
    half_fill = {"fill_id": "synthetic-half-exit", "qty": entry_qty / 2.0, "order_id": "synthetic-exchange-order"}
    r.ex.fills[half_fill["fill_id"]] = half_fill
    pos["exit_fill_ids"].append(half_fill["fill_id"])
    # simulate the exact reported pattern: exchange says the position is fully closed (qty 0, CLOSED)
    # but only half of it is accounted for in our local exit fills
    pos["qty"], pos["state"] = 0.0, "CLOSED"
    r.rm.positions.pop("BTCUSDT", None)                          # risk side already knows it's closed too
    assert r.ex.check_consistency() == []
    r.ex.inconsistent = r.ex.check_consistency()
    assert "LEDGER_INCONSISTENT" not in [g["code"] for g in r.ex.entry_gates(TS + 900)]
    # the exact same numbers (qty 0, half the fills missing) but still OPEN (real exposure) must still gate
    pos["state"] = "OPEN"
    probs = r.ex.check_consistency()
    assert any(f"qty {pos['qty']}" in p for p in probs)
    r.ex.inconsistent = probs
    assert "LEDGER_INCONSISTENT" in [g["code"] for g in r.ex.entry_gates(TS + 900)]


# illegal transitions --------------------------------------------------------------------------
def test_illegal_transition_is_refused_and_recorded():
    r = filled_long()
    o = order(r)
    assert o["state"] == "FILLED"
    assert r.ex._to(o, "SUBMITTED_SIMULATED", TS + 900) is False and o["state"] == "FILLED"
    assert any(x.get("reason") == "ILLEGAL_TRANSITION" and not x["accepted"]
               for x in r.ex.records if x["record_kind"] == "order_event")


def test_fee_not_configured_halts_entries_and_mode_mismatch():
    r = rig(taker_fee_rate=None)
    ok, _, _ = r.ex.on_candidate(cand(), NORMAL, TS)
    assert not ok and order(r)["reason"] == "SIM_CONFIG_INCOMPLETE"
    assert r.ex.view(TS)["totals"]["net_pnl_status"] == "NOT_CALIBRATED"
    c = C()
    m = Mkt()
    m.mode = "LIVE"                                     # TEST_FIXTURE agent must not use live data
    ex = ExecutionAgent(c, "TEST_FIXTURE", data=m, risk=None)
    assert "MODE_DATA_MISMATCH" in [g["code"] for g in ex.entry_gates(TS)]
    with pytest.raises(ValueError):
        ExecutionAgent(c, "LIVE_TRADING")


# integration: real Data engine, HISTORICAL_REPLAY, through the Pipeline --------------------
def test_historical_replay_through_pipeline_with_real_engine():
    from data_agent.pipeline import Pipeline
    from .helpers import BASE, SYM, Feed, agg, book_ticker, depth_ev, mark, prepared_engine, snapshot
    f = Feed()
    eng = prepared_engine(f, BASE - IV, mode="REPLAY")
    c = C()
    c.symbols = [SYM]
    eng.cfg = c
    eng.syms[SYM].info = dict(INFO)
    rm = RiskManager(c, "REPLAY", run_id="ir", data=eng)
    ex = ExecutionAgent(c, "HISTORICAL_REPLAY", run_id="ix", data=eng, risk=rm)
    ex.attach_strategy(Gate(c))
    pipe = Pipeline(c, eng)
    pipe.execution = ex
    t = BASE
    pipe.handle(f.rec("ws.depth", depth_ev(99, 101, 98, t=t), t))
    pipe.handle(f.rec("rest.depth", snapshot(100), t + 1, meta={}))
    a, u = 0, 101
    for k in range(70):
        tt = t + k * 1000
        pipe.handle(f.rec("ws.bookTicker", book_ticker(t=tt), tt))
        pipe.handle(f.rec("ws.markPrice", mark(t=tt), tt))
        a += 1
        pipe.handle(f.rec("ws.aggTrade", agg(a, t=tt), tt))
        pipe.handle(f.rec("ws.depth", depth_ev(u + 1, u + 1, u, a=[("100.50", "1")], t=tt), tt))
        u += 1
        if k % 60 == 0:
            pipe.handle(f.rec("rest.openInterest", {"openInterest": "1000", "symbol": SYM, "time": tt}, tt))
        if k == 65:
            rm.update(tt, force=True)
            cc = cand(sym=SYM, t=tt, bar=BASE - IV + 0, valid_until_ms=tt + IV)
            cc["bar_open_ms"] = BASE - IV
            assert ex.on_candidate(cc, NORMAL, tt)[0], order(SimpleNamespace(ex=ex))
    fl = [x for x in ex.fills.values()]
    assert fl, [o["reason"] for o in ex.orders.values()]
    e = fl[0]
    # fixture book: 1 unit per 0.01 from 100.01; 10 bps cap -> nothing above 100.110 is used
    assert e["levels"][0]["price"] == 100.01 and max(lv["price"] for lv in e["levels"]) <= 100.11
    assert e["execution_mode"] == "HISTORICAL_REPLAY" and e["data_available_at_ms"] <= e["at_ms"]
    assert ex.view(BASE + 70_000)["execution_mode"] == "HISTORICAL_REPLAY"
