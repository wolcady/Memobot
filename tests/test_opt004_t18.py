"""OPT-004 T18 - S01 optional entry filters: confirm, stop_mult, adx tf_minutes, regression min_norm_slope,
htf_trend method / persist_bars.  ALL DATA HERE IS SYNTHETIC (TEST FIXTURE) - not market data, no claim of profitability."""
import copy
import hashlib
import inspect
import json
import math
import random
from types import SimpleNamespace as B

import pytest

from strategy_agent.suite import optfilters as OF
from strategy_agent.suite.agent import _Inst
from strategy_agent.suite.ind import ADX
from strategy_agent.suite.settings import SettingsStore
from strategy_agent.suite.strategies import Res, S01AlphaTrend
from strategy_agent.suite.tf import XBar

IV = 900_000
H = 3_600_000
S01_SOURCE_SHA256 = "b278b1176c79c8224cc9b12dc2de8d9b7dcbea488bcc4936b5282fad0e7f882b"     # measured before T18


def bar(i, o, h, l, c, tf=IV, v=1000.0):
    return B(open_ms=i * tf, tf_ms=tf, o=o, h=h, l=l, c=c, v=v)


def plan(d="LONG", entry=100.0, stop=98.0, i=0):
    return {"direction": d, "entry_ref": entry, "stop": stop, "target_r": None, "target_price": None,
            "setup_id": f"S01_ALPHATREND:BTCUSDT:{i * IV}", "frozen": {"alphatrend": stop}, "stop_rule": "x",
            "timeframe": "15m", "tf_bar_open_ms": i * IV}


def res(d=None, entry=100.0, stop=98.0, i=0, **kw):
    r = Res("S01_ALPHATREND", result=d or "HOLD", plan=plan(d, entry, stop, i) if d else None, bar_open_ms=i * IV, **kw)
    return r


def step(f, b, r, has_pos=False):
    f.update(b)
    return f.apply(r, has_pos, b)


CONF = {"confirm": {"enabled": True}}


# ------------------------------------------------------------------ OFF == baseline
def _walk(n=700):
    rnd = random.Random(7)
    out, p = [], 100.0
    for i in range(n):
        o = p
        p = max(1.0, 100 + 12 * math.sin(i / 17.0) + rnd.gauss(0, 0.8))
        out.append(XBar(i * IV, IV, o, max(o, p) + 0.3, min(o, p) - 0.3, p, 1000 + 50 * (i % 7)))
    return out


def test_all_off_identical_to_baseline_and_s01_source_unchanged():
    st = SettingsStore(None, ["BTCUSDT"])
    base = copy.deepcopy(st.get("S01_ALPHATREND"))
    off = {**copy.deepcopy(base), "opt_filters": OF.defaults()}
    assert all(not v["enabled"] for v in OF.defaults().values())
    assert OF.key(off["opt_filters"]) == ""
    from coordinator.scoring import config_version
    assert config_version(off) == config_version(base)
    a, b = _Inst("S01_ALPHATREND", "BTCUSDT", base), _Inst("S01_ALPHATREND", "BTCUSDT", off)
    assert a.filt is None and b.filt is None and a.key == b.key
    ra, rb, n_sig = [], [], 0
    for x in _walk():
        ctx = {"tick": None, "pos": None, "warm": False}
        r1, r2 = a.feed(x, dict(ctx)), b.feed(x, dict(ctx))
        ra.append(r1.to_dict() if r1 else None)
        rb.append(r2.to_dict() if r2 else None)
        n_sig += bool(r1 and r1.plan)
    assert n_sig >= 3, "fixture must produce S01 signals"
    assert json.dumps(ra, sort_keys=True, default=str) == json.dumps(rb, sort_keys=True, default=str)
    assert hashlib.sha256(inspect.getsource(S01AlphaTrend).encode()).hexdigest() == S01_SOURCE_SHA256


def test_filter_with_only_non_blocking_defaults_leaves_plan_untouched():
    f = OF.Filter({"stop_mult": {"enabled": True, "k": 1.0}})
    r = step(f, bar(0, 100, 101, 99, 100), res("LONG"))
    assert r.result == "LONG" and r.plan["stop"] == 98.0 and "stop_mult" not in r.plan["frozen"]
    assert r.reason_codes == [] and r.conditions == []


# ------------------------------------------------------------------ confirm
def test_confirm_pending_then_confirmed_with_original_stop():
    f = OF.Filter(CONF)
    sig = bar(0, 99.5, 101, 99, 100)
    r0 = step(f, sig, res("LONG", 100.0, 98.0, 0))
    assert r0.result == "NONE" and r0.plan is None and "OPT_CONFIRM_PENDING" in r0.reason_codes
    r1 = step(f, bar(1, 100, 101.0, 99.8, 100.9), res(i=1))               # wick to 101 is not a close beyond the extreme
    assert r1.result == "HOLD" and r1.plan is None
    r2 = step(f, bar(2, 100.9, 102, 100.8, 101.6), res(i=2))
    assert r2.result == "LONG" and "OPT_CONFIRM_CONFIRMED" in r2.reason_codes
    p = r2.plan
    assert p["entry_ref"] == 101.6 and p["tf_bar_open_ms"] == 2 * IV and p["stop"] == 98.0      # ORIGINAL signal stop
    assert p["setup_id"] == "S01_ALPHATREND:BTCUSDT:0" and p["frozen"]["confirm"]["signal_bar"] == 0
    assert p["frozen"]["confirm"]["bars"] == 1 and p["frozen"]["alphatrend"] == 98.0
    assert [c for c in r2.conditions if c["name"] == "opt:confirm"][0]["passed"] is True
    r3 = step(f, bar(3, 101.6, 103, 101, 102.5), res(i=3))                # consumed: no second entry
    assert r3.result == "HOLD" and r3.plan is None


def test_confirm_short_and_types():
    f = OF.Filter(CONF)
    step(f, bar(0, 100.5, 101, 99, 100), res("SHORT", 100.0, 102.0, 0))
    r = step(f, bar(1, 99.5, 99.6, 98.5, 98.9), res(i=1))
    assert r.result == "SHORT" and r.plan["entry_ref"] == 98.9 and r.plan["stop"] == 102.0
    g = OF.Filter({"confirm": {"enabled": True, "type": "CLOSE_BEYOND_SIGNAL_CLOSE"}})
    step(g, bar(0, 99.5, 101, 99, 100), res("LONG", 100.0, 98.0, 0))
    assert step(g, bar(1, 100.2, 100.9, 99.9, 100.4), res(i=1)).result == "LONG"      # > signal close, below the extreme
    d = OF.Filter({"confirm": {"enabled": True, "type": "DIRECTIONAL_CANDLE"}})
    step(d, bar(0, 99.5, 101, 99, 100), res("LONG", 100.0, 98.0, 0))
    assert step(d, bar(1, 100, 100.1, 99.0, 99.2), res(i=1)).result == "HOLD"          # bearish candle
    assert step(d, bar(2, 99.2, 100.5, 99.1, 100.3), res(i=2)).result == "LONG"


def test_confirm_needs_consecutive_bars_and_expires():
    f = OF.Filter({"confirm": {"enabled": True, "bars": 2, "expiry_bars": 4}})
    step(f, bar(0, 99.5, 101, 99, 100), res("LONG", 100.0, 98.0, 0))
    assert step(f, bar(1, 100, 102, 100, 101.5), res(i=1)).result == "HOLD"           # 1 of 2
    assert step(f, bar(2, 101.5, 101.6, 99.5, 100.0), res(i=2)).result == "HOLD"      # streak broken
    assert step(f, bar(3, 100, 102.5, 100, 102.0), res(i=3)).result == "HOLD"         # 1 of 2 again
    r4 = step(f, bar(4, 102, 103.5, 101.9, 103.0), res(i=4))                          # 2 of 2 at the 4th bar = still valid
    assert r4.result == "LONG" and r4.plan["frozen"]["confirm"]["bars"] == 2
    g = OF.Filter({"confirm": {"enabled": True, "bars": 1, "expiry_bars": 2}})
    step(g, bar(0, 99.5, 101, 99, 100), res("LONG", 100.0, 98.0, 0))
    step(g, bar(1, 100, 100.5, 99.5, 100.2), res(i=1))
    r2 = step(g, bar(2, 100.2, 100.6, 99.6, 100.3), res(i=2))
    assert r2.result == "HOLD" and "OPT_CONFIRM_EXPIRED" in r2.reason_codes
    r3 = step(g, bar(3, 100.3, 105, 100, 104), res(i=3))                              # late close beyond: nothing held any more
    assert r3.result == "HOLD" and r3.plan is None and g.pend is None


def test_confirm_cancelled_by_opposite_signal_or_position():
    f = OF.Filter(CONF)
    step(f, bar(0, 99.5, 101, 99, 100), res("LONG", 100.0, 98.0, 0))
    r = step(f, bar(1, 100, 100.5, 99, 99.2), res("SHORT", 99.2, 101.0, 1))
    assert "OPT_CONFIRM_CANCELLED_OPPOSITE" in r.reason_codes
    assert f.pend is not None and f.pend["dir"] == "SHORT"                             # the opposite signal is held in turn
    g = OF.Filter(CONF)
    step(g, bar(0, 99.5, 101, 99, 100), res("LONG", 100.0, 98.0, 0))
    r = step(g, bar(1, 100, 102, 100, 101.8), res(i=1), has_pos=True)                   # a position exists -> no late entry
    assert r.result == "HOLD" and r.plan is None and "OPT_CONFIRM_CANCELLED_OPPOSITE" in r.reason_codes and g.pend is None


def test_confirm_stop_wrong_side_and_exits_never_delayed():
    f = OF.Filter({"confirm": {"enabled": True, "type": "DIRECTIONAL_CANDLE"}})
    step(f, bar(0, 99.5, 101, 99, 100), res("LONG", 100.0, 99.5, 0))
    r = step(f, bar(1, 98.0, 99.4, 97.9, 99.0), res(i=1))                              # bullish candle but close < original stop
    assert r.result == "HOLD" and r.plan is None and "OPT_CONFIRM_STOP_WRONG_SIDE" in r.reason_codes
    # exit / stop update / reverse exit pass through while an entry is pending
    g = OF.Filter(CONF)
    step(g, bar(0, 99.5, 101, 99, 100), res("LONG", 100.0, 98.0, 0))
    r = res(i=1)
    r.stop_update, r.exit = 99.1, {"reason": "X"}
    out = step(g, bar(1, 100, 100.4, 99.6, 100.1), r)
    assert out.stop_update == 99.1 and out.exit == {"reason": "X"}
    h = OF.Filter(CONF)
    rv = res("SHORT", 100.0, 102.0, 0)
    rv.reverse, rv.exit = True, {"reason": "ALPHATREND_OPPOSITE_SIGNAL"}
    out = step(h, bar(0, 100.5, 101, 99, 100), rv, has_pos=True)
    assert out.exit == {"reason": "ALPHATREND_OPPOSITE_SIGNAL"} and out.result == "NONE" and out.plan is None and not out.reverse
    out = step(h, bar(1, 99.5, 99.6, 98.5, 98.9), res(i=1))                             # position is flat by now -> flat entry
    assert out.result == "SHORT" and out.plan["entry_ref"] == 98.9


def test_confirm_no_look_ahead_only_closed_bars_after_signal():
    f = OF.Filter(CONF)
    step(f, bar(0, 99.5, 101, 99, 100), res("LONG", 100.0, 98.0, 0))
    assert f.pend["state"] == "PENDING"
    f.update(bar(1, 100, 110, 99, 100.5))                    # huge wick, close inside the signal range: not a confirmation
    assert f.pend["state"] == "PENDING" and f.pend["since"] == 1
    f.update(bar(0, 100, 110, 99, 105))                      # a bar not later than the signal bar is ignored
    assert f.pend["state"] == "PENDING" and f.pend["since"] == 1
    g = OF.Filter(CONF)
    r0 = step(g, bar(0, 99.5, 101, 99, 100), res("LONG", 100.0, 98.0, 0))
    assert r0.plan is None                                   # the signal bar itself is never a confirming bar
    assert g.pend["since"] == 0


# ------------------------------------------------------------------ stop_mult + sizing
def test_stop_mult_long_short_and_original_stop_frozen():
    f = OF.Filter({"stop_mult": {"enabled": True, "k": 2.0}})
    r = step(f, bar(0, 99.5, 101, 99, 100), res("LONG", 100.0, 98.0, 0))
    assert r.plan["stop"] == pytest.approx(96.0) and r.plan["frozen"]["stop_mult"] == {"k": 2.0, "original_stop": 98.0}
    assert "OPT_STOP_MULT_APPLIED" in r.reason_codes
    s = step(f, bar(1, 99.5, 101, 99, 100), res("SHORT", 100.0, 102.0, 1))
    assert s.plan["stop"] == pytest.approx(104.0)
    ex = res(i=2)
    ex.stop_update = 99.0
    assert step(f, bar(2, 100, 101, 99, 100), ex).stop_update == 99.0                   # not an entry: untouched
    g = OF.Filter({"stop_mult": {"enabled": True, "k": 1.5}, "confirm": {"enabled": True}})
    step(g, bar(0, 99.5, 101, 99, 100), res("LONG", 100.0, 98.0, 0))
    o = step(g, bar(1, 100, 102.5, 100, 102.0), res(i=1))
    assert o.plan["stop"] == pytest.approx(102.0 - 1.5 * (102.0 - 98.0)) and o.plan["frozen"]["stop_mult"]["original_stop"] == 98.0


def test_stop_mult_k2_halves_quantity_through_existing_sizing():
    from .test_risk import T0, approve, cand, rm
    f = OF.Filter({"stop_mult": {"enabled": True, "k": 2.0}})
    p = step(f, bar(0, 99.5, 101, 99, 100), res("LONG", 100.0, 98.0, 0)).plan
    m, _ = rm()
    ok1, d1 = approve(m, cand(sid="a", entry=100.0, stop=98.0))
    m.release("a", T0 + 3000, "test")
    ok2, d2 = approve(m, cand(sid="b", entry=p["entry_ref"], stop=p["stop"]))
    assert ok1 and ok2 and d2["sizing"]["stop"] == pytest.approx(96.0)
    q1, q2 = d1["quantity"], d2["quantity"]
    assert q2 < q1 and q2 == pytest.approx(q1 / 2, abs=q1 * 0.06)       # costs are a fixed ratio -> slightly above half
    assert abs(q2 / 0.001 - round(q2 / 0.001)) < 1e-6 and q2 * 100 >= 100                # step size and min notional
    assert d2["planned_risk_usdt"] <= 25.0 + 1e-9


# ------------------------------------------------------------------ adx tf_minutes
def _bars15(n, drop=()):
    out = []
    for i in range(n):
        if i in drop:
            continue
        c = 100 + 0.2 * i + (1.0 if i % 3 == 0 else -0.5)
        out.append(bar(i, c - 0.1, c + 0.6, c - 0.7, c))
    return out


def test_adx_tf_minutes_uses_completed_buckets_only():
    bars = _bars15(4 * 40 + 2)                                # 40 completed hourly buckets + 2 bars of an open one
    f = OF.Filter({"adx_min": {"enabled": True, "period": 5, "min": 10.0, "tf_minutes": 60}})
    for b in bars:
        f.update(b)
    ref = ADX(5)
    for k in range(40):
        g = bars[4 * k:4 * k + 4]
        ref.update(max(x.h for x in g), min(x.l for x in g), g[-1].c)
    assert f.adx.v == pytest.approx(ref.v) and f.adx.v is not None
    h = OF.Filter({"adx_min": {"enabled": True, "period": 5, "min": 10.0, "tf_minutes": 60}})
    for b in bars[:-2]:
        h.update(b)
    assert h.adx.v == pytest.approx(f.adx.v)                  # the partial bucket changed nothing
    gap = OF.Filter({"adx_min": {"enabled": True, "period": 5, "min": 10.0, "tf_minutes": 60}})
    calls = []
    real = gap.adx.update
    gap.adx.update = lambda h_, l_, c_: (calls.append(1), real(h_, l_, c_))[1]
    for b in _bars15(4 * 40, drop={50}):                      # one missing 15m bar -> its bucket is discarded, not synthesised
        gap.update(b)
    assert len(calls) == 39
    zero = OF.Filter({"adx_min": {"enabled": True, "period": 5, "min": 10.0}})        # tf_minutes 0 = strategy TF, unchanged
    for b in bars:
        zero.update(b)
    ref2 = ADX(5)
    for b in bars:
        ref2.update(b.h, b.l, b.c)
    assert zero.adx.v == pytest.approx(ref2.v)
    short = OF.Filter({"adx_min": {"enabled": True, "period": 14, "min": 10.0, "tf_minutes": 60}})
    for b in bars[:30]:
        short.update(b)
    assert short._check("adx_min", short.cfg["adx_min"], "LONG")[0] is None             # warm-up -> DATA_MISSING


# ------------------------------------------------------------------ regression min_norm_slope
def test_regression_min_norm_slope():
    closes = [100 + 0.05 * i + (0.01 if i % 2 else -0.01) for i in range(60)]          # ~0.05 %/bar
    mk = lambda **kw: OF.Filter({"regression": {"enabled": True, "window": 50, "r2_min": 0.3, **kw}})      # noqa: E731
    for kw, long_ok in (({}, True), ({"min_norm_slope": 0.0}, True), ({"min_norm_slope": 0.01}, True),
                        ({"min_norm_slope": 1.0}, False)):
        f = mk(**kw)
        for i, c in enumerate(closes):
            f.update(bar(i, c, c + 0.02, c - 0.02, c))
        assert f._check("regression", f.cfg["regression"], "LONG")[0] is long_ok, kw
        assert f._check("regression", f.cfg["regression"], "SHORT")[0] is False
    f = mk(min_norm_slope=0.01)
    for i, c in enumerate(closes[::-1]):
        f.update(bar(i, c, c + 0.02, c - 0.02, c))
    ok, _, rule = f._check("regression", f.cfg["regression"], "SHORT")
    assert ok is True and "normalize" in rule


# ------------------------------------------------------------------ htf_trend
class _LegacyHtf:
    """Copy of the pre-T18 _htf bucket logic (reference for 'htf_trend results must not change')."""

    def __init__(self, ms, n):
        self.ms, self.ema = ms * 60_000, OF.EMA(n)
        self.cur, self.n, self.last, self.prev = None, 0, None, None

    def update(self, b):
        tf = b.tf_ms
        if not tf or self.ms <= tf or self.ms % tf:
            return
        start = b.open_ms - b.open_ms % self.ms
        if self.cur != start:
            self.cur, self.n = (start, 1) if b.open_ms == start else (None, 0)
        elif self.cur is not None:
            self.n += 1
        if self.cur is not None and b.open_ms + tf == start + self.ms:
            if self.n == self.ms // tf:
                self.prev = self.ema.v
                self.ema.update(b.c)
                self.last = b.c
            self.cur, self.n = None, 0


def test_htf_trend_ema_default_matches_legacy_bucket_logic():
    bars = _bars15(4 * 80, drop={37, 150, 151})
    f = OF.Filter({"htf_trend": {"enabled": True, "htf_minutes": 60, "length": 5}})
    old = _LegacyHtf(60, 5)
    for b in bars:
        f.update(b)
        old.update(b)
        assert (f.htf_last, f.htf_prev_ema, f.htf_ema.v) == (old.last, old.prev, old.ema.v)
    e, pe = old.ema.v, old.prev
    for d, want in (("LONG", old.last > e and e > pe), ("SHORT", old.last < e and e < pe)):
        assert f._check("htf_trend", f.cfg["htf_trend"], d)[0] is want


def _htf_series(closes, per=4):
    out = []
    for k, c in enumerate(closes):
        for j in range(per):
            i = k * per + j
            out.append(bar(i, c, c + 0.2, c - 0.2, c))
    return out


def test_htf_trend_persist_bars():
    closes = [100.0] * 6 + [110.0, 120.0]
    one = OF.Filter({"htf_trend": {"enabled": True, "htf_minutes": 60, "length": 5}})
    two = OF.Filter({"htf_trend": {"enabled": True, "htf_minutes": 60, "length": 5, "persist_bars": 2}})
    for n, b in enumerate(_htf_series(closes[:7])):
        one.update(b)
        two.update(b)
    assert one._check("htf_trend", one.cfg["htf_trend"], "LONG")[0] is True
    assert two._check("htf_trend", two.cfg["htf_trend"], "LONG")[0] is False          # previous bucket was flat
    for b in _htf_series(closes)[28:]:
        one.update(b)
        two.update(b)
    assert two._check("htf_trend", two.cfg["htf_trend"], "LONG")[0] is True
    assert two._check("htf_trend", two.cfg["htf_trend"], "SHORT")[0] is False
    few = OF.Filter({"htf_trend": {"enabled": True, "htf_minutes": 60, "length": 5, "persist_bars": 5}})
    for b in _htf_series(closes):
        few.update(b)
    assert few._check("htf_trend", few.cfg["htf_trend"], "LONG")[0] is None             # not enough completed HTF bars


def test_htf_trend_regression_and_alphatrend_methods():
    up = [100 + 0.7 * k + (0.4 if k % 2 else -0.4) for k in range(60)]
    r = OF.Filter({"htf_trend": {"enabled": True, "htf_minutes": 60, "length": 8, "method": "REGRESSION"}})
    a = OF.Filter({"htf_trend": {"enabled": True, "htf_minutes": 60, "length": 8, "method": "ALPHATREND"}})
    pre = OF.Filter({"htf_trend": {"enabled": True, "htf_minutes": 60, "length": 8, "method": "ALPHATREND"}})
    for n, b in enumerate(_htf_series(up)):
        r.update(b)
        a.update(b)
        if n < 4 * 10:
            pre.update(b)
    assert r._check("htf_trend", r.cfg["htf_trend"], "LONG")[0] is True
    assert r._check("htf_trend", r.cfg["htf_trend"], "SHORT")[0] is False
    assert isinstance(a.htf_at, S01AlphaTrend) and a.htf_at is not None
    assert a._check("htf_trend", a.cfg["htf_trend"], "LONG")[0] is True
    assert a._check("htf_trend", a.cfg["htf_trend"], "SHORT")[0] is False
    assert pre._check("htf_trend", pre.cfg["htf_trend"], "LONG")[0] is None             # S01 warm-up -> DATA_MISSING
    down = OF.Filter({"htf_trend": {"enabled": True, "htf_minutes": 60, "length": 8, "method": "REGRESSION"}})
    for b in _htf_series(up[::-1]):
        down.update(b)
    assert down._check("htf_trend", down.cfg["htf_trend"], "SHORT")[0] is True
    blocked = step(OF.Filter({"htf_trend": {"enabled": True, "htf_minutes": 60, "length": 8, "method": "REGRESSION"}}),
                   bar(0, 100, 101, 99, 100, tf=IV), res("LONG"))
    assert blocked.result == "NONE" and any("OPT_FILTER_BLOCKED" in c and ("DATA_MISSING" in c or "WARMUP" in c)
                                                for c in blocked.reason_codes)   # OPT-005 T01: ısınma = WARMUP


# ------------------------------------------------------------------ validation / catalog
def test_validate_choice_and_stop_mult_bounds():
    assert OF.validate({"confirm": {"enabled": True, "type": "FOO"}})
    assert OF.validate({"confirm": {"enabled": True, "type": 3}})
    assert OF.validate({"htf_trend": {"enabled": True, "method": "SMA"}})
    assert OF.validate({"stop_mult": {"enabled": True, "k": 0.9}})
    assert OF.validate({"stop_mult": {"enabled": True, "k": 3.1}})
    assert OF.validate({"confirm": {"enabled": True, "bars": 6}}) and OF.validate({"confirm": {"enabled": True, "expiry_bars": 0}})
    assert OF.validate({"confirm": {"enabled": True, "bars": 5, "expiry_bars": 3}})
    assert OF.validate({"htf_trend": {"enabled": True, "method": "ALPHATREND", "htf_minutes": 45}})
    assert OF.validate({"adx_min": {"enabled": True, "tf_minutes": 20}})
    for cfg in ({"confirm": {"enabled": True, "type": "DIRECTIONAL_CANDLE", "bars": 2, "expiry_bars": 5}},
                {"stop_mult": {"enabled": True, "k": 1.0}}, {"stop_mult": {"enabled": True, "k": 3.0}},
                {"htf_trend": {"enabled": True, "method": "ALPHATREND", "htf_minutes": 240, "persist_bars": 3}},
                {"adx_min": {"enabled": True, "tf_minutes": 60}}, {"regression": {"enabled": True, "min_norm_slope": 0.02}}):
        assert OF.validate(cfg) == [], cfg
    d = OF.defaults()
    assert d["confirm"] == {"enabled": False, "type": "CLOSE_BEYOND_SIGNAL_EXTREME", "bars": 1, "expiry_bars": 3}
    assert d["stop_mult"] == {"enabled": False, "k": 1.0} and d["htf_trend"]["method"] == "EMA"
    assert d["adx_min"]["tf_minutes"] == 0 and d["regression"]["min_norm_slope"] == 0.0
    for fid in ("confirm", "htf_trend", "stop_mult"):
        assert fid in OF.SUGGESTED["S01_ALPHATREND"]
    assert OF.VERSION != "optfilters-1.1.0"
    assert OF.describe()["catalog"]["confirm"]["params"]["type"]["choices"] == list(OF.CONFIRM_TYPES)


# ------------------------------------------------------------------ one small engine smoke run (not an optimisation)
def test_engine_smoke_blocking_filter_shows_rejection_reason(monkeypatch):
    from backtest.engine import run_lab
    from .fixtures_market import FILTERS, series
    from .test_backtest_ledger import T0, _entries, _p
    from .test_execution import C
    n = 1700
    cand = {"BTCUSDT": series(1, n, 60000, T0)}                          # SYNTHETIC TEST FIXTURE
    prm = _p(end_ms=T0 + n * IV)
    base = run_lab(C(), prm, cand, None, FILTERS, None, _entries())["portfolio"]["counters"]
    seen = []
    orig = OF.Filter.apply

    def spy(self, r, has_pos, tb=None):
        out = orig(self, r, has_pos, tb)
        if out is not None and out.reason_codes:
            seen.extend(out.reason_codes)
        return out

    monkeypatch.setattr(OF.Filter, "apply", spy)
    e = _entries()
    e["S01_ALPHATREND"]["opt_filters"] = {"adx_min": {"enabled": True, "min": 100.0, "tf_minutes": 60}}
    flt = run_lab(C(), prm, cand, None, FILTERS, None, e)["portfolio"]["counters"]
    assert base["strategy_signals"] > 0 and flt["strategy_signals"] == 0
    assert any(c.startswith("OPT_FILTER_BLOCKED:adx_min") for c in seen)
