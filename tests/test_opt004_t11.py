"""OPT-004 T11 - in-trade MFE / MAE (risk_agent.trail_methods.excursions / group_excursions + daily report).
ALL PRICES / LEGS / CANDLES HERE ARE SYNTHETIC (TEST FIXTURE) - not market data, no claim of profitability."""
import json
from datetime import date
from types import SimpleNamespace

import pytest

from reports import daily as D
from risk_agent.trail_methods import excursions, group_excursions
from strategy_agent.store import StrategyStore

IV = 900_000
B0 = 1_760_000_000_000 - 1_760_000_000_000 % IV            # an aligned 15m bar start (SYNTHETIC)


def leg(role, qty, price, t, comm=0.05, asset="USDT"):
    return {"role": role, "qty": qty, "price": price, "time_ms": t, "commission": comm, "commission_asset": asset}


def bars(*hlc, start=B0):
    return [(start + i * IV, h, l, c) for i, (h, l, c) in enumerate(hlc)]


RB = {"entry": 100.0, "initial_stop": 98.0, "risked_amount_usdt": 4.0}


# ------------------------------------------------------------------ boundary bars are never exact
def test_boundary_extremes_are_bounded_and_outside_window_candle_excluded_from_lo_long():
    legs = [leg("ENTRY", 2, 100.0, B0 + 300_000), leg("EXIT", 2, 104.0, B0 + 3 * IV + 300_000)]
    cs = bars((110, 99.5, 100.5),        # bar0: the 110 spike may be BEFORE the entry fill
              (103, 100, 102),           # bar1: full interior bar -> exact
              (105, 101, 104),           # bar2: exact
              (120, 103, 110))           # bar3: the 120 spike may be AFTER the exit fill
    e = excursions("LONG", legs, RB, cs)
    assert e["status"] == "PARTIAL" and e["net"]["status"] == "NET_INCOMPLETE"       # no income rows given
    assert e["precision"] == "BOUNDED" and e["bars"] == {"exact": 2, "bounded": 2}
    assert e["mfe_r_lo"] == pytest.approx(2.5)        # exact bar2 high (105-100)/2; spike candles NOT in the lower bound
    assert e["mfe_r_hi"] == pytest.approx(10.0)       # 120 spike of the post-exit candle only as the upper bound
    assert e["mfe_r"] == e["mfe_r_lo"]                # point value = conservative lower bound
    assert e["mae_r_lo"] == pytest.approx(0.0) and e["mae_r_hi"] == pytest.approx(-0.25)    # pre-entry low 99.5 only in hi
    assert e["gross"]["mfe_usdt_lo"] == pytest.approx(10.0) and e["gross"]["mfe_usdt_hi"] == pytest.approx(40.0)
    assert e["gross"]["mfe_r"] == pytest.approx(2.5) and e["gross"]["mfe_r_hi"] == pytest.approx(10.0)
    assert "INTRABAR_ORDER_UNKNOWN" in e["flags"] and e["price_basis"] == "CONTRACT_LAST_15m"
    assert e["window"] == {"from_ms": B0 + 300_000, "to_ms": B0 + 3 * IV + 300_000}


def test_short_mirror_and_pre_entry_extreme_not_in_lo():
    legs = [leg("ENTRY", 1, 100.0, B0 + 300_000), leg("EXIT", 1, 97.0, B0 + 3 * IV + 300_000)]
    rb = {"entry": 100.0, "initial_stop": 102.0, "risked_amount_usdt": 2.0}
    cs = bars((100.5, 90, 99.5), (100, 98, 99), (99, 96, 97), (100, 80, 98))
    e = excursions("SHORT", legs, rb, cs)
    assert e["mfe_r_lo"] == pytest.approx(2.0) and e["mfe_r_hi"] == pytest.approx(10.0)    # 90 / 80 lows only upper bound
    assert e["mae_r_lo"] == pytest.approx(0.0) and e["mae_r_hi"] == pytest.approx(-0.25)
    assert e["precision"] == "BOUNDED"


def test_only_boundary_bars_gives_fills_only_precision():
    legs = [leg("ENTRY", 1, 100.0, B0 + 60_000), leg("EXIT", 1, 101.0, B0 + 600_000)]
    e = excursions("LONG", legs, RB, bars((103, 99, 100.5)))
    assert e["precision"] == "FILLS_ONLY" and e["bars"]["exact"] == 0
    assert e["mfe_r_lo"] == pytest.approx(0.5)         # the 101 exit fill is the highest PROVEN price
    assert e["mfe_r_hi"] == pytest.approx(1.5)         # candle high 103 only an upper bound


# ------------------------------------------------------------------ exposure profile (scale-in / partial close)
SCALE_LEGS = [leg("ENTRY", 1, 100.0, B0), leg("ENTRY", 1, 102.0, B0 + 2 * IV),
              leg("EXIT", 1, 104.0, B0 + 4 * IV), leg("EXIT", 1, 103.0, B0 + 6 * IV)]
SCALE_BARS = bars((101, 99.5, 100.5), (103, 100.5, 102), (105, 101, 104), (106, 102, 103), (107, 103, 106),
                  (108, 102, 103.5), (104, 100, 103))


def test_scale_in_partial_close_exposure_profile_usdt_and_net():
    funding = [{"income_type": "FUNDING_FEE", "time_ms": B0 + 3 * IV, "amount": -0.2, "asset": "USDT"}]
    e = excursions("LONG", SCALE_LEGS, RB, SCALE_BARS, income=funding, trigger_basis="CONTRACT_PRICE")
    assert e["precision"] == "BAR_EXACT" and e["bars"] == {"exact": 6, "bounded": 0}
    g = e["gross"]
    assert g["mfe_usdt"] == pytest.approx(10.0) and g["mfe_usdt_lo"] == g["mfe_usdt_hi"]       # qty(t) * move(t), not final qty
    assert g["mae_usdt"] == pytest.approx(-0.5)
    assert e["mfe_r"] == pytest.approx(4.0)            # per-unit R ignores quantity: (108-100)/2
    assert g["mfe_r"] == pytest.approx(2.5) and e["realized_gross_usdt"] == pytest.approx(5.0) and e["realized_r"] == pytest.approx(1.25)
    assert e["capture"] == pytest.approx(0.5) and e["giveback"] == pytest.approx(0.5)
    n = e["net"]
    assert n["status"] == "OK" and n["mfe_usdt"] == pytest.approx(9.7) and n["mae_usdt"] == pytest.approx(-0.55)
    assert n["net_realized_usdt"] == pytest.approx(4.6) and n["funding_events"] == 1       # 5 - 4*0.05 - 0.2
    assert e["status"] == "OK" and e["reasons"] == [] and "PRICE_BASIS_MISMATCH" not in e["flags"]


def test_net_incomplete_when_income_missing_or_commission_unusable():
    e = excursions("LONG", SCALE_LEGS, RB, SCALE_BARS, income=None)
    assert e["status"] == "PARTIAL" and e["net"]["status"] == "NET_INCOMPLETE" and "INCOME_NOT_PROVIDED" in e["net"]["reasons"]
    assert "mfe_usdt" not in e["net"] and e["gross"]["mfe_usdt"] == pytest.approx(10.0)       # gross still rated
    nocomm = [dict(x, commission=None) if i == 0 else x for i, x in enumerate(SCALE_LEGS)]
    assert "COMMISSION_UNKNOWN" in excursions("LONG", nocomm, RB, SCALE_BARS, income=[])["net"]["reasons"]
    bnb = [dict(x, commission_asset="BNB") for x in SCALE_LEGS]
    assert "COMMISSION_NON_USDT" in excursions("LONG", bnb, RB, SCALE_BARS, income=[])["net"]["reasons"]
    ok = excursions("LONG", SCALE_LEGS, RB, SCALE_BARS, income=[])
    assert ok["net"]["status"] == "OK" and ok["net"]["net_realized_usdt"] == pytest.approx(4.8)


def test_trigger_basis_flags():
    cs = SCALE_BARS
    assert "PRICE_BASIS_MISMATCH" in excursions("LONG", SCALE_LEGS, RB, cs, trigger_basis="MARK_PRICE")["flags"]
    assert "PRICE_BASIS_MISMATCH" in excursions("LONG", SCALE_LEGS, RB, cs, trigger_basis={"workingType": "MARK_PRICE"})["flags"]
    f = excursions("LONG", SCALE_LEGS, RB, cs)["flags"]
    assert "TRIGGER_BASIS_UNKNOWN" in f and "PRICE_BASIS_MISMATCH" not in f


def test_capture_unrated_codes():
    legs = [leg("ENTRY", 1, 100.0, B0), leg("EXIT", 1, 99.0, B0 + 2 * IV)]
    flat = bars((100, 98.5, 99.5), (100, 98.5, 99.0), (99, 98, 98.5))                 # never above the entry
    e = excursions("LONG", legs, RB, flat)
    assert e["gross"]["mfe_usdt"] == pytest.approx(0.0) and e["capture"] is None and e["capture_unrated"] == "MFE_NOT_POSITIVE"
    e = excursions("LONG", SCALE_LEGS, {"entry": 100.0, "initial_stop": 98.0}, SCALE_BARS, income=[])
    assert e["capture"] is None and e["capture_unrated"] == "R_MULTIPLE_MISSING" and "RISKED_AMOUNT_MISSING" in e["reasons"]
    assert e["status"] == "PARTIAL" and e["gross"]["mfe_r"] is None and e["mfe_r"] == pytest.approx(4.0)   # per-unit R still known


# ------------------------------------------------------------------ groups
def _grp_cycle(cid, sym, d, entry, gid="g1"):
    return {"cycle_id": cid, "symbol": sym, "direction": d, "group_id": gid,
            "legs": [leg("ENTRY", 1, entry, B0), leg("EXIT", 1, entry, B0 + 3 * IV)]}


def _px(*closes):
    return bars(*[(c, c, c) for c in closes])


def test_group_extreme_is_not_the_sum_of_leg_extrema():
    a, b = _grp_cycle("a", "AAAUSDT", "LONG", 100.0), _grp_cycle("b", "BBBUSDT", "SHORT", 100.0)
    cbs = {"AAAUSDT": _px(100, 110, 100, 100), "BBBUSDT": _px(100, 100, 90, 100)}
    # each leg alone peaks at +10 (A at bar 1, B at bar 2) -> naive sum of leg extrema = 20; the summed series peaks at 10
    ea = excursions("LONG", a["legs"], {"entry": 100.0, "initial_stop": 95.0, "risked_amount_usdt": 5.0}, cbs["AAAUSDT"])
    eb = excursions("SHORT", b["legs"], {"entry": 100.0, "initial_stop": 105.0, "risked_amount_usdt": 5.0}, cbs["BBBUSDT"])
    leg_sum = ea["gross"]["mfe_usdt"] + eb["gross"]["mfe_usdt"]
    assert leg_sum == pytest.approx(20.0)
    g = group_excursions([a, b], cbs, {"g1": 10.0})["g1"]
    assert g["status"] == "OK" and g["gross"]["mfe_usdt"] == pytest.approx(10.0) != leg_sum
    assert g["gross"]["mfe_usdt_hi"] == pytest.approx(10.0) and g["precision"] == "BAR_EXACT"
    assert g["gross"]["mfe_r"] == pytest.approx(1.0) and g["gross"]["mae_usdt"] == pytest.approx(0.0)
    assert g["cycle_ids"] == ["a", "b"] and "INTRABAR_ORDER_UNKNOWN" in g["flags"]
    # losing counterpart: summed MAE is the netted value (-10 at bar 2 for B alone, +0 for A) not the sum of leg MAEs
    cbs2 = {"AAAUSDT": _px(100, 90, 100, 100), "BBBUSDT": _px(100, 100, 110, 100)}
    g2 = group_excursions([a, b], cbs2, {"g1": 10.0})["g1"]
    assert g2["gross"]["mae_usdt"] == pytest.approx(-10.0) and g2["gross"]["mfe_usdt"] == pytest.approx(0.0)


def test_group_missing_bar_and_missing_risk_never_zero():
    a, b = _grp_cycle("a", "AAAUSDT", "LONG", 100.0), _grp_cycle("b", "BBBUSDT", "SHORT", 100.0)
    full = {"AAAUSDT": _px(100, 110, 100, 100), "BBBUSDT": _px(100, 100, 90, 100)}
    cut = {"AAAUSDT": full["AAAUSDT"], "BBBUSDT": [x for i, x in enumerate(full["BBBUSDT"]) if i != 1]}
    g = group_excursions([a, b], cut, {"g1": 10.0})["g1"]
    assert g["status"] == "UNRATED" and g["reasons"] == ["GROUP_BAR_MISSING"] and "gross" not in g
    g = group_excursions([a, b], full, {})["g1"]
    assert "GROUP_RISK_MISSING" in g["reasons"] and g["status"] == "PARTIAL"
    assert g["gross"]["mfe_r"] is None and g["gross"]["mfe_usdt"] == pytest.approx(10.0)
    open_b = dict(b, legs=b["legs"][:1])
    g = group_excursions([a, open_b], full, {"g1": 10.0})["g1"]
    assert g["status"] == "UNRATED" and "NOT_CLOSED" in g["reasons"]


# ------------------------------------------------------------------ missing data -> UNRATED + reason, never 0
@pytest.mark.parametrize("name,kw,code", [
    ("no legs", {"legs": []}, "NO_LEGS"),
    ("pre-ledger", {"legs": [leg("EXIT", 1, 101.0, B0 + 3 * IV)]}, "ENTRY_TIME_UNKNOWN"),
    ("open", {"legs": [leg("ENTRY", 1, 100.0, B0)]}, "NOT_CLOSED"),
    ("risk", {"rb": None}, "RISK_BASIS_MISSING"),
    ("risk equal", {"rb": {"entry": 100.0, "initial_stop": 100.0}}, "RISK_BASIS_MISSING"),
    ("no candles", {"cs": []}, "NO_CANDLES"),
])
def test_missing_data_is_unrated_with_reason_never_zero(name, kw, code):
    legs = kw.get("legs", SCALE_LEGS)
    e = excursions("LONG", legs, kw.get("rb", RB), kw.get("cs", SCALE_BARS), income=[])
    assert e["status"] == "UNRATED" and code in e["reasons"]
    assert all(k not in e for k in ("mfe_r", "mae_r", "gross", "net", "capture", "realized_r"))


def test_candle_gap_is_unrated_with_count():
    e = excursions("LONG", SCALE_LEGS, RB, [x for i, x in enumerate(SCALE_BARS) if i not in (2, 3)], income=[])
    assert e["status"] == "UNRATED" and e["reasons"] == ["CANDLE_GAP"] and e["candle_gap_bars"] == 2 and "mfe_r" not in e


# ------------------------------------------------------------------ daily report: legacy keys, JSON, Markdown
DAY = date(2026, 11, 28)
F, T = D.day_bounds(DAY)
O = F + 3_600_000 - (F + 3_600_000) % IV
X = O + 6 * IV


def _cycle(**kw):
    c = {"cycle_id": "c1", "symbol": "XUSDT", "direction": "LONG", "status": "CLOSED", "origin": "BOT", "strategy_id": "S01_ALPHATREND",
         "opened_ms": O, "closed_ms": X, "entry_avg": 101.0, "exit_avg": 103.5, "close_source": "STOP_LOSS", "net_pnl_usdt": 4.6,
         "reconciliation": "COMPLETE", "r_multiple": 1.15, "rating_status": "RATED", "bot_trade_id": "t1", "position_id": "p1",
         "risked_amount_usdt": 4.0, "risk_basis": {"entry": 100.0, "initial_stop": 98.0},
         "legs": [dict(x, time_ms=x["time_ms"] - B0 + O) for x in SCALE_LEGS]}
    c.update(kw)
    return c


def _cs4():
    return [(O + i * IV, h, l, c) for i, (h, l, c) in enumerate([(x[1], x[2], x[3]) for x in SCALE_BARS])]


def test_legacy_excursion_keys_unchanged_and_new_key_added():
    c = _cycle()
    c4, c3 = _cs4(), [x[:3] for x in _cs4()]
    r4, r3 = D.trade_row(c, {"exit_reason": "TRAILING_STOP"}, c4), D.trade_row(c, {"exit_reason": "TRAILING_STOP"}, c3)
    assert r4["excursion"] == r3["excursion"] == D.mfe_mae(c, c3)                 # legacy accepts both candle shapes
    assert set(r4["excursion"]) == {"mfe_r", "mae_r", "bars", "method"} and r4["excursion"]["mfe_r"] == pytest.approx(4.0)
    assert r4["excursion_in_trade"]["status"] == "PARTIAL"                         # no income passed -> net incomplete
    r = D.trade_row(c, None, c4, income=[])
    assert r["excursion_in_trade"]["status"] == "OK" and r["excursion"] == r4["excursion"]
    assert D.trade_row(_cycle(reconciliation="INCOMPLETE"), None, c4, income=[])["excursion_in_trade"]["net"]["status"] == "NET_INCOMPLETE"
    assert D.trade_row(_cycle(status="OPEN"), None, c4)["excursion_in_trade"] is None
    assert D.trade_row(_cycle(legs=None), None, c4)["excursion_in_trade"]["reasons"] == ["NO_LEGS"]


def test_summary_profit_protection_in_trade_and_markdown_section():
    c4 = _cs4()
    rows = [D.trade_row(_cycle(), {"exit_reason": "TRAILING_STOP"}, c4, income=[]),
            D.trade_row(_cycle(cycle_id="c2"), {"exit_reason": "TRAILING_STOP"}, c4),                    # net incomplete
            D.trade_row(_cycle(cycle_id="c3"), {"exit_reason": "TRAILING_STOP"}, [])]                    # no candles
    s = D.excursion_summary(rows)
    assert s["counts"] == {"OK": 1, "PARTIAL": 1, "UNRATED": 1}
    assert s["unrated_reasons"]["NO_CANDLES"] == 1 and s["unrated_reasons"]["NET_INCOMPLETE"] == 1
    assert s["gross"]["mfe_usdt"]["n"] == 2 and s["net"]["mfe_usdt"]["n"] == 1 and s["per_unit_r"]["mfe_r"]["median"] == pytest.approx(4.0)
    assert s["precision"] == {"BAR_EXACT": 2}
    json.dumps(s)
    pp = D.profit_protection(rows, [])
    it = pp["in_trade"]
    assert it["n"] == 3 and it["capture"]["n"] == 2 and it["capture"]["median"] == pytest.approx(0.5)
    assert it["high_mfe_n"] == 2 and it["unrated_reasons"] == {"NO_CANDLES": 1, "NET_INCOMPLETE": 1}
    assert "mfe_cross_check" in pp and "capture" in pp                             # existing T13 keys still there
    md = "\n".join(D._exc_lines({"day": s, "last30": s}))
    assert "İşlem içi MFE/MAE" in md and "PARTIAL" in md and "NO_CANDLES" in md and "alt sınır" in md


def test_build_smoke_has_excursions_json_and_markdown():
    c = _cycle(legs=None)
    ledger = SimpleNamespace(db=SimpleNamespace(cycles=lambda env: [dict(c, closed_ms=F + 7_200_000, opened_ms=F + 3_600_000)]),
                             env="TESTNET", positions=[], positions_ms=None)
    ctx = SimpleNamespace(link=SimpleNamespace(ledger=ledger, testnet=SimpleNamespace(trades={})),
                          orchestrator=SimpleNamespace(store=StrategyStore()), engine=None, storage=None, cfg=None,
                          runner=None, scan=None)
    body, md, _, _ = D.build(ctx, DAY, T + 1000)
    ex = body["summary"]["excursions"]
    assert {"day", "last30"} == set(ex) and ex["day"]["counts"] == {"OK": 0, "PARTIAL": 0, "UNRATED": 1}
    assert ex["day"]["unrated_reasons"] == {"NO_LEGS": 1}
    assert "in_trade" in body["summary"]["profit_protection"]["day"]
    assert "### İşlem içi MFE/MAE" in md and "NO_LEGS" in md
    json.dumps(body["summary"]["excursions"])
