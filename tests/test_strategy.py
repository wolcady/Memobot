"""Strategy Agent + EVENT_GATED_V1 tests (1-25).  All bars, quotes and news here are
SYNTHETIC TEST FIXTURES; nothing in this file is market data."""
import copy
import json
import math

import jsonschema
import pytest

from data_agent import common as DC
from strategy_agent.agent import StrategyAgent
from strategy_agent.indicators import EMA, TD, Bar, Indicators, Wilder
from strategy_agent.policy import NewsPolicy, first_full_bar_close_after
from strategy_agent.schema_gen import evaluation_schema, signal_schema
from strategy_agent.strategies import S1, S2, S4, Raw
from news_agent.engine import NewsEngine

from .helpers import cfg
from .news_fixtures import ICS, Clock, ok_all, rss

IV = 900_000
MIN = 60_000
T0 = 1767225600000                              # 2026-01-01T00:00Z


def C(**over):
    c = cfg(symbols=["BTCUSDT", "ETHUSDT"])
    for k, v in over.items():
        obj = c.strategy
        parts = k.split("__")
        for p in parts[:-1]:
            obj = getattr(obj, p)
        setattr(obj, parts[-1], v)
    return c


def lcg_series(n, seed=7, start=100.0):
    x, out, px = seed, [], start
    for i in range(n):
        x = (1103515245 * x + 12345) % 2 ** 31
        r = (x / 2 ** 31 - 0.5) * 0.01
        o = px
        c = px * (1 + r)
        x = (1103515245 * x + 12345) % 2 ** 31
        h = max(o, c) * (1 + 0.003 * x / 2 ** 31)
        x = (1103515245 * x + 12345) % 2 ** 31
        l = min(o, c) * (1 - 0.003 * x / 2 ** 31)
        out.append(Bar(T0 + i * IV, o, h, l, c))
        px = c
    return out


def candle(b: Bar):
    return {"open_time_ms": b.open_ms, "open": b.o, "high": b.h, "low": b.l, "close": b.c, "closed": True}


def meta(b: Bar, live=True, **kw):
    return {"decision_cutoff_ms": b.close_ms + 2000, "available_ms": b.close_ms + 2000, "live": live, **kw}


# ---------------------------------------------------------------- 1 indicators
def ref_ema(xs, n):
    out = [None] * len(xs)
    if len(xs) < n:
        return out
    v = sum(xs[:n]) / n
    out[n - 1] = v
    a = 2 / (n + 1)
    for i in range(n, len(xs)):
        v = a * xs[i] + (1 - a) * v
        out[i] = v
    return out


def ref_atr_adx(bars, n=14):
    tr, pdm, mdm = [None], [None], [None]
    for i in range(1, len(bars)):
        b, p = bars[i], bars[i - 1]
        tr.append(max(b.h - b.l, abs(b.h - p.c), abs(b.l - p.c)))
        up, dn = b.h - p.h, p.l - b.l
        pdm.append(up if up > dn and up > 0 else 0.0)
        mdm.append(dn if dn > up and dn > 0 else 0.0)
    atr, adx = [None] * len(bars), [None] * len(bars)
    a = sum(tr[1:n + 1]) / n
    atr[n] = a
    st, sp, sm = sum(tr[1:n + 1]), sum(pdm[1:n + 1]), sum(mdm[1:n + 1])
    dxs = []
    for i in range(n, len(bars)):
        if i > n:
            a = (a * (n - 1) + tr[i]) / n
            atr[i] = a
            st, sp, sm = st - st / n + tr[i], sp - sp / n + pdm[i], sm - sm / n + mdm[i]
        pdi, mdi = (100 * sp / st, 100 * sm / st) if st else (0, 0)
        dx = 0 if pdi + mdi == 0 else 100 * abs(pdi - mdi) / (pdi + mdi)
        dxs.append(dx)
        if len(dxs) == n:
            adx[i] = sum(dxs) / n
        elif len(dxs) > n:
            adx[i] = (adx[i - 1] * (n - 1) + dx) / n
    return atr, adx


def test_01_ema_atr_adx_match_independent_reference():
    e = EMA(3)
    assert [e.update(x) for x in [1, 2, 3, 4, 5]] == [None, None, 2.0, 3.0, 4.0]       # SMA seed, alpha 0.5
    bars = lcg_series(300)
    ind = Indicators("BTCUSDT", 500)
    snaps = [ind.update(b) for b in bars]
    closes = [b.c for b in bars]
    for n in (9, 20, 21, 50, 200):
        ref = ref_ema(closes, n)
        for i in (n - 2, n - 1, n + 5, 299):
            got = snaps[i][f"ema{n}"]
            assert (got is None and ref[i] is None) or abs(got - ref[i]) < 1e-9, (n, i)
    atr, adx = ref_atr_adx(bars)
    assert snaps[13]["atr14"] is None and abs(snaps[14]["atr14"] - atr[14]) < 1e-12
    assert snaps[26]["adx14"] is None and abs(snaps[27]["adx14"] - adx[27]) < 1e-9
    assert all(abs(snaps[i]["atr14"] - atr[i]) < 1e-9 and abs(snaps[i]["adx14"] - adx[i]) < 1e-9
               for i in range(28, 300))
    w = Wilder()                                     # constant range: ATR = range; pure uptrend: ADX = 100
    for i in range(30):
        w.update(Bar(i, 100 + i, 101 + i, 99 + i, 100 + i))
    assert abs(w.atr - 2.0) < 1e-12 and abs(w.adx - 100.0) < 1e-9 and w.mdi == 0.0


# ---------------------------------------------------------------- 2-3 TD
def td_feed(closes, lows=None):
    td, evs = TD(), []
    for i, c in enumerate(closes):
        lo = lows[i] if lows else c - 0.5
        e, p = td.update(Bar(T0 + i * IV, c, c + 0.5, lo, c), "BTCUSDT")
        evs.append((i, [x.to_dict() for x in e], [x.to_dict() for x in p], td.buy, td.sell))
    return evs


def test_02_td9_count_equality_break_and_single_completion():
    closes = [100, 101, 102, 103] + [99 - i for i in range(14)]        # strictly lower than 4 bars back
    ev = td_feed(closes)
    comp = [(i, e) for i, e, _, _, _ in ev if e]
    assert len(comp) == 1 and comp[0][0] == 12 and comp[0][1][0]["side"] == "buy"   # bar index 4..12 = nine bars
    assert [x[3] for x in ev][4:14] == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]               # keeps counting, no new event
    eq = [100, 101, 102, 103, 99, 98, 97, 96, 99, 95]                                 # close == close[t-4] at idx 8
    ev2 = td_feed(eq)
    assert ev2[7][3] == 4 and ev2[8][3] == 0 and ev2[9][3] == 1


def test_03_perfected_now_and_later_without_backdating():
    closes = [100, 101, 102, 103] + [99 - i for i in range(9)] + [95, 96]
    lows = [c - 0.5 for c in closes]
    lows[9], lows[10] = 90.0, 90.0                     # bars 6 and 7 of the setup are very low
    ev = td_feed(closes, lows)
    s = ev[12][1][0]
    assert s["perfected"] is False and s["perfected_at_ms"] is None and s["perfection_level"] == 90.0
    lows2 = list(lows) + [89.5]
    ev2 = td_feed(closes + [94], lows2)
    later = [x for x in ev2 if x[2]]
    assert later and later[0][0] == 15 and later[0][2][0]["perfected_at_ms"] == T0 + 16 * IV
    assert ev2[12][1][0]["perfected"] is False                         # completion record not rewritten
    lows3 = [c - 0.5 for c in closes]                                   # bar 8 low below bars 6,7 lows
    lows3[11] = min(lows3[9], lows3[10]) - 1
    s3 = td_feed(closes, lows3)[12][1][0]
    assert s3["perfected"] is True and s3["perfected_at_ms"] == T0 + 13 * IV


# ---------------------------------------------------------------- 4-7 strategies
def snap(**kw):
    base = {"ema9": None, "ema20": None, "ema21": None, "ema50": None, "ema200": None, "atr14": 1.0, "adx14": 20.0,
            "adx_hist": [20.0, 20.0, 20.0, 20.0], "prev": {}, "td": {"completed": [], "perfected_later": [],
                                                                     "buy_count": 0, "sell_count": 0}}
    base.update(kw)
    return base


def s1_run(side, dist_ok=True, cfgc=None):
    c = (cfgc or C()).strategy.s1
    s = S1("BTCUSDT", c)
    sg = 1 if side == "long" else -1
    e20, e50 = 100 + sg * 1.0, 100.0
    out = []
    out.append(s.on_bar(Bar(T0, 101 + sg * 2, 102 + sg * 2, 100 + sg * 2, 101 + sg * 2), None,
                        snap(ema20=e20, ema50=e50)))
    prev = Bar(T0, 103, 104, 101.5, 102) if side == "long" else Bar(T0, 97, 98.5, 96, 98)
    out.append(s.on_bar(prev, Bar(T0 - IV, 103, 104, 102, 103), snap(ema20=e20, ema50=e50)))   # leaves zone
    touch = Bar(T0 + IV, 101, 101.6, 100.2, 101.0) if side == "long" else Bar(T0 + IV, 99, 99.8, 98.4, 99.0)
    out.append(s.on_bar(touch, prev, snap(ema20=e20, ema50=e50)))
    close = (104.2 if side == "long" else 95.8) if dist_ok else (106 if side == "long" else 94)
    conf = Bar(T0 + 2 * IV, touch.c, max(close, touch.c) + 0.1, min(close, touch.c) - 0.1, close)
    out.append(s.on_bar(conf, touch, snap(ema20=e20, ema50=e50, atr14=4.0 if dist_ok else 2.0)))
    return out


def test_04_each_strategy_produces_long_and_short():
    assert s1_run("long")[-1].result == "LONG" and s1_run("short")[-1].result == "SHORT"
    for side, p, n, cl, res in (("long", (99.0, 100.0), (100.5, 100.0), 101, "LONG"),
                                ("short", (101.0, 100.0), (99.5, 100.0), 99, "SHORT")):
        s2 = S2("BTCUSDT", C().strategy.s2)
        r = s2.on_bar(Bar(T0, 100, 102, 98, cl), None,
                      snap(ema9=n[0], ema21=n[1], ema50=100.0, prev={"ema9": p[0], "ema21": p[1]}))
        assert r.result == res
    for side, res in (("buy", "LONG"), ("sell", "SHORT")):
        r4 = s4_run(side)
        assert r4[-1].result == res


def s4_run(side, closes_after=None, structural=True):
    from strategy_agent.indicators import TDSetup
    c = C(s4__structural_invalidation=structural).strategy.s4
    s = S4("BTCUSDT", c)
    long = side == "buy"
    bars9 = [Bar(T0 + i * IV, 100, 101, 95 if long else 99, 100) if long else Bar(T0 + i * IV, 100, 101 if False else 105,
                                                                                    99, 100) for i in range(9)]
    setup = TDSetup(side, bars9, bars9[-1].close_ms, False, None, 95 if long else 105, f"BTCUSDT:td:{side}:{T0}")
    e = snap(ema50=110 if long else 90, ema200=100, atr14=2.0)
    out = [s.on_bar(bars9[-1], bars9[-2], dict(e, td={**e["td"], "completed": [setup]}))]
    prev = bars9[-1]
    closes_after = closes_after or ([102] if long else [98])
    for k, cl in enumerate(closes_after):
        b = Bar(T0 + (9 + k) * IV, prev.c, max(cl, prev.c) + 0.2, min(cl, prev.c) - 0.2, cl)
        out.append(s.on_bar(b, prev, e))
        prev = b
    return out


def test_05_s1_distance_window_and_stop():
    r = s1_run("long")[-1]
    # stop = lowest low since the setup bar (100.2, confirmation low 100.9) - 0.25*ATR(4) = 99.2
    assert r.result == "LONG" and abs(r.plan["stop"] - (100.2 - 0.25 * 4.0)) < 1e-12
    assert abs(r.plan["frozen"]["ema20"] - 101.0) < 1e-12 and r.plan["entry_ref"] == 104.2
    far = s1_run("long", dist_ok=False)[-1]                       # |106-101|/2 = 2.5 ATR > 1.0
    assert far.result == "NONE" and far.filtered_by[0]["addon"] == "S1_DISTANCE"
    off = s1_run("long", dist_ok=False, cfgc=C(s1__distance_filter=False))[-1]
    assert off.result == "LONG"
    s = S1("BTCUSDT", C().strategy.s1)                             # window: 4 bars incl. the setup bar
    e = snap(ema20=101.0, ema50=100.0)
    prev = Bar(T0, 103, 104, 102, 103)
    evs = []
    for k in range(5):
        b = Bar(T0 + (k + 1) * IV, 101.0, 101.4, 100.5, 101.0)     # touches, never confirms
        evs += s.on_bar(b, prev, e).events
        prev = b
    assert [x["event"] for x in evs][:2] == ["SETUP_FORMED", "EXPIRED"]
    assert sum(1 for x in evs if x["event"] == "SETUP_FORMED") == 1    # still touching: not re-armed


def test_06_s2_cross_once_and_adx_or_rule():
    s = S2("BTCUSDT", C().strategy.s2)
    r1 = s.on_bar(Bar(T0, 100, 102, 99, 101), None, snap(ema9=100.5, ema21=100, ema50=99, prev={"ema9": 99.9, "ema21": 100}))
    r2 = s.on_bar(Bar(T0 + IV, 101, 103, 100, 102), None, snap(ema9=100.8, ema21=100.1, ema50=99,
                                                                prev={"ema9": 100.5, "ema21": 100}))
    assert r1.result == "LONG" and r2.result == "NONE"
    assert abs(r1.plan["stop"] - (101 - 1.5 * 1.0)) < 1e-12
    base = dict(ema9=100.5, ema21=100, ema50=99, prev={"ema9": 99.9, "ema21": 100})
    rising = s.on_bar(Bar(T0, 100, 102, 99, 101), None, snap(**base, adx14=12.0, adx_hist=[9.0, 10.0, 11.0, 12.0]))
    flat_low = s.on_bar(Bar(T0, 100, 102, 99, 101), None, snap(**base, adx14=12.0, adx_hist=[12.0, 11.0, 12.5, 12.0]))
    level = s.on_bar(Bar(T0, 100, 102, 99, 101), None, snap(**base, adx14=18.0, adx_hist=[19.0, 18.5, 18.2, 18.0]))
    assert rising.result == "LONG" and level.result == "LONG"
    assert flat_low.result == "NONE" and flat_low.filtered_by[0]["addon"] == "S2_ADX"
    off = S2("BTCUSDT", C(s2__adx_filter=False).strategy.s2)
    assert off.on_bar(Bar(T0, 100, 102, 99, 101), None, snap(**base, adx14=5.0, adx_hist=[5, 5, 5, 5])).result == "LONG"


def test_07_s4_invalidation_uses_the_fixed_setup_level():
    # fixed low 95; first bar wicks to 93 but closes 96 (valid), second closes 94.5: below the FIXED 95
    # (a running minimum would be 93.0 and would NOT cancel here)
    out = s4_run("buy", closes_after=[96.0, 94.5, 99.0])
    b1 = Bar(0, 0, 0, 0, 0)
    assert out[1].result == "NONE" and not out[1].filtered_by
    assert out[2].filtered_by and out[2].filtered_by[0]["addon"] == "S4_STRUCTURAL"
    assert any(e["event"] == "INVALIDATED_FIXED_LEVEL" for e in out[2].events)
    assert out[3].result == "NONE"                                # cancelled setup is never reused
    off = s4_run("buy", closes_after=[96.0, 94.5, 97.0], structural=False)
    assert off[-1].result == "LONG"
    _ = b1
    stop = s4_run("buy")[-1].plan["stop"]
    assert abs(stop - (95 - 0.25 * 2.0)) < 1e-12                   # setup/confirmation low - 0.25 ATR


# ---------------------------------------------------------------- 8 warm-up / gaps
def test_08_warmup_gap_and_invalid_candle_hold():
    c = C(warmup_bars=50)
    ag = StrategyAgent(c, "REPLAY", scenario="TECHNICAL_ONLY", fill_model="ohlc")
    bars = lcg_series(120)
    recs = []
    for b in bars[:60]:
        recs += ag.on_bar("BTCUSDT", candle(b), meta(b))
    ev = [r for r in recs if r["record_kind"] == "evaluation"]
    assert all("WARMUP" in e["reason_codes"] and e["final_result"] == "HOLD" for e in ev[:49])
    assert "WARMUP" not in ev[49]["reason_codes"]
    recs = []
    for b in bars[70:80]:                                         # 10-bar hole -> reset, no synthetic bars
        recs += ag.on_bar("BTCUSDT", candle(b), meta(b))
    ev = [r for r in recs if r["record_kind"] == "evaluation"]
    assert all("WARMUP" in e["reason_codes"] for e in ev) and ev[0]["indicators"]["gap"]["got_open_ms"] == bars[70].open_ms
    assert ev[-1]["indicators"]["contiguous_bars"] == 10
    bad = candle(bars[80])
    bad["closed"] = False
    e = ag.on_bar("BTCUSDT", bad, meta(bars[80]))[-1]
    assert "DATA_INVALID" in e["reason_codes"] and e["final_result"] == "HOLD"
    hold = s1_run("long")[0]
    assert hold.result in ("HOLD", "NONE")
    assert S2("BTCUSDT", C().strategy.s2).on_bar(bars[0], None, snap(ema9=None, ema21=None, ema50=None)).result == "HOLD"


# ---------------------------------------------------------------- policy fixtures
CPI_UTC = 1773145800000              # 2026-03-10T12:30:00Z = 08:30 EDT (ICS fixture)


def news_with_calendar(recv_ms):
    n = NewsEngine(cfg(symbols=["BTCUSDT", "ETHUSDT"]), "REPLAY")
    n.process(Clock().fetch("bls_calendar", ICS, recv_ms))
    return n


def mode_at(pol, news, t, sym="BTCUSDT", bars=(), data=None):
    return pol.evaluate(sym, t, news, data, list(bars))


def test_09_scheduled_wait_and_reevaluation_after_release():
    c = C(news_policy="CALENDAR_ONLY")
    pol, news = NewsPolicy(c), news_with_calendar(CPI_UTC - 3 * 86_400_000)
    assert mode_at(pol, news, CPI_UTC - 15 * MIN - 1)["mode"] == "NORMAL"
    w = mode_at(pol, news, CPI_UTC - 15 * MIN)
    assert w["mode"] == "WAIT" and "NEWS_SCHEDULED_WAIT" in w["reason_codes"] and w["allowed_directions"] == []
    assert mode_at(pol, news, CPI_UTC + 14 * MIN)["mode"] == "WAIT"
    release = first_full_bar_close_after(CPI_UTC)
    assert release == CPI_UTC + IV                                  # first full bar after 12:30 closes 12:45
    assert mode_at(pol, news, release + 2000)["mode"] == "NORMAL"   # evaluation of that bar's close
    up = mode_at(pol, news, CPI_UTC - 3600_000)["upcoming"]
    assert up["topic"] == "cpi" and up["event_time_ms"] == CPI_UTC


def test_10_fomc_decision_and_press_conference_are_separate():
    dec, press = "2026-12-09T19:00:00Z", "2026-12-09T19:30:00Z"
    c = C(news_policy="CALENDAR_ONLY", policy__scheduled_overrides=[
        {"topic": "fomc_decision", "start_utc": dec, "end_utc": None, "source_url": "fixture"},
        {"topic": "fomc_press", "start_utc": press, "end_utc": None, "source_url": "fixture"}])
    pol = NewsPolicy(c)
    t = DC.iso  # noqa
    from strategy_agent.policy import iso_ms
    d, p = iso_ms(dec), iso_ms(press)
    s = pol.evaluate("BTCUSDT", d - 15 * MIN, None, None, [])
    assert s["mode"] == "WAIT" and [x["topic"] for x in s["constraints"]] == ["fomc_decision"]
    s = pol.evaluate("BTCUSDT", p + 20 * MIN, None, None, [])
    kinds = {x["topic"]: x for x in s["constraints"]}
    assert set(kinds) == {"fomc_press"}                              # decision window already released (19:15 close)
    pc = kinds["fomc_press"]
    assert pc["end_is_assumed"] is True and pc["end_ms"] == p + 45 * MIN and "assumed" in pc["end_note"]
    assert pc["release_at_ms"] == iso_ms("2026-12-09T20:30:00Z")
    assert pol.evaluate("BTCUSDT", iso_ms("2026-12-09T20:30:02Z"), None, None, [])["mode"] == "NORMAL"
    n = NewsEngine(cfg(symbols=["BTCUSDT"]), "REPLAY")              # FOMC page: dates only -> no window, no time
    from .news_fixtures import FOMC
    n.process(Clock().fetch("fomc_calendar", FOMC, iso_ms("2026-12-01T00:00:00Z")))
    s = NewsPolicy(C(news_policy="CALENDAR_ONLY")).evaluate("BTCUSDT", iso_ms("2026-12-09T18:00:00Z"), n, None, [])
    assert s["mode"] == "NORMAL"
    unk = s["notes"]["scheduled_time_unknown"]
    assert {u["topic"] for u in unk} == {"fomc_decision", "fomc_press"}


def test_11_time_zone_and_dst():
    pol = NewsPolicy(C(news_policy="CALENDAR_ONLY"))
    news = news_with_calendar(1767225600000)
    jan = 1768311000000                    # 2026-01-13T13:30Z = 08:30 EST
    assert DC.iso(jan) == "2026-01-13T13:30:00.000Z"
    assert mode_at(pol, news, jan - 15 * MIN)["mode"] == "WAIT" and mode_at(pol, news, jan - 16 * MIN)["mode"] == "NORMAL"
    assert mode_at(pol, news, CPI_UTC - 15 * MIN)["mode"] == "WAIT"      # March: EDT, one hour earlier in UTC
    assert mode_at(pol, news, CPI_UTC - 16 * MIN)["mode"] == "NORMAL"
    # a date-only entry never blocks a whole day
    ppi_day = 1797292800000                # 2026-12-15 (VALUE=DATE)
    assert mode_at(pol, news, ppi_day + 13 * 3600_000)["mode"] == "NORMAL"


def test_12_late_learned_calendar_does_not_change_past_decisions():
    c = C(news_policy="CALENDAR_ONLY", warmup_bars=30)
    news = NewsEngine(cfg(symbols=["BTCUSDT", "ETHUSDT"]), "REPLAY")
    ag = StrategyAgent(c, "REPLAY", news=news, scenario="CALENDAR_ONLY", fill_model="ohlc")
    bars = lcg_series(60)
    first = CPI_UTC - 50 * IV
    bars = [Bar(first + i * IV, b.o, b.h, b.l, b.c) for i, b in enumerate(lcg_series(52))]
    recs = []
    learned = CPI_UTC - 5 * MIN                                     # calendar first seen 5 min before T
    for b in bars:
        if b.close_ms + 2000 > learned and not news.events:
            for p in news.process(Clock().fetch("bls_calendar", ICS, learned)):
                recs += ag.on_news(p, learned)
        recs += ag.on_bar("BTCUSDT", candle(b), meta(b))
    ev = {r["bar_open_ms"]: r for r in recs if r["record_kind"] == "evaluation"}
    before = ev[CPI_UTC - 2 * IV]                                     # cutoff 12:15:02 > T-15m but before learned
    assert before["news_policy_mode"] == "NORMAL"
    tr = [r for r in recs if r["record_kind"] == "policy_transition" and r["to_mode"] == "WAIT"]
    assert tr and tr[0]["at_ms"] == learned                          # WAIT starts when learned, not backdated
    assert not any(r["record_kind"] == "evaluation" and r["at_ms"] < learned and r["news_policy_mode"] == "WAIT"
                   for r in recs)


# ---------------------------------------------------------------- direction fixtures
class FakeData:
    """TEST FIXTURE: minimal stand-in exposing the data engine fields the agent reads."""

    def __init__(self, syms=("BTCUSDT", "ETHUSDT")):
        from types import SimpleNamespace
        self.syms = {s: SimpleNamespace(bt=None, info={"status": "TRADING"}, funding_hist={},
                                        funding_history_ready=True) for s in syms}

    def quote(self, sym, bid, ask, t):
        self.syms[sym].bt = {"bid": bid, "ask": ask, "recv_ms": t}


def sec_item(title, pub_ms, guid):
    from email.utils import formatdate
    return rss([(title, f"https://www.sec.gov/{guid}", guid, formatdate(pub_ms / 1000, usegmt=True), "fixture", [])])


def direction_setup(scenario="CALENDAR_DIRECTIONAL", ref_mid=100.0, atr=2.0):
    c = C(news_policy=scenario, warmup_bars=30)
    news = NewsEngine(cfg(symbols=["BTCUSDT", "ETHUSDT"]), "REPLAY")
    data = FakeData()
    ag = StrategyAgent(c, "REPLAY", news=news, data=data, scenario=scenario, fill_model="ohlc")
    clk = Clock()
    news.process(clk.fetch("sec_press", rss([]), T0 - 3600_000))
    news.process(clk.fetch("coindesk", rss([]), T0 - 3600_000))
    st = ag.syms["BTCUSDT"]
    st.last_snap = {"atr14": atr, "bar_open_ms": T0 - IV}
    data.quote("BTCUSDT", ref_mid - 0.05, ref_mid + 0.05, T0 + 59_000)
    return c, news, data, ag, clk


def publish(news, ag, clk, sid, title, pub, recv, guid):
    out = []
    body = sec_item(title, pub, guid) if sid == "sec_press" else rss([(title, "https://cd.invalid/" + guid, guid,
                                                                        __import__("email.utils").utils.formatdate(
                                                                            pub / 1000, usegmt=True), "x", [])])
    for p in news.process(clk.fetch(sid, body, recv)):
        out += ag.on_news(p, recv)
    return out


def bars_after(start_open, closes):
    return [Bar(start_open + i * IV, c, c + 0.2, c - 0.2, c) for i, c in enumerate(closes)]


def test_13_repeated_publication_does_not_extend_the_effect():
    c, news, data, ag, clk = direction_setup()
    pub = T0 + 60_000
    r = publish(news, ag, clk, "sec_press", "SEC Approves Listing of Spot Bitcoin Fixture ETF Options", pub, pub + 1000, "s1")
    ref = [x for x in r if x["record_kind"] == "news_reference"][0]
    assert ref["expires_ms"] == pub + 30 * MIN and ref["anchor_ms"] == pub
    publish(news, ag, clk, "coindesk", "SEC Approves Listing of Spot Bitcoin Fixture ETF Options", pub + 20 * MIN,
            pub + 20 * MIN + 1000, "c1")
    assert ag.policy.refs[ref["event_id"]]["expires_ms"] == pub + 30 * MIN      # unchanged by the copy
    assert len(ag.policy.refs) == 1


def test_14_direction_needs_news_and_price_confirmation():
    c, news, data, ag, clk = direction_setup()
    pub = T0 + 60_000
    publish(news, ag, clk, "sec_press", "SEC Approves Listing of Spot Bitcoin Fixture ETF Options", pub, pub + 1000, "s1")
    bars = bars_after(T0, [100.2, 100.8])                       # bar closing 00:15 (>= avail + 5 min)
    pol = ag.policy.evaluate("BTCUSDT", bars[0].close_ms + 2000, news, data, bars[:1])
    assert pol["mode"] == "NORMAL" and pol["notes"]["direction"][0]["state"] == "UNCONFIRMED"   # 100.2 < 100.5
    pol = ag.policy.evaluate("BTCUSDT", bars[1].close_ms + 2000, news, data, bars)
    assert pol["mode"] == "LONG_ONLY" and pol["allowed_directions"] == ["LONG"]            # 100.8 >= 100 + 0.25*2
    con = [x for x in pol["constraints"] if x["kind"] == "DIRECTION"][0]
    assert con["reference"]["reference_mid"] == 100.0 and con["reference"]["reference_atr"] == 2.0
    # without a fresh quote at availability: no reference, no restriction (nothing invented)
    c2, news2, data2, ag2, clk2 = direction_setup()
    data2.syms["BTCUSDT"].bt = None
    publish(news2, ag2, clk2, "sec_press", "SEC Approves Listing of Spot Bitcoin Fixture ETF Options", pub, pub + 1000, "s1")
    p2 = ag2.policy.evaluate("BTCUSDT", bars[1].close_ms + 2000, news2, data2, bars)
    assert p2["mode"] == "NORMAL" and p2["notes"]["direction"][0]["state"] == "NO_REFERENCE_PRICE"
    # filings / proposals are not final decisions
    c3, news3, data3, ag3, clk3 = direction_setup()
    publish(news3, ag3, clk3, "sec_press", "SEC Considers Proposal on Spot Bitcoin Fixture ETF Options", pub, pub + 1000, "s9")
    assert ag3.policy.refs == {}


def test_15_contrary_price_reaction_gives_no_opposite_permission():
    c, news, data, ag, clk = direction_setup()
    pub = T0 + 60_000
    publish(news, ag, clk, "sec_press", "SEC Approves Listing of Spot Bitcoin Fixture ETF Options", pub, pub + 1000, "s1")
    bars = bars_after(T0, [99.0])                               # close <= 100 - 0.5: against the positive hint
    pol = ag.policy.evaluate("BTCUSDT", bars[0].close_ms + 2000, news, data, bars)
    assert pol["mode"] == "NORMAL" and set(pol["allowed_directions"]) == {"LONG", "SHORT"}
    assert pol["notes"]["direction"][0]["state"] == "CONTRARY_REACTION"


def test_16_direction_expiry_and_broken_confirmation():
    c, news, data, ag, clk = direction_setup()
    pub = T0 + 60_000
    publish(news, ag, clk, "sec_press", "SEC Approves Listing of Spot Bitcoin Fixture ETF Options", pub, pub + 1000, "s1")
    bars = bars_after(T0, [100.8, 100.1, 101.0])
    assert ag.policy.evaluate("BTCUSDT", bars[0].close_ms + 1, news, data, bars[:1])["mode"] == "LONG_ONLY"
    p = ag.policy.evaluate("BTCUSDT", bars[1].close_ms + 1, news, data, bars[:2])
    assert p["mode"] == "NORMAL" and p["notes"]["direction"][0]["state"] == "UNCONFIRMED"   # confirmation broke
    p = ag.policy.evaluate("BTCUSDT", pub + 30 * MIN, news, data, bars)
    assert p["mode"] == "NORMAL" and p["notes"]["direction"][0]["state"] == "EXPIRED"       # never restarts later


def test_17_irrelevant_news_does_not_gate_entries():
    c, news, data, ag, clk = direction_setup(scenario="EVENT_GATED_V1")
    ok_all(news, clk, T0)
    pub = T0 + 60_000
    publish(news, ag, clk, "sec_press", "SEC Approves Listing of Solana Fixture ETF", pub, pub + 1000, "s5")
    publish(news, ag, clk, "coindesk", "Ethernet switch maker approves buyback", pub, pub + 2000, "c5")
    publish(news, ag, clk, "sec_press", "SEC Approves Listing of Spot Ether Fixture ETF Options", pub, pub + 3000, "s6")
    bars = bars_after(T0, [100.8])
    p = ag.policy.evaluate("BTCUSDT", bars[0].close_ms + 1, news, data, bars)
    assert p["mode"] == "NORMAL" and p["constraints"] == []                # ETH-only approval does not touch BTC


def binance_page(*titles):
    import hashlib
    links = "".join(f'<a href="/en/support/announcement/detail/{hashlib.md5(t.encode()).hexdigest()}">{t}</a>'
                    for t in titles)
    return f"<html><body>{links}</body></html>".encode()


def halt_setup():
    c = C(news_policy="EVENT_GATED_V1", warmup_bars=30)
    news = NewsEngine(cfg(symbols=["BTCUSDT", "ETHUSDT"]), "REPLAY")
    data = FakeData()
    ag = StrategyAgent(c, "REPLAY", news=news, data=data, fill_model="quotes")
    clk = Clock()
    ok_all(news, clk, T0)
    return c, news, data, ag, clk


def test_18_spot_maintenance_is_not_a_futures_halt():
    c, news, data, ag, clk = halt_setup()
    base = "Fixture Binance Will List New Token Pair (2026-01-01)"
    news.process(clk.fetch("binance_announcements", binance_page(base, "Binance Spot Trading is currently under maintenance"),
                           T0 + 1000))
    assert ag.policy.evaluate("BTCUSDT", T0 + 2000, news, data, [])["mode"] == "NORMAL"
    news.process(clk.fetch("binance_announcements", binance_page(
        base, "Binance Spot Trading is currently under maintenance",
        "Binance Futures trading is currently experiencing an interruption"), T0 + 3000))
    p = ag.policy.evaluate("BTCUSDT", T0 + 4000, news, data, [])
    assert p["mode"] == "HALTED" and p["allowed_directions"] == []
    assert ag.policy.evaluate("ETHUSDT", T0 + 4000, news, data, [])["mode"] == "HALTED"


def test_19_critical_event_is_not_resolved_by_time_only():
    c, news, data, ag, clk = halt_setup()
    base = "Fixture Binance Will List New Token Pair (2026-01-01)"
    news.process(clk.fetch("binance_announcements", binance_page(base), T0 + 500))
    news.process(clk.fetch("binance_announcements", binance_page(
        base, "Binance Futures trading is currently experiencing an interruption"), T0 + 1000))
    for sid in {s for v in vars(news.cfg.news.required_sources).values() for s in v}:  # keep coverage healthy
        news.sources[sid]["checks"].append({"ms": T0 + 6 * 3600_000, "status": "OK_NO_NEW_ITEMS"})
    assert ag.policy.evaluate("BTCUSDT", T0 + 6 * 3600_000 + 1, news, data, [])["mode"] == "HALTED"
    fail = {"stage": "proxy_connect", "detail": "x", "proxy_status": 403, "http_status": None}
    news.process(clk.fetch("binance_announcements", None, T0 + 6 * 3600_000 + 10, failure=fail))
    assert any(x["kind"] == "HALT" for x in
               ag.policy.evaluate("BTCUSDT", T0 + 6 * 3600_000 + 20, news, data, [])["constraints"])  # outage keeps it
    news.process(clk.fetch("binance_announcements", binance_page(
        base, "Binance Futures trading is currently experiencing an interruption",
        "Binance Futures trading interruption has been resolved"), T0 + 7 * 3600_000))
    p = ag.policy.evaluate("BTCUSDT", T0 + 7 * 3600_000 + 1, news, data, [])
    assert not any(x["kind"] == "HALT" for x in p["constraints"])


def test_20_missing_news_coverage_is_not_no_news():
    c = C(news_policy="EVENT_GATED_V1")
    news = NewsEngine(cfg(symbols=["BTCUSDT", "ETHUSDT"]), "REPLAY")
    clk = Clock()
    fail = {"stage": "dns", "detail": "x", "proxy_status": None, "http_status": None}
    for sid in {s for v in vars(news.cfg.news.required_sources).values() for s in v}:
        news.process(clk.fetch(sid, None, T0, failure=fail))
    p = NewsPolicy(c).evaluate("BTCUSDT", T0 + 1, news, None, [])
    assert p["mode"] == "WAIT" and "NEWS_COVERAGE_UNAVAILABLE" in p["reason_codes"]
    assert p["coverage"]["status"] == "UNAVAILABLE"
    assert NewsPolicy(c, "TECHNICAL_ONLY").evaluate("BTCUSDT", T0 + 1, news, None, [])["mode"] == "NORMAL"   # explicit only
    n2, c2 = NewsEngine(cfg(symbols=["BTCUSDT", "ETHUSDT"]), "REPLAY"), Clock()
    ok_all(n2, c2, T0, except_ids=("sec_press",))                    # one source down: partial, not blocked
    n2.process(c2.fetch("sec_press", None, T0, failure=fail))
    p2 = NewsPolicy(c).evaluate("BTCUSDT", T0 + 1, n2, None, [])
    assert p2["mode"] == "NORMAL" and "PARTIAL_NEWS_COVERAGE" in p2["reason_codes"]


# ---------------------------------------------------------------- agent-level
class Stub:
    """TEST FIXTURE strategy returning a scripted raw result on the scripted bar."""

    def __init__(self, sid, script):
        self.sid, self.script = sid, script

    def reset(self):
        pass

    def on_bar(self, b, prev, s):
        res = self.script.get(b.open_ms)
        if not res:
            return Raw(self.sid, "NONE", [])
        d, stop = res
        return Raw(self.sid, d, [{"name": "scripted", "passed": True}], plan={
            "direction": d, "entry_ref": b.c, "stop": stop, "setup_id": f"{self.sid}:{b.open_ms}",
            "frozen": {"atr14": 1.0, "ema20": b.c, "max_entry_distance_atr": None}, "stop_rule": "fixture"})


def stub_agent(scripts, scenario="TECHNICAL_ONLY", news=None, data=None, fill="ohlc", store=None, run_id=None):
    c = C(warmup_bars=5, news_policy=scenario)
    ag = StrategyAgent(c, "REPLAY", news=news, data=data, scenario=scenario, fill_model=fill, store=store,
                       run_id=run_id)
    for st in ag.syms.values():
        st.strats = {sid: Stub(sid, scr) for sid, scr in scripts.items()}
    return ag


def flat_bars(n, px=100.0, start=T0):
    return [Bar(start + i * IV, px, px + 0.5, px - 0.5, px) for i in range(n)]


def test_21_later_event_revokes_pending_permission():
    c = C(news_policy="EVENT_GATED_V1")
    news = NewsEngine(cfg(symbols=["BTCUSDT", "ETHUSDT"]), "REPLAY")
    clk = Clock()
    ok_all(news, clk, T0)
    news.process(clk.fetch("binance_announcements", binance_page("Fixture Binance Will List New Token Pair (2026-01-01)"),
                           T0 + 10))
    data = FakeData()
    bars = flat_bars(8)
    ag = stub_agent({"S1_EMA_PULLBACK": {bars[6].open_ms: ("LONG", 98.0)}}, "EVENT_GATED_V1", news, data, "quotes")
    recs = []
    for b in bars[:7]:
        for sid in {s for v in vars(news.cfg.news.required_sources).values() for s in v}:
            news.sources[sid]["checks"].append({"ms": b.close_ms, "status": "OK_NO_NEW_ITEMS"})
        recs += ag.on_bar("BTCUSDT", candle(b), meta(b))
    ev = [r for r in recs if r["record_kind"] == "evaluation"][-1]
    assert ev["final_result"] == "LONG" and ev["entry_permission"] == "ALLOWED"
    frozen = copy.deepcopy(ev)
    t_halt = bars[6].close_ms + 2500                                 # before any quote arrives
    for p in news.process(clk.fetch("binance_announcements", binance_page(
            "Fixture Binance Will List New Token Pair (2026-01-01)",
            "Binance Futures trading is currently experiencing an interruption"), t_halt)):
        recs += ag.on_news(p, t_halt)
    data.quote("BTCUSDT", 100.0, 100.1, t_halt + 500)
    recs += ag.on_time(t_halt + 500)
    chk = [r for r in recs if r["record_kind"] == "permission_check"]
    assert chk and chk[0]["result"] == "REVOKED" and chk[0]["reason"] == "NEWS_HALT"
    assert not [r for r in recs if r["record_kind"] == "sim_trade"]
    assert ag.syms["BTCUSDT"].last_eval == frozen                    # evaluation record unchanged


def test_22_wait_and_halt_never_block_exits():
    data = FakeData()
    bars = flat_bars(8)
    ag = stub_agent({"S1_EMA_PULLBACK": {bars[6].open_ms: ("LONG", 98.0)}}, "CALENDAR_ONLY", None, data, "quotes")
    recs = []
    for b in bars[:7]:
        recs += ag.on_bar("BTCUSDT", candle(b), meta(b))
    t = bars[6].close_ms + 2500
    data.quote("BTCUSDT", 100.0, 100.1, t)
    recs += ag.on_time(t)
    opened = [r for r in recs if r["record_kind"] == "sim_trade"][0]
    assert opened["status"] == "OPEN" and opened["entry_price"] == 100.1           # ask, not the close
    assert abs(opened["target"] - (100.1 + 2 * (100.1 - 98.0))) < 1e-9             # 2R from the actual fill
    ag.policy.p.scheduled_overrides = [{"topic": "cpi", "start_utc": DC.iso(t + 10 * MIN), "end_utc": None}]
    recs += ag.on_time(t + 1000, force=True)                                         # WAIT begins now
    assert ag.syms["BTCUSDT"].policy["mode"] == "WAIT"
    assert any(r["record_kind"] == "position_warning" for r in recs)
    assert ag.syms["BTCUSDT"].position is not None                                  # no forced close
    data.quote("BTCUSDT", 97.9, 98.0, t + 2000)
    recs += ag.on_time(t + 2000)
    closed = [r for r in recs if r["record_kind"] == "sim_trade" and r["status"] == "CLOSED"][0]
    assert closed["exit_reason"] == "STOP" and closed["exit_price"] == 97.9          # actual bid, gap not hidden
    assert closed["fee_r"] > 0 and closed["funding_status"] == "REALIZED_FROM_RECORDS"


def test_23_same_direction_merge_and_conflicts():
    bars = flat_bars(8)
    t6 = bars[6].open_ms
    ag = stub_agent({"S1_EMA_PULLBACK": {t6: ("LONG", 98.0)}, "S2_EMA_CROSS": {t6: ("LONG", 97.0)},
                     "S4_TD9_PULLBACK": {t6: ("LONG", 96.0)}})
    recs = []
    for b in bars[:7]:
        recs += ag.on_bar("BTCUSDT", candle(b), meta(b))
    sig = [r for r in recs if r["record_kind"] == "signal"]
    assert len(sig) == 1 and sig[0]["owner_strategy"] == "S1_EMA_PULLBACK" and sig[0]["stop_price"] == 98.0
    assert sig[0]["supporting_strategies"] == ["S1_EMA_PULLBACK", "S2_EMA_CROSS", "S4_TD9_PULLBACK"]
    ag2 = stub_agent({"S1_EMA_PULLBACK": {t6: ("LONG", 98.0)}, "S2_EMA_CROSS": {t6: ("SHORT", 102.0)}})
    r2 = []
    for b in bars[:7]:
        r2 += ag2.on_bar("BTCUSDT", candle(b), meta(b))
    ev = [r for r in r2 if r["record_kind"] == "evaluation"][-1]
    assert ev["final_result"] == "HOLD" and "STRATEGY_CONFLICT" in ev["reason_codes"]
    assert not [r for r in r2 if r["record_kind"] == "signal"]
    # the news policy removes one side first, then the remaining side is used
    ag3 = stub_agent({"S1_EMA_PULLBACK": {t6: ("SHORT", 102.0)}, "S2_EMA_CROSS": {t6: ("LONG", 97.0)}},
                     "CALENDAR_DIRECTIONAL")
    ag3.policy.evaluate = lambda sym, t, *a, **k: {
        "news_policy": "CALENDAR_DIRECTIONAL", "mode": "LONG_ONLY", "allowed_directions": ["LONG"],
        "constraints": [{"kind": "DIRECTION", "mode": "LONG_ONLY", "event_id": "fixture"}], "coverage": {"status": "N/A"},
        "notes": {}, "upcoming": None, "reason_codes": ["NEWS_DIRECTION_RESTRICTION"], "news_policy_snapshot_id": "fx",
        "evaluated_at_ms": t}
    r3 = []
    for b in bars[:7]:
        r3 += ag3.on_bar("BTCUSDT", candle(b), meta(b))
    ev3 = [r for r in r3 if r["record_kind"] == "evaluation"][-1]
    assert ev3["final_result"] == "LONG" and ev3["blocked"][0]["direction"] == "SHORT"
    assert ev3["blocked"][0]["reason"] == "NEWS_DIRECTION_RESTRICTION"
    assert [r for r in r3 if r["record_kind"] == "signal"][0]["owner_strategy"] == "S2_EMA_CROSS"


def test_24_dedupe_restart_and_replay_consistency(tmp_path):
    from strategy_agent.store import StrategyStore
    db = str(tmp_path / "strategy.db")
    bars = lcg_series(700)
    c = C(warmup_bars=500)

    def run(store=None):
        ag = StrategyAgent(c, "REPLAY", run_id="replay-fixture", scenario="TECHNICAL_ONLY", fill_model="ohlc",
                           store=store)
        out = []
        for b in bars:
            out += ag.ohlc_step("BTCUSDT", b)
            out += ag.on_bar("BTCUSDT", candle(b), meta(b))
        return ag, out
    a1, r1 = run()
    a2, r2 = run()
    assert json.dumps(r1, sort_keys=True, default=str) == json.dumps(r2, sort_keys=True, default=str)
    assert sum(1 for r in r1 if r["record_kind"] == "evaluation") == 700
    s = StrategyStore(db)
    _, first = run(s)
    n = s.count("replay-fixture", "evaluation")
    s.db.close()
    s2 = StrategyStore(db)
    _, again = run(s2)                                              # restart on the same store and run id
    assert again == [] and s2.count("replay-fixture", "evaluation") == n == 700
    live_id = StrategyAgent(c, "LIVE").run_id
    assert live_id.startswith("live-") and live_id != "replay-fixture"


def test_25_data_to_news_to_strategy_to_record_and_api():
    """Positive integration: data agent bar_closed -> news context -> raw S1/S2/S4 -> policy -> final
    candidate -> records and API.  Fixture prices are built so that S2 crosses on the live bar."""
    from data_agent.pipeline import Pipeline
    from strategy_agent.view import handle_strategy_api
    from .helpers import BASE, SYM, Feed, prepared_engine, rest_row, ws_kline
    from .helpers import candle as dcandle
    closes = [100 - 0.05 * i for i in range(80)] + [96.0] * 15          # decline, then flat
    hist = [dcandle(BASE - (len(closes) - i) * IV, close=f"{c_:.2f}", o=f"{c_:.2f}", h=f"{c_ + 0.3:.2f}",
                    l=f"{c_ - 0.3:.2f}") for i, c_ in enumerate(closes)]
    f = Feed()
    deng = prepared_engine(f, BASE - IV, n_hist=0)
    deng.cfg.strategy.warmup_bars = 60
    for cnd in hist:
        deng.syms[SYM].candles[cnd.open_time_ms] = cnd
    news = NewsEngine(deng.cfg, "LIVE")
    clk = Clock(start_seq=20_000)
    ok_all(news, clk, BASE + IV - 120_000)
    data_q = deng
    ag = StrategyAgent(deng.cfg, "LIVE", news=news, data=data_q, fill_model="quotes", run_id="live-fixture")
    ag.warm(SYM, [c_.to_dict() for c_ in hist])
    pipe = Pipeline(deng.cfg, deng, news=news)
    pipe.strategy = ag
    from .helpers import book_ticker
    live = dcandle(BASE, close="98.50", o="96.00", h="98.60", l="95.90")   # EMA9 crosses above EMA21 here
    pipe.handle(f.rec("ws.bookTicker", book_ticker(bid="98.48", ask="98.52", t=BASE + IV - 500), BASE + IV - 500))
    out = pipe.handle(f.rec("ws.kline", ws_kline(live), BASE + IV + 100))
    out += pipe.tick(BASE + IV + 2200)
    ev = [p for p in out if p.get("record_kind") == "evaluation" and p["symbol"] == SYM][0]
    bar = [p for p in out if p["event_type"] == "bar_closed"][0]
    ctx = [p for p in out if p["event_type"] == "news_context"][0]
    assert ev["data_snapshot_id"] == bar["snapshot_id"] and ev["news_snapshot_id"] == ctx["news_snapshot_id"]
    assert ev["raw_technical_results"]["S2_EMA_CROSS"]["result"] == "LONG"
    assert ev["news_policy_mode"] == "NORMAL" and ev["final_result"] == "LONG" and ev["entry_permission"] == "ALLOWED"
    jsonschema.validate(json.loads(DC.dumps(ev)), evaluation_schema())
    sig = [p for p in out if p.get("record_kind") == "signal"][0]
    jsonschema.validate(json.loads(DC.dumps(sig)), signal_schema())
    assert sig["valid_until_ms"] == BASE + 2 * IV
    out2 = pipe.handle(f.rec("ws.bookTicker", book_ticker(bid="98.55", ask="98.57", t=BASE + IV + 3000), BASE + IV + 3000))
    trade = [p for p in out2 if p.get("record_kind") == "sim_trade"][0]
    assert trade["status"] == "OPEN" and trade["entry_price"] == 98.57 and trade["entry_ms"] >= sig["available_ms"]
    assert abs(sig["stop_price"] - (98.5 - 1.5 * ev["indicators"]["atr14"])) < 1e-9
    code, st = handle_strategy_api(ag, "/api/strategy/state", {"symbol": SYM}, BASE + IV + 4000)
    assert code == 200 and st["last_evaluation"]["evaluation_id"] == ev["evaluation_id"]
    assert st["simulated_position"]["signal_id"] == sig["signal_id"]
    assert st["real_account_position"].startswith("UNKNOWN")


def test_compare_runs_addons_and_news_scenarios_without_claiming_news_value():
    from strategy_agent.compare import compare, markdown
    c = C(warmup_bars=200)
    bars = {"BTCUSDT": lcg_series(900)}
    rep = compare(c, bars)
    assert set(rep["news_scenarios"]) == {"TECHNICAL_ONLY", "CALENDAR_ONLY", "CALENDAR_DIRECTIONAL", "EVENT_GATED_V1"}
    assert set(rep["technical_addons"]) >= {"S1_EMA_PULLBACK", "S2_EMA_CROSS", "S4_TD9_PULLBACK"}
    assert rep["news_verification"].startswith("NOT VERIFIED")
    tech = rep["news_scenarios"]["TECHNICAL_ONLY"]["joint"]["BTCUSDT"]
    cal = rep["news_scenarios"]["CALENDAR_ONLY"]["joint"]["BTCUSDT"]
    full = rep["news_scenarios"]["EVENT_GATED_V1"]
    assert tech["valid_evaluations"] == 900 - 199 and tech["unevaluated_bars"] == {"WARMUP": 199}
    assert cal["trades"] == tech["trades"]                                  # no news records -> no calendar effect
    assert full["joint"]["BTCUSDT"]["trades"] == 0                          # unknown coverage -> WAIT, not "no news"
    eff = full["vs_technical_only"]["BTCUSDT"]
    assert eff["removed_trades"] == tech["trades"]
    assert abs(eff["prevented_losses_r"] + eff["blocked_gains_r"] - sum(r for _, r in tech["trade_keys"])) < 1e-4   # keys are rounded to 1e-6
    assert "Haber senaryoları" in markdown(rep)
