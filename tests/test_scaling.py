"""Scaling fixes (10 -> 100 symbols): REST error classes / retries / budget, action coalescing, bounded ingest queue,
WebSocket renewal jitter + close codes, per-symbol DATA STATUS + environment coverage, light path for scanned klines,
the monitoring view and the load evaluation tool.  All market data here is SYNTHETIC test data (fixtures)."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from data_agent import common as C
from data_agent.config import load_config
from data_agent.engine import Engine
from data_agent.quality import data_status, order_env_coverage
from data_agent.rest import RateGate, RestClient, RestError, classify_error, klines_weight

from .helpers import BASE, IV, SYM, Feed, book_ticker, candle, prepared_engine, ws_kline


def run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------ REST error classes / headers
def test_error_classes_decide_retry():
    assert classify_error("rate_limited", 429, None) == ("RATE_LIMITED", True)
    assert classify_error("rate_limited", 418, None) == ("RATE_LIMITED", True)
    assert classify_error("http_error", 503, None) == ("SERVER_ERROR", True)
    assert classify_error("source_unavailable", None, None, "timeout") == ("NETWORK", True)
    assert classify_error("http_error", 400, -1121) == ("INVALID_SYMBOL", False)
    assert classify_error("http_error", 400, -1102) == ("BAD_REQUEST", False)
    assert classify_error("http_error", 401, None) == ("AUTH", False)
    assert classify_error("source_unavailable", 403, None) == ("FORBIDDEN", False)
    assert classify_error("source_unavailable", None, None, "proxy_connect", 403) == ("PROXY_REFUSED", False)


def _client(responses):
    gate = RateGate(2400, 0.5)
    c = RestClient("https://fapi.binance.com", 5, gate, 2)
    it = iter(responses)
    c._fetch = lambda url: next(it)
    return c, gate


def test_binance_code_retry_after_and_weight_header_are_recorded_without_secrets():
    body = json.dumps({"code": -1121, "msg": "Invalid symbol."})
    c, gate = _client([(400, {"X-MBX-USED-WEIGHT-1M": "37"}, body, 1, 2),
                       (429, {"Retry-After": "7", "X-MBX-USED-WEIGHT-1M": "2400"}, "{}", 3, 4)])
    with pytest.raises(RestError) as e:
        run(c.get("/fapi/v1/klines", {"symbol": "NOPEUSDT"}, 1))
    assert (e.value.binance_code, e.value.binance_msg, e.value.error_class, e.value.retryable) == \
        (-1121, "Invalid symbol.", "INVALID_SYMBOL", False)
    assert e.value.to_payload()["used_weight_1m"] == 37 and c.last_used_weight == 37
    with pytest.raises(RestError) as e2:
        run(c.get("/fapi/v1/depth", {"symbol": "BTCUSDT"}, 5))
    assert e2.value.retry_after_s == 7 and e2.value.retry_after_source == "retry-after-header" and e2.value.retryable
    assert gate.blocked_until > 0                                  # the whole budget waits for Retry-After
    v = c.view()
    assert v["endpoints"]["/fapi/v1/klines"]["last_error"]["binance_code"] == -1121
    assert set(v["last_rate_headers"]) <= {"x-mbx-used-weight-1m", "retry-after", "at_ms", "path"}
    assert "symbol=" not in json.dumps(v)                          # no request URLs (could carry signatures)


# ------------------------------------------------------------------ runner: retries, sizing, coalescing
def _runner(tmp_path, **over):
    from data_agent.runner import LiveRunner
    o = {"storage": {"dir": str(tmp_path)}, "news": {"enabled": False}, "archive": {"enabled": False},
         "scanner": {"enabled": False}, "rest": {"retry_base_s": 0.0, "retry_cap_s": 0.0}}
    o.update(over)
    return LiveRunner(load_config("config.yaml", o))


def test_rest_fill_stops_on_non_retryable_and_bounds_transient_retries(tmp_path):
    r = _runner(tmp_path)
    calls = []

    async def bad(path, params=None, weight=1, group=None):
        calls.append(params["limit"])
        raise RestError("http_error", 400, '{"code":-1121}', binance_code=-1121, binance_msg="Invalid symbol.")
    r.rest.get = bad
    f = run(r.rest_fill("BTCUSDT", BASE, BASE + 3 * IV))
    assert len(calls) == 1 and f["error_class"] == "INVALID_SYMBOL" and f["retryable"] is False
    assert calls == [3]                                             # LIMIT sized to the 3 missing bars (weight 1)
    calls.clear()

    async def down(path, params=None, weight=1, group=None):
        calls.append(1)
        raise RestError("source_unavailable", None, "timed out", stage="timeout")
    r.rest.get = down
    f = run(r.rest_fill("BTCUSDT", BASE, BASE + 3 * IV))
    assert len(calls) == r.cfg.rest.max_retries + 1 and f["retryable"] is True    # bounded, then visible
    st = r.engine.syms["BTCUSDT"]
    assert st.last_error["error_class"] == "NETWORK" and st.last_error["endpoint"] == "/fapi/v1/klines"


def test_failed_history_load_marks_only_that_symbol_insufficient(tmp_path):
    r = _runner(tmp_path, symbols=["BTCUSDT", "ETHUSDT"])

    async def get(path, params=None, weight=1, group=None):
        if params and params.get("symbol") == "ETHUSDT":
            raise RestError("http_error", 400, '{"code":-1100}', binance_code=-1100, binance_msg="Illegal characters")
        if params and params.get("symbol") == "SOLUSDT":
            raise RestError("source_unavailable", 403, "HTTP 403 from source")
        return [], "[]", 1, 2
    r.rest.get = get
    f = run(r.backfill("ETHUSDT", days=1))
    assert f["error_class"] == "BAD_REQUEST" and not f["retryable"] and f["attempts"] == 1
    eth, btc = r.engine.syms["ETHUSDT"], r.engine.syms["BTCUSDT"]
    assert eth.backfill_error["binance_code"] == -1100 and not eth.backfill_done
    q = r.engine.health(eth, r.engine.now_ms)
    assert q["data_status"]["code"] == C.DS_INSUFFICIENT_HISTORY
    assert "BACKFILL_FAILED:BAD_REQUEST:400:-1100" in q["data_status"]["why"]
    assert btc.backfill_error is None                               # the other symbol is not touched
    r.engine.syms["SOLUSDT"] = type(btc)("SOLUSDT", r.cfg)
    f = run(r.backfill("SOLUSDT", days=1))                          # the source refuses: shown as such, not retried
    assert f["error_class"] == "FORBIDDEN" and f["attempts"] == 1
    assert r.engine.health(r.engine.syms["SOLUSDT"], r.engine.now_ms)["data_status"]["code"] == C.DS_SOURCE_UNAVAILABLE


def test_actions_coalesce_per_symbol_skip_agg_repair_and_spread_verifications(tmp_path):
    r = _runner(tmp_path)
    t = 1_000_000
    acts = [{"kind": "fetch_klines", "symbol": "BTCUSDT", "start": BASE, "end": BASE},
            {"kind": "fetch_klines", "symbol": "BTCUSDT", "start": BASE + 2 * IV, "end": BASE + 3 * IV},
            {"kind": "fetch_aggtrades", "symbol": "BTCUSDT", "from_id": 5, "upto": 9},
            {"kind": "fetch_klines", "symbol": "BTCUSDT", "start": BASE, "end": BASE, "verify": True, "not_before_ms": t},
            {"kind": "fetch_klines", "symbol": "ETHUSDT", "start": BASE, "end": BASE, "verify": True, "not_before_ms": t}]
    m = r.coalesce(acts, t)
    gap = m["fetch_klines|BTCUSDT"]
    assert (gap["start"], gap["end"]) == (BASE, BASE + 3 * IV)      # two gap repairs -> one request
    assert not any(a["kind"] == "fetch_aggtrades" for a in m.values()) and r.agg_skipped["BTCUSDT"] == 1
    ver = sorted(a["not_before_ms"] - t for a in m.values() if a.get("verify"))
    assert all(0 <= v < r.cfg.rest.verify_spread_s * 1000 for v in ver) and len(ver) == 2
    again = r.coalesce([dict(acts[3])], t)                          # the spread is stable per symbol
    assert [a["not_before_ms"] for a in again.values()] == [a["not_before_ms"] for a in m.values()
                                                            if a.get("verify") and a["symbol"] == "BTCUSDT"]


def test_gap_repair_requests_only_missing_bars_with_sized_limit(tmp_path):
    r = _runner(tmp_path)
    st = r.engine.syms["BTCUSDT"]
    for b in (BASE, BASE + IV):
        st.candles[b] = candle(b)
    seen = []

    async def call(channel, path, params=None, symbol=None, weight=1, group=None, meta=None):
        seen.append((params["startTime"], params["limit"], weight))
        return True
    r.call = call
    run(r._run_action({"kind": "fetch_klines", "symbol": "BTCUSDT", "start": BASE, "end": BASE + 3 * IV}, "k"))
    assert seen == [(BASE + 2 * IV, 2, klines_weight(2))] and klines_weight(2) == 1
    seen.clear()
    run(r._run_action({"kind": "fetch_klines", "symbol": "BTCUSDT", "start": BASE, "end": BASE + IV}, "k"))
    assert seen == []                                               # already filled: no request at all


def test_premium_index_bulk_and_funding_limits(tmp_path):
    r = _runner(tmp_path)
    calls = []
    syms = [f"S{i:02d}USDT" for i in range(20)]
    r.live_symbols = lambda: syms

    async def get(path, params=None, weight=1, group=None):
        calls.append((path, params, weight, group))
        if path == "/fapi/v1/premiumIndex":
            data = [{"symbol": s, "markPrice": "1", "indexPrice": "1", "lastFundingRate": "0.0001",
                     "nextFundingTime": 1, "time": 1} for s in syms + ["OTHERUSDT"]]
            return data, json.dumps(data), 1, 2
        return [], "[]", 1, 2
    r.rest.get = get
    seen = []
    r.ingest_rest = lambda ch, sym, data, text, s, rr, meta=None: seen.append((ch, sym, meta))
    run(r.premium_all())
    assert len(calls) == 1 and calls[0][1] is None and calls[0][2] == 10       # 1 request, weight 10 (not 20)
    assert sorted(s for _, s, _ in seen) == sorted(syms) and all(m == {"bulk": True} for *_, m in seen)
    calls.clear()
    run(r.initial_derivatives("BTCUSDT", days=1))
    fr = [c for c in calls if c[0] == "/fapi/v1/fundingRate"]
    assert fr[0][1]["limit"] == 200 and fr[0][3] == ("funding", 500, 300.0)     # <=200 -> shared 500/5min window
    run(r.initial_derivatives("ETHUSDT", days=1))
    assert sum(1 for c in calls if c[0] == "/fapi/v1/fundingInfo") <= 1          # symbol-less: once per TTL


# ------------------------------------------------------------------ bounded ingest queue + WebSocket loop
def test_ingest_queue_backpressure_never_drops_and_keeps_order():
    from data_agent.ingest import IngestQueue

    async def go():
        q = IngestQueue(100)
        for i in range(100):
            await q.put(("ws", str(i), 0, i, "c"))
        blocked = asyncio.ensure_future(q.put(("ws", "100", 0, 100, "c")))
        await asyncio.sleep(0.01)
        assert not blocked.done() and q.full_events == 1             # reader waits, nothing dropped
        got = [(await q.get())[3] for _ in range(101)]
        await blocked
        return got, q.view(0)
    got, v = run(go())
    assert got == list(range(101)) and v["max_length"] == 100 and v["full_events"] == 1


class FakeWS:
    script = []

    def __init__(self, url, max_bytes):
        self.url, self.reader, self.items = url, None, list(FakeWS.script)

    async def connect(self):
        return None

    async def recv(self):
        if not self.items:
            from data_agent.ws import WSClosed
            raise WSClosed("closed by server (code 1008)", close_code=1008)
        return self.items.pop(0)

    async def close(self):
        return None


def test_ws_loop_queues_in_order_and_records_close_code_and_jittered_life(tmp_path, monkeypatch):
    from data_agent import runner as R
    from data_agent.ingest import IngestQueue
    r = _runner(tmp_path)
    t = BASE + 1000
    FakeWS.script = [json.dumps({"stream": "btcusdt@bookTicker", "data": {**book_ticker(u=i, t=t + i), "s": "BTCUSDT"}})
                     for i in range(1, 4)]
    monkeypatch.setattr(R, "WSClient", FakeWS)
    lives = []
    real_uniform = R.random.uniform
    monkeypatch.setattr(R.random, "uniform", lambda a, b: (lives.append((a, b)), b)[1] if b == 3600 else real_uniform(a, b))

    async def go():
        r.ingest = IngestQueue(1000)
        task = asyncio.ensure_future(r.ws_loop("public", "wss://fstream.binance.com/public", ["btcusdt@bookTicker"]))
        items = [await r.ingest.get() for _ in range(5)]            # up, 3 messages, down
        r.stop.set()
        task.cancel()
        return items
    items = run(go())
    kinds = [(k, getattr(p, "channel", None)) for k, p, *_ in items]
    assert kinds[0] == ("rec", "sys.ws_state") and [k for k, _ in kinds[1:4]] == ["ws", "ws", "ws"]
    seqs = [x[3] for x in items]
    assert seqs == sorted(seqs)                                      # arrival order = processing order
    down = items[4][1].payload
    assert down["state"] == "down" and down["close_code"] == 1008 and down["last_msg_ms"] is not None
    assert (0, 3600) in lives                                         # 24 h renewal minus a random 0..1 h


# ------------------------------------------------------------------ DATA STATUS + environment coverage
def _eng_ready():
    feed = Feed()
    eng = prepared_engine(feed, BASE)
    return feed, eng


def test_symbol_missing_from_data_environment_is_unsupported_not_a_data_error():
    feed, eng = _eng_ready()
    eng.process(feed.rec("rest.exchangeInfo", {"symbols": [], "rateLimits": []}, BASE + IV + 10, symbol=None))
    q = eng.health(eng.syms[SYM], BASE + IV + 20)
    assert q["data_status"]["code"] == C.DS_UNSUPPORTED
    assert q["data_status"]["why"] == ["NOT_IN_ENVIRONMENT:MAINNET_PUBLIC"]
    assert C.NOT_IN_ENVIRONMENT in q["reason_codes"] and C.SYMBOL_NOT_TRADING not in q["reason_codes"]


def test_order_environment_coverage_states():
    assert order_env_coverage(None, "X")["state"] == "UNKNOWN"                   # never assumed supported
    env = {"env": "BINANCE_DEMO", "symbols": {"AUSDT": {"status": "TRADING", "contract_type": "PERPETUAL",
                                                        "quote_asset": "USDT"},
                                              "BUSDT": {"status": "SETTLING", "contract_type": "PERPETUAL",
                                                        "quote_asset": "USDT"},
                                              "CUSDT": {"status": "TRADING", "contract_type": "CURRENT_QUARTER",
                                                        "quote_asset": "USDT"}}}
    assert [order_env_coverage(env, s)["state"] for s in ("AUSDT", "BUSDT", "CUSDT", "DUSDT")] == \
        ["SUPPORTED", "NOT_TRADING", "MARKET_TYPE_MISMATCH", "NOT_LISTED"]
    q = {"state": C.READY, "reason_codes": []}
    kw = dict(info={"found": True, "problems": []}, invalid_symbol=False, backfill_done=True, backfill_error=None,
              data_env="MAINNET_PUBLIC")
    assert data_status(q, order_cov=order_env_coverage(env, "AUSDT"), **kw)["code"] == C.DS_READY
    d = data_status(q, order_cov=order_env_coverage(env, "DUSDT"), **kw)
    assert d["code"] == C.DS_UNSUPPORTED and d["why"] == ["ORDER_ENV_NOT_LISTED:BINANCE_DEMO"]
    assert data_status(q, order_cov=order_env_coverage(None, "AUSDT"), **kw)["code"] == C.DS_READY


def test_order_env_record_and_per_symbol_independence():
    feed, eng = _eng_ready()
    eng.syms["ETHUSDT"] = type(eng.syms[SYM])("ETHUSDT", eng.cfg)
    eng.process(feed.rec("sys.order_env_info", {"env": "BINANCE_DEMO", "fetched_ms": 1, "error": None,
                                                "symbols": {SYM: {"status": "TRADING", "contract_type": "PERPETUAL",
                                                                  "quote_asset": "USDT"}}}, BASE + IV, symbol=None))
    eth = eng.health(eng.syms["ETHUSDT"], BASE + IV + 5)["data_status"]
    btc = eng.health(eng.syms[SYM], BASE + IV + 5)["data_status"]
    assert eth["code"] == C.DS_UNSUPPORTED and eth["order_env"]["state"] == "NOT_LISTED"
    assert btc["code"] != C.DS_UNSUPPORTED and btc["order_env"]["state"] == "SUPPORTED"


def test_source_unavailable_and_stale_states():
    feed, eng = _eng_ready()
    eng.process(feed.rec("sys.ws_state", {"conn": "public", "state": "down", "close_code": 1006}, BASE + IV, symbol=None))
    d = eng.health(eng.syms[SYM], BASE + IV + 5)["data_status"]
    assert d["code"] == C.DS_SOURCE_UNAVAILABLE and eng.conn_state["public"]["close_code"] == 1006
    q = {"state": C.STALE, "reason_codes": [C.QUOTE_STALE]}
    assert data_status(q, info=None, invalid_symbol=False, order_cov={"state": "UNKNOWN"}, backfill_done=True,
                       backfill_error=None, data_env="X")["code"] == C.DS_STALE


def test_open_kline_is_never_closed_duplicates_and_out_of_order_are_counted():
    feed, eng = _eng_ready()
    st = eng.syms[SYM]
    bo = BASE + IV
    eng.process(feed.rec("ws.kline", ws_kline(candle(bo), closed=False), bo + 1000, event_ms=bo + 1000))
    assert bo not in st.candles and st.open_bar is not None
    eng.process(feed.rec("ws.kline", ws_kline(candle(bo)), bo + IV + 10, event_ms=bo + IV + 5))
    eng.process(feed.rec("ws.kline", ws_kline(candle(bo)), bo + IV + 20, event_ms=bo + IV + 5))
    assert bo in st.candles and st.dup_closed == 1                     # (symbol, interval, open_time) dedup
    eng.process(feed.rec("ws.kline", ws_kline(candle(bo)), bo + IV + 30, event_ms=bo + 2))
    assert st.out_of_order["ws.kline"] == 1


def test_data_status_reaches_strategy_meta_and_packets():
    from orchestrator.orchestrator import Orchestrator
    p = {"snapshot_id": "x", "quality": {"state": "READY", "reason_codes": [], "data_status": {"code": "READY", "why": []}}}
    m = Orchestrator._meta(SimpleNamespace(), p, {}, True)
    assert m["data_status"] == "READY"


# ------------------------------------------------------------------ CPU: light path + gates once + warm-up yield
def test_scanned_open_kline_takes_light_path():
    from data_agent.pipeline import Pipeline
    c = load_config(None, {"symbols": [SYM]})
    eng = Engine(c, "LIVE")
    calls = []
    orch = SimpleNamespace(data_process=lambda fn, rec: fn(rec), before=lambda t: [],
                           after=lambda t, light=False: calls.append(light) or [], on_data=lambda *a: [])
    pl = Pipeline(c, eng, None, None)
    pl.orchestrator = orch
    eng.process(Feed().rec("sys.scan_set", {"symbols": {"AUSDT": {"market": "scan1-market", "public": "scan1-public"}}},
                           BASE, symbol=None))
    for k in range(3):                                   # the first one may carry the 1 s health packets
        pl.handle(Feed().rec("ws.kline", ws_kline(candle(BASE), closed=False, sym="AUSDT"), BASE + 1000 + k * 250,
                             symbol="AUSDT"))
    assert calls[-2:] == [True, True]


def test_state_snapshot_reads_account_gates_once_for_all_symbols():
    from orchestrator.orchestrator import Orchestrator
    n = {"gates": 0}

    def gates(t):
        n["gates"] += 1
        return [{"code": "KILL_SWITCH"}]
    o = Orchestrator.__new__(Orchestrator)
    o.execution = SimpleNamespace(entry_gates=gates)
    o._gate_memo = None
    o._ledger = lambda t: {}
    o.syms = {f"S{i}": {} for i in range(50)}
    o.symbol_state = lambda s, t: {"reasons": o._entry_gate_codes(t)}
    o.reconciliation, o.last_state_fp, o.run_id = None, None, "t"
    o._emit = lambda kind, rec: [rec]
    out = o._state_snapshot(5)
    assert n["gates"] == 1 and out[0]["symbols"]["S7"]["reasons"] == ["KILL_SWITCH"]   # still blocks every symbol


def test_scan_apply_yields_between_coins():
    from memobot.scan import ScanManager
    order = []

    async def go():
        m = ScanManager.__new__(ScanManager)

        async def ticker():
            for _ in range(5):
                order.append("tick")
                await asyncio.sleep(0)
        strat = SimpleNamespace(warm=lambda s, c: order.append(s))
        added = ["A", "B", "C"]
        m.r = SimpleNamespace(pipeline=SimpleNamespace(restore_symbol=lambda s: None, strategy=strat),
                              storage=SimpleNamespace(load_candles=lambda s, n: []), warm_bars=lambda: 10)
        t = asyncio.ensure_future(ticker())
        for s in added:                                   # the loop body of ScanManager.apply
            m.r.pipeline.restore_symbol(s)
            strat.warm(s, m.r.storage.load_candles(s, m.r.warm_bars()))
            await asyncio.sleep(0)
        await t
    run(go())
    assert order.index("tick") < order.index("B")         # other tasks run between two coins' warm-up
    import inspect
    src = inspect.getsource(ScanManager.apply)
    assert "strat.warm(s" in src and "await asyncio.sleep(0)" in src.split("strat.warm(s")[1][:200]


# ------------------------------------------------------------------ config: explicit environment
def test_market_data_environment_must_be_explicit_and_match_hosts():
    with pytest.raises(ValueError, match="source_environment"):
        load_config(None, {"market_data": {"source_environment": None}})
    with pytest.raises(ValueError, match="rest.base_url"):
        load_config(None, {"market_data": {"source_environment": "BINANCE_DEMO"}})
    with pytest.raises(ValueError, match="allow_cross_environment"):
        load_config(None, {"market_data": {"allow_cross_environment": False}})
    c = load_config("config.yaml")
    assert c.market_data.source_environment == "MAINNET_PUBLIC" and c.market_data.order_environment == "BINANCE_DEMO"


# ------------------------------------------------------------------ monitoring view
def test_pipeline_view_shows_na_not_zero_and_counts_unique_streams(tmp_path):
    from memobot.pipeline_view import pipeline_view, subscriptions
    r = _runner(tmp_path)
    sc = SimpleNamespace(streams={"scan1-market": ("u", ["ausdt@kline_15m", "ausdt@aggTrade"]),
                                  "scan1-public": ("u", ["ausdt@bookTicker", "btcusdt@bookTicker"])},
                         queue_view=lambda: None)
    r.scan = sc
    sub = subscriptions(r)
    assert sub["unique_symbol_interval"] == 3 and sub["duplicate_streams"][0]["stream"] == "btcusdt@bookTicker"
    ctx = SimpleNamespace(engine=r.engine, runner=r, cfg=r.cfg, scan=None)
    v = pipeline_view(ctx, 10**13)
    assert v["rest"]["server_used_weight_1m"] is None                # no header seen yet -> N/A
    assert v["queues"]["ingest"] is None and v["environment"]["cross_environment"] is True
    assert {x["symbol"] for x in v["symbols"]} == {"BTCUSDT", "ETHUSDT"}
    assert all(x["order_env"] == "UNKNOWN" for x in v["symbols"])


# ------------------------------------------------------------------ order env coverage service
def test_order_env_coverage_refresh_success_and_failure(tmp_path):
    r = _runner(tmp_path)
    cov = r.envcov

    async def ok(path, params=None, weight=1, group=None):
        return {"symbols": [{"symbol": "BTCUSDT", "status": "TRADING", "contractType": "PERPETUAL",
                             "quoteAsset": "USDT"}]}, "", 1, 2
    cov.client.get = ok
    run(cov.refresh())
    assert r.engine.order_env["symbols"]["BTCUSDT"]["status"] == "TRADING"
    eth = r.engine.health(r.engine.syms["ETHUSDT"], 10**13)["data_status"]
    assert eth["code"] == C.DS_UNSUPPORTED and eth["order_env"]["state"] == "NOT_LISTED"

    async def bad(path, params=None, weight=1, group=None):
        raise RestError("source_unavailable", None, "x", stage="proxy_connect", proxy_status=403)
    cov.client.get = bad
    p = run(cov.refresh())
    assert p["error"].startswith("PROXY_REFUSED") and p["symbols"] is not None    # previous map kept, error shown


# ------------------------------------------------------------------ load evaluation tool (fakes, no network)
def test_live_loadtest_reports_unreachable_source_without_results(tmp_path, monkeypatch):
    from data_agent import loadtest as L
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.yaml").write_text(f"storage:\n  dir: {tmp_path}/d\n", encoding="utf-8")

    async def fail(self, path, params=None, weight=1, group=None):
        raise RestError("source_unavailable", None, "Tunnel connection failed: 403", stage="proxy_connect",
                        proxy_status=403)
    monkeypatch.setattr(RestClient, "get", fail)
    out = run(L.run_live_async([10, 25], 1))
    assert out["source_reachable"] is False and "KAYNAĞA ERİŞİLEMEDİ" in out["summary_tr"]
    assert all(lv["measured"] is False for lv in out["levels"].values()) and out["orders_sent"] == 0


def test_live_level_with_fake_sources_measures_per_symbol(tmp_path, monkeypatch):
    from data_agent import loadtest as L
    from data_agent import ws as W
    monkeypatch.chdir(tmp_path)
    (tmp_path / "config.yaml").write_text(f"storage:\n  dir: {tmp_path}/d\nws:\n  connect_stagger_s: 0\n", encoding="utf-8")
    cfg = load_config("config.yaml")
    now = L.now_ms()
    end = C.align_bar_open(now)

    async def get(self, path, params=None, weight=1, group=None):
        if params["symbol"] == "BUSDT":
            raise RestError("http_error", 400, "x", binance_code=-1121, binance_msg="Invalid symbol.")
        rows = [[end - (200 - i) * IV] for i in range(200) if i != 50]   # one missing bar
        return rows, "", 1, 2
    monkeypatch.setattr(RestClient, "get", get)

    class WS:
        def __init__(self, url, mb):
            self.n, self.url = 0, url

        async def connect(self):
            return None

        async def recv(self):
            await asyncio.sleep(0.01)
            self.n += 1
            t = L.now_ms()
            if "public" in self.url:
                return json.dumps({"stream": "ausdt@bookTicker", "data": {**book_ticker(u=self.n, t=t), "s": "AUSDT", "E": t}})
            return json.dumps({"stream": "ausdt@markPrice", "data": {"e": "markPriceUpdate", "E": t, "s": "AUSDT",
                                                                       "p": "1", "i": "1", "P": "1", "r": "0", "T": t}})

        async def close(self):
            return None
    monkeypatch.setattr(W, "WSClient", WS)
    lv = run(L.live_level(cfg, 2, ["AUSDT", "BUSDT"], 1, 0, {"AUSDT": "TRADING"}, None, None))
    rows = {x["symbol"]: x for x in lv["per_symbol"]}
    assert rows["BUSDT"]["status"] == C.DS_UNSUPPORTED and rows["BUSDT"]["rest_errors"][0]["binance_code"] == -1121
    a = rows["AUSDT"]
    assert a["missing_candles"] == 2 and a["streams"]["ws.bookTicker"]["count"] > 0      # 199 of 200 + 1 hole
    assert a["status"] in (C.DS_STALE, C.DS_DEGRADED)               # aggTrade/kline/depth never arrived here
    assert lv["ws_messages"] > 0 and lv["processing_us_p95"] is not None


def test_staggered_group_cancelled_during_wait_leaves_no_unawaited_coroutine():
    import gc
    import warnings
    from memobot.scan import _after
    made = []

    async def loop():
        made.append(1)
        await asyncio.sleep(3600)

    async def go():
        t = asyncio.ensure_future(_after(5.0, loop))
        await asyncio.sleep(0.01)
        t.cancel()
        await asyncio.gather(t, return_exceptions=True)
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always")
        run(go())
        gc.collect()
    assert made == [] and not [x for x in w if "never awaited" in str(x.message)]
