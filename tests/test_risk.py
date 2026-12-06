"""Risk Manager tests.  Every price, quote, bracket and account value here is a SYNTHETIC
TEST FIXTURE (no Binance data, no account, no orders)."""
import json
from types import SimpleNamespace

import pytest

from risk_agent.manager import RiskManager
from strategy_agent.store import StrategyStore

from .helpers import cfg

IV = 900_000
T0 = 1767225600000                       # 2026-01-01T00:00Z = 03:00 Istanbul
BAR = T0 - IV
# FIXTURE maintenance-margin bracket (not Binance data): one tier, MMR 0.4 %, no maintenance amount
FIX_BRACKETS = {"BTCUSDT": [{"notional_cap": 10_000_000, "mmr": 0.004, "maint_amount": 0}],
                "ETHUSDT": [{"notional_cap": 10_000_000, "mmr": 0.005, "maint_amount": 0}]}


def C(**over):
    c = cfg(symbols=["BTCUSDT", "ETHUSDT"])
    r = c.risk
    r.bot_capital_usdt = 10_000.0
    r.stop_trigger = "MARK_PRICE"
    r.liquidation.brackets = SimpleNamespace(**{k: [SimpleNamespace(**b) for b in v] for k, v in FIX_BRACKETS.items()})
    r.liquidation.brackets_source = "TEST FIXTURE"
    for k, v in over.items():
        obj = r
        parts = k.split("__")
        for p in parts[:-1]:
            obj = getattr(obj, p)
        setattr(obj, parts[-1], v)
    return c


class Data:
    """TEST FIXTURE data stand-in (quotes, mark, last trade, exchange filters, funding)."""

    def __init__(self):
        info = {"BTCUSDT": {"status": "TRADING", "step_size": "0.001", "min_qty": "0.001", "min_notional": "100",
                            "market_step_size": "0.001", "market_min_qty": "0.001"},
                "ETHUSDT": {"status": "TRADING", "step_size": "0.001", "min_qty": "0.001", "min_notional": "20"}}
        self.syms = {s: SimpleNamespace(bt=None, mark=None, last_trade=None, info=info[s], funding_hist={},
                                        funding_history_ready=True) for s in info}

    def px(self, sym, price, t, spread=0.02):
        s = self.syms[sym]
        s.bt = {"bid": price - spread / 2, "ask": price + spread / 2, "recv_ms": t}
        s.mark = {"mark": price, "recv_ms": t}
        s.last_trade = {"price": price, "recv_ms": t}


NORMAL = {"mode": "NORMAL", "allowed_directions": ["LONG", "SHORT"], "reason_codes": [], "news_policy_snapshot_id": "fx"}


def cand(sym="BTCUSDT", d="LONG", entry=100.0, stop=98.0, sid="s1", t=T0 + 2000, bar=BAR, **kw):
    c = {"signal_id": sid, "symbol": sym, "direction": d, "supporting_strategies": ["S1_EMA_PULLBACK"],
         "owner_strategy": "S1_EMA_PULLBACK", "evaluation_id": "e-" + sid, "created_ms": t, "bar_open_ms": bar,
         "entry_reference_price": entry, "stop_price": stop, "target_r": 2.0, "valid_until_ms": bar + 2 * IV,
         "data_snapshot_id": "d-" + sid}
    c.update(kw)
    return c


def rm(c=None, t=T0, prices=(("BTCUSDT", 100.0), ("ETHUSDT", 100.0)), store=None, run_id="risk-fixture"):
    d = Data()
    for s, p in prices:
        d.px(s, p, t)
    m = RiskManager(c or C(), "REPLAY", run_id=run_id, data=d, store=store)
    m.update(t, force=True)
    return m, d


def approve(m, c, t=T0 + 2000, pol=NORMAL):
    ok, dec, _ = m.on_candidate(c, pol, t)
    return ok, dec


# 1 ----------------------------------------------------------------------------------
def test_01_quantity_from_stop_distance_long_and_short():
    m, d = rm()
    cr = (2 * 5 + 2 + 5 + 1) / 10000
    for side, stop in (("LONG", 98.0), ("SHORT", 102.0)):
        ok, dec = approve(m, cand(d=side, stop=stop, sid=side))
        assert ok and dec["decision"] == "APPROVE"
        expected = int(25.0 / (0.02 + cr) / 100 / 0.001) * 0.001          # 0.25 % of 10 000 = 25 USDT budget
        assert abs(dec["quantity"] - expected) < 1e-9 and dec["quantity"] == pytest.approx(11.467)
        assert dec["planned_risk_usdt"] <= 25.0 + 1e-9
        assert dec["sizing"]["binding"] == "risk_per_trade"
        m.release(side, T0 + 3000, "test")
    assert m.view(T0 + 3000)["reserved"]["total_risk_usdt"] == 0


# 2 ----------------------------------------------------------------------------------
def test_02_fees_and_slippage_reduce_quantity_and_missing_costs_are_not_zero():
    zero = C(costs__taker_fee_bps=0.0, costs__entry_slippage_bps=0.0, costs__stop_slippage_bps=0.0,
             costs__funding_allowance_bps=0.0)
    m0, _ = rm(zero)
    m1, _ = rm()
    q0 = approve(m0, cand())[1]["quantity"]
    q1 = approve(m1, cand())[1]["quantity"]
    assert q0 == pytest.approx(12.5) and q1 < q0
    fallback = C(costs__taker_fee_bps=None)
    m2, _ = rm(fallback)
    assert m2.cost_source == "conservative_default" and m2.costs["taker_fee_bps"] == 5.0
    assert m2.costs["entry_slippage_bps"] == 2.0                                 # per-field fallback only
    none = C(costs__taker_fee_bps=None, costs__conservative_defaults=SimpleNamespace())
    m3, _ = rm(none)
    ok, dec = approve(m3, cand())
    assert not ok and "COST_MODEL_UNAVAILABLE" in dec["reason_codes"]


# 3 ----------------------------------------------------------------------------------
def test_03_minimum_qty_or_notional_that_would_exceed_risk_is_rejected():
    m, _ = rm()
    ok, dec = approve(m, cand(stop=50.0))              # 50 % stop: allowed notional ~49.8 < MIN_NOTIONAL 100
    assert not ok and dec["decision"] == "REJECT" and dec["reason_codes"] == ["EXCHANGE_FILTER_REJECT"]
    assert dec["qty_after_rounding"] * 100 < 100


# 4 ----------------------------------------------------------------------------------
def test_04_open_and_pending_reservations_are_counted_together():
    m, d = rm(C(normal__total_reserved_risk_pct=0.40))
    ok, a = approve(m, cand(sid="btc"))
    m.on_fill("btc", a["quantity"], 100.0, T0 + 3000)
    ok2, b = approve(m, cand("ETHUSDT", "SHORT", 100.0, 102.0, sid="eth"), T0 + 4000)
    assert ok2 and b["decision"] == "APPROVE_REDUCED" and "TOTAL_RISK_LIMIT" in b["reason_codes"]
    assert b["reserved_before"]["risk"] == pytest.approx(m.positions["BTCUSDT"]["reserved_risk"])
    assert b["planned_risk_usdt"] <= 40.0 - b["reserved_before"]["risk"] + 1e-9
    v = m.view(T0 + 4000)["reserved"]
    assert v["open_risk_usdt"] > 0 and v["pending_risk_usdt"] > 0
    assert v["total_risk_usdt"] == pytest.approx(v["open_risk_usdt"] + v["pending_risk_usdt"])   # no hedge credit


# 5-6 --------------------------------------------------------------------------------
def test_05_btc_and_eth_use_separate_slots_and_the_slot_limit():
    m, _ = rm()
    assert approve(m, cand(sid="b"))[0]
    assert approve(m, cand("ETHUSDT", sid="e"))[0]
    assert m.view(T0 + 3000)["reserved"]["slots_used"] == 2
    m1, _ = rm(C(max_positions=1))
    assert approve(m1, cand(sid="b"))[0]
    ok, dec = approve(m1, cand("ETHUSDT", sid="e"))
    assert not ok and "POSITION_LIMIT" in dec["reason_codes"]


def test_06_duplicate_candidate_on_same_symbol_is_rejected():
    m, _ = rm()
    assert approve(m, cand(sid="a"))[0]
    ok, dec = approve(m, cand(sid="b", d="LONG"))
    assert not ok and "DUPLICATE_OR_EXISTING_POSITION" in dec["reason_codes"]
    m.on_fill("a", m.pending["a"]["qty"], 100.0, T0 + 3000)
    ok, dec = approve(m, cand(sid="c", d="SHORT", stop=102.0))
    assert not ok and "DUPLICATE_OR_EXISTING_POSITION" in dec["reason_codes"]


# 7 ----------------------------------------------------------------------------------
def test_07_daily_loss_halts_new_entries_but_stops_and_closes_still_work():
    m, d = rm()
    ok, a = approve(m, cand(sid="a"))
    m.on_fill("a", a["quantity"], 100.0, T0 + 3000)
    d.px("BTCUSDT", 85.0, T0 + 60_000)                 # gap far below the stop (fixture)
    m.update(T0 + 60_000, force=True)
    v = m.view(T0 + 60_000)
    assert v["daily_loss_pct"] > 1.5 and v["locks"]["daily_lock"] is True and v["state"] == "HALT_NEW_ENTRIES"
    ok, dec = approve(m, cand("ETHUSDT", sid="e", t=T0 + 61_000), T0 + 61_000)
    assert not ok and dec["decision"] == "HALT_NEW_ENTRIES" and dec["reason_codes"] == ["DAILY_LOSS_LIMIT"]
    hit, fill, info = m.stop_check({"symbol": "BTCUSDT", "direction": "LONG", "stop": 98.0}, T0 + 61_000)
    assert hit and fill < 98.0 and info["trigger_price"] == 85.0                  # protective stop still active
    out = m.on_close("BTCUSDT", fill, T0 + 61_000, "STOP")
    close = [r for r in out if r.get("kind") == "CLOSE"][0]
    assert -close["net_pnl_usdt"] > close["planned_risk_usdt"]                    # loss exceeded the planned risk
    assert "BTCUSDT" not in m.positions


# 8 ----------------------------------------------------------------------------------
def test_08_istanbul_day_change_resets_only_the_daily_lock():
    m, d = rm()
    m.daily_lock_day = m._day(T0)
    m.dd_lock = {"since_ms": T0, "drawdown_pct": 6.5}
    before_midnight = T0 + 20 * 3600_000 + 59 * 60_000          # 2026-01-01 20:59Z = 23:59 Istanbul
    d.px("BTCUSDT", 100.0, before_midnight)
    m.update(before_midnight, force=True)
    assert m.view(before_midnight)["locks"]["daily_lock"] is True
    after = T0 + 21 * 3600_000 + 60_000                          # 21:01Z = 00:01 Istanbul on 2026-01-02
    m.update(after, force=True)
    v = m.view(after)
    assert v["istanbul_day"] == "2026-01-02" and v["locks"]["daily_lock"] is False
    assert v["locks"]["drawdown_lock"] is not None and v["state"] == "HALT_NEW_ENTRIES"


# 9 ----------------------------------------------------------------------------------
def test_09_reduced_risk_at_3pct_and_hysteresis_back_below_2pct():
    m, d = rm(C(daily_loss_limit_pct=50.0))
    ok, a = approve(m, cand(sid="a", stop=90.0))
    assert ok
    m.on_fill("a", 7.5, 100.0, T0 + 3000)                       # fixture quantity so marks move equity cleanly
    for mark, mode in ((60.0, "REDUCED"), (64.0, "REDUCED"), (75.0, "NORMAL")):
        d.px("BTCUSDT", mark, T0 + 100_000)
        m.update(T0 + 100_000, force=True)
        dd = m.view(T0 + 100_000)["drawdown_pct"]
        assert m.risk_mode == mode, (mark, dd)
    # mark 60: dd ~3.0 %, 64: ~2.7 % (still reduced), 75: ~1.9 % -> normal
    d.px("BTCUSDT", 60.0, T0 + 200_000)                       # back into a >=3 % drawdown
    d.px("ETHUSDT", 100.0, T0 + 200_000)
    m.update(T0 + 200_000, force=True)
    m.on_close("BTCUSDT", 60.0, T0 + 200_000, "fixture close")  # realised loss keeps the drawdown >= 3 %
    assert m.risk_mode == "REDUCED" and not m.positions
    ok, dec = approve(m, cand("ETHUSDT", sid="e", t=T0 + 200_000, bar=T0 + 200_000 - 200_000 % IV - IV), T0 + 200_000)
    assert dec["decision"] == "APPROVE_REDUCED" and "DRAWDOWN_REDUCED_RISK" in dec["reason_codes"]
    assert dec["planned_risk_usdt"] <= 12.5 + 1e-9                             # 0.125 % of 10 000


# 10 ---------------------------------------------------------------------------------
def test_10_drawdown_lock_survives_restart_and_day_change(tmp_path):
    db = str(tmp_path / "risk.db")
    c = C(daily_loss_limit_pct=50.0)
    m, d = rm(c, store=StrategyStore(db))
    assert approve(m, cand(sid="a", stop=90.0))[0]
    m.on_fill("a", 10.0, 100.0, T0 + 3000)
    d.px("BTCUSDT", 93.0, T0 + 50_000)                          # -70 USDT ... not enough
    m.update(T0 + 50_000, force=True)
    assert m.dd_lock is None
    d.px("BTCUSDT", 39.0, T0 + 60_000)                          # -610 USDT: 6.1 % drawdown
    m.update(T0 + 60_000, force=True)
    assert m.dd_lock is not None
    m.on_close("BTCUSDT", 39.0, T0 + 61_000, "STOP")
    m.store.db.close()
    m2, d2 = rm(c, t=T0 + 2 * 86_400_000, store=StrategyStore(db))            # restart + two days later
    assert m2.dd_lock is not None and m2.view(T0 + 2 * 86_400_000)["state"] == "HALT_NEW_ENTRIES"
    ok, dec = approve(m2, cand(sid="z", t=T0 + 2 * 86_400_000, bar=T0 + 2 * 86_400_000 - IV), T0 + 2 * 86_400_000)
    assert dec["decision"] == "HALT_NEW_ENTRIES" and dec["reason_codes"] == ["DRAWDOWN_LOCK"]
    assert m2.manual_reset("", "no reviewer", T0 + 2 * 86_400_000) == []          # needs a reviewer
    out = m2.manual_reset("fixture reviewer", "reviewed", T0 + 2 * 86_400_000)
    assert out and m2.dd_lock is None and out[0]["kind"] == "MANUAL_DRAWDOWN_RESET"


# 11 ---------------------------------------------------------------------------------
def test_11_news_wait_halt_and_direction_are_respected():
    m, _ = rm()
    cases = [({"mode": "WAIT", "allowed_directions": [], "reason_codes": ["NEWS_SCHEDULED_WAIT"]}, ["NEWS_WAIT"]),
             ({"mode": "WAIT", "allowed_directions": [], "reason_codes": ["NEWS_COVERAGE_UNAVAILABLE"]},
              ["NEWS_COVERAGE_UNAVAILABLE", "NEWS_WAIT"]),
             ({"mode": "HALTED", "allowed_directions": [], "reason_codes": ["NEWS_HALT"]}, ["NEWS_HALTED"]),
             ({"mode": "SHORT_ONLY", "allowed_directions": ["SHORT"], "reason_codes": []}, ["NEWS_DIRECTION_BLOCK"]),
             (None, ["NEWS_WAIT"])]
    for i, (pol, codes) in enumerate(cases):
        ok, dec = approve(m, cand(sid=f"n{i}"), pol=pol)
        assert not ok and dec["reason_codes"] == codes, (pol, dec["reason_codes"])
    ok, dec = approve(m, cand(sid="long-ok"), pol={"mode": "LONG_ONLY", "allowed_directions": ["LONG"], "reason_codes": []})
    assert ok


# 12 ---------------------------------------------------------------------------------
def test_12_stale_or_broken_data_and_unknown_account_are_rejected():
    m, d = rm()
    d.syms["BTCUSDT"].bt["recv_ms"] = T0 - 60_000                              # stale quote
    assert "DATA_NOT_READY" in approve(m, cand(sid="q"))[1]["reason_codes"]
    m, d = rm()
    ok, dec, _ = m.on_candidate(cand(sid="bad"), NORMAL, T0 + 2000, data_ok=False)
    assert "DATA_NOT_READY" in dec["reason_codes"]
    m, d = rm(C(bot_capital_usdt=None))
    assert "ACCOUNT_STATE_UNKNOWN" in approve(m, cand(sid="cap"))[1]["reason_codes"]
    m, d = rm()
    approve(m, cand(sid="a"))
    m.on_fill("a", 1.0, 100.0, T0 + 3000)
    d.syms["BTCUSDT"].mark = None                                               # open position cannot be valued
    assert "ACCOUNT_STATE_UNKNOWN" in approve(m, cand("ETHUSDT", sid="e"), T0 + 4000)[1]["reason_codes"]
    m, d = rm()
    assert {"INVALID_CANDIDATE", "STOP_INVALID"} <= set(approve(m, cand(sid="f", stop_price=None))[1]["reason_codes"])
    bad = cand(sid="f2")
    bad.pop("evaluation_id")
    assert "INVALID_CANDIDATE" in approve(m, bad)[1]["reason_codes"]
    assert "STALE_CANDIDATE" in approve(m, cand(sid="old"), T0 + 3 * IV)[1]["reason_codes"]
    assert "INVALID_CANDIDATE" in approve(m, cand(sid="open-bar", bar=T0))[1]["reason_codes"]   # bar not closed yet
    assert "STOP_INVALID" in approve(m, cand(sid="st", stop=101.0))[1]["reason_codes"]
    assert RiskManager(C(stop_trigger=None), "REPLAY", data=Data()).evaluate(cand(), T0, "SIGNAL", NORMAL)[
        "reason_codes"] == ["CONFIG_INVALID"]                                    # trigger not chosen -> halt
    nb = C(liquidation__brackets=SimpleNamespace())
    m, d = rm(nb)
    assert approve(m, cand(sid="liq"))[1]["reason_codes"] == ["LIQUIDATION_BUFFER_UNKNOWN"]


# 13 ---------------------------------------------------------------------------------
def test_13_all_checks_run_again_at_fill_with_the_actual_price():
    m, d = rm()
    ok, a = approve(m, cand(sid="a"))
    q_signal = a["quantity"]
    d.px("BTCUSDT", 100.5, T0 + 4000)
    ok, f, _ = m.pre_fill(cand(sid="a"), 100.5, T0 + 4000, NORMAL)            # farther from the stop: smaller size
    assert ok and f["phase"] == "PRE_FILL" and f["quantity"] < q_signal
    assert m.pending["a"]["qty"] == f["quantity"]
    ok, g, _ = m.pre_fill(cand(sid="a"), 97.5, T0 + 5000, NORMAL)              # fill beyond the stop
    assert not ok and "STOP_INVALID" in g["reason_codes"] and "a" not in m.pending      # reservation released
    # through the strategy agent: no simulated entry without approval, quantity from the fill price
    from strategy_agent.agent import StrategyAgent
    from .test_strategy import Stub, candle, flat_bars, meta
    c = C()
    c.strategy.warmup_bars = 5
    d2 = Data()
    risk = RiskManager(c, "REPLAY", run_id="risk-int", data=d2)
    ag = StrategyAgent(c, "REPLAY", data=d2, scenario="TECHNICAL_ONLY", fill_model="quotes", risk=risk)
    bars = flat_bars(8)
    for st in ag.syms.values():
        st.strats = {"S1_EMA_PULLBACK": Stub("S1_EMA_PULLBACK", {bars[6].open_ms: ("LONG", 98.0)})}
    recs = []
    for b in bars[:7]:
        d2.px("BTCUSDT", 100.0, b.close_ms + 1000)
        d2.px("ETHUSDT", 100.0, b.close_ms + 1000)
        recs += ag.on_bar("BTCUSDT", candle(b), meta(b))
    sig_dec = [r for r in recs if r.get("record_kind") == "decision"]
    assert sig_dec and sig_dec[0]["phase"] == "SIGNAL" and sig_dec[0]["decision"] == "APPROVE"
    t = bars[6].close_ms + 2500
    d2.px("BTCUSDT", 99.5, t)
    recs += ag.on_time(t)
    opened = [r for r in recs if r.get("record_kind") == "sim_trade"][0]
    pre = [r for r in recs if r.get("record_kind") == "decision" and r["phase"] == "PRE_FILL"][0]
    assert opened["quantity"] == pre["quantity"] and opened["entry_price"] == pytest.approx(99.51)
    assert risk.positions["BTCUSDT"]["qty"] == pre["quantity"]


# 14 ---------------------------------------------------------------------------------
def test_14_stop_trigger_source_slippage_and_no_loss_guarantee():
    m, d = rm()
    pos = {"symbol": "BTCUSDT", "direction": "LONG", "stop": 98.0}
    d.px("BTCUSDT", 98.5, T0 + 10)
    assert m.stop_check(pos, T0 + 10)[0] is False
    d.px("BTCUSDT", 97.9, T0 + 20)
    hit, fill, info = m.stop_check(pos, T0 + 20)
    assert hit and info["source"] == "MARK_PRICE" and fill == pytest.approx((97.9 - 0.01) * (1 - 5 / 10000))
    assert fill < 98.0                                                          # never the trigger price itself
    d.syms["BTCUSDT"].mark = None
    hit, fill, info = m.stop_check(pos, T0 + 30)
    assert not hit and info["alarm"] == "STOP_TRIGGER_PRICE_UNAVAILABLE"          # unknown, not invented
    mc, dc = rm(C(stop_trigger="CONTRACT_PRICE"))
    dc.syms["BTCUSDT"].mark = {"mark": 99.0, "recv_ms": T0}
    dc.syms["BTCUSDT"].last_trade = {"price": 97.0, "recv_ms": T0}
    assert mc.stop_check(pos, T0)[0] is True
    ok, a = approve(m, cand(sid="x"))
    assert "not a maximum loss" in a["loss_note"]
    lp = a["liquidation"]
    assert lp["price"] < 98.0 and lp["buffer_pct"] > 0.5 and "estimate" in lp["note"]


# 15 ---------------------------------------------------------------------------------
def test_15_same_inputs_give_the_same_decision():
    def run():
        m, d = rm()
        out = []
        for i, (sym, side, stop) in enumerate((("BTCUSDT", "LONG", 98.0), ("ETHUSDT", "SHORT", 103.0))):
            ok, dec, recs = m.on_candidate(cand(sym, side, 100.0, stop, sid=f"s{i}"), NORMAL, T0 + 2000 + i)
            out += recs
        return out
    a, b = run(), run()
    assert json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)
    decs = [r for r in a if r["record_kind"] == "decision"]
    assert [(x["decision"], x["reason_codes"], x["quantity"]) for x in decs] == \
           [(x["decision"], x["reason_codes"], x["quantity"]) for x in b if x["record_kind"] == "decision"]


# extra -------------------------------------------------------------------------------
def test_partial_fill_stop_tightening_and_cash_flows():
    m, d = rm()
    ok, a = approve(m, cand(sid="p"))
    q = a["quantity"]
    m.on_fill("p", q / 2, 100.0, T0 + 3000, partial=True)
    assert m.positions["BTCUSDT"]["qty"] == pytest.approx(q / 2) and m.pending["p"]["qty"] == pytest.approx(q / 2)
    total = m.view(T0 + 3000)["reserved"]["total_risk_usdt"]
    assert total == pytest.approx(a["planned_risk_usdt"], rel=1e-6)            # still the full reservation
    m.on_fill("p", q / 2, 100.0, T0 + 4000, partial=True)
    assert "p" not in m.pending
    r0 = m.positions["BTCUSDT"]["reserved_risk"]
    assert m.stop_change("BTCUSDT", 100.0, T0 + 5000)["accepted"] is True          # to break-even
    assert m.positions["BTCUSDT"]["reserved_risk"] == r0                         # reservation not released
    assert m.stop_change("BTCUSDT", 95.0, T0 + 6000) == {"accepted": False, "reason": "STOP_WIDEN_NOT_SUPPORTED"}
    d.px("BTCUSDT", 100.0, T0 + 6000)
    eq0 = m.equity(T0 + 6000)[0]
    peak0 = m.peak
    m.cash_flow(1000.0, T0 + 7000, "fixture deposit")
    d.px("BTCUSDT", 100.0, T0 + 7000)
    assert m.equity(T0 + 7000)[0] == pytest.approx(eq0 + 1000) and m.peak == pytest.approx(peak0 + 1000)
    assert m.realized == pytest.approx(-m.fees)                                  # deposit is not PnL


def test_decision_records_match_schema_and_api():
    import jsonschema
    from pathlib import Path
    from data_agent import common as DC
    from risk_agent.view import handle_risk_api
    schema = json.loads((Path(__file__).resolve().parent.parent / "schema" / "risk_decision.schema.json").read_text(encoding="utf-8"))
    m, d = rm()
    for c, pol in ((cand(sid="ok"), NORMAL), (cand("ETHUSDT", sid="w"), {"mode": "WAIT", "allowed_directions": [],
                                                                          "reason_codes": []})):
        _, dec, recs = m.on_candidate(c, pol, T0 + 2000)
        jsonschema.validate(json.loads(DC.dumps(dec)), schema)
    code, st = handle_risk_api(m, "/api/risk/state", {}, T0 + 2000)
    assert code == 200 and st["reserved"]["slots_used"] == 1 and st["state"] == "NORMAL"
    assert st["last_decision"]["reason_codes"] == ["NEWS_WAIT"]
    unknown = RiskManager(C(bot_capital_usdt=None), "REPLAY", data=Data()).view(T0)
    assert unknown["equity"] is None and unknown["drawdown_pct"] is None              # unknown is not shown as 0
