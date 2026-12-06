"""Strategies 11-15 (research candidates).  Every bar / 1m series here is a SYNTHETIC TEST FIXTURE
(hand-built OHLC sequences, labelled), never market data."""
import ast
import hashlib
import json
import math
from decimal import Decimal

import pytest

from data_agent.features import Candle
from strategy_agent.suite import structural as SX
from strategy_agent.suite.settings import SettingsStore
from strategy_agent.suite.strategies import CLASSES, CORE_IDS, ORDER, VERSION
from strategy_agent.suite.tf import IV, TF_MS, Agg, XBar

H4, H1 = TF_MS["4h"], TF_MS["1h"]
T0 = 1_760_000_000_000 - 1_760_000_000_000 % H4
NEW = ("S11_CROSS_CRYPTO_LEAD_LAG", "S12_FIBONACCI_TREND_PULLBACK", "S13_ORDER_BLOCK_BOS_RETEST",
       "S14_SUPPLY_DEMAND_RETEST", "S15_PIVOT_SR_BREAKOUT_RETEST")


class Fix:
    """Stub indicator returning a fixed value (unit tests isolate the structure logic)."""

    def __init__(self, v):
        self.v = v

    def update(self, *a):
        return self.v


def bars(rows, tf_ms, start=T0):
    return [XBar(start + i * tf_ms, tf_ms, *r) for i, r in enumerate(rows)]


def feed(obj, bs, ctx=None):
    out = []
    for b in bs:
        out.append(obj.on_bar(b, ctx or {"pos": None}))
    return out


# =============================================================== registry / settings / migration
def test_strategies_1_to_10_unchanged_and_11_to_15_registered():
    src = open(__import__("strategy_agent.suite.strategies", fromlist=["x"]).__file__, encoding="utf-8").read()
    tree = ast.parse(src)
    seg = {n.name: ast.get_source_segment(src, n) for n in tree.body if isinstance(n, ast.ClassDef) and n.name.startswith("S")}
    # sha256 of the S01..S10 class sources as delivered on 2026-11-26 (before strategies 11-15 were added)
    assert hashlib.sha256("".join(seg[k] for k in sorted(seg)).encode()).hexdigest() == \
        "7e07b54c2b150a79407e153c43306d9cdc72f4dccf49155bd0e58f16fd0b0f6f"
    assert ORDER[:10] == list(CORE_IDS) and all(VERSION[s] == "1.0.0" for s in CORE_IDS)
    assert ORDER[10:15] == list(NEW) and all(CLASSES[s].research for s in NEW)
    assert ORDER[15:16] == ["S16_SMC_SWEEP_MSS_RETEST"] and CLASSES[ORDER[15]].research   # appended, ids unchanged
    assert not any(CLASSES[s].research for s in CORE_IDS)


def test_new_strategies_default_off_and_bulk_on_skips_them(tmp_path):
    st = SettingsStore(str(tmp_path / "s.json"))
    assert all(st.get(s)["active"] for s in CORE_IDS) and not any(st.get(s)["active"] for s in NEW)
    st.set_active_all(True)
    assert not any(st.get(s)["active"] for s in NEW)
    ok, err, _ = st.update("S11_CROSS_CRYPTO_LEAD_LAG", {"timeframe": "15m"})
    assert not ok                                                            # 1m data / 10-minute clock is fixed
    ok, err, _ = st.update("S12_FIBONACCI_TREND_PULLBACK", {"timeframe": "1h"})
    assert not ok                                                            # methodology time frame is fixed
    ok, err, _ = st.update("S12_FIBONACCI_TREND_PULLBACK", {"active": True, "params": {"stop_buf_atr": 0.2}})
    assert ok, err
    st2 = SettingsStore(str(tmp_path / "s.json"))                           # restart: kept
    assert st2.get("S12_FIBONACCI_TREND_PULLBACK")["active"] is True
    assert st2.get("S12_FIBONACCI_TREND_PULLBACK")["params"]["stop_buf_atr"] == 0.2


def test_old_settings_file_with_ten_strategies_loads_unchanged(tmp_path):
    p = tmp_path / "old.json"
    old = SettingsStore(None).all()
    legacy = {sid: old[sid] for sid in CORE_IDS}
    legacy["S02_EMA_TREND"]["active"] = False
    legacy["S04_DONCHIAN"]["timeframe"] = "4h"
    p.write_text(json.dumps({"version": 7, "updated_at_ms": 1, "strategies": legacy}), encoding="utf-8")
    st = SettingsStore(str(p))
    assert st.load_error is None and st.version == 7
    assert st.get("S02_EMA_TREND")["active"] is False and st.get("S04_DONCHIAN")["timeframe"] == "4h"
    assert not any(st.get(s)["active"] for s in NEW)


def test_describe_shows_fixed_methodology_time_frames():
    from strategy_agent.suite.settings import describe
    d = describe("S14_SUPPLY_DEMAND_RETEST")
    assert d["research"] and d["timeframe_fixed"] and [m["timeframe"] for m in d["methodology_timeframes"]] == ["4h", "15m"]
    d = describe("S11_CROSS_CRYPTO_LEAD_LAG")
    assert d["available"] is True and [m["timeframe"] for m in d["methodology_timeframes"]] == ["1m", "10 dk"]


def test_4h_bar_only_from_16_complete_15m_bars():
    a = Agg("4h")
    xs = bars([(100, 101, 99, 100)] * 16, IV)
    assert [a.add(x) for x in xs][-1] is not None
    a = Agg("4h")
    xs = bars([(100, 101, 99, 100)] * 16, IV, start=T0 + H4)
    out = [a.add(x) for i, x in enumerate(xs) if i != 7]                     # one 15m bar missing
    assert all(o is None for o in out)


def test_pivot_needs_three_closed_right_bars():
    pv = SX.Pivots()
    bs = bars([(1, 2, 0.5, 1), (1, 3, 0.6, 2), (2, 4, 1, 3), (3, 9, 2, 4), (4, 5, 2.5, 3), (3, 4, 2, 3), (3, 4, 2.2, 3)], H4)
    got = [pv.update(b) for b in bs]
    assert all(g == [] for g in got[:6])                                     # 2 right bars closed: not yet
    assert got[6][0]["kind"] == "H" and got[6][0]["price"] == 9 and got[6][0]["confirmed_ms"] == bs[6].close_ms


def test_tick_rounding_is_protective():
    assert SX.to_tick(100.456, 0.01, "LONG") == 100.45 and SX.to_tick(100.451, 0.01, "SHORT") == 100.46
    assert SX.to_tick(1048.55, 0.1, "LONG") == 1048.5


# =============================================================== S12 Fibonacci
FIB = [(108, 109, 104, 105), (105, 106, 103, 104), (104, 105, 101, 102), (102, 103, 100, 101), (101, 104, 100.5, 103),
       (103, 106, 102, 105), (105, 108, 104, 107), (107, 110, 106, 109), (109, 114, 108, 113), (113, 117, 112, 116),
       (116, 120, 115, 118), (118, 119, 114, 115), (115, 117, 113, 114), (114, 116, 113, 113.5)]
FIB_SIG = (111.5, 114, 111, 113)


def s12(trend=("LONG")):
    o = CLASSES["S12_FIBONACCI_TREND_PULLBACK"]("BTCUSDT", {}, "4h")
    o.e50, o.e200 = (Fix(110), Fix(100)) if trend == "LONG" else (Fix(90), Fix(100))
    o.atr, o.tick = Fix(2.0), 0.01
    return o


def test_s12_swing_fib_levels_and_confirmed_pullback_signal():
    o = s12()
    rs = feed(o, bars(FIB + [FIB_SIG], H4))
    assert all(r.result != "LONG" for r in rs[:-1])
    r = rs[-1]
    assert r.result == "LONG"
    fz = r.plan["frozen"]
    assert fz["swing_start"]["price"] == 100 and fz["swing_end"]["price"] == 120
    assert math.isclose(fz["fib_levels"]["38.2"], 120 - 0.382 * 20) and math.isclose(fz["fib_levels"]["61.8"], 120 - 0.618 * 20)
    assert math.isclose(fz["fib_levels"]["50.0"], 110)
    assert fz["swing_anchored_ms"] == bars(FIB, H4)[13].close_ms                # fixed when the high was confirmed
    assert r.plan["stop"] == 99.8 and r.plan["target_r"] is None and r.plan["target_price"] is None
    # same swing -> at most one signal
    assert feed(o, bars([FIB_SIG], H4, start=T0 + 15 * H4))[0].result != "LONG"


def test_s12_no_signal_without_zone_test_or_confirmation_and_trend_filter():
    o = s12()
    r = feed(o, bars(FIB + [(113, 114.5, 112.8, 114)], H4))[-1]               # no touch of 38.2
    assert r.result != "LONG"
    o = s12()
    r = feed(o, bars(FIB + [(113, 114, 111, 112)], H4))[-1]                   # bearish close: no confirmation
    assert r.result != "LONG"
    o = s12(trend="SHORT")
    r = feed(o, bars(FIB + [FIB_SIG], H4))[-1]
    assert r.result != "LONG" and "TREND_FILTER_MISMATCH" in r.reason_codes


def test_s12_short_fib_direction():
    inv = [(200 - o, 200 - l, 200 - h, 200 - c) for o, h, l, c in FIB]      # mirror image
    o = s12(trend="SHORT")
    r = feed(o, bars(inv + [(200 - 111.5, 200 - 111, 200 - 114, 200 - 113)], H4))[-1]
    assert r.result == "SHORT"
    lv = r.plan["frozen"]["fib_levels"]
    assert math.isclose(lv["38.2"], 80 + 0.382 * 20) and r.plan["stop"] == 100.2


def test_s12_swing_start_break_cancels_and_future_bars_do_not_change_past_signal():
    o = s12()
    rs = feed(o, bars(FIB + [(113, 113.5, 99, 99.5), FIB_SIG], H4))
    assert rs[-2].reason_codes and "LONG_SETUP_INVALIDATED_SWING_START_BROKEN" in rs[-2].reason_codes
    assert rs[-1].result != "LONG"
    a = s12()
    ra = feed(a, bars(FIB + [FIB_SIG], H4))[-1]
    b = s12()
    rb = feed(b, bars(FIB + [FIB_SIG] + [(113, 130, 112, 129), (129, 140, 128, 139)], H4))[len(FIB)]
    assert ra.to_dict() == rb.to_dict()


def test_s12_unknown_tick_blocks():
    o = s12()
    o.tick = None
    r = feed(o, bars(FIB + [FIB_SIG], H4))[-1]
    assert r.result != "LONG" and "TICK_SIZE_UNKNOWN" in r.reason_codes


# =============================================================== S13 order block
OB = [(100, 101, 99, 100.5), (100.5, 102, 100, 101.5), (101.5, 103, 101, 102.5), (102.5, 105, 102, 103),
      (103, 104, 101, 101.5), (101.5, 103, 100.5, 102.5), (102.5, 104, 102, 103.5), (103.5, 104.5, 102.5, 103),
      (103, 107, 102.9, 106.5), (106.5, 107.5, 105, 106)]


def s13(trend="LONG"):
    o = CLASSES["S13_ORDER_BLOCK_BOS_RETEST"]("BTCUSDT", {}, "1h")
    o.atr, o.tick = Fix(1.0), 0.01
    o.trend, o.trend_vals = trend, {"ema50_4h": 1, "ema200_4h": 0, "bar_open_ms": 0, "close_ms": 0}
    return o


def test_s13_bos_order_block_bounds_and_first_retest_signal():
    o = s13()
    feed(o, bars(OB[:6], H1))
    assert o.sh is None                                       # pivot at bar 3 needs 3 closed right bars
    feed(o, bars(OB[6:7], H1, start=T0 + 6 * H1))
    assert o.sh["price"] == 105
    rs = feed(o, bars(OB[7:], H1, start=T0 + 7 * H1))
    assert len(o.obs) == 1 and o.obs[0]["low"] == 102.5 and o.obs[0]["high"] == 103.5   # bearish OB: low / open
    assert o.obs[0]["active_ms"] == bars(OB, H1)[8].close_ms                    # active only after the BOS close
    assert all(r.result != "LONG" for r in rs)                                  # BOS bar touched the OB: not a retest
    r = feed(o, bars([(105, 105.5, 103.2, 104)], H1, start=T0 + 10 * H1))[0]
    assert r.result == "LONG" and r.plan["stop"] == 102.4
    fz = r.plan["frozen"]
    assert fz["order_block"]["mid"] == 103.0 and fz["bos_pivot"]["price"] == 105 and fz["ob_age_bars"] == 2


def test_s13_first_retest_only_invalidation_timeout_and_trend_flip():
    o = s13()
    feed(o, bars(OB, H1))
    r = feed(o, bars([(105, 105.5, 103.2, 102.9), (103, 104.5, 103.1, 104.2)], H1, start=T0 + 10 * H1))
    assert r[0].result != "LONG" and "FIRST_RETEST_NOT_CONFIRMED" in r[0].reason_codes and r[1].result != "LONG"
    o = s13()
    feed(o, bars(OB, H1))
    r = feed(o, bars([(104, 104.5, 101, 102)], H1, start=T0 + 10 * H1))[0]
    assert "OB_INVALIDATED_CLOSE_BEYOND" in r.reason_codes
    for k, want in ((46, "LONG"), (47, None)):                                 # retest at BOS age 48 / 49
        o = s13()
        feed(o, bars(OB, H1))
        rs = feed(o, bars([(106, 107, 105, 106)] * k + [(105, 105.5, 103.2, 104)], H1, start=T0 + 10 * H1))
        if want:
            assert rs[-1].result == "LONG"
        else:
            assert rs[-1].result != "LONG" and any("OB_EXPIRED_48" in r.reason_codes for r in rs)
    o = s13()
    feed(o, bars(OB, H1))
    o.trend = "SHORT"
    r = feed(o, bars([(105, 105.5, 103.2, 104)], H1, start=T0 + 10 * H1))[0]
    assert r.result != "LONG" and "OB_CANCELLED_TREND_FLIP" in r.reason_codes


# =============================================================== S14 supply & demand
SD4 = [(100, 101, 99, 100.5), (100.5, 102, 100, 101.5), (101.5, 103, 101, 102), (102, 104, 101.5, 102.5),
       (102.5, 103, 101, 101.5), (101.5, 102.5, 100.8, 101.2), (101.2, 102, 100.5, 101), (101, 101.8, 100.6, 101.4),
       (101.4, 101.9, 100.9, 101.2), (101.2, 106, 101.1, 105.8)]


def s14(trend="LONG"):
    o = CLASSES["S14_SUPPLY_DEMAND_RETEST"]("BTCUSDT", {}, "15m")
    o.atr4, o.atr15, o.tick = Fix(2.0), Fix(0.5), 0.01
    o.e50, o.e200 = (Fix(110), Fix(100)) if trend == "LONG" else (Fix(90), Fix(100))
    return o


def zone_ready(o):
    for b in bars(SD4, H4):
        o.on_htf(b)
    return T0 + len(SD4) * H4


def test_s14_zone_bounds_active_after_displacement_and_first_retest():
    o = s14()
    t = zone_ready(o)
    z = o.zones["LONG"][0]
    assert z["distal"] == 100.5 and z["proximal"] == 101.5 and z["active_ms"] == t   # demand: base low / max body top
    assert len(z["base_bars"]) == 4
    early = feed(o, bars([(101.3, 102.3, 101.2, 102.2)], IV, start=t - IV))[0]        # opened before activation
    assert early.result != "LONG" and o.zones["LONG"]
    r = feed(o, bars([(101.3, 102.3, 101.2, 102.2)], IV, start=t))[0]
    assert r.result == "LONG" and r.plan["stop"] == 100.45 and r.plan["target_r"] is None
    assert r.plan["frozen"]["zone"]["distal"] == 100.5 and not o.zones["LONG"]


def test_s14_unconfirmed_first_touch_consumes_and_trend_filter_blocks():
    o = s14()
    t = zone_ready(o)
    r = feed(o, bars([(101.6, 101.7, 101.2, 101.4), (101.3, 102.3, 101.2, 102.2)], IV, start=t))
    assert "FIRST_RETEST_NOT_CONFIRMED" in r[0].reason_codes and r[1].result != "LONG"
    o = s14(trend="SHORT")
    t = zone_ready(o)
    r = feed(o, bars([(101.3, 102.3, 101.2, 102.2)], IV, start=t))[0]
    assert r.result != "LONG" and "TREND_FILTER_MISMATCH" in r.reason_codes


def test_s14_distal_break_and_expiry_invalidate():
    o = s14()
    t = zone_ready(o)
    o.on_htf(XBar(t, H4, 101, 101.2, 99, 100))                                      # 4h close below distal
    assert not o.zones["LONG"]
    o = s14()
    t = zone_ready(o)
    for k in range(31):
        o.on_htf(XBar(t + k * H4, H4, 110, 111, 109, 110))
    assert not o.zones["LONG"]


def test_s14_signal_only_on_closed_15m_through_the_agent():
    """Agent level: an unclosed candle never reaches a strategy (DATA_INVALID)."""
    from strategy_agent.suite.agent import SuiteStrategyAgent

    from .test_execution import C
    cfg = C()
    cfg.strategy.engine = "SUITE10"
    st = SettingsStore(None)
    st.update("S14_SUPPLY_DEMAND_RETEST", {"active": True})
    ag = SuiteStrategyAgent(cfg, "LIVE", run_id="t", scenario="TECHNICAL_ONLY", settings=st)
    c = {"open_time_ms": T0, "open": "1", "high": "2", "low": "0.5", "close": "1.5", "closed": False}
    recs = ag.on_bar("BTCUSDT", c, {"decision_cutoff_ms": T0 + IV, "live": True})
    ev = [r for r in recs if r["record_kind"] == "evaluation"][0]
    assert ev["raw_technical_results"]["S14_SUPPLY_DEMAND_RETEST"]["status"] == "DATA_INVALID"
    assert ev["raw_technical_results"]["S11_CROSS_CRYPTO_LEAD_LAG"]["status"] == "NOT_DUE"   # own 10-minute clock
    assert ev["signal_id"] is None


# =============================================================== S15 pivot S/R
S15_4H = [(105, 106, 104, 105.5), (105.5, 107, 105, 106.5), (106.5, 108, 106, 107.5), (107.5, 110, 107, 108),
          (108, 109, 106.5, 107), (107, 108, 105.5, 106), (106, 107, 105, 106.5), (106.5, 108, 106, 107.5),
          (107.5, 109, 107, 108.5), (108.5, 109.5, 108, 109), (109, 110.3, 108.5, 109.5), (109.5, 110, 108, 108.5),
          (108.5, 109, 107.5, 108), (108, 108.5, 107, 107.5)]
BRK = [(109.8, 110.2, 109.6, 110.0), (110.0, 111.2, 109.95, 111.1)]
RET = (110.6, 111.2, 110.3, 111.15)


def s15():
    o = CLASSES["S15_PIVOT_SR_BREAKOUT_RETEST"]("BTCUSDT", {}, "15m")
    o.atr4, o.atr15, o.tick = Fix(2.0), Fix(0.5), 0.01
    return o


def levels_ready(o, rows=S15_4H):
    for b in bars(rows, H4):
        o.on_htf(b)
    return T0 + len(rows) * H4


def test_s15_level_needs_second_confirmed_pivot_and_has_buffered_band():
    o = s15()
    levels_ready(o, S15_4H[:10])
    assert not [lv for lv in o.levels if lv["type"] == "RESISTANCE"]                # one pivot high: no level
    o = s15()
    t = levels_ready(o)
    lv = [x for x in o.levels if x["type"] == "RESISTANCE"][0]
    g = lv["versions"][-1]
    assert lv["active_ms"] == t and math.isclose(g["lo"], 109.9) and math.isclose(g["hi"], 110.4)


def test_s15_breakout_opens_nothing_then_first_retest_signals():
    o = s15()
    t = levels_ready(o)
    rs = feed(o, bars(BRK, IV, start=t))
    assert all(r.result not in ("LONG", "SHORT") for r in rs) and len(o.setups) == 1
    r = feed(o, bars([RET], IV, start=t + 2 * IV))[0]
    assert r.result == "LONG" and r.plan["stop"] == 109.85
    fz = r.plan["frozen"]
    assert fz["counter_check"] == "NOT_APPLICABLE_NO_COUNTER_LEVEL" and math.isclose(fz["level"]["hi"], 110.4)
    assert fz["breakout_bar"]["open_ms"] == t + IV


def test_s15_retest_window_first_retest_and_counter_level():
    o = s15()
    t = levels_ready(o)
    rs = feed(o, bars(BRK + [(111.1, 112, 111, 111.5)] * 8 + [RET], IV, start=t))
    assert rs[-1].result != "LONG" and any("SETUP_EXPIRED_8" in r.reason_codes for r in rs)
    o = s15()
    t = levels_ready(o)
    rs = feed(o, bars(BRK + [(111.1, 112, 111, 111.5)] * 7 + [RET], IV, start=t))      # 8th bar after breakout
    assert rs[-1].result == "LONG"
    o = s15()
    t = levels_ready(o)
    rs = feed(o, bars(BRK + [(110.6, 111.2, 110.3, 110.5), RET], IV, start=t))
    assert "FIRST_RETEST_NOT_CONFIRMED" in rs[2].reason_codes and rs[3].result != "LONG"
    o = s15()
    t = levels_ready(o)
    feed(o, bars(BRK, IV, start=t))
    o.levels.append({"id": "fixture-above", "type": "RESISTANCE", "pivots": [], "created_i": o.n4, "active_ms": 0,
                     "broken": False, "versions": [{"lo": 111.3, "hi": 111.6, "pmin": 111.4, "pmax": 111.5}]})
    r = feed(o, bars([RET], IV, start=t + 2 * IV))[0]
    assert r.result != "LONG" and "COUNTER_LEVEL_TOO_CLOSE" in r.reason_codes


def test_s15_extra_pivot_creates_a_new_version_and_expiry():
    o = s15()
    levels_ready(o)
    lv = [x for x in o.levels if x["type"] == "RESISTANCE"][0]
    first = dict(lv["versions"][0])
    o._add_pivot({"i": 30, "bar_open_ms": T0 + 30 * H4, "confirmed_ms": T0 + 33 * H4, "kind": "H", "price": 110.45}, 2.0,
                 T0 + 34 * H4)
    assert len(lv["versions"]) == 2 and lv["versions"][0] == first and lv["versions"][1]["valid_from_ms"] == T0 + 34 * H4
    o = s15()
    t = levels_ready(o)
    for k in range(61):
        o.on_htf(XBar(t + k * H4, H4, 200 + k, 201 + k, 199 + k, 200.5 + k))
    assert not [x for x in o.levels if x["type"] == "RESISTANCE"]


# =============================================================== end to end: common backtest engine
def _c(t, o, h, l, c):
    D = lambda x: Decimal(f"{x:.4f}")                                       # noqa: E731
    return Candle(t, t + IV - 1, D(o), D(h), D(l), D(c), D(100), D(100 * c), 100, D(50), D(50 * c), source="test_fixture")


def _split(t, o, h, l, c):
    """One 4h fixture bar -> 16 15m fixture candles whose aggregate is exactly (o, h, l, c)."""
    a, b = (l, h) if c >= o else (h, l)
    pts = [o]
    for k in range(1, 17):
        if k <= 5:
            pts.append(o + (a - o) * k / 5)
        elif k <= 10:
            pts.append(a + (b - a) * (k - 5) / 5)
        else:
            pts.append(b + (c - b) * (k - 10) / 6)
    return [_c(t + (k - 1) * IV, pts[k - 1], max(pts[k - 1], pts[k]), min(pts[k - 1], pts[k]), pts[k]) for k in range(1, 17)]


def test_s15_end_to_end_backtest_uses_common_fill_risk_and_stop():
    from backtest.engine import run_one

    from .fixtures_market import FILTERS
    from .test_execution import C
    f = lambda v: 1000 + (v - 105) * 10                                     # noqa: E731
    rows = [(1000, 1010, 990, 1000)] * 90 + [tuple(f(x) for x in r) for r in S15_4H]   # >= 84 4h bars of history
    cs = []
    for i, r in enumerate(rows):
        cs += _split(T0 + i * H4, *r)
    t = T0 + len(rows) * H4
    q = [(1045, 1047, 1043, 1045)] * 20 + [(1046, 1060, 1045.5, 1059.5), (1059.5, 1062, 1056, 1058),
                                         (1055, 1060, 1053, 1059.5), (1059.5, 1061, 1058, 1060)] + [(1060, 1061, 1059, 1060)] * 4
    cs += [_c(t + k * IV, *r) for k, r in enumerate(q)]
    st = SettingsStore(None, ["BTCUSDT"])
    st.update("S15_PIVOT_SR_BREAKOUT_RETEST", {"active": True})
    entries = {"S15_PIVOT_SR_BREAKOUT_RETEST": st.get("S15_PIVOT_SR_BREAKOUT_RETEST")}
    p = {"run_id": "bt-s15", "symbols": ["BTCUSDT"], "start_ms": t, "end_ms": t + len(q) * IV, "capital": 100000,
         "fee_bps": 5, "slippage_bps": 2, "include_fees": True, "include_slippage": True, "include_funding": False,
         "strategies": ["S15_PIVOT_SR_BREAKOUT_RETEST"]}
    r = run_one(C(), p, {"BTCUSDT": cs}, None, FILTERS, None, ["S15_PIVOT_SR_BREAKOUT_RETEST"], entries, "S15")
    trades = r["trades"]
    assert len(trades) == 1
    tr = trades[0]
    sig_open = t + 22 * IV                                                   # retest (signal) bar
    assert tr["strategy_id"] == "S15_PIVOT_SR_BREAKOUT_RETEST" and tr["direction"] == "LONG"
    assert tr["entry_ms"] >= sig_open + IV                                   # never filled at the signal close
    assert math.isclose(tr["entry_price"], 1059.5 * (1 + 2 / 10000), rel_tol=1e-9)   # next open + slippage
    assert tr["initial_stop"] < 1049 and tr["risk_usdt"] > 0                 # structural stop, Risk Manager sizing
    assert set(r["by_direction"]) == {"LONG", "SHORT"} and len(r["by_period"]["folds"]) == 4
    # too little history -> WARMUP, no trade (same candles without the long calm prefix)
    short = cs[60 * 16:]
    r2 = run_one(C(), {**p, "run_id": "bt-s15b"}, {"BTCUSDT": short}, None, FILTERS, None, ["S15_PIVOT_SR_BREAKOUT_RETEST"],
                 entries, "S15")
    assert r2["trades"] == []


# =============================================================== decision snapshot additions (all strategies)
def test_snapshot_records_trailing_config_and_risk_rejections_without_any_order():
    from .test_orchestrator import bar, runs, stack
    S = stack()
    bar(S)
    sn = [r for r in S.o.records if r["record_kind"] == "decision_snapshot"]
    assert sn and sn[0]["outcome"] == "SIMULATED_ORDER_SUBMITTED"
    assert sn[0]["trailing_stop_config"].get("enabled") is not None              # the policy used at that moment
    S = stack()
    S.c.risk.normal.total_reserved_risk_pct = 0.000001                           # fixture: Risk must reject
    bar(S)
    assert runs(S)[0]["outcome"] == "RISK_REJECTED"
    sn = [r for r in S.o.records if r["record_kind"] == "decision_snapshot"]
    assert len(sn) == 1 and sn[0]["outcome"] == "RISK_REJECTED" and sn[0]["execution"] is None
    assert sn[0]["risk"]["decision"] == "REJECT" and not S.ex.orders and not S.ex.positions   # never bypassed
