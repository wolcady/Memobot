"""Backtest result consistency: one run = one run_id, one frozen parameter snapshot, one ledger.
All candles are SYNTHETIC TEST FIXTURES (tests/fixtures_market.py)."""
import asyncio
import copy
import json
from datetime import datetime, timezone

import pytest

from backtest.engine import downsample, run_lab, run_one
from memobot.backtest_service import BacktestService
from strategy_agent.suite.settings import SettingsStore

from .fixtures_market import FILTERS, IV, FakeRest, series
from .test_execution import C

T0 = 1_760_000_000_000 - 1_760_000_000_000 % IV
N = 6200                                  # > 5000 orchestrator runs: the old counters only saw the tail


def _p(**kw):
    p = {"run_id": "bt-test", "symbols": ["BTCUSDT"], "start_ms": T0 + 800 * IV, "end_ms": T0 + N * IV,
         "capital": 100000, "fee_bps": 5, "slippage_bps": 2, "include_fees": True, "include_slippage": True,
         "include_funding": False, "strategies": ["S01_ALPHATREND"]}
    p.update(kw)
    return p


def _entries(tf="15m"):
    st = SettingsStore(None, ["BTCUSDT"])
    st.update("S01_ALPHATREND", {"symbols": ["BTCUSDT"], "timeframe": tf})
    return {"S01_ALPHATREND": st.get("S01_ALPHATREND")}


@pytest.fixture(scope="module")
def lab():
    cand = {"BTCUSDT": series(1, N, 60000, T0)}
    return cand, run_lab(C(), _p(), cand, None, FILTERS, None, _entries())


def test_counters_cover_the_whole_run_and_trades_match_the_ledger(lab):
    _, r = lab
    P = r["portfolio"]
    k = P["counters"]
    assert k["orchestrator_runs"] == k["bars_processed"] == N - 800 > 5000
    assert P["flow"]["runs"] == k["orchestrator_runs"]
    # every simulated entry request -> one entry fill -> one position; round trips <= positions
    assert k["entry_order_requests"] == k["orders_created_by_kind"]["ENTRY"] == k["fills_by_kind"]["ENTRY"]
    assert k["positions_opened"] == k["fills_by_kind"]["ENTRY"]
    assert k["round_trips_closed"] + k["open_at_end"] + k["incomplete_records"] == k["positions_opened"]
    assert P["metrics"]["trades"] == k["round_trips_closed"] > 10
    assert k["risk_approved"] == k["entry_order_requests"]              # no risk rejects in this fixture
    assert k["raw_candidates"] == k["strategy_signals"]                 # paused strategies are not candidates
    assert k["ignored_signals_inactive"] == sum(k["ignored_signals_by_status"].values())
    assert set(k["ignored_signals_by_status"]) <= {"PAUSED", "SYMBOL_DISABLED", "WARMUP", "OUTSIDE_HOURS"}
    closed = [t for t in P["trades"] if t["status"] == "CLOSED"]
    for t in closed:                                                    # every trade traceable to its fills
        assert t["entry_fill_ids"] and t["exit_fill_ids"] and t["strategy_id"] == "S01_ALPHATREND"
        assert abs(t["exit_qty"] - t["qty"]) < 1e-9 and not t["record_problems"]


def test_equity_identity_chart_last_point_and_drawdown_from_the_same_series(lab):
    _, r = lab
    P = r["portfolio"]
    a, m = P["accounting"], P["metrics"]
    assert all(c["ok"] for c in P["integrity"]), [c for c in P["integrity"] if not c["ok"]]
    final = a["start_equity_usdt"] + a["net_realized_usdt"] + a["unrealized_usdt"] + a["deposits_withdrawals_usdt"]
    assert final == pytest.approx(a["final_equity_usdt"], abs=1e-6)
    assert a["net_realized_usdt"] == pytest.approx(a["gross_realized_usdt"] - a["fees_usdt"], abs=1e-6)  # funding excl.
    assert a["funding_usdt"] is None and not a["funding_included"]                                 # never a silent 0
    assert m["net_pnl_usdt"] == pytest.approx(a["final_equity_usdt"] - 100000, abs=1e-6)
    assert r["equity_curve"][-1][1] == pytest.approx(a["final_equity_usdt"], abs=1e-9)
    assert r["chart"]["last_point_equity_usdt"] == r["chart"]["final_equity_usdt"]
    assert a["risk_agent_final_equity_usdt"] == pytest.approx(a["final_equity_usdt"], abs=0.01)
    # drawdown card == min of the thinned drawdown series (min-preserving thinning)
    assert min(v for _, v in r["drawdown_curve"]) == pytest.approx(m["max_drawdown_pct"], abs=1e-9)
    # slippage is inside the fill prices: informational, not subtracted again
    assert a["slippage_in_fill_prices"] and a["slippage_effect_usdt"] > 0
    closed_net = sum(t["net_usdt"] for t in P["trades"] if t["status"] == "CLOSED")
    assert closed_net == pytest.approx(sum(t["net_realized_usdt"] for t in P["trades"] if t["status"] == "CLOSED"))


def test_downsample_keeps_extremes_and_last_point():
    cur = [(i, 100.0 + (i % 97) - (50 if i == 4321 else 0)) for i in range(20000)]
    d = downsample(cur, 1200)
    assert d[0] == cur[0] and d[-1] == cur[-1]
    assert min(v for _, v in d) == min(v for _, v in cur) and max(v for _, v in d) == max(v for _, v in cur)
    assert [t for t, _ in d] == sorted(t for t, _ in d)


def test_runs_are_independent_and_deterministic(lab):
    cand, r1 = lab
    cfg = C()
    r2 = run_lab(cfg, _p(run_id="bt-other"), cand, None, FILTERS, None, _entries())
    a, b = r1["portfolio"], r2["portfolio"]
    assert a["run_id"] != b["run_id"] and a["run_id"].startswith("bt-test")
    assert a["counters"] == b["counters"] and a["accounting"] == b["accounting"]    # nothing carried over


def test_drawdown_lock_stops_entries_keeps_exits_and_is_recorded():
    cand = {"BTCUSDT": series(1, N, 60000, T0)}
    cfg = C()
    cfg.risk.drawdown_lock_pct = 1.0                   # TEST: a low lock so it triggers inside the fixture
    cfg.risk.reduced.enter_drawdown_pct, cfg.risk.reduced.exit_drawdown_pct = 0.5, 0.3
    # trailing OFF: this fixture needs a position that is still open when the lock triggers (with the tighter
    # trailing-2 rule the fixture's trades close before the lock); the lock / exit behaviour itself is unchanged
    from risk_agent import trailing as TS
    p = dict(_p(), trailing={"version": 1, "general": dict(TS.DEFAULTS, enabled=False), "strategies": {}})
    r = run_one(cfg, p, cand, None, FILTERS, None, ["S01_ALPHATREND"], _entries(), "lock")
    ev = [e for e in r["risk_events"] if "DRAWDOWN_LOCK" in e["events"]]
    assert ev, r["risk_events"]
    lock = ev[0]
    assert lock["equity_usdt"] is not None and lock["drawdown_pct"] >= 1.0 and lock["at_ms"]
    t_lock = lock["at_ms"]
    assert all(t["entry_ms"] <= t_lock for t in r["trades"])          # no new position after the lock
    k = r["counters"]
    assert k["entries_blocked_by_risk_lock"] > 0 or k["risk_reject_reasons"].get("DRAWDOWN_LOCK", 0) > 0
    assert "DRAWDOWN_LOCK" in k["block_reasons"] or "DRAWDOWN_LOCK" in k["risk_reject_reasons"]
    open_at_lock = [t for t in r["trades"] if t["entry_ms"] <= t_lock and (t["exit_ms"] or 10**15) > t_lock]
    # protective exits continue after the lock (this fixture has a position open across the lock)
    assert any(t["status"] == "CLOSED" and t["exit_ms"] > t_lock for t in open_at_lock)
    assert r["risk_config"]["values"]["drawdown_lock_pct"] == 1.0   # the value used is in the run record


def _day(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def test_service_freezes_run_snapshot_and_flags_legacy_results(tmp_path):
    from data_agent.storage import Storage
    cfg = C()
    assert cfg.risk.bot_capital_usdt == 10_000.0
    cs = series(5, 4000, 60000, T0)
    now = T0 + 4000 * IV + 5
    rest = FakeRest(candles={"BTCUSDT": cs}, now=now)
    st = SettingsStore(None)
    svc = BacktestService(cfg, rest, Storage(str(tmp_path / "a.db")), None, st, str(tmp_path), clock=lambda: now,
                          use_process=False)
    body = {"symbols": ["BTCUSDT"], "start": _day(T0 + 3600 * IV), "end": _day(T0 + 3900 * IV),
            "strategies": ["S01_ALPHATREND"], "capital": 100000, "fee_bps": 5, "slippage_bps": 2,
            "include_fees": True, "include_slippage": True, "include_funding": False}

    async def go():
        code, r = svc.start(body)
        assert code == 202, r
        st.update("S01_ALPHATREND", {"timeframe": "4h"})            # form/settings change DURING the run
        await svc.task
        return svc.status_view()
    s = asyncio.new_event_loop().run_until_complete(go())
    assert s["state"] == "DONE", s
    res = svc.result(s["id"])
    run = res["run"]
    assert res["run_id"] == run["run_id"] == "bt-" + s["id"] and res["portfolio"]["run_id"].startswith(run["run_id"])
    assert run["capital_usdt"] == run["sizing_capital_usdt"] == 100000
    assert run["global_risk_capital_usdt"] == 10_000.0                  # shown separately, not used for sizing
    assert run["strategies"][0]["timeframe"] == "15m"                    # frozen at start, not the later 4h
    assert run["risk"]["values"]["bot_capital_usdt"] == 100000 and run["risk"]["hash"]
    assert run["execution_assumptions"]["stop_target_same_bar"].startswith("STOP_FIRST")
    assert run["range"]["semantics"] and run["finished_ms"] and run["data_coverage"]["candles"]
    assert res["integrity_status"] == "OK", res["integrity_failed"]
    ids = {c["id"] for c in res["portfolio"]["integrity"]}
    assert {"RUN_SNAPSHOT_UNCHANGED", "RUN_SNAPSHOT_COMPLETE", "EQUITY_IDENTITY", "CHART_LAST_POINT"} <= ids
    lst = svc.list_results()[0]
    assert lst["run_id"] == run["run_id"] and lst["capital"] == 100000 and lst["integrity_status"] == "OK"
    json.dumps(res, allow_nan=False)
    # an old (format 1) result file is shown, but flagged as not verified
    old = copy.deepcopy(res)
    for k in ("run", "run_id", "integrity_status", "integrity_failed", "result_format"):
        old.pop(k, None)
    old["id"] = "20260101-000000-legacy"
    (tmp_path / "backtests" / (old["id"] + ".json")).write_text(json.dumps(old), encoding="utf-8")
    lg = svc.result(old["id"])
    assert lg["integrity_status"] == "LEGACY_UNVERIFIED" and lg["legacy_note"]
    assert next(x for x in svc.list_results() if x["id"] == old["id"])["integrity_status"] == "LEGACY_UNVERIFIED"
