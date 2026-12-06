"""Decision charts (Telegram).  Bars are a SYNTHETIC TEST FIXTURE (seeded random walk, labelled), never market data.
The Telegram transport is a fake; nothing leaves the machine."""
import asyncio
import json
import random

import pytest

from notify import chart as CH
from notify.chart_source import make_source
from notify.service import NotifyService
from notify import messages as MSG
from strategy_agent.suite import chart_spec as CS
from strategy_agent.suite.agent import _Inst
from strategy_agent.suite.strategies import CLASSES, ORDER
from strategy_agent.suite.tf import IV, XBar

T0 = 1_760_000_000_000 - 1_760_000_000_000 % 86_400_000


def walk(n=1400, seed=7):
    rnd = random.Random(seed)
    p, out = 100.0, []
    for i in range(n):
        o = p
        c = max(1.0, o + rnd.gauss(0, 0.6))
        h, l = max(o, c) + abs(rnd.gauss(0, 0.3)), min(o, c) - abs(rnd.gauss(0, 0.3))
        v = 100 + rnd.random() * 50
        out.append(XBar(T0 + i * IV, IV, o, h, l, c, v, v * c, v * rnd.random()))
        p = c
    return out


def entry(sid):
    c = CLASSES[sid]
    return {"active": True, "symbols": ["BTCUSDT"], "timeframe": c.default_tf, "params": {}, "hours": None}


def test_every_bar_strategy_has_a_chart_spec_and_s11_is_reported_unsupported():
    bar = [s for s in ORDER if CLASSES[s].bar_driven]
    assert set(bar) == set(CS._M), "every bar-driven strategy declares what it draws"
    assert "S11_CROSS_CRYPTO_LEAD_LAG" in CS.UNSUPPORTED and not CS.supported("S11_CROSS_CRYPTO_LEAD_LAG")


@pytest.mark.parametrize("sid", [s for s in ORDER if CLASSES[s].bar_driven])
def test_recorded_series_are_the_strategy_own_values_and_render(sid):
    inst = _Inst(sid, "BTCUSDT", entry(sid))
    o = inst.obj
    first_plan = None
    for b in walk():
        r = inst.feed(b, {"pos": None, "t": b.close_ms, "market": None, "warm": False, "tick": 0.01, "quality": "READY"})
        if r is not None and r.plan and first_plan is None:
            first_plan = r.plan
    rec = inst.chart
    assert len(rec.bars) == len(rec.vals) <= CS.KEEP
    last = rec.vals[-1]
    # spot-check that the recorded value IS the strategy's own state at that bar
    own = {"S02_EMA_TREND": lambda: {"ef": o.ef.v, "em": o.em.v, "es": o.es.v},
           "S03_FVG": lambda: {"ema": o.ema.v}, "S06_VWAP_RECLAIM": lambda: {"vwap": o.pv},
           "S10_CVD_DIVERGENCE": lambda: {"cvd": o.cvd},
           "S12_FIBONACCI_TREND_PULLBACK": lambda: {"e50": o.e50.v, "e200": o.e200.v}}.get(sid)
    if own:
        for k, v in own().items():
            assert last[k] == (None if v is None else pytest.approx(v, rel=1e-9)), (sid, k)
    if sid == "S04_DONCHIAN":                     # the channel of PREVIOUS bars (signal bar excluded)
        assert last["hh"] == pytest.approx(max(b[2] for b in list(rec.bars)[-21:-1]), rel=1e-9)
    plan = first_plan or {"direction": "LONG", "entry_ref": rec.bars[-1][4], "stop": rec.bars[-1][3] - 1, "frozen": {}}
    if first_plan is None:
        plan["chart"] = rec.payload(o, plan, o.htf)
    ch = plan["chart"]
    assert ch["schema"] == CS.SCHEMA and ch["decision_bar_open_ms"] == ch["bars"][-1][0]
    if first_plan is not None:
        assert ch["decision_bar_open_ms"] == plan["tf_bar_open_ms"]          # the decision bar is the signal bar
    assert all(len(v) == len(ch["bars"]) for v in ch["series"].values())
    json.dumps(ch)                                                          # stored in the decision snapshot
    png = CH.render({"stage": "SIGNAL", "symbol": "BTCUSDT", "strategy_name": CLASSES[sid].name, "plan": plan,
                     "at_ms": ch["bars"][-1][0] + IV})
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 20_000


def test_chart_needs_recorded_data_and_never_extends_past_the_event():
    with pytest.raises(CH.ChartUnavailable):
        CH.render({"stage": "SIGNAL", "plan": {"direction": "LONG", "entry_ref": 1, "stop": 0.5}})
    inst = _Inst("S02_EMA_TREND", "BTCUSDT", entry("S02_EMA_TREND"))
    for b in walk(400):
        inst.feed(b, {"pos": None, "t": 0, "warm": False, "tick": 0.01})
    plan = {"direction": "LONG", "entry_ref": 100, "stop": 99, "frozen": {}}
    plan["chart"] = inst.chart.payload(inst.obj, plan)
    dec = plan["chart"]["decision_bar_open_ms"]

    class St:                                    # stored 15m candles (fixture)
        def load_candles_between(self, sym, lo, hi):
            from data_agent.features import Candle
            from decimal import Decimal as D
            return [Candle(t, t + IV - 1, D(100), D(101), D(99), D(100), D(1), D(100), 1, D(0), D(0), True, "test")
                    for t in range(lo, hi, IV)]
    snap = {"symbol": "BTCUSDT", "decision": {"strategy_id": "S02_EMA_TREND"}, "strategy_result": {"plan": plan}}
    src = make_source(None, None, St(), find=lambda o, sid: snap if sid == "sig1" else None)
    ev = dec + IV * 5 + 10
    ctx = src({"stage": "CLOSED", "symbol": "BTCUSDT", "signal_id": "sig1", "at_ms": ev,
               "position": {"direction": "LONG", "avg_entry": 100.1, "initial_stop": 99, "opened_ms": dec + IV + 5,
                            "closed_ms": ev - 5, "avg_exit": 99.0, "exit_reason": "STOP",
                            "level_history": [{"at_ms": dec + IV + 6, "stop": 99}]}})
    assert [b[0] for b in ctx["post_bars"]] == [dec + IV * k for k in range(1, 5)]   # only bars closed by the event
    assert ctx["plan"] is plan and ctx["position"]["avg_entry"] == 100.1
    assert CH.render(ctx)[:4] == b"\x89PNG"
    with pytest.raises(CH.ChartUnavailable):
        src({"stage": "REJECTED", "signal_id": "unknown"})


def _svc(tmp_path, sent):
    from notify import telegram as TG

    class Client:
        def __init__(self, *a, **k):
            pass

        def send(self, chat, text):
            sent.append(("text", text))

        def send_photo(self, chat, png, caption):
            assert png[:4] == b"\x89PNG"
            sent.append(("photo", caption))

    s = NotifyService(str(tmp_path))
    s.settings.update(enabled=True, chat_id=1)
    s.settings["categories"]["signal"] = True               # off by default; switched on for the test
    s._client = lambda: Client()
    s.sleep = lambda *_: asyncio.sleep(0)
    return s


def _signal_rec(plan):
    return {"event_type": "strategy_evaluation", "evaluation_id": "e1", "symbol": "BTCUSDT", "bar_close_ms": 5,
            "at_ms": None, "raw_technical_results": {"S02_EMA_TREND": {"status": "EVALUATED", "result": "LONG",
                                                                        "timeframe": "15m", "plan": plan}}}


def test_signal_goes_as_photo_and_chart_failure_falls_back_to_text(tmp_path):
    inst = _Inst("S02_EMA_TREND", "BTCUSDT", entry("S02_EMA_TREND"))
    for b in walk(400):
        inst.feed(b, {"pos": None, "t": 0, "warm": False, "tick": 0.01})
    plan = {"direction": "LONG", "entry_ref": 100, "stop": 99, "target_r": 2.0, "frozen": {}}
    plan["chart"] = inst.chart.payload(inst.obj, plan)
    sent = []
    s = _svc(tmp_path, sent)
    s.chart_source = make_source()
    s.on_record(_signal_rec(plan))
    stop = asyncio.Event()
    asyncio.run(s._send_due(stop))
    assert sent and sent[0][0] == "photo" and "SİNYAL OLUŞTU" in sent[0][1] and "bu bir emir değildir" in sent[0][1]
    assert s.counters["charts_sent"] == 1
    # broken source: the message still goes, as text, with the reason; the error is counted and visible
    sent.clear()
    s.chart_source = lambda spec: (_ for _ in ()).throw(RuntimeError("boom"))
    rec = _signal_rec(plan)
    rec["evaluation_id"] = "e2"
    s.on_record(rec)
    asyncio.run(s._send_due(stop))
    assert sent[0][0] == "text" and "Grafik yok" in sent[0][1]
    assert s.counters["chart_errors"] == 1 and s.view()["charts"]["last_error"]
    # charts switched off: plain text, no render
    sent.clear()
    assert s.update_settings({"charts": "no"})[0] == 400
    s.settings["charts"] = False                             # (update_settings also needs a stored token)
    rec["evaluation_id"] = "e3"
    s.on_record(rec)
    asyncio.run(s._send_due(stop))
    assert sent[0][0] == "text" and "Grafik yok" not in sent[0][1]


def test_rejected_signal_is_never_drawn_as_a_position():
    inst = _Inst("S02_EMA_TREND", "BTCUSDT", entry("S02_EMA_TREND"))
    for b in walk(400):
        inst.feed(b, {"pos": None, "t": 0, "warm": False, "tick": 0.01})
    plan = {"direction": "LONG", "entry_ref": 100, "stop": 99, "frozen": {}}
    plan["chart"] = inst.chart.payload(inst.obj, plan)
    n = MSG.classify({"event_type": "risk_decision", "decision": "REJECT", "phase": "SIGNAL", "symbol": "BTCUSDT",
                      "signal_id": "s9", "reason_codes": ["POSITION_LIMIT"], "record_id": "r"}, {"orders": {}, "fills": {}})[0]
    assert n["chart"]["stage"] == "REJECTED" and "position" not in n["chart"]
    import matplotlib.patches as mp
    seen = []
    orig = mp.Rectangle.__init__

    def spy(self, *a, **k):
        seen.append(k.get("facecolor"))
        orig(self, *a, **k)
    mp.Rectangle.__init__ = spy
    try:
        CH.render({"stage": "REJECTED", "plan": plan, "reasons": ["Açık pozisyon sayısı limiti"]})
    finally:
        mp.Rectangle.__init__ = orig
    assert CH.STOP not in seen and CH.TARGET not in seen                  # no risk / reward box


def test_send_photo_multipart_and_token_never_in_errors():
    from notify.telegram import TelegramClient, TelegramError
    tok = "123456789:" + "A" * 35
    got = {}

    def pt(url, body, ctype, timeout):
        got.update(url=url, body=body, ctype=ctype)
        return 200, json.dumps({"ok": True, "result": {"message_id": 1}})
    c = TelegramClient(tok, photo_transport=pt)
    c.send_photo(42, b"\x89PNGdata", "x" * 2000)
    assert got["ctype"].startswith("multipart/form-data; boundary=") and b'name="photo"' in got["body"]
    assert b'name="chat_id"\r\n\r\n42' in got["body"] and b"\x89PNGdata" in got["body"]
    assert ("x" * 1020 + " …").encode() in got["body"] and ("x" * 1021).encode() not in got["body"]

    def bad(url, body, ctype, timeout):
        raise OSError(f"connect failed {url}")
    with pytest.raises(TelegramError) as e:
        TelegramClient(tok, photo_transport=bad).send_photo(1, b"x", "c")
    assert tok not in str(e.value)
