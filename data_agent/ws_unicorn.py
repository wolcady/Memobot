"""MQTP DATA-013 (in progress, NOT yet wired into production - DATA-012 is the unrelated, already-shipped health
panel ticket; this is a new number to avoid confusing the two): WS ingestion for Binance USD-M Futures via the
``unicorn-binance-websocket-api`` library, in place of the hand-rolled RFC 6455 client in ``ws.py`` +
``runner.run_ws_session``'s connection/reconnect loop.

Why: 22-23.12.2026 found that ``run_ws_session`` could die silently on an exception outside its narrow
except-clause list (fixed separately, see runner.py), and that nothing supervises these asyncio tasks at all -
a connection that goes down for any reason not already anticipated just stays down forever, invisibly, until a
full process restart.  A actively-maintained, Binance-specific library that already solves "many symbols across
several multiplexed connections, Binance USD-M Futures testnet, 100% auto-reconnect, and an explicit
unrecoverable-stream signal (instead of silent death)" removes a whole class of these bugs - we do not have to
re-discover and patch each one ourselves.

Status of this module: the core data path (connect, feed raw frames into the existing ``sink``, translate
connect/disconnect into the existing ``sys.ws_state`` record shape) AND DATA-003 (live subscribe/unsubscribe
without a reconnect) are implemented and unit-tested against a FAKE manager (no real network - this sandbox
cannot reach Binance).  NOT yet implemented/verified: DATA-008 connect-rate budgeting (the library may already
throttle its own reconnect attempts - needs checking against real behaviour, not just docs), the 24h
proactive-reconnect jitter (the library's own session-renewal timing needs checking against Binance's limit
before deciding whether runner.py's jitter is still needed on top of it).  Until those are settled and the whole
thing is validated against a REAL Binance Futures testnet connection (which only the target machine can do),
this module is not wired into workerproc.py / feedproc.py / runner.py and must not be treated as a drop-in
replacement yet.

Public entry point mirrors ``runner.run_ws_session``'s signature so the swap-in, when ready, touches only an
import: ``run_ws_session(name, base, streams, w, sink, stop, control=None)``.
"""
from __future__ import annotations

import asyncio
import time

STREAM_UNREPAIRABLE = "STREAM_UNREPAIRABLE"  # the library's own signal name for a stream it has given up on

SUB_CHUNK = 100            # streams per SUBSCRIBE / UNSUBSCRIBE call (matches runner.py's existing limit)
SUB_MIN_GAP_S = 0.25       # <= 4 control calls / s (Binance: <= 10 incoming messages / s per connection)


def now_ms() -> int:
    return int(time.time() * 1000)


# ---------------------------------------------------------------------------------------------- manager lifecycle
_manager_factory = None   # set to the real BinanceWebSocketApiManager class on first use; tests inject a fake
_managers: dict[str, object] = {}   # "testnet"/"live" -> one shared manager per process (each name is its own
                                     # create_stream() call on it - own underlying connection, shared supervision)


def _default_factory():
    from unicorn_binance_websocket_api.manager import BinanceWebSocketApiManager
    return BinanceWebSocketApiManager


def set_manager_factory(factory) -> None:
    """Tests (and, later, process start-up) call this to control which manager class is built.  ``factory()``
    must return a class (or callable) with the same constructor signature as BinanceWebSocketApiManager."""
    global _manager_factory
    _manager_factory = factory
    _managers.clear()


def _get_manager(testnet: bool):
    """ONE shared manager per (process, environment) - NOT one per ``base`` URL.  23.12.2026: a real-testnet probe
    (tools/verify_unicorn_ws.py) found that creating a SEPARATE manager per base URL, each with
    ``websocket_base_uri`` forced to our own market/public split, silently starved the "market" connection
    (kline/aggTrade/markPrice): over 30s it received only its subscribe ack, zero real messages, while "public"
    (bookTicker/depth) worked fine on its own separate manager.  Dropping the websocket_base_uri override and
    using ONE manager for both streams fixed it immediately (575 market + 589 public messages, 0 errors) - the
    library already knows Binance's own market/public channel routing (it is Binance-specific), and overriding it
    per-manager broke something between the two concurrent manager instances.  So ``base`` (the config's
    market_url/public_url) is NOT passed to the library at all anymore; it is kept only as a label."""
    global _manager_factory
    if _manager_factory is None:
        _manager_factory = _default_factory
    key = "testnet" if testnet else "live"
    mgr = _managers.get(key)
    if mgr is None:
        cls = _manager_factory()
        mgr = cls(exchange="binance.com-futures-testnet" if testnet else "binance.com-futures",
                  output_default="raw_data", high_performance=True, enable_stream_signal_buffer=True)
        _managers[key] = mgr
    return mgr


def reset_managers() -> None:
    """Tests only: drop cached manager instances between cases."""
    _managers.clear()


# ---------------------------------------------------------------------------------------------- stream shape
def split_channels_markets(streams: list[str]) -> tuple[list[str], list[str], list[str]]:
    """Our stream lists (data_agent.runner.LiveRunner.streams / memobot.scan) are pre-combined 'symbol@channel'
    strings, built from a uniform channel set applied to every symbol (verified: runner.py's core streams() and
    scan.py's scan-group streams both loop one fixed channel list per symbol - never an asymmetric mix), plus at
    most a handful of symbol-less special streams such as '!forceOrder@arr' (all-market liquidations).  Splitting
    into (channels, markets) for create_stream's cross-join and handling specials separately exactly reconstructs
    the original stream set - it is not a lossy approximation of it."""
    channels, markets, specials = [], [], []
    seen_c, seen_m = set(), set()
    for s in streams:
        if s.startswith("!"):
            specials.append(s)
            continue
        market, sep, channel = s.partition("@")
        if not sep:
            specials.append(s)
            continue
        if channel not in seen_c:
            seen_c.add(channel)
            channels.append(channel)
        if market not in seen_m:
            seen_m.add(market)
            markets.append(market)
    return channels, markets, specials


# ---------------------------------------------------------------------------------------------- session
async def run_ws_session(name: str, base: str, streams: list[str], w, sink, stop,
                         control: "asyncio.Queue | None" = None) -> None:
    """Same contract as runner.run_ws_session: runs until ``stop`` is set or the task is cancelled, feeding frames
    to ``sink.msg(text, recv_ms)`` and connection state to ``sink.sys('sys.ws_state', {...})`` in the same shape
    the rest of the system (incident tracking, health checks, UI) already expects.  Unlike the hand-rolled client,
    reconnection itself is the library's job - this function's loop is only: create the stream once, then poll the
    library's own asyncio queue for frames and for stream signals (up / down / unrepairable) until told to stop."""
    # market_data.source_environment is "MAINNET_PUBLIC" or "BINANCE_DEMO" (data_agent/config.py ENV_HOSTS) - this
    # is the MARKET-DATA source, independent of market_data.order_environment (where orders execute).  Production
    # today reads market data from MAINNET_PUBLIC while routing orders to BINANCE_DEMO (allow_cross_environment),
    # so this must NOT be inferred as "anything other than LIVE" - that would have silently pointed a real
    # mainnet-market-data connection at the futures testnet exchange.
    testnet = sink.source_env() == "BINANCE_DEMO"
    mgr = _get_manager(testnet)
    channels, markets, specials = split_channels_markets(streams)
    stream_ids, buffer_names, main_stream_id = [], [], None
    if channels and markets:
        bn = name
        main_stream_id = mgr.create_stream(channels=channels, markets=markets, stream_label=name,
                                           stream_buffer_name=bn)
        stream_ids.append(main_stream_id)
        buffer_names.append(bn)
    for s in specials:
        # a special like '!forceOrder@arr' (all-market liquidations) is itself the WHOLE literal stream name, not
        # a market+channel pair to split - Binance has no symbol component for it, so markets stays unset.
        bn = f"{name}:{s}"
        stream_ids.append(mgr.create_stream(channels=[s], markets=None, stream_label=bn, stream_buffer_name=bn))
        buffer_names.append(bn)
    sink.inc(f"ws.connects.{'scan' if name.startswith('scan') else name}")
    sink.inc(f"ws.conn.{name}.connects")
    await sink.sys("sys.ws_state", {"conn": name, "state": "up", "url": base, "streams": len(streams),
                                    "source_env": sink.source_env()})
    connected = True
    # DATA-003: unlike the hand-rolled client, the manager's own reconnects are invisible to us (no per-connection
    # "now send the matching SUBSCRIBE/UNSUBSCRIBE" moment) - there is also no need for one: subscribe_to_stream /
    # unsubscribe_from_stream act on the stream_id itself and the library is expected to re-apply the then-current
    # subscription set on every reconnect on its own.  So this task just runs for the whole session lifetime,
    # draining `control` as updates arrive, instead of being recreated once per connect like _control_sender was.
    ctl_task = (asyncio.ensure_future(_drain_control(name, mgr, main_stream_id, control, sink))
                if control is not None and main_stream_id is not None else None)
    try:
        while not stop.is_set():
            sig = mgr.pop_stream_signal_from_stream_signal_buffer()
            if sig:
                down = await _handle_signal(name, sig, sink)
                if down:
                    connected = False
                    break
                continue
            got_any = False
            for bn in buffer_names:
                data = mgr.pop_stream_data_from_stream_buffer(stream_buffer_name=bn)
                if data is False or data is None:
                    continue
                got_any = True
                if data.startswith('{"error"'):
                    await sink.sys("sys.error", {"kind": "ws_subscription_error", "conn": name, "detail": data[:300]})
                    continue
                await sink.msg(data, now_ms())
            if not got_any:
                await asyncio.sleep(0.01)
    finally:
        if ctl_task is not None:
            ctl_task.cancel()
            try:
                await ctl_task
            except (asyncio.CancelledError, Exception):      # noqa: BLE001 - never block shutdown on cleanup
                pass
        for sid in stream_ids:
            try:
                mgr.stop_stream(sid)
            except Exception:                        # noqa: BLE001 - best-effort cleanup, never block shutdown on it
                pass
        if connected:
            sink.inc(f"ws.disconnects.{'scan' if name.startswith('scan') else name}")
            sink.inc(f"ws.conn.{name}.disconnects")
            await sink.sys("sys.ws_state", {"conn": name, "state": "down", "detail": "stopped",
                                            "diag": {"stage": "stopped"}, "was_connected": True,
                                            "last_msg_ms": sink.last_msg_ms()})


async def _drain_control(name: str, mgr, stream_id, control: "asyncio.Queue", sink) -> None:
    """DATA-003: consume (method, params) tuples put on ``control`` by the caller (apply_stream_update already
    mutated the shared ``streams`` list in place; these tuples are just the matching SUBSCRIBE/UNSUBSCRIBE calls
    to make on the live stream).  ``params`` is a list of the same pre-combined 'symbol@channel' strings as
    ``streams`` itself, so the same split_channels_markets reconstructs (channels, markets) for the library call.
    Chunked and rate-limited exactly as runner.py's _control_sender was, and emits the same sys.ws_subscription
    record shape so anything downstream watching it (health/incident views) keeps working unchanged."""
    mid = 0

    async def send(chans, markts):
        nonlocal mid
        mid += 1
        call = mgr.subscribe_to_stream if method == "SUBSCRIBE" else mgr.unsubscribe_from_stream
        call(stream_id=stream_id, channels=chans, markets=markts)
        sink.inc(f"ws.control.{method.lower()}")
        sent = [f"{m}@{c}" for m in markts for c in chans] if markts else list(chans)
        await sink.sys("sys.ws_subscription", {"conn": name, "method": method, "streams": sent, "id": mid})
        await asyncio.sleep(SUB_MIN_GAP_S)

    while True:
        method, params = await control.get()
        channels, markets, specials = split_channels_markets(list(params))
        if channels and markets:
            for i in range(0, len(markets), SUB_CHUNK):          # chunk by market: channel set per call is small
                await send(channels, markets[i:i + SUB_CHUNK])   # and fixed (same reasoning as split_channels_markets)
        for s in specials:
            await send([s], None)


async def _handle_signal(name, sig, sink) -> bool:
    """Returns True when the connection is considered down and run_ws_session should stop polling it (the caller
    that owns this task - the per-name supervisor - is responsible for noticing the task ended and restarting it;
    unlike before, that end is never silent: it is always preceded by this sys.ws_state 'down' record)."""
    kind = sig.get("type") if isinstance(sig, dict) else None
    if kind == STREAM_UNREPAIRABLE:
        await sink.sys("sys.ws_state", {"conn": name, "state": "down",
                                        "detail": "unicorn-binance-websocket-api: stream unrepairable",
                                        "diag": {"stage": "unrepairable", "detail": str(sig)[:300]},
                                        "was_connected": True, "last_msg_ms": sink.last_msg_ms()})
        return True
    return False
