"""BTC/ETH transient data errors: per-symbol scoping (root-cause regression), incident log, gap-fetch retry,
Telegram data-message cooldown.  Synthetic fixtures (tests only)."""
from __future__ import annotations

import asyncio

from data_agent import common as C
from data_agent.assemble import make_ctx
from data_agent.view import symbol_view

from .helpers import BASE, IV, SYM, Feed, drive_bar, prepared_engine

ETH = "ETHUSDT"


def _ready():
    f = Feed()
    eng = prepared_engine(f, BASE - IV, symbols=[SYM, ETH])
    drive_bar(f, eng, BASE, until=BASE + 20_000)
    eng.tick(BASE + 20_001)
    assert eng.health(eng.syms[SYM], BASE + 20_001)["state"] == C.READY
    return f, eng, BASE + 20_002


def _err(f, t, symbol=None, endpoint="/fapi/v1/openInterest"):
    return f.rec("sys.error", {"kind": "source_unavailable", "stage": "source_http", "http_status": 503,
                               "detail": "HTTP 503", "endpoint": endpoint}, t, symbol=symbol)


def test_other_symbol_rest_error_does_not_make_btc_stale():
    """Root cause: a REST failure of ETH / a scanned coin / a symbol-less call used to set ONE engine-wide
    source_error -> SOURCE_UNAVAILABLE -> STALE on every symbol until the next REST answer."""
    f, eng, t = _ready()
    eng.process(_err(f, t, symbol=ETH))
    eng.process(_err(f, t + 1, symbol="SOLUSDT"))                     # a scanner coin not in the engine
    eng.process(_err(f, t + 2, symbol=None, endpoint="/fapi/v1/time"))
    q = eng.health(eng.syms[SYM], t + 3)
    assert C.SOURCE_UNAVAILABLE not in q["reason_codes"] and q["state"] == C.READY
    assert make_ctx(eng, eng.syms[ETH], t + 3)["source_unavailable"]
    assert eng.source_error is not None                                # still visible at engine level
    v = symbol_view(eng, SYM, t + 3)
    assert v["errors"]["source_error"] is None and v["errors"]["engine_source_error"]["endpoint"] == "/fapi/v1/time"


def test_own_rest_error_blocks_with_reason_and_clears_on_answer():
    f, eng, t = _ready()
    eng.process(_err(f, t, symbol=SYM))
    q = eng.health(eng.syms[SYM], t + 1)
    assert q["state"] == C.STALE and C.SOURCE_UNAVAILABLE in q["reason_codes"]
    eng.process(f.rec("rest.openInterest", {"symbol": SYM, "openInterest": "10", "time": t + 2}, t + 2))
    assert eng.syms[SYM].source_error is None


def test_rate_limit_does_not_degrade_symbol_with_healthy_streams():
    f, eng, t = _ready()
    eng.process(f.rec("sys.error", {"kind": "rate_limited", "retry_after_s": 30, "http_status": 429}, t))
    assert C.RATE_LIMITED not in eng.health(eng.syms[SYM], t + 1)["reason_codes"]
    eng.syms[SYM].backfill_done = False                               # now it does wait on REST
    assert C.RATE_LIMITED in eng.health(eng.syms[SYM], t + 2)["reason_codes"]


def test_incident_opens_and_recovers_with_duration_and_counters():
    f, eng, t = _ready()
    eng.process(f.rec("sys.ws_state", {"conn": "market", "state": "down", "detail": "reset"}, t, symbol=None))
    eng.process(_err(f, t + 1, symbol=SYM))
    eng.tick(t + 1_500)                                                # health is evaluated once per second
    inc = eng.incidents_view(t + 5_000, SYM)[0]
    assert inc["status"] == "OPEN" and inc["symbol"] == SYM and inc["interval"] == C.INTERVAL
    assert C.SOURCE_UNAVAILABLE in inc["reasons"] and "WebSocket" in inc["source"]
    assert inc["duration_ms"] == 5_000 - 1_500
    assert not [x for x in eng.incidents_view(t + 5_000, ETH)], "ETH had no READY state: no incident"
    eng.process(f.rec("sys.ws_state", {"conn": "market", "state": "up"}, t + 9_000, symbol=None))
    eng.process(f.rec("rest.openInterest", {"symbol": SYM, "openInterest": "10", "time": t + 9_001}, t + 9_001))
    drive_bar(f, eng, t + 9_002, until=t + 12_000)
    eng.tick(t + 13_500)
    assert eng.health(eng.syms[SYM], t + 13_500)["state"] == C.READY
    inc = eng.incidents_view(t + 14_000, SYM)[0]
    if True:
        assert inc["status"] == "RECOVERED" and inc["end_ms"] is not None
        assert inc["duration_ms"] == inc["end_ms"] - inc["start_ms"]
        assert inc["rest_retries"] == 1 and inc["ws_reconnects"] == 1
        assert not any(k.startswith("_") for k in inc)


def test_failed_gap_fetch_is_retried_and_bar_can_be_requested_again(monkeypatch):
    from data_agent import runner as R
    from data_agent.config import load_config
    calls = []

    class Fake(R.LiveRunner):
        def __init__(self):
            self.cfg = load_config(None, {"symbols": [SYM]})
            self.stop = asyncio.Event()
            from data_agent.engine import Engine
            self.engine = Engine(self.cfg, "LIVE")
            self.inflight = {"k1"}

        async def call(self, channel, path, params=None, symbol=None, weight=1, group=None, meta=None):
            calls.append(meta["attempt"])
            return False

    async def no_sleep(*_):
        return None
    monkeypatch.setattr(R.asyncio, "sleep", no_sleep)
    r = Fake()
    st = r.engine.syms[SYM]
    st.gap_requested.add(BASE)
    asyncio.run(r._run_action({"kind": "fetch_klines", "symbol": SYM, "start": BASE, "end": BASE}, "k1"))
    assert calls == list(range(1, R.KLINE_RETRIES + 1))               # bounded
    assert BASE not in st.gap_requested                                # re-requested by the engine later


def test_telegram_data_alerts_have_cooldown(tmp_path):
    from notify import service as NS
    n = NS.NotifyService(str(tmp_path))
    n.settings["enabled"] = True
    sent = []
    n._enqueue = lambda m: sent.append(m["event_id"])                  # capture instead of Telegram
    w = NS.DATA_WINDOW_MS

    def flap(t):
        n._data_quality({"symbol": SYM, "to": "STALE", "at_ms": t})
        n._flush_data(t + w)
        n._data_quality({"symbol": SYM, "to": "READY", "at_ms": t + w + 1})
        n._flush_data(t + 2 * w + 1)
    t0 = 1_000_000
    flap(t0)
    assert [x.split(":")[1] for x in sent] == ["bad", "ok"]
    flap(t0 + 5 * 60_000)                                               # flapping again 5 min later: silent
    assert len(sent) == 2 and n.dq["suppressed"] == 1
    flap(t0 + NS.DATA_COOLDOWN_MS + 3 * w)                             # after the cooldown: one more pair
    assert [x.split(":")[1] for x in sent] == ["bad", "ok", "bad", "ok"]
