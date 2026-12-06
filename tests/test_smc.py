"""Strategy 16 (SMC).  Every bar here is a SYNTHETIC TEST FIXTURE (hand-built OHLC, labelled), never market data."""
import copy

from strategy_agent.suite.strategies import CLASSES, ORDER
from strategy_agent.suite.tf import TF_MS, XBar

SID = "S16_SMC_SWEEP_MSS_RETEST"
M15, H1 = TF_MS["15m"], TF_MS["1h"]
T0 = 1_760_000_000_000 - 1_760_000_000_000 % H1
OK = {"pos": None, "quality": "READY"}

# (o, h, l, c)  - synthetic LONG scenario
ROWS = [(100, 101, 99, 100), (100, 101, 98.5, 99), (99, 100, 98, 99.5),
        (99.5, 100, 97, 98),          # 3: liquidity pivot low 97 (3/3, confirmed at 6's close)
        (98, 102, 98, 101.5),
        (101.5, 103, 100, 102.5),     # 5: internal pivot high 103 (2/2, confirmed at 7's close)
        (102.5, 102.8, 99, 99.5), (99.5, 100, 98, 98.5),
        (98.5, 99, 96.5, 98),         # 8: SWEEP: below 97, closes back above
        (98, 100, 97.5, 99.5),
        (99.5, 104, 99.4, 103.8),     # 10: MSS close > 103, body 4.3 >= 1.0 x ATR, green
        (103.8, 105, 101, 104.5),     # 11: FVG third bar: low 101 > bar 9 high 100 -> FVG [100, 101]
        (104.5, 104.6, 100.5, 102),   # 12: touches FVG but closes red -> not a valid retest
        (102, 103, 100.2, 102.8)]     # 13: touches FVG, closes green -> LONG


class Fix:
    def __init__(self, v):
        self.v = v

    def update(self, *a):
        return self.v


def bars(rows, tf=M15, start=T0):
    return [XBar(start + i * tf, tf, *r) for i, r in enumerate(rows)]


def s16(d="LONG", **params):
    o = CLASSES[SID]("BTCUSDT", params, "15m")
    o.atr, o.tick = Fix(1.0), 0.01
    o.hn = 10_000
    o.h_dir = d
    o.h_break = {"direction": "up" if d == "LONG" else "down", "pivot": {"price": 1.0}, "bar": None, "close": 2.0,
                 "known_ms": T0 - H1}
    return o


def run(o, rows, ctx=OK, start=0):
    return [o.on_bar(b, dict(ctx)) for b in bars(rows, start=T0 + start * M15)]


def test_registered_as_16th_research_strategy_default_off():
    c = CLASSES[SID]
    assert ORDER[15] == SID and c.research and c.htf == "1h" and c.tfs == ("15m",)
    assert {k: v["default"] for k, v in c.PARAMS.items()} == {
        "htf_left": 3, "htf_right": 3, "liq_left": 3, "liq_right": 3, "int_left": 2, "int_right": 2,
        "mss_max_bars": 8, "disp_atr": 1.0, "ob_lookback": 3, "retest_max_bars": 12, "stop_buf_atr": 0.1}
    assert any("kurumsal emir akışını" in r for r in c.rules)       # no claim of observing institutional flow


def test_long_sequence_sweep_mss_fvg_retest_signal_and_record():
    o = s16()
    rs = run(o, ROWS)
    assert [r.result for r in rs[:13]].count("LONG") == 0
    assert "RETEST_CLOSE_NOT_IN_DIRECTION" in rs[12].reason_codes
    r = rs[13]
    assert r.result == "LONG"
    fz = r.plan["frozen"]
    assert fz["sweep"]["swept_pivot"]["price"] == 97 and fz["sweep"]["sweep_bar"]["l"] == 96.5
    assert fz["sweep"]["swept_pivot"]["confirmed_ms"] <= fz["sweep"]["sweep_bar"]["open_ms"]   # known before the sweep
    assert fz["mss"]["level_pivot"]["price"] == 103 and fz["mss"]["bars_after_sweep"] == 2
    assert fz["mss"]["displacement"]["ratio"] == 4.3 / 1.0 or abs(fz["mss"]["displacement"]["ratio"] - 4.3) < 1e-9
    assert (fz["fvg"]["low"], fz["fvg"]["high"]) == (100, 101)
    assert (fz["order_block"]["low"], fz["order_block"]["high"]) == (96.5, 99)          # last red candle before MSS
    assert fz["chosen_zone"]["type"] == "FVG" and fz["retest_bar"]["open_ms"] == T0 + 13 * M15
    assert fz["invalidation_level"] == 96.5 and r.plan["stop"] == 96.4 and r.plan["entry_ref"] == 102.8
    assert fz["fvg"]["active_ms"] == T0 + 12 * M15                  # known only at the third bar's close
    assert r.plan["target_price"] is None and r.plan["target_r"] is None and not r.reverse
    assert "kurumsal" in fz["explanation_tr"] and fz["data_quality"] == "READY"
    assert fz["htf_1h"]["direction"] == "LONG" and fz["atr14_15m"] == 1.0
    # one signal per setup: more retest-like bars produce nothing
    more = run(o, [(102.8, 103, 100.4, 102.9)] * 3, start=14)
    assert all(x.result != "LONG" for x in more)


def test_future_bars_never_change_a_past_record():
    o = s16()
    r = run(o, ROWS)[13]
    snap = copy.deepcopy(r.plan)
    run(o, [(110, 120, 90, 95)] * 5, start=14)
    assert r.plan == snap


def test_mss_without_sweep_is_ignored_and_order_is_mandatory():
    o = s16()
    rows = ROWS[:8] + [(98.5, 99, 97.5, 98)] + ROWS[9:]           # bar 8 does not go below 97: no sweep
    rs = run(o, rows)
    assert all(x.result is None or x.result not in ("LONG", "SHORT") for x in rs)
    assert o.wait_retest["LONG"] is None


def test_mss_timeout_weak_displacement_and_htf_filter():
    rs = run(s16(mss_max_bars=1), ROWS)                           # MSS 2 bars after the sweep > 1
    assert any("MSS_TIMEOUT" in r.reason_codes for r in rs) and all(r.result != "LONG" for r in rs)
    rs = run(s16(disp_atr=5.0), ROWS)                             # body 4.3 < 5 x ATR
    assert "MSS_WEAK_DISPLACEMENT" in rs[10].reason_codes and all(r.result != "LONG" for r in rs)
    rs = run(s16("SHORT"), ROWS)                                  # LONG sweep against a 1h down structure
    assert "SWEEP_AGAINST_HTF" in rs[8].reason_codes and all(r.result != "LONG" for r in rs)
    o = s16()
    o.h_dir, o.h_break = None, None
    rs = run(o, ROWS)
    assert "HTF_NO_STRUCTURE_BREAK" in rs[-1].reason_codes and all(r.result != "LONG" for r in rs)


def test_retest_expiry_and_close_beyond_sweep_invalidates():
    rs = run(s16(retest_max_bars=2), ROWS)                        # valid retest is 3 bars after MSS
    assert rs[13].result != "LONG" and "RETEST_EXPIRED" in rs[13].reason_codes
    rows = ROWS[:12] + [(101, 101, 96, 96.2)] + ROWS[13:]         # closes below the sweep low
    rs = run(s16(), rows)
    assert "SETUP_INVALIDATED_CLOSE_BEYOND_SWEEP" in rs[12].reason_codes and rs[13].result != "LONG"


def test_bad_data_quality_is_never_a_signal_and_setup_waits():
    o = s16()
    rs = run(o, ROWS[:13])
    r = o.on_bar(bars([ROWS[13]], start=T0 + 13 * M15)[0], {"pos": None, "quality": "STALE"})
    assert r.result != "LONG" and "DATA_QUALITY_STALE" in r.reason_codes
    r = o.on_bar(bars([(102.8, 103, 100.3, 102.9)], start=T0 + 14 * M15)[0], dict(OK))
    assert r.result == "LONG"


def test_open_position_is_never_reversed_and_unknown_tick_blocks():
    o = s16()
    run(o, ROWS[:13])
    r = o.on_bar(bars([ROWS[13]], start=T0 + 13 * M15)[0], {"pos": {"direction": "SHORT"}, "quality": "READY"})
    assert r.result != "LONG" and "OWN_POSITION_OPEN" in r.reason_codes and not r.reverse
    o = s16()
    o.tick = None
    assert run(o, ROWS)[13].result != "LONG"


def test_ob_retest_when_no_fvg():
    rows = ROWS[:11] + [(103.8, 104, 99.6, 103.9)]                # bar 11 low 99.6 < 100: no FVG
    rows += [(103.9, 104, 98.8, 103.95)]                          # touches OB [96.5, 99], closes green
    o = s16()
    rs = run(o, rows)
    assert rs[12].result == "LONG"
    fz = rs[12].plan["frozen"]
    assert fz["fvg"] is None and fz["fvg_reason"] == "NO_FVG_GAP" and fz["chosen_zone"]["type"] == "OB"


def test_short_mirror():
    m = 200.0
    rows = [(m - o, m - l, m - h, m - c) for (o, h, l, c) in ROWS]  # price mirror of the LONG fixture
    o = s16("SHORT")
    r = run(o, rows)[13]
    assert r.result == "SHORT"
    fz = r.plan["frozen"]
    assert fz["sweep"]["swept_pivot"]["price"] == 103 and fz["invalidation_level"] == 103.5
    assert r.plan["stop"] == 103.6 and fz["chosen_zone"]["type"] == "FVG"
    assert (fz["fvg"]["low"], fz["fvg"]["high"]) == (99, 100)


def test_htf_direction_from_confirmed_1h_breaks_and_same_bar_conflict():
    o = CLASSES[SID]("BTCUSDT", {}, "15m")
    h = [(100, 101, 99, 100), (100, 102, 99, 101), (101, 103, 100, 102), (102, 105, 101, 103),   # 3: pivot high 105
         (103, 104, 100, 101), (101, 103, 98, 99), (99, 102, 97, 100),                          # 6: confirms 105
         (100, 104.9, 99, 104.5)]                                                                # close < 105: no break
    for b in bars(h, H1):
        o.on_htf(b)
    assert o.h_sh["price"] == 105 and o.h_dir is None
    o.on_htf(bars([(104.5, 106, 104, 105.5)], H1, start=T0 + 8 * H1)[0])                         # close > 105
    assert o.h_dir == "LONG" and o.h_break["pivot"]["price"] == 105 and o.h_break["direction"] == "up"
    # same 1h bar closing beyond both confirmed swings -> no direction
    o.h_sh, o.h_sl = {"price": 106, "kind": "H"}, {"price": 107, "kind": "L"}
    o.on_htf(bars([(105, 108, 104, 106.5)], H1, start=T0 + 9 * H1)[0])
    assert o.h_dir is None and o.h_conflict is not None


def test_through_the_agent_signal_needs_closed_bars_and_htf(tmp_path):
    """The suite feeds the 1h bar that closes with a 15m bar BEFORE that 15m bar (last closed 1h bar)."""
    from strategy_agent.suite.agent import _Inst
    e = {"active": True, "symbols": ["BTCUSDT"], "timeframe": "15m", "params": {}, "hours": None}
    inst = _Inst(SID, "BTCUSDT", e)
    seen = []
    orig = inst.obj.on_htf
    inst.obj.on_htf = lambda hb: (seen.append(("htf", hb.close_ms)), orig(hb))
    orig_bar = inst.obj.on_bar
    inst.obj.on_bar = lambda b, ctx: (seen.append(("15m", b.close_ms)), orig_bar(b, ctx))[1]
    for b in bars([(100, 101, 99, 100)] * 4):
        inst.feed(b, {"pos": None, "tick": 0.01, "quality": "READY"})
    assert seen[-2:] == [("htf", T0 + H1), ("15m", T0 + H1)]


def test_end_to_end_backtest_common_fill_risk_and_structural_stop():
    """Through the backtest engine: signal only after the retest bar closes, fill at the next 15m open
    (common fill model), size by the Risk Manager, initial stop = the strategy's structural stop."""
    import math
    from decimal import Decimal

    from backtest.engine import run_one
    from data_agent.features import Candle
    from strategy_agent.suite.settings import SettingsStore

    from .fixtures_market import FILTERS
    from .test_execution import C
    IV = M15

    def c(t, o, h, l, cl):
        D = lambda x: Decimal(f"{x:.4f}")                                   # noqa: E731
        return Candle(t, t + IV - 1, D(o), D(h), D(l), D(cl), D(100), D(100 * cl), 100, D(50), D(50 * cl),
                      source="test_fixture")
    hours = [(90, 90.4, 89.6, 90)] * 40 + [(90, 91, 89.5, 90.8), (90.8, 91.5, 90, 91.2), (91.2, 92, 90.6, 91.5),
                                          (91.5, 91.8, 90.4, 90.7), (90.7, 91.2, 90.1, 90.5), (90.5, 91, 90, 90.6),
                                          (90.6, 93.2, 90.5, 93)]                          # close 93 > pivot 92: up
    hours += [(93 + k, 94 + k, 92.8 + k, 94 + k) for k in range(6)]                       # ramp to ~99
    cs, t = [], T0
    for r in hours:
        for k in range(4):
            cs.append(c(t + k * IV, *r))
        t += H1
    start = t
    tail = ROWS + [(102.8, 103.5, 102.5, 103.2)] * 4
    cs += [c(start + k * IV, *r) for k, r in enumerate(tail)]
    st = SettingsStore(None, ["BTCUSDT"])
    st.update(SID, {"active": True, "params": {"disp_atr": 0.5}})
    entries = {SID: st.get(SID)}
    p = {"run_id": "bt-s16", "symbols": ["BTCUSDT"], "start_ms": start, "end_ms": start + len(tail) * IV,
         "capital": 100000, "fee_bps": 5, "slippage_bps": 2, "include_fees": True, "include_slippage": True,
         "include_funding": False, "strategies": [SID]}
    r = run_one(C(), p, {"BTCUSDT": cs}, None, FILTERS, None, [SID], entries, "S16")
    trades = r["trades"]
    assert len(trades) == 1, r.get("reject_reasons") or r.get("summary")
    tr = trades[0]
    assert tr["strategy_id"] == SID and tr["direction"] == "LONG"
    assert tr["entry_ms"] >= start + 14 * IV                                   # never filled at the signal close
    assert math.isclose(tr["entry_price"], 102.8 * (1 + 2 / 10000), rel_tol=1e-9)
    assert tr["initial_stop"] < 96.5 and tr["risk_usdt"] > 0
