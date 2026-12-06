"""Data-flow / performance stage: the speed-ups must not change results.  All market data here is
SYNTHETIC TEST FIXTURE data (tests/fixtures_market.py), never shown as real."""
import asyncio
import json
import math
import sqlite3
import threading
import time
from decimal import Decimal
from types import SimpleNamespace

import pytest

from data_agent import common as C
from data_agent.config import load_config
from data_agent.metrics import Metrics
from data_agent.rest import RateGate

from .fixtures_market import IV, kline_row, series


# ------------------------------------------------------------------ dumps fast path
class _TD:
    def __init__(self, d):
        self.d = d

    def to_dict(self):
        return self.d


def _ref(obj):
    return json.dumps(C.jsonable(obj), sort_keys=True, separators=(",", ":"), allow_nan=False)


@pytest.mark.parametrize("obj", [
    {"a": Decimal("1.2300"), "b": [Decimal("0"), 1, 2.5, None, True], "c": {"z": "x", "y": (1, 2)}},
    {"nan": float("nan"), "inf": float("-inf"), "ok": 1.0},
    {"d": Decimal("NaN"), "e": Decimal("Infinity"), "n": [Decimal("-0.000001")]},
    {"set": {3, 1, 2}, "obj": _TD({"k": Decimal("2"), "f": float("nan")})},
    {"nested": [{"q": [Decimal("1e-8"), {"r": float("inf")}]}]},
    {1: "int key", "s": "str"},
    [_TD({"x": 1}), {"y": [Decimal("5")]}],
    "plain", 3, None,
])
def test_dumps_fast_path_matches_reference(obj):
    assert C.dumps(obj) == _ref(obj)


def test_dumps_on_real_packet_shapes():
    """Shapes the agents persist: Decimal prices, nested quality / features, lists of reasons."""
    pkt = {"schema_version": 3, "symbol": "BTCUSDT", "bar_open_time_ms": 1, "features": {
        "close": {"value": Decimal("98765.4"), "state": "OK"}, "vol": {"value": None, "reason": "NOT_OBSERVED"},
        "lr": {"value": 0.000123456789}}, "quality": {"state": "READY", "reason_codes": []}}
    assert C.dumps(pkt) == _ref(pkt)


# ------------------------------------------------------------------ chunked history ingestion
def _runner(tmp_path, name, chunk):
    from data_agent.runner import LiveRunner
    d = tmp_path / name
    d.mkdir()
    cfg = load_config("config.yaml", {"storage": {"dir": str(d)}, "news": {"enabled": False},
                                      "archive": {"enabled": False}, "scanner": {"enabled": False},
                                      "performance": {"ingest_chunk_bars": chunk}})
    return LiveRunner(cfg)


def test_chunked_history_page_gives_identical_engine_and_strategy_state(tmp_path):
    now = int(time.time() * 1000)
    now -= now % IV
    n = 1400
    t0 = now - (n + 1) * IV
    data = series(7, n, 50_000.0, t0)
    results = []
    for name, chunk in (("whole", 1500), ("chunked", 50)):
        r = _runner(tmp_path, name, chunk)
        seen = []
        r.pipeline.listener = lambda p, seen=seen: seen.append(
            (p.get("event_type"), p.get("snapshot_id"), p.get("bar_open_time_ms")))
        calls = []

        async def fake_get(path, params=None, weight=1, group=None, calls=calls):
            calls.append(params)
            lo, lim = params["startTime"], params["limit"]
            rows = [kline_row(c) for c in data if c.open_time_ms >= lo][:lim]
            return rows, json.dumps(rows), now, now
        r.rest.get = fake_get
        async def run(r=r):
            try:
                await r.rest_fill("BTCUSDT", t0, data[-1].open_time_ms + IV)
            finally:
                await r.shutdown()
        asyncio.run(run())
        st = r.engine.syms["BTCUSDT"]
        strat = r.pipeline.strategy
        results.append({
            "candles": sorted((k, str(v.key())) for k, v in st.candles.items()),
            "stored": r.storage.count_candles_between("BTCUSDT", t0, now),
            "packets": seen,
            "rest_requests": len(calls),
            "strategy": json.dumps(strat.strategy_view("BTCUSDT"), sort_keys=True, default=str)
            if hasattr(strat, "strategy_view") else None,
        })
    whole, chunked = results
    assert whole["stored"] == chunked["stored"] == n
    assert whole["candles"] == chunked["candles"]
    # same packets (same snapshot ids); per event type in the same order.  Only where the one-time
    # startup records (policy / risk state) fall relative to the history packets differs.
    assert sorted(map(str, whole["packets"])) == sorted(map(str, chunked["packets"]))
    for et in {p[0] for p in whole["packets"]}:
        assert [p for p in whole["packets"] if p[0] == et] == [p for p in chunked["packets"] if p[0] == et]
    assert whole["strategy"] == chunked["strategy"]
    assert whole["rest_requests"] == chunked["rest_requests"]   # chunking never re-downloads


# ------------------------------------------------------------------ backfill queue
def test_backfill_queue_respects_concurrency_and_priority():
    from memobot.scan import ScanManager
    cfg = load_config("config.yaml", {"scanner": {"backfill_concurrency": 2}})
    rn = SimpleNamespace(cfg=cfg, stop=asyncio.Event())
    sm = ScanManager(rn)
    order, gates, peak = [], {}, {"n": 0, "cur": 0}

    async def one(s):
        order.append(s)
        peak["cur"] += 1
        peak["n"] = max(peak["n"], peak["cur"])
        await gates[s].wait()
        peak["cur"] -= 1
    sm._backfill_one = one

    async def go():
        syms = ["C5", "C1", "C3", "HELD", "C2"]
        for s in syms:
            gates[s] = asyncio.Event()
        for i, s in enumerate(syms):
            pri = (0, 50) if s == "HELD" else (1, int(s[1:]))     # open position first, then volume rank
            sm.bf_queue[s] = {"priority": pri, "queued_ms": 1000 + i}
        sm._pump()
        await asyncio.sleep(0)
        assert sm.queue_view()["running"] == 2 and sm.queue_view()["queued"] == 3
        for _ in range(10):
            for s in list(order):
                gates[s].set()
            await asyncio.sleep(0.01)
        await asyncio.gather(*sm.bf_tasks.values())
    asyncio.run(go())
    assert order == ["HELD", "C1", "C2", "C3", "C5"]
    assert peak["n"] == 2
    assert sm.queue_view()["queued"] == 0


# ------------------------------------------------------------------ config errors are not silent
@pytest.mark.parametrize("over", [{"performance": {"sqlite_synchronous": "OFF"}},
                                  {"performance": {"ingest_chunk_bars": 0}},
                                  {"scanner": {"backfill_concurrency": 100}}])
def test_invalid_performance_settings_raise(over):
    with pytest.raises(ValueError):
        load_config("config.yaml", over)


# ------------------------------------------------------------------ SQLite: durability split
def test_execution_ledger_stays_full_sync_agent_stores_normal(tmp_path):
    from data_agent import sqlite_tune
    old = dict(sqlite_tune.SETTINGS)
    try:
        sqlite_tune.SETTINGS["synchronous"] = "NORMAL"
        a = sqlite3.connect(str(tmp_path / "a.db"))
        a.execute("PRAGMA journal_mode=WAL")
        sqlite_tune.tune(a)
        b = sqlite3.connect(str(tmp_path / "b.db"))
        b.execute("PRAGMA journal_mode=WAL")
        sqlite_tune.tune(b, durable=True)
        assert a.execute("PRAGMA synchronous").fetchone()[0] == 1          # NORMAL
        assert b.execute("PRAGMA synchronous").fetchone()[0] == 2          # FULL (default kept)
        assert a.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    finally:
        sqlite_tune.SETTINGS.clear()
        sqlite_tune.SETTINGS.update(old)


def test_storage_reads_from_worker_thread_do_not_take_writer_lock(tmp_path):
    """Chart / backtest reads run in a worker thread with their own read-only connection, so a
    long read never makes the live writer wait (and the writer never blocks the read)."""
    from data_agent.storage import Storage
    s = Storage(str(tmp_path / "m.db"))
    t0 = 1_700_000_000_000 - 1_700_000_000_000 % IV
    for c in series(3, 30, 100.0, t0):
        s.save_candle("BTCUSDT", c)
    got = {}
    s._lock.acquire()                                       # the writer (event-loop thread) holds the lock
    try:
        th = threading.Thread(target=lambda: got.update(n=s.count_candles_between("BTCUSDT", t0, t0 + 40 * IV),
                                                         own=s._reader() is not None))
        th.start()
        th.join(5)
        assert not th.is_alive(), "worker-thread read blocked on the writer lock"
    finally:
        s._lock.release()
    assert got["own"] is True
    assert got["n"] == 30


# ------------------------------------------------------------------ REST rate gate / metrics
def test_rate_gate_books_server_reported_weight():
    g = RateGate(2400, 0.5)
    assert g.budget == 1200
    g.observe_server_weight(900)                             # server says more is used than we booked
    used = sum(w for _, w in g.events)
    assert used >= 900


def test_metrics_view_never_invents_values():
    m = Metrics()
    v = m.view()
    assert v["counters"] == {} and v["timings"] == {} and v["gauges"] == {}
    m.timing("x", 5)
    m.timing("x", 15)
    m.inc("c", 2)
    v = m.view()
    assert v["timings"]["x"]["count"] == 2 and v["timings"]["x"]["avg_ms"] == 10 and v["timings"]["x"]["max_ms"] == 15
    assert v["counters"]["c"] == 2


# ------------------------------------------------------------------ İşlem Analizi: paging, selected symbol only
def _fake_trades(n_btc=120, n_eth=7):
    out = []
    for i in range(n_btc + n_eth):
        sym = "BTCUSDT" if i < n_btc else "ETHUSDT"
        out.append({"trade_id": f"T{i:04d}", "symbol": sym, "entry_ms": 1_000_000 + i * IV, "exit_ms": None,
                    "position_state": "OPEN", "direction": "LONG", "strategy_id": "S01_ALPHATREND",
                    "realized_usdt": None, "funding_status": "COMPLETE"})
    return out


def test_trades_view_is_paged_and_chart_gets_only_selected_symbol(monkeypatch):
    from memobot import trades as TR
    fake = _fake_trades()
    monkeypatch.setattr(TR, "build_trades", lambda ex, t, unc=None, modes=None: list(fake))
    monkeypatch.setattr(TR, "apply_filters", lambda ts, f, t: ts)
    ex = SimpleNamespace(inconsistent=False)
    code, v = TR.view(None, {"mode": "PAPER", "symbol": "BTCUSDT", "page": "2", "page_size": "50"}, 10**13, archive=ex)
    assert code == 200
    assert v["paging"] == {"page": 2, "page_size": 50, "pages": 3, "total": 120, "order": v["paging"]["order"]}
    assert len(v["trades"]) == 50 and v["trades"][0]["trade_id"] == "T0069"     # newest first
    assert {x["symbol"] for x in v["chart_trades"]} == {"BTCUSDT"} and len(v["chart_trades"]) == 120
    assert [x["entry_ms"] for x in v["chart_trades"]] == sorted(x["entry_ms"] for x in v["chart_trades"])
    assert {p["symbol"]: p["total"] for p in v["pairs"]} == {"BTCUSDT": 120, "ETHUSDT": 7}
    code, v = TR.view(None, {"mode": "PAPER", "page": "99"}, 10**13, archive=ex)             # clamped, no symbol: no chart rows
    assert v["paging"]["page"] == v["paging"]["pages"] and v["chart_trades"] == []
    assert TR.view(None, {"mode": "PAPER", "page": "x"}, 10**13, archive=ex)[0] == 400


def test_trade_candles_are_read_off_the_event_loop(monkeypatch, tmp_path):
    """The chart's candle read runs in a worker thread: a slow DB read must not stop the loop."""
    from memobot import trades as TR
    from data_agent.storage import Storage
    s = Storage(str(tmp_path / "m.db"))
    t0 = 1_700_000_000_000 - 1_700_000_000_000 % IV
    for c in series(5, 40, 100.0, t0):
        s.save_candle("BTCUSDT", c)
    slow = s.load_candles_between

    def slow_read(*a):
        time.sleep(0.3)
        return slow(*a)
    monkeypatch.setattr(s, "load_candles_between", slow_read)

    async def go():
        ticks = 0

        async def ticker():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.01)
                ticks += 1
        tk = asyncio.create_task(ticker())
        code, v = await TR.candles(s, None, {"symbol": "BTCUSDT", "interval": "15m", "from_ms": str(t0),
                                              "to_ms": str(t0 + 40 * IV)}, t0 + 50 * IV)
        tk.cancel()
        return code, v, ticks
    code, v, ticks = asyncio.run(go())
    assert code == 200 and len(v["candles"]) == 40
    assert ticks >= 10                                   # the loop kept running during the 0.3 s read


# ------------------------------------------------------------------ /api/metrics
def test_metrics_endpoint_reports_coverage_and_never_invents(tmp_path):
    from data_agent.engine import Engine
    from memobot.metrics_view import system_metrics
    from strategy_agent.suite.settings import SettingsStore
    cfg = load_config("config.yaml", {"storage": {"dir": str(tmp_path)}})
    eng = Engine(cfg)
    st = SettingsStore(str(tmp_path / "s.json"))
    ok, err, _ = st.update("S03_FVG", {"active": True, "symbols": ["BTCUSDT"], "timeframe": "4h"})
    assert ok, err
    ctx = SimpleNamespace(engine=eng, orchestrator=None, strategy=None, scan=None, settings=st, runner=None)
    v = system_metrics(ctx, 10**13)
    assert {r["symbol"] for r in v["symbols"]} == set(cfg.symbols)
    r0 = v["symbols"][0]
    assert r0["last_closed_bar_open_ms"] is None and r0["bars_behind"] is None      # no data: null, not 0
    assert v["queues"]["history_backfill"] is None and v["strategies"] is None
    assert v["rest"]["weight_budget_1m"] is None
    btc = [r for r in v["symbols"] if r["symbol"] == "BTCUSDT"][0]
    assert "S03_FVG" in btc["strategies"] and "4h" in btc["timeframes"]       # union of active strategies
    assert v["coverage"]["active_strategies"]["S03_FVG"] == {"symbols": 1, "timeframe": "4h"}


# ------------------------------------------------------------------ features: cached log returns
def test_kline_features_cache_is_bit_identical_and_follows_corrections():
    from data_agent.features import Candle, kline_features
    t0 = 1_700_000_000_000 - 1_700_000_000_000 % IV
    cs = series(11, 120, 30_000.0, t0)
    a = {c.open_time_ms: c for c in cs}
    def _new(c):                                                          # same values, no cached values
        return Candle(c.open_time_ms, c.close_time_ms, c.o, c.h, c.l, c.c, c.v_base, c.v_quote, c.trades,
                      c.taker_buy_base, c.taker_buy_quote, source=c.source)
    fresh = lambda: {k: _new(v) for k, v in a.items()}
    last = cs[-1].open_time_ms
    first = kline_features(a, last)
    again = kline_features(a, last)                                       # served from the candle cache
    ref = kline_features(fresh(), last)
    assert C.dumps(first) == C.dumps(again) == C.dumps(ref)
    assert all(v._lr_x is None for v in fresh().values())
    # a corrected close (new object) must be recomputed, never served stale
    prev = a[last - IV]
    a[last - IV] = Candle(prev.open_time_ms, prev.close_time_ms, prev.o, prev.h, prev.l,
                          prev.c * Decimal("1.01"), prev.v_base, prev.v_quote, prev.trades,
                          prev.taker_buy_base, prev.taker_buy_quote, source=prev.source)
    fixed = kline_features(a, last)
    assert C.dumps(fixed) == C.dumps(kline_features(fresh(), last))
    assert C.dumps(fixed) != C.dumps(first)
