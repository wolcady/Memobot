"""Strategy 21 (Elliott Wave).  Every bar series here is a SYNTHETIC TEST FIXTURE (hand-built OHLC
zigzags), never market data.  Checks: registration (ORDER/CLASSES/VERSION, research/default-OFF), a
clean 6-point UP impulse (three cardinal rules pass) firing the expected SHORT correction signal with
correct stop/target, the mirrored DOWN impulse firing LONG, and a wave-4/wave-1 overlap (rule 3
violation) producing no signal at all."""
import math

from strategy_agent.suite.strategies import CLASSES, ORDER, VERSION
from strategy_agent.suite.s21_elliott_wave import S21ElliottWave
from strategy_agent.suite.tf import TF_MS, XBar

H4 = TF_MS["4h"]
T0 = 1_760_000_000_000 - 1_760_000_000_000 % H4


class Fix:
    """Stub indicator returning a fixed value (isolates the wave-counting logic from ATR warmup)."""

    def __init__(self, v):
        self.v = v

    def update(self, *a):
        return self.v


def leg(a, b, n):
    """n bars linearly interpolating closes from a to b (exclusive start, inclusive end).  The last bar
    (the turning point into the next, opposite-direction leg) gets a wider high/low buffer so it is
    unambiguously the single local extreme of its 7-bar pivot window (no tie with the next leg's first
    bar, whose open sits exactly at this leg's close)."""
    rows = []
    for i in range(1, n + 1):
        o, c = a + (b - a) * (i - 1) / n, a + (b - a) * i / n
        buf = 1.0 if i == n else 0.3
        h, l = max(o, c) + buf, min(o, c) - buf
        rows.append((o, h, l, c))
    return rows


def bars(rows, start=T0):
    return [XBar(start + i * H4, H4, *r) for i, r in enumerate(rows)]


def feed(obj, bs, ctx=None):
    return [obj.on_bar(b, ctx or {"pos": None}) for b in bs]


def mk():
    o = S21ElliottWave("BTCUSDT", {}, "4h")
    o.atr, o.tick = Fix(2.0), 0.01
    return o


# a clean 6-point UP impulse: p0=100 (L) p1=120 (H) p2=110 (L) p3=140 (H) p4=125 (L) p5=150 (H)
UP_IMPULSE = leg(110, 100, 5) + leg(100, 120, 5) + leg(120, 110, 5) + leg(110, 140, 5) + leg(140, 125, 5) \
    + leg(125, 150, 5) + leg(150, 145, 4)                                        # tail confirms p5


def test_registered_research_default_off():
    assert "S21_ELLIOTT_WAVE" in CLASSES and ORDER[-1] == "S21_ELLIOTT_WAVE"
    assert CLASSES["S21_ELLIOTT_WAVE"].research is True              # new strategy: default OFF, same rule as 11-20
    assert VERSION["S21_ELLIOTT_WAVE"] == "0.1.0"


def test_clean_up_impulse_fires_short_correction_with_fib_target():
    o = mk()
    rs = feed(o, bars(UP_IMPULSE))
    shorts = [r for r in rs if r.result == "SHORT"]
    assert shorts, "a clean 5-point UP impulse (rules 1-3 pass) must fire the expected SHORT correction"
    r = shorts[0]
    w = r.plan["frozen"]["wave_points"]
    assert w["impulse_dir"] == "UP"
    # the three cardinal rules, re-checked directly against the recorded wave points
    assert w["p1"] > w["p0"] and w["p3"] > w["p1"] and w["p5"] > w["p4"] and w["p5"] > w["p3"]   # progression
    assert w["p2"] > w["p0"]                                           # rule 1: wave 2 <= 100% of wave 1
    assert w["p4"] > w["p1"]                                           # rule 3: wave 4 does not overlap wave 1
    assert not (w["wave3"] < w["wave1"] and w["wave3"] < w["wave5"])    # rule 2: wave 3 not the shortest
    assert r.plan["stop"] > w["p5"]                                    # stop beyond wave 5's extreme (side_ok: SHORT)
    rng = w["p5"] - w["p0"]
    assert math.isclose(r.plan["target_price"], w["p5"] - 0.5 * rng, abs_tol=0.01)   # default target_fib=0.5
    # one impulse -> at most one signal (no repeat fire on later bars of the same confirmed pivot set)
    assert all(x.result != "SHORT" for x in rs[rs.index(r) + 1:])


def test_mirrored_down_impulse_fires_long_correction():
    inv = [(200 - o, 200 - l, 200 - h, 200 - c) for o, h, l, c in UP_IMPULSE]     # mirror image -> DOWN impulse
    o = mk()
    rs = feed(o, bars(inv))
    longs = [r for r in rs if r.result == "LONG"]
    assert longs, "the mirrored DOWN impulse must fire the expected LONG correction"
    r = longs[0]
    w = r.plan["frozen"]["wave_points"]
    assert w["impulse_dir"] == "DOWN" and w["p0"] > w["p1"] > w["p3"] > w["p5"] and w["p5"] < w["p4"]
    assert r.plan["stop"] < w["p5"]                                    # stop beyond wave 5's extreme (side_ok: LONG)


def test_wave4_overlaps_wave1_blocks_the_signal():
    # same as UP_IMPULSE but wave 4's low (p4) dips to 115 -> BELOW wave 1's top (p1=120): rule 3 violated
    bad = leg(110, 100, 5) + leg(100, 120, 5) + leg(120, 110, 5) + leg(110, 140, 5) + leg(140, 115, 5) \
        + leg(115, 150, 5) + leg(150, 145, 4)
    o = mk()
    rs = feed(o, bars(bad))
    assert all(r.result == "NONE" for r in rs), "a wave-4/wave-1 price overlap must invalidate the whole count"


def test_own_position_open_blocks_a_new_signal():
    o = mk()
    rs = feed(o, bars(UP_IMPULSE), ctx={"pos": {"direction": "LONG", "stop": 90}})
    assert all(r.result == "NONE" for r in rs)
    assert any("OWN_POSITION_OPEN" in r.reason_codes for r in rs)
