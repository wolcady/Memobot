"""Memobot tests: chart universe, strategy suite rules, settings, suite agent gating, backtest
engine (no lookahead, conservative same-bar rule), backtest service and the JSON API.
Every candle / ticker / REST answer here is a SYNTHETIC TEST FIXTURE (tests/fixtures_market.py)."""
import asyncio
import copy
import json
import os

import pytest

from backtest.engine import run_lab, run_one
from memobot import api as A
from memobot.backtest_service import BacktestService, validate_params
from memobot.market import STALE_AFTER_MS, MarketService, build_universe
from strategy_agent.suite.agent import SuiteStrategyAgent
from strategy_agent.suite.settings import SettingsStore, in_hours, validate, default_entry
from strategy_agent.suite.strategies import CLASSES, ORDER, S04Donchian, S06Vwap, S08FundingOi, S10Cvd
from strategy_agent.suite.tf import XBar

from .fixtures_market import FILTERS, IV, FakeRest, exchange_info, series
from .test_execution import C

T0 = 1_760_000_000_000 - 1_760_000_000_000 % IV
H = 3_600_000


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


# =============================================================== universe
def _tick(sym, qv):
    return {"symbol": sym, "quoteVolume": qv, "lastPrice": "1", "priceChangePercent": "0", "closeTime": 1}


def test_universe_filters_and_sorts_by_quote_volume():
    extra = [{"symbol": f"C{i}USDT", "status": "TRADING", "contractType": "PERPETUAL", "quoteAsset": "USDT",
              "baseAsset": f"C{i}"} for i in range(120)]
    extra += [{"symbol": "XQUARTERUSDT", "status": "TRADING", "contractType": "CURRENT_QUARTER", "quoteAsset": "USDT"},
              {"symbol": "XBREAKUSDT", "status": "SETTLING", "contractType": "PERPETUAL", "quoteAsset": "USDT"},
              {"symbol": "XUSDC", "status": "TRADING", "contractType": "PERPETUAL", "quoteAsset": "USDC"}]
    tick = [_tick(f"C{i}USDT", str(1000 + i)) for i in range(120)]
    tick += [_tick("BTCUSDT", "9e12"), _tick("ETHUSDT", "5e12"), _tick("XQUARTERUSDT", "1e15"),
             _tick("XBREAKUSDT", "1e15"), _tick("XUSDC", "1e15"), _tick("C0USDT", None)]
    tick = [t for t in tick if not (t["symbol"] == "C0USDT" and t["quoteVolume"] == "1000")]
    rows, probs = build_universe(exchange_info(extra), tick)
    assert len(rows) == 100
    assert [r["symbol"] for r in rows[:3]] == ["BTCUSDT", "ETHUSDT", "C119USDT"]
    assert [r["rank"] for r in rows[:3]] == [1, 2, 3]
    assert not {"XQUARTERUSDT", "XBREAKUSDT", "XUSDC"} & {r["symbol"] for r in rows}
    assert "C0USDT" not in {r["symbol"] for r in rows}            # unparseable volume: left out, not zero
    assert probs == ["QUOTE_VOLUME_UNPARSEABLE:1"]
    assert build_universe({"x": 1}, [])[0] == []


def test_universe_stale_and_error_states(tmp_path):
    clock = [5_000_000_000_000]
    ok = FakeRest(tickers=[_tick("BTCUSDT", "10"), _tick("ETHUSDT", "5")], now=clock[0])
    m = MarketService(ok, str(tmp_path), clock=lambda: clock[0])
    assert m.view()["state"] == "ERROR" and m.view()["rows"] == []
    assert run(m.refresh())
    assert m.view()["state"] == "OK" and m.view()["count"] == 2
    m.rest = FakeRest(fail=True)
    assert not run(m.refresh())
    v = m.view()
    assert v["state"] == "STALE" and v["count"] == 2 and not v["current"] and v["last_error"]
    # restart: the persisted list is shown, explicitly not current
    m2 = MarketService(FakeRest(fail=True), str(tmp_path), clock=lambda: clock[0])
    assert m2.view()["state"] == "STALE" and m2.view()["from_disk"] and m2.view()["fetched_at_ms"] == clock[0]
    # nothing verified at all -> ERROR, no invented symbols
    m3 = MarketService(FakeRest(fail=True), None, clock=lambda: clock[0])
    run(m3.refresh())
    assert m3.view()["state"] == "ERROR" and m3.view()["rows"] == []
    clock[0] += STALE_AFTER_MS + 1
    assert m.state() == "STALE"


def test_chart_klines_only_from_source_and_marks_open_candle():
    cs = series(1, 50, 100.0, T0)
    m = MarketService(FakeRest(candles={"BTCUSDT": cs}, now=cs[-1].close_time_ms - 10), None)
    code, body = run(m.klines("BTCUSDT", "15m", 50))
    assert code == 200 and len(body["candles"]) == 50
    assert body["candles"][-1]["closed"] is False and all(c["closed"] for c in body["candles"][:-1])
    assert run(m.klines("DOGEUSDT", "15m", 50))[0] == 404          # not in a verified list
    assert run(m.klines("BTCUSDT", "3m", 50))[0] == 400
    m2 = MarketService(FakeRest(fail=True), None)
    code, body = run(m2.klines("BTCUSDT", "1h", 100))
    assert code == 502 and "candles" not in body


# ============================================================ strategy rules
def xb(i, o, h, l, c, v=10.0, q=None, tbb=5.0, tf=IV, start=T0):
    return XBar(start + i * tf, tf, o, h, l, c, v, q if q is not None else v * c, tbb)


def test_s04_donchian_excludes_signal_bar_and_needs_full_channel():
    s = S04Donchian("BTCUSDT", {"length": 5}, "15m")
    res = None
    for i in range(20):
        res = s.on_bar(xb(i, 100, 101, 99, 100), {"pos": None})
    assert res.result == "NONE"
    r = s.on_bar(xb(20, 100, 102, 99.5, 101.5), {"pos": None})          # close above previous 5-bar high 101
    assert r.result == "LONG" and r.plan["stop"] < 101.5 and r.plan["frozen"]["channel_high"] == 101
    r2 = s.on_bar(xb(21, 101.5, 102.2, 101, 101.9), {"pos": None})      # channel now includes 102 -> no breakout
    assert r2.result == "NONE"
    r3 = s.on_bar(xb(22, 101.9, 103, 101, 102.5), {"pos": {"strategy_id": "S04_DONCHIAN"}})
    assert r3.result == "NONE" and r3.plan is None                       # no adding to an open position


def test_s06_no_signal_without_volume():
    s = S06Vwap("BTCUSDT", {}, "15m")
    for i in range(30):
        r = s.on_bar(XBar(T0 + i * IV, IV, 100, 101, 99, 100, None, None, None), {"pos": None})
        assert r.result == "HOLD" and "VWAP_VOLUME_DATA_MISSING" in r.reason_codes


def test_s08_no_signal_on_missing_or_stale_data():
    s = S08FundingOi("BTCUSDT", {}, "1h")
    for i in range(140):
        r = s.on_bar(xb(i, 100, 101, 99, 100, tf=4 * IV), {"pos": None, "market": None, "t": T0 + (i + 1) * 4 * IV})
    assert r.result in ("HOLD", "NONE") and r.plan is None
    assert any(c in r.reason_codes for c in ("FUNDING_HISTORY_INSUFFICIENT", "OI_DATA_MISSING"))
    end = T0 + 140 * 4 * IV
    fund = {end - 8 * H * 200 + k * 8 * H: {"rate": 0.0001, "recv_ms": end - 8 * H * 200 + k * 8 * H} for k in range(100)}
    r = s.on_bar(xb(140, 100, 101, 99, 100, tf=4 * IV), {"pos": None, "market": {"funding": fund, "oi": {}}, "t": end + 4 * IV})
    assert r.plan is None and ("FUNDING_STALE" in r.reason_codes or "OI_DATA_MISSING" in r.reason_codes)


def test_s10_no_signal_without_taker_volume():
    s = S10Cvd("BTCUSDT", {}, "15m")
    for i in range(60):
        r = s.on_bar(XBar(T0 + i * IV, IV, 100, 101 + (i % 7), 99 - (i % 5), 100, 10.0, 1000.0, None), {"pos": None})
        assert r.result == "HOLD" and r.reason_codes == ["CVD_DATA_MISSING"]


def test_every_strategy_has_rules_params_and_valid_defaults():
    syms = ("BTCUSDT", "ETHUSDT")
    for sid in ORDER:
        c = CLASSES[sid]
        assert c.name and c.desc and c.rules and c.default_tf in c.tfs
        assert validate(sid, default_entry(sid, syms), syms) == []


# ================================================================== settings
def test_settings_validation_and_atomic_persist(tmp_path):
    p = str(tmp_path / "s.json")
    st = SettingsStore(p)
    ok, err, _ = st.update("S02_EMA_TREND", {"timeframe": "3m", "symbols": ["DOGEUSDT"]})
    assert not ok and len(err) == 2 and not os.path.exists(p)          # nothing written on error
    ok, err, _ = st.update("S02_EMA_TREND", {"params": {"ema_fast": -5}})
    assert not ok
    ok, err, e = st.update("S02_EMA_TREND", {"active": False, "symbols": ["ETHUSDT"], "timeframe": "1h",
                                             "hours": {"mode": "CUSTOM", "timezone": "Europe/Istanbul", "days": [0, 1, 2, 3, 4],
                                                       "start": "09:00", "end": "18:00"}})
    assert ok, err
    st2 = SettingsStore(p)
    assert st2.get("S02_EMA_TREND")["timeframe"] == "1h" and st2.get("S02_EMA_TREND")["active"] is False
    assert st2.version == st.version
    st2.set_active_all(True)
    from strategy_agent.suite.strategies import CORE_IDS
    after = SettingsStore(p).all()
    assert all(after[s]["active"] for s in CORE_IDS)                              # strategies 1-10
    assert not any(e["active"] for s, e in after.items() if s not in CORE_IDS)     # 11-15 stay OFF (enabled one by one)


def test_working_hours_timezone_and_overnight():
    from datetime import datetime, timezone
    ms = lambda y, mo, d, h, mi: int(datetime(y, mo, d, h, mi, tzinfo=timezone.utc).timestamp() * 1000)  # noqa: E731
    h = {"mode": "CUSTOM", "timezone": "Europe/Istanbul", "days": [0], "start": "09:00", "end": "18:00"}
    assert in_hours(h, ms(2026, 11, 23, 6, 0))          # Mon 09:00 Istanbul (UTC+3)
    assert not in_hours(h, ms(2026, 11, 23, 5, 45))
    assert not in_hours(h, ms(2026, 11, 24, 8, 0))      # Tuesday
    on = {"mode": "CUSTOM", "timezone": "UTC", "days": [0], "start": "22:00", "end": "06:00"}
    assert in_hours(on, ms(2026, 11, 23, 23, 0)) and in_hours(on, ms(2026, 11, 24, 3, 0))   # Mon night -> Tue 03:00
    assert not in_hours(on, ms(2026, 11, 23, 3, 0))     # Monday 03:00 belongs to Sunday's window
    assert in_hours({"mode": "24_7"}, 0)


# ================================================================ suite agent
def _agent(settings=None):
    c = C()
    c.strategy.news_policy = "TECHNICAL_ONLY"
    return SuiteStrategyAgent(c, "LIVE", run_id="t", scenario="TECHNICAL_ONLY", settings=settings or SettingsStore(None)), c


def _meta(c):
    t = c.open_time_ms + IV + 1
    return {"decision_cutoff_ms": t, "available_ms": t, "live": True, "data_snapshot_id": f"x:{c.open_time_ms}",
            "quality_state": "READY"}


def test_suite_gating_statuses_and_no_duplicates():
    st = SettingsStore(None)
    st.update("S01_ALPHATREND", {"active": False})
    st.update("S02_EMA_TREND", {"symbols": ["ETHUSDT"]})
    st.update("S06_VWAP_RECLAIM", {"hours": {"mode": "CUSTOM", "timezone": "UTC", "days": [0, 1, 2, 3, 4, 5, 6],
                                             "start": "23:00", "end": "23:01"}})
    ag, _ = _agent(st)
    cs = series(3, 400, 100.0, T0)
    ag.warm("BTCUSDT", cs[:300])
    seen = {}
    for c in cs[300:]:
        out = ag.on_bar("BTCUSDT", {**c.to_dict(), "closed": True}, _meta(c))
        for r in out:
            if r["record_kind"] == "evaluation":
                for sid, d in r["raw_technical_results"].items():
                    seen.setdefault(sid, set()).add(d["status"])
                for k in ("symbol", "bar_open_ms", "decision_cutoff_at_ms", "data_snapshot_id", "final_result",
                          "settings_version", "strategy_versions"):
                    assert k in r
            if r["record_kind"] == "signal":
                for k in ("owner_strategy", "symbol", "timeframe", "bar_open_ms", "direction", "stop_price",
                          "target_price", "target_r", "data_snapshot_id", "frozen", "stop_rule"):
                    assert k in r
    assert seen["S01_ALPHATREND"] == {"PAUSED"}
    assert seen["S02_EMA_TREND"] == {"SYMBOL_DISABLED"}
    assert "OUTSIDE_HOURS" in seen["S06_VWAP_RECLAIM"]
    assert seen["S04_DONCHIAN"] <= {"EVALUATED", "NOT_DUE", "WARMUP"}
    n = len(ag.records)
    c = cs[-1]
    assert ag.on_bar("BTCUSDT", {**c.to_dict(), "closed": True}, _meta(c)) == [] or len(ag.records) == n


def test_settings_change_applies_from_next_bar_and_rebuilds_without_signals():
    st = SettingsStore(None)
    ag, _ = _agent(st)
    cs = series(4, 600, 100.0, T0)
    ag.warm("BTCUSDT", cs[:500])
    before = ag.ss["BTCUSDT"].inst["S04_DONCHIAN"]
    st.update("S04_DONCHIAN", {"timeframe": "15m", "params": {"length": 10}})
    c = cs[500]
    out = ag.on_bar("BTCUSDT", {**c.to_dict(), "closed": True}, _meta(c))
    ev = [r for r in out if r["record_kind"] == "evaluation"][0]
    assert ev["settings_changed_now"] == ["S04_DONCHIAN"] and ev["settings_version"] == st.version
    assert ag.ss["BTCUSDT"].inst["S04_DONCHIAN"] is not before and ag.ss["BTCUSDT"].inst["S04_DONCHIAN"].ready


# =================================================================== backtest
def _bt_params(**kw):
    p = {"symbols": ["BTCUSDT", "ETHUSDT"], "start_ms": T0 + 3500 * IV, "end_ms": T0 + 4300 * IV, "capital": 10000,
         "fee_bps": 5, "slippage_bps": 2, "include_fees": True, "include_slippage": True, "include_funding": False,
         "strategies": ["S02_EMA_TREND", "S04_DONCHIAN"]}
    p.update(kw)
    return p


@pytest.fixture(scope="module")
def lab():
    cfg = C()
    cand = {"BTCUSDT": series(1, 4300, 60000, T0), "ETHUSDT": series(2, 4300, 1700, T0)}
    p = _bt_params()
    res = run_lab(cfg, p, cand, None, FILTERS, None, SettingsStore(None, p["symbols"]).all())
    return cfg, cand, p, res


def test_backtest_no_lookahead_entry_at_next_open(lab):
    _, cand, p, res = lab
    by = {s: {c.open_time_ms: c for c in cs} for s, cs in cand.items()}
    trades = [t for r in [res["portfolio"]] + list(res["singles"].values()) for t in r["trades"]]
    assert trades, "fixture should produce trades"
    slip = p["slippage_bps"] / 10000
    for t in trades:
        bo = (t["entry_ms"] // IV) * IV
        bar = by[t["symbol"]][bo]
        assert t["entry_ms"] > bo                          # after the next bar opened (signal bar already closed)
        o = float(bar.o)
        exp = o * (1 + slip) if t["direction"] == "LONG" else o * (1 - slip)
        assert t["entry_price"] == pytest.approx(exp, rel=1e-6, abs=0.01)
        assert t["entry_ms"] >= p["start_ms"]


def test_backtest_metrics_consistent(lab):
    _, _, p, res = lab
    for r in [res["portfolio"]] + list(res["singles"].values()):
        m = r["metrics"]
        closed = [t for t in r["trades"] if t["status"] == "CLOSED"]
        assert m["trades"] == len(closed)
        if closed:
            wins = sum(1 for t in closed if t["net_usdt"] > 0)
            assert m["win_rate_pct"] == pytest.approx(wins / len(closed) * 100)
        assert m["max_drawdown_pct"] <= 0
        assert m["funding_usdt"] is None and m["funding_complete"] is False      # funding excluded -> not zero
        if not r["trades"]:
            assert m["net_pnl_usdt"] == pytest.approx(0.0)
    assert res["equity_curve"] and res["drawdown_curve"] and res["benchmark_btc"]
    assert res["portfolio"]["flow"]["risk_rejected"] == 0 or res["portfolio"]["block_reasons"]


def test_backtest_same_bar_stop_and_target_assumes_stop_next_open_mode():
    from strategy_agent.indicators import Bar
    from .test_execution import BAR, NORMAL as XN, candle_rig, cand
    c, mk, rm, ex = candle_rig()
    c.execution.candle.entry_fill = "NEXT_BAR_OPEN"
    ex.x.candle.entry_fill = "NEXT_BAR_OPEN"
    b0 = Bar(BAR, 99.5, 100.2, 99.4, 100.0)
    mk.set_close("BTCUSDT", b0.c, b0.close_ms)
    rm.update(b0.close_ms + 1, force=True)
    assert ex.on_candidate(cand(t=b0.close_ms + 1), XN, b0.close_ms + 1)[0]
    b1 = Bar(BAR + IV, 100.05, 100.4, 99.9, 100.2)
    ex.on_candle("BTCUSDT", b1, b1.close_ms)
    p = list(ex.positions.values())[0]
    ef = ex.fills[p["entry_fill_ids"][0]]
    assert ef["price"] == pytest.approx(100.05 * 1.0002)           # next bar OPEN + slippage, not the signal close
    assert ef["at_ms"] > b0.close_ms
    b2 = Bar(BAR + 2 * IV, 100.1, p["target"] + 1, 97.0, 99.0)     # stop AND target inside one bar
    mk.set_close("BTCUSDT", b1.c, b1.close_ms)
    ex.on_candle("BTCUSDT", b2, b2.close_ms)
    assert p["exit_reason"] == "STOP" and p["state"] == "CLOSED"


def test_backtest_validation_rejects_bad_requests():
    cfg, st = C(), SettingsStore(None)
    good = {"symbols": ["BTCUSDT"], "start": "2026-10-01", "end": "2026-10-05", "strategies": ["S02_EMA_TREND"],
            "capital": 10000, "fee_bps": 5, "slippage_bps": 2, "include_fees": True, "include_slippage": True,
            "include_funding": False}
    t = 1_795_000_000_000
    v, err = validate_params(good, cfg, st, t)
    assert not err and v["p"]["start_ms"] < v["p"]["end_ms"]
    assert v["per_strategy"]["S02_EMA_TREND"]["timeframe"] == st.get("S02_EMA_TREND")["timeframe"]
    for bad in ({"symbols": ["DOGEUSDT"]}, {"strategies": []}, {"start": "2026-10-09", "end": "2026-10-01"},
                {"capital": -1}, {"fee_bps": 500}, {"include_fees": "yes"}, {"start": "01.10.2026"}):
        assert validate_params({**good, **bad}, cfg, st, t)[1], bad
    assert validate_params({k: v for k, v in good.items() if k != "capital"}, cfg, st, t)[1]   # no silent default
    st.update("S02_EMA_TREND", {"symbols": ["ETHUSDT"]})
    assert validate_params(good, cfg, st, t)[1]                 # strategy's saved symbols don't intersect


def test_backtest_service_end_to_end_with_fixture_rest(tmp_path):
    from data_agent.storage import Storage
    cfg = C()
    cs = series(5, 4000, 60000, T0)
    now = T0 + 4000 * IV + 5
    rest = FakeRest(candles={"BTCUSDT": cs}, now=now)
    storage = Storage(str(tmp_path / "a.db"))
    for c in cs[:1000]:                                           # part local, part via REST
        storage.save_candle("BTCUSDT", c)
    st = SettingsStore(None)
    svc = BacktestService(cfg, rest, storage, None, st, str(tmp_path), clock=lambda: now, use_process=False)
    from datetime import datetime, timezone
    day = lambda ms: datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")  # noqa: E731
    body = {"symbols": ["BTCUSDT"], "start": day(T0 + 3700 * IV), "end": day(T0 + 3900 * IV),
            "strategies": ["S04_DONCHIAN", "S06_VWAP_RECLAIM"], "capital": 10000, "fee_bps": 5, "slippage_bps": 2,
            "include_fees": True, "include_slippage": True, "include_funding": False}

    async def go():
        code, r = svc.start(body)
        assert code == 202, r
        assert svc.start(body)[0] == 409                          # one job at a time
        await svc.task
        return svc.status_view()
    s = run(go())
    assert s["state"] == "DONE", s
    res = svc.result(s["id"])
    assert set(res["singles"]) == {"S04_DONCHIAN", "S06_VWAP_RECLAIM"} and res["portfolio"]
    assert res["news_filter"].startswith("KULLANILMADI") and res["disclaimer"]
    assert res["data"]["candles"]["BTCUSDT"]["fetched_from_rest"] > 0
    for r in [res["portfolio"]] + list(res["singles"].values()):     # unselected strategies never trade
        assert {t["strategy_id"] for t in r["trades"]} <= set(r["active"])
    assert res["data"]["candles"]["BTCUSDT"]["missing_bars"] >= 0
    assert any(p == "/fapi/v1/exchangeInfo" for p, _ in rest.calls)   # filters verified, not assumed
    assert svc.list_results()[0]["id"] == s["id"]
    assert svc.result("../x") is None
    json.dumps(res, allow_nan=False)


def test_backtest_service_unreachable_source_is_an_error(tmp_path):
    from data_agent.storage import Storage
    svc = BacktestService(C(), FakeRest(fail=True), Storage(":memory:"), None, SettingsStore(None), str(tmp_path),
                          clock=lambda: 1_795_000_000_000, use_process=False)
    body = {"symbols": ["BTCUSDT"], "start": "2026-10-01", "end": "2026-10-03", "strategies": ["S04_DONCHIAN"],
            "capital": 10000, "fee_bps": 5, "slippage_bps": 2, "include_fees": True, "include_slippage": True,
            "include_funding": False}

    async def go():
        svc.start(body)
        await svc.task
    run(go())
    s = svc.status_view()
    assert s["state"] == "ERROR" and "proxy" in s["error"] and svc.list_results() == []


# ======================================================================== API
class _Srv:
    def __init__(self):
        self.cfg = C()
        self.cfg.strategy.engine = "SUITE10"
        self.settings = SettingsStore(None)
        self.strategy, _ = _agent(self.settings)
        self.strategy.settings = self.settings
        self.market = MarketService(FakeRest(fail=True), None)
        self.backtest = None
        self.risk = self.execution = self.orchestrator = self.news = self.storage = None


def test_api_strategy_settings_and_bulk_confirmation():
    srv = _Srv()
    ctx = A.Ctx(srv)
    code, body = run(A.handle(ctx, "GET", "/api/strategies", {}, None, 1))
    assert code == 200 and len(body["items"]) == 21 and all(i["last_signal"] is None for i in body["items"])
    code, body = run(A.handle(ctx, "POST", "/api/strategies/S03_FVG/settings", {}, {"timeframe": "4h", "bogus": 1}, 1))
    assert code == 400
    code, body = run(A.handle(ctx, "POST", "/api/strategies/S03_FVG/settings", {},
                              {"timeframe": "1h", "symbols": ["BTCUSDT"]}, 1))
    assert code == 200 and srv.settings.get("S03_FVG")["timeframe"] == "1h"
    assert run(A.handle(ctx, "POST", "/api/strategies/bulk", {}, {"active": False}, 1))[0] == 400   # no confirm
    code, _ = run(A.handle(ctx, "POST", "/api/strategies/bulk", {}, {"active": False, "confirm": True}, 1))
    assert code == 200 and not any(e["active"] for e in srv.settings.all().values())
    code, d = run(A.handle(ctx, "GET", "/api/strategies/S03_FVG", {}, None, 1))
    assert code == 200 and d["rules"] and d["timeframes"] and d["active"] is False
    assert run(A.handle(ctx, "GET", "/api/strategies/S99", {}, None, 1))[0] == 404
    code, app = run(A.handle(ctx, "GET", "/api/app", {}, None, 1))
    live = [m for m in app["modes"] if m["id"] == "LIVE"][0]
    assert live["enabled"] is False and app["trading_mode"] == "BINANCE_DEMO"


def test_server_post_requires_header_and_json():
    from data_agent.server import UiServer
    srv = _Srv()
    ui = UiServer(srv.cfg, type("E", (), {"syms": {}})(), None, ".")
    for k in ("settings", "strategy", "market"):
        setattr(ui, k, getattr(srv, k))

    async def req(raw):
        r = asyncio.StreamReader()
        r.feed_data(raw)
        r.feed_eof()
        out = []

        class W:
            def write(self, b):
                out.append(b)

            async def drain(self):
                pass

            def close(self):
                pass
        await ui._handle(r, W())
        return b"".join(out).decode()
    b = json.dumps({"active": False}).encode()
    no_hdr = run(req(b"POST /api/strategies/S01_ALPHATREND/active HTTP/1.1\r\nContent-Type: application/json\r\n"
                     b"Content-Length: %d\r\n\r\n" % len(b) + b))
    assert " 403 " in no_hdr.split("\r\n")[0] and srv.settings.get("S01_ALPHATREND")["active"] is True
    ok = run(req(b"POST /api/strategies/S01_ALPHATREND/active HTTP/1.1\r\nContent-Type: application/json\r\n"
                 b"X-Memobot: 1\r\nContent-Length: %d\r\n\r\n" % len(b) + b))
    assert " 200 " in ok.split("\r\n")[0] and srv.settings.get("S01_ALPHATREND")["active"] is False
    bad = run(req(b"POST /api/strategies/S01_ALPHATREND/active HTTP/1.1\r\nContent-Type: application/json\r\n"
                  b"X-Memobot: 1\r\nContent-Length: 3\r\n\r\n{x}"))
    assert " 400 " in bad.split("\r\n")[0]
    uni = run(req(b"GET /api/market/universe HTTP/1.1\r\n\r\n"))
    assert '"state":"ERROR"' in uni and '"rows":[]' in uni


# ============================================ strategy exits / trailing stop / no target
def _open_position(target_r=2.0, target_price="unset"):
    from strategy_agent.indicators import Bar
    from .test_execution import BAR, NORMAL as XN, candle_rig, cand
    c, mk, rm, ex = candle_rig()
    ex.x.candle.entry_fill = "NEXT_BAR_OPEN"
    b0 = Bar(BAR, 99.5, 100.2, 99.4, 100.0)
    mk.set_close("BTCUSDT", b0.c, b0.close_ms)
    rm.update(b0.close_ms + 1, force=True)
    cd = cand(t=b0.close_ms + 1)
    cd["target_r"] = target_r
    if target_price != "unset":
        cd["target_price"] = target_price
    ok = ex.on_candidate(cd, XN, b0.close_ms + 1)[0]
    b1 = Bar(BAR + IV, 100.05, 100.4, 99.9, 100.2)
    ex.on_candle("BTCUSDT", b1, b1.close_ms)
    mk.set_close("BTCUSDT", b1.c, b1.close_ms)
    return ok, ex, mk, rm, b1


def test_trailing_stop_only_in_favour_and_strategy_exit_closes_at_next_open():
    from strategy_agent.indicators import Bar
    ok, ex, mk, rm, b1 = _open_position()
    assert ok
    p = list(ex.positions.values())[0]
    sid, old = p["strategy_id"], p["stop"]
    ex.update_stop("BTCUSDT", old - 1, b1.close_ms + 2, sid)          # would widen risk -> refused
    assert p["stop"] == old
    ex.update_stop("BTCUSDT", old + 0.5, b1.close_ms + 3, "OTHER")    # not the owner -> ignored
    assert p["stop"] == old
    ex.update_stop("BTCUSDT", old + 0.5, b1.close_ms + 4, sid)
    assert p["stop"] == old + 0.5
    ex.close_position("BTCUSDT", b1.close_ms + 5, "TREND_FILTER_FLIPPED", sid)
    assert p["state"] == "CLOSE_PENDING"
    assert all(ex.orders[p[k]]["state"] == "CANCELED" for k in ("stop_order_id", "target_order_id") if p.get(k))
    b2 = Bar(b1.open_ms + IV, 100.3, 100.9, 100.1, 100.6)
    ex.on_candle("BTCUSDT", b2, b2.close_ms)
    assert p["state"] == "CLOSED" and p["exit_reason"].startswith("STRATEGY_EXIT")
    xf = ex.fills[p["exit_fill_ids"][0]]
    assert xf["price"] == pytest.approx(100.3 * (1 - 0.0002))           # next bar OPEN - slippage, never a strategy price
    ex.close_position("BTCUSDT", b2.close_ms + 1, "again", sid)          # nothing left: no double close
    assert len(p["exit_fill_ids"]) == 1


def test_no_target_candidate_is_accepted_and_has_no_target_order():
    ok, ex, mk, rm, b1 = _open_position(target_r=None, target_price=None)
    assert ok
    p = list(ex.positions.values())[0]
    assert p["state"] == "OPEN" and p["target"] is None and not p.get("target_order_id")


def test_missing_target_field_is_still_invalid():
    from .test_execution import NORMAL as XN, candle_rig, cand, BAR
    c, mk, rm, ex = candle_rig()
    mk.set_close("BTCUSDT", 100.0, BAR + IV)
    rm.update(BAR + IV + 1, force=True)
    cd = cand(t=BAR + IV + 1)
    cd.pop("target_r", None)
    cd.pop("target_price", None)
    ok, d, _ = rm.on_candidate(cd, XN, BAR + IV + 1)
    assert not ok and "INVALID_CANDIDATE" in d["reason_codes"]


def test_every_strategy_can_complete_a_backtest_run(lab):
    cfg, cand, p, _ = lab
    st = SettingsStore(None, p["symbols"]).all()
    for sid in ("S01_ALPHATREND", "S05_RANGE_MEANREV", "S09_PREV_DAY_FAIL"):   # no-target / fixed-price-target kinds
        r = run_one(cfg, {**p, "strategies": [sid]}, cand, None, FILTERS, None, [sid], {sid: st[sid]}, sid)
        assert "INVALID_CANDIDATE" not in r["block_reasons"], (sid, r["block_reasons"])
        assert r["trades"], sid


def test_strategy_exit_in_order_book_mode_fills_from_the_book():
    from .test_execution import LAT, TD, TS, scenario, step
    r = scenario()
    p = [x for x in r.ex.positions.values() if x["state"] == "OPEN"][0]
    sid = p["strategy_id"]
    t = TS + LAT + 500
    r.m.snap("BTCUSDT", t, bids=[(100.40, 50)], asks=[(100.45, 50)], u=400)
    r.m.px("BTCUSDT", 100.42, t)
    r.ex.close_position("BTCUSDT", t, "TREND_FILTER_FLIPPED", sid)
    step(r, t + LAT + 1)
    assert p["state"] == "CLOSED" and p["exit_reason"].startswith("STRATEGY_EXIT")
    f = r.ex.fills[p["exit_fill_ids"][-1]]
    assert f["price"] == pytest.approx(100.40) and f["trigger_level"] is None
