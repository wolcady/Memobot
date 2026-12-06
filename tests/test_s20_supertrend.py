"""Strategy 20 (Supertrend).  Every bar series here is a SYNTHETIC TEST FIXTURE (hand-built OHLC), never
market data.  Checks: registration (ORDER/CLASSES/VERSION, research/default-OFF), the band/flip math on a
simple synthetic uptrend -> sharp reversal -> downtrend sequence, no-pyramiding, and the trailing-stop /
reverse contract shape (same as S01 AlphaTrend)."""
from strategy_agent.suite.strategies import CLASSES, ORDER, VERSION
from strategy_agent.suite.s20_supertrend import S20Supertrend
from strategy_agent.suite.tf import TF_MS, XBar

M15 = TF_MS["15m"]
T0 = 1_760_000_000_000 - 1_760_000_000_000 % M15


def bars(rows, start=T0):
    return [XBar(start + i * M15, M15, *r) for i, r in enumerate(rows)]


def feed(obj, bs, ctx=None):
    return [obj.on_bar(b, ctx or {"pos": None}) for b in bs]


def test_registered_research_default_off():
    assert "S20_SUPERTREND" in CLASSES and "S20_SUPERTREND" in ORDER                 # no longer last once S21+ exist
    assert CLASSES["S20_SUPERTREND"].research is True                # new strategy: default OFF, same rule as 11-19
    assert VERSION["S20_SUPERTREND"] == "0.1.0"


def test_flat_then_down_then_uptrend_then_reversal():
    s = S20Supertrend("BTCUSDT", {}, "15m")
    # mild chop around 100 for warmup (period=10 default -> needs >= ~11 bars before any signal is even possible);
    # the baseline trend this settles into (up or down) depends only on close vs. band, not on the chop itself
    flat = [(100, 100.6, 99.4, 100 + (0.3 if i % 2 else -0.3)) for i in range(14)]
    res = feed(s, bars(flat))
    assert all(r.result in ("HOLD", "NONE") for r in res)              # no entries from pure chop
    # a clean sustained decline must flip the line down (SHORT) regardless of the baseline it inherited
    down = [(100 - i, 100.5 - i, 98.5 - i, 99.3 - i) for i in range(1, 10)]
    res_down = feed(s, bars(down, start=T0 + 14 * M15))
    shorts = [r for r in res_down if r.result == "SHORT"]
    assert shorts, "a sustained downtrend must eventually flip the line and fire a SHORT"
    assert shorts[0].plan["direction"] == "SHORT" and shorts[0].plan["stop"] > shorts[0].plan["entry_ref"]

    # then a clean sustained rally must flip the line back up (LONG)
    up = [(91 + i, 92 + i, 90.5 + i, 91.8 + i) for i in range(1, 12)]
    res_up = feed(s, bars(up, start=T0 + 23 * M15))
    longs = [r for r in res_up if r.result == "LONG"]
    assert longs, "a sustained rally must eventually flip the line back up and fire a LONG"
    first_long = longs[0]
    assert first_long.plan["direction"] == "LONG"
    assert first_long.plan["stop"] < first_long.plan["entry_ref"]      # stop below price (side_ok contract)

    # simulate the agent now owns a LONG position at the flip bar's plan
    pos = {"direction": "LONG", "stop": first_long.plan["stop"]}
    idx = res_up.index(first_long)
    for b in bars(up, start=T0 + 23 * M15)[idx + 1:]:
        r = s.on_bar(b, {"pos": pos})
        assert r.plan is None or not (r.result == "LONG" and not r.reverse)  # no fresh same-direction entry while in pos
        if r.stop_update is not None:
            assert r.stop_update >= pos["stop"]                        # trailing stop only ever tightens (LONG: rises)
            pos["stop"] = r.stop_update

    # sharp sustained reversal: must flip the line down and reverse the open LONG into SHORT
    crash = [(103 - i * 2, 103.5 - i * 2, 101 - i * 2, 101.8 - i * 2) for i in range(1, 8)]
    rev = None
    for b in bars(crash, start=T0 + 35 * M15):
        r = s.on_bar(b, {"pos": pos})
        if r.reverse:
            rev = r
            break
    assert rev is not None, "a sharp sustained downtrend must eventually reverse the open LONG"
    assert rev.exit == {"reason": "SUPERTREND_OPPOSITE_SIGNAL"}
    assert rev.plan["direction"] == "SHORT"
    assert rev.plan["stop"] > rev.plan["entry_ref"]                     # stop above price for a SHORT


def test_params_defaults_match_classic_supertrend():
    s = S20Supertrend("ETHUSDT", {}, "15m")
    assert s.p["period"] == 10 and s.p["mult"] == 3.0                   # Kıvanç Özbilgiç'in yaygın kullandığı klasik ayar
