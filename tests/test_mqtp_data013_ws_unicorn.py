"""MQTP DATA-013 (in progress - WS ingestion library migration, see data_agent/ws_unicorn.py docstring for scope
and status): hermetic tests against a FAKE unicorn-binance-websocket-api manager (no real network - this suite
must never try to reach Binance). These only prove the adapter's own logic (stream construction, data/signal
pump, sys.ws_state shape, cleanup); they are NOT a substitute for a real Binance Futures testnet run."""
import asyncio
from types import SimpleNamespace

import pytest

from data_agent import ws_unicorn as wu


class FakeManager:
    """Stands in for BinanceWebSocketApiManager. Records create_stream() calls and lets a test script frames /
    signals onto named buffers for the adapter to pop."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.streams = []            # list of create_stream kwargs, in call order
        self.buffers = {}            # stream_buffer_name -> list[str] (FIFO, pop from front)
        self.signals = []            # list[dict], pop from front
        self.stopped = []            # stream_ids passed to stop_stream
        self.subs = []               # (stream_id, channels, markets) passed to subscribe_to_stream
        self.unsubs = []             # same, for unsubscribe_from_stream

    def create_stream(self, **kw):
        sid = f"sid{len(self.streams)}"
        self.streams.append(kw)
        self.buffers.setdefault(kw.get("stream_buffer_name"), [])
        return sid

    def pop_stream_data_from_stream_buffer(self, stream_buffer_name=None, mode="FIFO"):
        buf = self.buffers.get(stream_buffer_name)
        if not buf:
            return False
        return buf.pop(0)

    def pop_stream_signal_from_stream_signal_buffer(self):
        if not self.signals:
            return False
        return self.signals.pop(0)

    def stop_stream(self, stream_id, delete_listen_key=True):
        self.stopped.append(stream_id)

    def subscribe_to_stream(self, stream_id=None, channels=None, markets=None):
        self.subs.append((stream_id, channels, markets))
        return True

    def unsubscribe_from_stream(self, stream_id=None, channels=None, markets=None):
        self.unsubs.append((stream_id, channels, markets))
        return True


class FakeSink:
    def __init__(self):
        self.msgs = []
        self.sys_recs = []
        self.counters = {}
        self._env = "BINANCE_DEMO"
        self._last_msg_ms = None

    async def sys(self, channel, payload):
        self.sys_recs.append((channel, payload))

    async def msg(self, text, t):
        self.msgs.append(text)
        self._last_msg_ms = t

    def inc(self, metric, n=1):
        self.counters[metric] = self.counters.get(metric, 0) + n

    def gauge(self, metric, value):
        pass

    def source_env(self):
        return self._env

    def last_msg_ms(self):
        return self._last_msg_ms


@pytest.fixture(autouse=True)
def fake_factory():
    wu.set_manager_factory(lambda: FakeManager)
    yield
    wu.reset_managers()
    wu.set_manager_factory(None)


def test_split_channels_markets_reconstructs_the_cross_product():
    streams = ["btcusdt@kline_1h", "btcusdt@aggTrade", "btcusdt@markPrice@1s",
               "ethusdt@kline_1h", "ethusdt@aggTrade", "ethusdt@markPrice@1s",
               "!forceOrder@arr"]
    channels, markets, specials = wu.split_channels_markets(streams)
    assert channels == ["kline_1h", "aggTrade", "markPrice@1s"]
    assert markets == ["btcusdt", "ethusdt"]
    assert specials == ["!forceOrder@arr"]
    # cross-product must reconstruct exactly the original (minus the special), not a superset
    rebuilt = {f"{m}@{c}" for m in markets for c in channels}
    assert rebuilt == set(streams) - set(specials)


def test_market_and_public_connections_share_one_manager_no_url_override():
    """23.12.2026 real-testnet probe (tools/verify_unicorn_ws.py): two separate managers, each with
    websocket_base_uri forced to our own market/public split URL, silently starved the 'market' connection (0 real
    messages in 30s while 'public' got hundreds). One shared manager with NO websocket_base_uri override fixed it.
    Lock in: (a) market/public share the same manager instance, (b) create_stream calls never receive
    websocket_base_uri."""
    sink = FakeSink()
    stop = asyncio.Event()
    stop.set()
    asyncio.run(wu.run_ws_session("scan1-market", "wss://fstream.binance.com/market",
                                  ["btcusdt@aggTrade"], None, sink, stop))
    asyncio.run(wu.run_ws_session("scan1-public", "wss://fstream.binance.com/public",
                                  ["btcusdt@bookTicker"], None, sink, stop))
    assert len(wu._managers) == 1
    mgr = next(iter(wu._managers.values()))
    assert "websocket_base_uri" not in mgr.kwargs
    assert len(mgr.streams) == 2                    # both connections' create_stream calls landed on it


def test_testnet_flag_follows_source_environment_not_live_string():
    """market_data.source_environment is 'MAINNET_PUBLIC' or 'BINANCE_DEMO' (never 'LIVE') - get this wrong and a
    real mainnet market-data connection silently points at the futures testnet exchange instead."""
    sink = FakeSink()
    sink._env = "MAINNET_PUBLIC"
    stop = asyncio.Event()
    stop.set()                                       # exit the loop immediately after setup
    asyncio.run(wu.run_ws_session("scan1-market", "wss://fstream.binance.com/market",
                                  ["btcusdt@aggTrade"], None, sink, stop))
    mgr = next(iter(wu._managers.values()))
    assert mgr.kwargs["exchange"] == "binance.com-futures"       # NOT ...-testnet


def test_create_stream_called_once_per_category_with_matching_buffer_names():
    sink = FakeSink()
    stop = asyncio.Event()
    stop.set()
    streams = ["btcusdt@kline_1h", "btcusdt@aggTrade", "ethusdt@kline_1h", "ethusdt@aggTrade",
               "!forceOrder@arr"]
    asyncio.run(wu.run_ws_session("scan1-market", "wss://fstream.binance.com/market", streams, None, sink, stop))
    mgr = next(iter(wu._managers.values()))
    assert len(mgr.streams) == 2                                 # one for the symbol channels, one for the special
    main = mgr.streams[0]
    assert set(main["channels"]) == {"kline_1h", "aggTrade"}
    assert set(main["markets"]) == {"btcusdt", "ethusdt"}
    assert main["stream_buffer_name"] == "scan1-market"
    special = mgr.streams[1]
    assert special["channels"] == ["!forceOrder@arr"] and special["markets"] is None


def test_up_record_emitted_then_frames_flow_to_sink_until_stop():
    sink = FakeSink()
    stop = asyncio.Event()

    async def scenario():
        task = asyncio.create_task(wu.run_ws_session("scan1-market", "wss://fstream.binance.com/market",
                                                      ["btcusdt@aggTrade"], None, sink, stop))
        await asyncio.sleep(0)                                    # let create_stream + the 'up' record happen
        mgr = next(iter(wu._managers.values()))
        mgr.buffers["scan1-market"].append('{"stream":"btcusdt@aggTrade","data":{"e":"aggTrade"}}')
        await asyncio.sleep(0.03)
        stop.set()
        await asyncio.wait_for(task, timeout=1)

    asyncio.run(scenario())
    kinds = [c for c, _ in sink.sys_recs]
    assert kinds[0] == "sys.ws_state" and sink.sys_recs[0][1]["state"] == "up"
    assert sink.msgs == ['{"stream":"btcusdt@aggTrade","data":{"e":"aggTrade"}}']
    assert kinds[-1] == "sys.ws_state" and sink.sys_recs[-1][1]["state"] == "down"
    mgr = next(iter(wu._managers.values()))
    assert mgr.stopped == ["sid0"]                                # cleaned up on exit


def test_stream_unrepairable_signal_ends_the_session_as_down():
    sink = FakeSink()
    stop = asyncio.Event()

    async def scenario():
        task = asyncio.create_task(wu.run_ws_session("scan1-public", "wss://fstream.binance.com/public",
                                                      ["btcusdt@bookTicker"], None, sink, stop))
        await asyncio.sleep(0)
        mgr = next(iter(wu._managers.values()))
        mgr.signals.append({"type": wu.STREAM_UNREPAIRABLE, "stream_id": "sid0"})
        await asyncio.wait_for(task, timeout=1)

    asyncio.run(scenario())
    down = [p for c, p in sink.sys_recs if c == "sys.ws_state" and p["state"] == "down"]
    assert len(down) == 1
    assert down[0]["diag"]["stage"] == "unrepairable"
    # the task ended on its own (no stop.set() needed) - the caller's per-name supervisor sees the task finish
    # and can restart it; it is never a silent, invisible death the way the old bug class was.


def test_data003_add_remove_on_the_control_queue_calls_subscribe_and_unsubscribe():
    sink = FakeSink()
    stop = asyncio.Event()
    control = asyncio.Queue()

    async def scenario():
        task = asyncio.create_task(wu.run_ws_session("scan1-market", "wss://fstream.binance.com/market",
                                                      ["btcusdt@kline_1h", "btcusdt@aggTrade"], None, sink, stop,
                                                      control))
        await asyncio.sleep(0)                                   # let create_stream + ctl_task start
        control.put_nowait(("UNSUBSCRIBE", ["btcusdt@kline_1h", "btcusdt@aggTrade"]))
        control.put_nowait(("SUBSCRIBE", ["ethusdt@kline_1h", "ethusdt@aggTrade"]))
        await asyncio.sleep(0.6)                                  # 2 chunks * SUB_MIN_GAP_S(0.25s) + margin
        stop.set()
        await asyncio.wait_for(task, timeout=1)

    asyncio.run(scenario())
    mgr = next(iter(wu._managers.values()))
    assert len(mgr.unsubs) == 1
    sid, chans, markts = mgr.unsubs[0]
    assert sid == "sid0" and set(chans) == {"kline_1h", "aggTrade"} and markts == ["btcusdt"]
    assert len(mgr.subs) == 1
    sid, chans, markts = mgr.subs[0]
    assert sid == "sid0" and set(chans) == {"kline_1h", "aggTrade"} and markts == ["ethusdt"]
    subs_recs = [p for c, p in sink.sys_recs if c == "sys.ws_subscription"]
    assert [r["method"] for r in subs_recs] == ["UNSUBSCRIBE", "SUBSCRIBE"]
    assert set(subs_recs[1]["streams"]) == {"ethusdt@kline_1h", "ethusdt@aggTrade"}


def test_data003_control_task_is_cancelled_cleanly_on_stop():
    sink = FakeSink()
    stop = asyncio.Event()
    control = asyncio.Queue()

    async def scenario():
        task = asyncio.create_task(wu.run_ws_session("scan1-market", "wss://fstream.binance.com/market",
                                                      ["btcusdt@aggTrade"], None, sink, stop, control))
        await asyncio.sleep(0)
        stop.set()
        await asyncio.wait_for(task, timeout=1)                 # must not hang waiting on the control task

    asyncio.run(scenario())


def test_proactive_reconnect_renews_before_the_24h_cutoff_with_jitter():
    """Ported from runner.py rather than trusted to the library (see ws_unicorn.py docstring): the session must
    tear down and recreate its own streams on the SAME manager before w.proactive_reconnect_s elapses, emitting a
    down('proactive reconnect...')/up pair so health/incident views don't mistake it for a real outage."""
    sink = FakeSink()
    stop = asyncio.Event()
    w = SimpleNamespace(proactive_reconnect_s=0.05, proactive_reconnect_jitter_s=0)

    async def scenario():
        task = asyncio.create_task(wu.run_ws_session("scan1-market", "wss://fstream.binance.com/market",
                                                      ["btcusdt@aggTrade"], w, sink, stop))
        await asyncio.sleep(0.2)                                 # several multiples of proactive_reconnect_s
        stop.set()
        await asyncio.wait_for(task, timeout=1)

    asyncio.run(scenario())
    mgr = next(iter(wu._managers.values()))
    assert len(mgr.streams) >= 2                                 # at least one renewal happened
    states = [p for c, p in sink.sys_recs if c == "sys.ws_state"]
    reasons = [p["state"] for p in states]
    assert "down" in reasons[:-1]                                 # a proactive down/up pair before the final stop
    proactive = [p for p in states if p.get("detail") == "proactive reconnect before the 24h connection limit"]
    assert len(proactive) >= 1
    assert proactive[0]["diag"]["stage"] == "proactive_reconnect"
    # old stream_ids must have been stopped (not just abandoned) before the new ones were created
    assert len(mgr.stopped) >= 1


def test_subscription_error_frame_is_reported_and_does_not_crash_the_loop():
    sink = FakeSink()
    stop = asyncio.Event()

    async def scenario():
        task = asyncio.create_task(wu.run_ws_session("scan1-market", "wss://fstream.binance.com/market",
                                                      ["btcusdt@aggTrade"], None, sink, stop))
        await asyncio.sleep(0)
        mgr = next(iter(wu._managers.values()))
        mgr.buffers["scan1-market"].append('{"error": {"code": -1121, "msg": "Invalid symbol."}}')
        await asyncio.sleep(0.03)
        stop.set()
        await asyncio.wait_for(task, timeout=1)

    asyncio.run(scenario())
    errs = [p for c, p in sink.sys_recs if c == "sys.error"]
    assert len(errs) == 1 and errs[0]["kind"] == "ws_subscription_error"
    assert sink.msgs == []                                        # the malformed/error frame never reaches ws_to_rec
