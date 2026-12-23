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

Status of this module: the core data path, DATA-003 (live subscribe/unsubscribe), and our OWN 24h
proactive-reconnect jitter (ported from runner.py rather than trusted to the library - see below) are
implemented and unit-tested against a FAKE manager (no real network - this sandbox cannot reach Binance).

DATA-008 (IP connect-rate budget, <=300 connects/5min, see Binance's WebSocket limits docs): NOT ported as our
own ConnectBudget wrapper, deliberately.  The library's reconnects happen inside its own internal loop with no
exposed hook to throttle attempts from outside, so our old "wait before connect()" approach has nowhere to
attach.  The library's own README states it "respects Binance's API guidelines and protects you from avoidable
reconnects and bans", and its changelog (see github.com/oliver-zehentleitner/unicorn-binance-websocket-api)
records it already extracting an IP-ban's cooldown window from Binance's own response and waiting it out.  This
is a reasoned decision based on the library's stated and documented behaviour, NOT independently verified by
reading its (compiled/Cython) internals in this sandbox - the 24h live acceptance run after merge is what
actually confirms or refutes it.  If it turns out insufficient, the fix is a wrapper here, not a revert.

24h proactive reconnect: unlike DATA-008, this one we DO control directly (we own the stream lifecycle via
stream_id), so rather than trust an unverified library behaviour for something Binance hard-cuts at exactly
24h, run_ws_session tears down and recreates its own streams on the same manager before the deadline, with the
same jittered timing runner.py used (w.proactive_reconnect_s - random jitter) - see _PROACTIVE define below.

Validated against a REAL Binance Futures/mainnet connection on 23.12.2026 (tools/verify_unicorn_ws.py, run on
the target machine): confirmed real data flows for both the market and public channel groups with zero errors.
That run also caught and fixed a real bug (see git history) - a per-base-URL manager with a forced
websocket_base_uri silently starved one connection; the fix was one shared manager with no URL override.  Not
yet run for anything close to 24h, so the proactive-reconnect path above and the DATA-008 assumption above are
both still unverified live - that is what the post-merge 24h acceptance run is for.  Until then this module is
not wired into workerproc.py / feedproc.py / runner.py and must not be treated as a drop-in replacement yet.

Public entry point mirrors ``runner.run_ws_session``'s signature so the swap-in, when ready, touches only an
import: ``run_ws_session(name, base, streams, w, sink, stop, control=None)``.
"""
from __future__ import annotations

import asyncio
import random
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

    def open_streams():
        channels, markets, specials = split_channels_markets(streams)
        sids, bns, main_sid = [], [], None
        if channels and markets:
            bn = name
            main_sid = mgr.create_stream(channels=channels, markets=markets, stream_label=name,
                                         stream_buffer_name=bn)
            sids.append(main_sid)
            bns.append(bn)
        for s in specials:
            # a special like '!forceOrder@arr' (all-market liquidations) is itself the WHOLE literal stream name,
            # not a market+channel pair to split - Binance has no symbol component for it, markets stays unset.
            bn = f"{name}:{s}"
            sids.append(mgr.create_stream(channels=[s], markets=None, stream_label=bn, stream_buffer_name=bn))
            bns.append(bn)
        return sids, bns, main_sid

    def close_streams(sids):
        for sid in sids:
            try:
                mgr.stop_stream(sid)
            except Exception:                        # noqa: BLE001 - best-effort cleanup, never block on it
                pass

    stream_ids, buffer_names, main_stream_id = open_streams()
    sink.inc(f"ws.connects.{'scan' if name.startswith('scan') else name}")
    sink.inc(f"ws.conn.{name}.connects")
    await sink.sys("sys.ws_state", {"conn": name, "state": "up", "url": base, "streams": len(streams),
                                    "source_env": sink.source_env()})
    connected = True
    # 24h proactive reconnect (ported from runner.py, NOT trusted to the library - see module docstring): renew
    # before Binance's hard 24h cutoff, at a per-connection jittered time so scan1-4's connections don't all renew
    # together.  w may be a plain namespace without these attrs in a minimal caller (e.g. a test) - default to
    # "never" (a huge number) rather than crash, matching runner.py's own getattr-with-default for the jitter attr.
    life_s = float(getattr(w, "proactive_reconnect_s", 10**9) or 10**9)
    jitter_s = float(getattr(w, "proactive_reconnect_jitter_s", 0) or 0)
    deadline = time.monotonic() + life_s - random.uniform(0, jitter_s)

    async def _ctl_task_for(stream_id):
        return (asyncio.ensure_future(_drain_control(name, mgr, stream_id, control, sink))
                if control is not None and stream_id is not None else None)

    # DATA-003: unlike the hand-rolled client, the manager's own reconnects are invisible to us (no per-connection
    # "now send the matching SUBSCRIBE/UNSUBSCRIBE" moment) - there is also no need for one: subscribe_to_stream /
    # unsubscribe_from_stream act on the stream_id itself and the library is expected to re-apply the then-current
    # subscription set on every reconnect on its own.  So this task just runs for the whole session lifetime,
    # draining `control` as updates arrive, instead of being recreated once per connect like _control_sender was.
    ctl_task = await _ctl_task_for(main_stream_id)
    try:
        while not stop.is_set():
            if time.monotonic() >= deadline:
                # self-triggered, planned renewal - emit the same down/up pair runner.py did, so health/incident
                # views see it as what it is (not a real outage), then start fresh streams on the SAME manager.
                if ctl_task is not None:
                    ctl_task.cancel()
                    try:
                        await ctl_task
                    except (asyncio.CancelledError, Exception):     # noqa: BLE001
                        pass
                close_streams(stream_ids)
                await sink.sys("sys.ws_state", {"conn": name, "state": "down",
                                                "detail": "proactive reconnect before the 24h connection limit",
                                                "diag": {"stage": "proactive_reconnect"}, "was_connected": True,
                                                "last_msg_ms": sink.last_msg_ms()})
                stream_ids, buffer_names, main_stream_id = open_streams()
                ctl_task = await _ctl_task_for(main_stream_id)
                deadline = time.monotonic() + life_s - random.uniform(0, jitter_s)
                await sink.sys("sys.ws_state", {"conn": name, "state": "up", "url": base, "streams": len(streams),
                                                "source_env": sink.source_env()})
                continue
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
        close_streams(stream_ids)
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
