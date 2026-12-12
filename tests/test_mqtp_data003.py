"""MQTP DATA-003: tarama coin seti canlı bağlantıda güncellenir (yeniden bağlanmadan), kenardaki coin için
histerezis, SUBSCRIBE/UNSUBSCRIBE hız sınırı, ağ süreci komutu ve sağlık listesi."""
import asyncio
import json
from types import SimpleNamespace

from data_agent import runner as RN
from memobot.scan import ScanManager
from strategy_agent.suite.settings import SettingsStore

from .test_scan import UNI, _Runner


class _LiveRunner(_Runner):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.updates = []

    def ws_update(self, name, add, remove):
        self.updates.append((name, tuple(add), tuple(remove)))
        return True


def test_apply_stream_update_in_place():
    lst = ["a", "b", "c"]
    assert RN.apply_stream_update(lst, ["d", "a", "d"], ["b", "x"]) == (["d"], ["b"])
    assert lst == ["a", "c", "d"]


def test_changed_group_is_updated_live_not_restarted():
    async def go():
        st = SettingsStore(None, ("BTCUSDT", "ETHUSDT"), universe=lambda: UNI)
        st.update("S04_DONCHIAN", {"symbols": ["SOLUSDT"]})
        r = _LiveRunner(st, UNI)
        m = ScanManager(r)
        assert await m.apply()
        await asyncio.sleep(0)
        assert sorted(n for n, _ in r.ws) == ["scan1-market", "scan1-public"]
        st.update("S04_DONCHIAN", {"symbols": ["SOLUSDT", "XRPUSDT"]})       # same group (2 per connection)
        assert await m.apply()
        await asyncio.sleep(0)
        assert len(r.ws) == 2                                                 # no new connection opened
        up = dict((n, (a, rm)) for n, a, rm in r.updates)
        assert up["scan1-public"] == (("xrpusdt@bookTicker", "xrpusdt@depth@500ms"), ())
        assert "xrpusdt@kline_15m" in up["scan1-market"][0] and up["scan1-market"][1] == ()
        assert m.live_updates == 2 and r.engine.syms["XRPUSDT"].scan_active
        r.updates.clear()
        st.update("S04_DONCHIAN", {"symbols": ["XRPUSDT"]})                  # strategy de-selection: removed at once
        assert await m.apply()
        assert dict((n, rm) for n, _a, rm in r.updates)["scan1-public"] == ("solusdt@bookTicker", "solusdt@depth@500ms")
        assert not r.engine.syms["SOLUSDT"].scan_active and len(r.ws) == 2
        m.stop()
        await asyncio.gather(*m.tasks.values(), return_exceptions=True)
    asyncio.new_event_loop().run_until_complete(go())


def test_edge_coin_kept_for_grace_then_removed(monkeypatch):
    import memobot.scan as S
    clock = [1_000_000]
    monkeypatch.setattr(S, "now_ms", lambda: clock[0])

    async def go():
        uni = set(UNI)
        st = SettingsStore(None, ("BTCUSDT", "ETHUSDT"), universe=lambda: uni)
        st.update("S04_DONCHIAN", {"symbols": ["SOLUSDT", "XRPUSDT"]})
        r = _LiveRunner(st, uni)
        r.market.uni = uni
        r.cfg.scanner.remove_grace_s = 900
        m = ScanManager(r)
        await m.apply()
        assert m.active == ["SOLUSDT", "XRPUSDT"]
        uni.discard("XRPUSDT")                                               # fell out of the top list
        clock[0] += 300_000
        assert not await m.apply()                                           # kept (grace)
        assert "XRPUSDT" in m.active
        uni.add("XRPUSDT")                                                   # back in: grace resets
        clock[0] += 300_000
        await m.apply()
        assert "XRPUSDT" not in m.missing_since
        uni.discard("XRPUSDT")
        clock[0] += 300_000
        await m.apply()
        clock[0] += 901_000
        assert await m.apply()                                               # grace over: removed
        assert m.active == ["SOLUSDT"] and m.excluded["XRPUSDT"] == "NOT_IN_CURRENT_TOP100"
        m.stop()
        await asyncio.gather(*m.tasks.values(), return_exceptions=True)
    asyncio.new_event_loop().run_until_complete(go())


def test_control_sender_rate_and_chunks(monkeypatch):
    sent, recs, gaps = [], [], []
    real_sleep = asyncio.sleep

    class WS:
        async def send_text(self, s):
            sent.append(json.loads(s))

    class Sink:
        def inc(self, *a):
            pass

        async def sys(self, ch, p):
            recs.append(p)

    async def go():
        async def spy(s):
            gaps.append(s)
            await real_sleep(0)
        monkeypatch.setattr(RN.asyncio, "sleep", spy)
        q = asyncio.Queue()
        q.put_nowait(("SUBSCRIBE", [f"s{i}" for i in range(250)]))
        q.put_nowait(("UNSUBSCRIBE", ["a"]))
        t = asyncio.ensure_future(RN._control_sender(WS(), q, Sink(), "scan1-public"))
        for _ in range(50):
            await real_sleep(0)
        t.cancel()
    asyncio.run(go())
    assert [x["method"] for x in sent] == ["SUBSCRIBE"] * 3 + ["UNSUBSCRIBE"]
    assert [len(x["params"]) for x in sent] == [100, 100, 50, 1] and [x["id"] for x in sent] == [1, 2, 3, 4]
    assert gaps[:4] == [RN.SUB_MIN_GAP_S] * 4 and RN.SUB_MIN_GAP_S >= 0.1        # <= 10 control msgs / s
    assert recs[0]["conn"] == "scan1-public" and recs[0]["method"] == "SUBSCRIBE"


def test_feed_worker_update_command():
    from data_agent import feedproc as F
    w = SimpleNamespace(live={"scan1-public": (["a@x"], asyncio.Queue())})

    async def go():
        F._Worker._command(w, ("update", "scan1-public", ["b@x"], ["a@x"]))
        lst, q = w.live["scan1-public"]
        assert lst == ["b@x"]
        assert [q.get_nowait(), q.get_nowait()] == [("UNSUBSCRIBE", ["a@x"]), ("SUBSCRIBE", ["b@x"])]
    asyncio.run(go())


def test_feed_process_update_keeps_list_for_restart():
    from data_agent import feedproc as F
    fp = SimpleNamespace(active={"scan1-market": (object(), "wss://x", ["a"])}, sent=[])
    fp._send = lambda c: fp.sent.append(c)
    assert F.FeedProcess.update(fp, "scan1-market", ["b"], ["a"])
    assert fp.active["scan1-market"][2] == ["b"] and fp.sent == [("update", "scan1-market", ["b"], ["a"])]
    assert not F.FeedProcess.update(fp, "scan9-market", ["b"], [])


def test_inactive_coins_not_reported_not_ready():
    from memobot import metrics_view as V
    rows = [{"symbol": "AUSDT", "active": False, "health": {"state": "STALE"}, "bars_behind": 3},
            {"symbol": "BUSDT", "active": True, "health": {"state": "STALE"}, "bars_behind": 0}]
    on = [r for r in rows if r.get("active", True)]
    assert [r["symbol"] for r in on] == ["BUSDT"]
    assert "on = [r for r in rows if r.get(\"active\", True)]" in open(V.__file__, encoding="utf-8").read()


def test_session_sends_control_on_live_connection_and_drains_stale_on_connect(monkeypatch):
    sent = []

    class WS:
        def __init__(self, url, *a):
            self.url, self.reader = url, None

        async def connect(self):
            pass

        async def recv(self):
            await asyncio.sleep(3600)

        async def send_text(self, s):
            sent.append(json.loads(s))

        async def close(self):
            pass

    class Sink:
        def __init__(self):
            self.recs = []

        async def sys(self, kind, p):
            self.recs.append((kind, p))

        def sys_now(self, kind, p):
            self.recs.append((kind, p))

        def source_env(self):
            return "x"

        def inc(self, *a):
            pass

        def gauge(self, *a):
            pass

        def last_msg_ms(self):
            return None
    monkeypatch.setattr(RN, "WSClient", WS)
    monkeypatch.setattr(RN, "SUB_MIN_GAP_S", 0)
    w = SimpleNamespace(max_message_bytes=1, proactive_reconnect_s=86000, proactive_reconnect_jitter_s=0,
                        backoff_initial_s=1, stall_timeout_s=3600)

    async def go():
        lst, ctl = ["a@x"], asyncio.Queue()
        ctl.put_nowait(("SUBSCRIBE", ["stale@x"]))           # queued while disconnected: URL covers it -> dropped
        t = asyncio.ensure_future(RN.run_ws_session("scan1-public", "wss://h", lst, w, Sink(), asyncio.Event(), ctl))
        await asyncio.sleep(0.01)
        ad, rm = RN.apply_stream_update(lst, ["b@x"], [])
        ctl.put_nowait(("SUBSCRIBE", ad))
        await asyncio.sleep(0.01)
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
    asyncio.run(go())
    assert sent == [{"method": "SUBSCRIBE", "params": ["b@x"], "id": 1}]


def test_local_ws_update_registry():
    from data_agent.runner import LiveRunner
    q = asyncio.Queue()
    r = SimpleNamespace(feed=None, _ws_live={"scan1-market": (object(), ["a"], q)})
    assert LiveRunner.ws_update(r, "scan1-market", ["b"], ["a"])
    assert r._ws_live["scan1-market"][1] == ["b"]
    assert [q.get_nowait(), q.get_nowait()] == [("UNSUBSCRIBE", ["a"]), ("SUBSCRIBE", ["b"])]
    assert not LiveRunner.ws_update(r, "scan2-market", ["b"], [])
