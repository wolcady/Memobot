"""ADIM4 (core bugs + sync): CUTOFF_IN_FUTURE on the tick / deferred / S11 paths, BINANCE_DEMO readiness after a
reconnect, entry-guard record <-> runtime sync, end-of-day open-position / unrealized PnL reconciliation and the
signal -> fill funnel by Cycle ID.  Every price, position and record here is TEST FIXTURE data (no network)."""
import json
from types import SimpleNamespace

import pytest

from data_agent.pipeline import Pipeline

IV = 900_000


# ------------------------------------------------------------------ 1. CUTOFF_IN_FUTURE
class TickEngine:
    storage_failed = False
    syms = {}

    def __init__(self, now_ms, pkts):
        self.now_ms, self.pkts = now_ms, pkts

    def tick(self, now_ms):
        self.now_ms = max(self.now_ms, now_ms)          # same rule as data_agent.engine.advance_time
        out, self.pkts = self.pkts, []
        return out


class Orch:
    def __init__(self):
        self.seen = []

    def data_tick(self, fn, t):
        return fn(t)

    def before(self, t):
        return []

    def after(self, t, light=False):
        self.seen.append(("after", t))
        return []

    def on_data(self, pkts, ctxs, now):
        self.seen.append(("on_data", now))
        return []


def test_tick_path_passes_engine_time_with_frozen_packets():
    pkt = {"event_type": "bar_closed", "symbol": "BTCUSDT", "decision_cutoff_at_ms": 10_500}
    p = Pipeline(SimpleNamespace(), TickEngine(11_000, [pkt]))
    p.orchestrator = Orch()
    p.tick(9_000)                                               # timer time older than the engine clock
    assert ("on_data", 11_000) in p.orchestrator.seen


def test_tick_without_packets_keeps_tick_time():
    p = Pipeline(SimpleNamespace(), TickEngine(11_000, []))
    p.orchestrator = Orch()
    p.tick(9_000)
    assert ("on_data", 9_000) in p.orchestrator.seen


def _bare_orch(**kw):
    from orchestrator.orchestrator import Orchestrator
    o = Orchestrator.__new__(Orchestrator)
    for k, v in kw.items():
        setattr(o, k, v)
    return o


def _pkt(closed=True, cut=IV + 500):
    c = {"open_time_ms": 0}
    if closed is not None:
        c["closed"] = closed
    return {"candle": c, "quality": {"state": "READY"}, "bar_open_time_ms": 0, "decision_cutoff_at_ms": cut,
            "available_at_ms": cut}


def test_candle_without_closed_flag_is_not_a_closed_candle():
    o = _bare_orch()
    assert "CANDLE_NOT_CLOSED" in o.validate_packet(_pkt(closed=None), IV + 1_000)
    assert "CANDLE_NOT_CLOSED" in o.validate_packet(_pkt(closed=False), IV + 1_000)
    assert o.validate_packet(_pkt(closed=True), IV + 1_000) == []


def test_deferred_run_is_judged_on_the_orchestrator_clock_not_on_an_older_time():
    o = _bare_orch(now=IV + 1_000)                              # the orchestrator has already seen IV+1000
    assert "CUTOFF_IN_FUTURE" not in o.validate_packet(_pkt(), IV + 100)
    o.now = 0
    assert "CUTOFF_IN_FUTURE" in o.validate_packet(_pkt(), IV + 100)     # a real future cutoff is still refused


def test_s11_clock_uses_measured_exchange_offset_only_within_the_skew_bound():
    eng = SimpleNamespace(clock_synced=True, clock_offset_ms=40)
    o = _bare_orch(now=0, mode="BINANCE_DEMO", engine_ref=eng)
    clk, basis = o._s11_clock(1_000)
    assert clk == 1_040 and basis.startswith("exchange_clock")
    eng.clock_offset_ms = -40                                    # local clock ahead: never moved forward
    assert o._s11_clock(1_000)[0] == 1_000
    eng.clock_offset_ms = 5_000                                  # too large: local clock only (fail closed)
    assert o._s11_clock(1_000) == (1_000, "local_clock (offset 5000 ms > 1000 ms sınırı)")
    eng.clock_synced = False
    o.clock_offset_fn = None
    assert o._s11_clock(1_000)[0] == 1_000 and "ölçülmedi" in o._s11_clock(1_000)[1]
    o.clock_offset_fn = lambda: 25                               # fallback: demo adapter's sync_time
    assert o._s11_clock(1_000) == (1_025, "exchange_clock (binance_demo offset 25 ms)")


def test_cutoff_diag_names_the_offset_source():
    o = _bare_orch(engine_ref=SimpleNamespace(clock_synced=True, clock_offset_ms=12, processing_backlog_ms=None))
    d = o._cutoff_diag("BTCUSDT", "15m", 2_000, 0, 1_000, "binance")
    assert d["clock_offset_ms"] == 12 and d["clock_offset_source"] == "data_agent"


def test_s11_path_refuses_a_minute_not_closed_yet_and_records_the_clock_basis():
    T_END = 1_760_000_400_000 - 1_760_000_400_000 % (3_600_000 * 4)            # fixture clock (as test_s11)
    from execution_agent.agent import ExecutionAgent
    from execution_agent.candle import CandleMarket
    from orchestrator.orchestrator import Orchestrator
    from risk_agent.manager import RiskManager

    from .fixtures_market import FILTERS
    from .test_execution import C
    cfg = C()
    cfg.symbols = ["BTCUSDT"]
    mk = CandleMarket(cfg.symbols, FILTERS)
    mk.set_close("BTCUSDT", 100.0, T_END)
    risk = RiskManager(cfg, "REPLAY", run_id="r", data=mk, price_basis="CANDLE_CLOSE_APPROX")
    ex = ExecutionAgent(cfg, "CANDLE_APPROXIMATION", run_id="x", data=mk, risk=risk)
    orch = Orchestrator(cfg, "BACKTEST", data=mk, strategy=None, risk=risk, execution=ex, run_id="o",
                        clock=lambda: 0.0)
    dec = {"decision_ms": T_END, "status": "DECIDED", "decision_id": f"s11:{T_END}", "universe": ["BTCUSDT"],
           "candidates": []}
    it = {"symbol": "BTCUSDT", "direction": "LONG", "close": 100.0, "available_ms": T_END}
    out = orch.on_s11(dec, [it], {}, T_END - 1)                # the minute closing at T has not closed yet
    run = [x for x in out if x["record_kind"] == "run"][0]
    assert "CUTOFF_IN_FUTURE" in run["data"]["validation_reasons"]
    assert run["data"]["decision_clock_basis"] == "backtest_clock" and run["outcome"] != "SIMULATED_ORDER_SUBMITTED"
    dec2 = {**dec, "decision_ms": T_END + 30_000, "decision_id": "s11:odd"}
    out = orch.on_s11(dec2, [it], {}, T_END + 60_000)          # not a minute boundary
    run = [x for x in out if x["record_kind"] == "run"][0]
    assert "TIMESTAMP_INCONSISTENT" in run["data"]["validation_reasons"]


# ------------------------------------------------------------------ 2. BINANCE_DEMO readiness
def _tn():
    from .test_testnet_exec import FakeDemo, _svc
    sv = _svc(FakeDemo())
    tn = sv.testnet
    tn.primary = True
    return sv, tn


def test_entries_wait_for_a_reconciliation_after_the_stream_reconnects():
    sv, tn = _tn()
    assert "EXCHANGE_RECONCILIATION_PENDING" in tn.entry_blockers()
    tn.reconcile()
    sv.sync["TESTNET"]["stream"] = {"connected_ms": tn.reconciled_ms - 10}
    assert not any(b.startswith("RECONNECT") for b in tn.entry_blockers())
    sv.sync["TESTNET"]["stream"] = {"connected_ms": tn.reconciled_ms + 5_000}      # stream dropped and came back
    assert tn.reconnect_pending() and "RECONNECT_RECONCILIATION_PENDING" in tn.entry_blockers()
    assert tn.submit("entry", cand={"signal_id": "x"}, dec={}, symbol="BTCUSDT") is None   # nothing is queued
    tn.reconcile(True)
    tn.reconciled_ms = sv.sync["TESTNET"]["stream"]["connected_ms"] + 1
    assert not tn.reconnect_pending() and "RECONNECT_RECONCILIATION_PENDING" not in tn.entry_blockers()
    r = tn.readiness()
    assert r["reconnect_pending"] is False and r["stream_connected_ms"] == sv.sync["TESTNET"]["stream"]["connected_ms"]
    assert any("RECONNECT_RECONCILIATION_PENDING" in e["codes"] for e in r["events"])   # the transition was kept


def test_reconnect_reconciliation_leaves_a_sending_entry_to_the_worker():
    sv, tn = _tn()
    tn.reconcile()
    tn.trades["tn-1"] = {"trade_id": "tn-1", "signal_id": "s1", "symbol": "BTCUSDT", "state": "SENDING",
                         "entry_client_id": "mbe1"}
    fake_pos = tn._positions_all
    tn._positions_all = lambda cl: {"BTCUSDT": {"amount": 0.01}}          # the in-flight entry already filled
    tn.reconcile(True)
    assert tn.trades["tn-1"]["state"] == "SENDING" and "BTCUSDT" not in tn.unknown_positions
    tn._positions_all = fake_pos


def test_stream_down_is_still_its_own_blocker():
    sv, tn = _tn()
    tn.reconcile()
    sv.sync["TESTNET"]["state"] = "CONNECTING"
    bl = tn.entry_blockers()
    assert "USER_STREAM_NOT_CONNECTED" in bl and tn.stream_connected_ms() is None


# ------------------------------------------------------------------ 3. entry guards sync
def _rm(tmp_path, file_settings=None):
    from risk_agent.manager import RiskManager

    from .test_execution import C
    if file_settings is not None:
        (tmp_path / "entry_guards.json").write_text(json.dumps({"settings": file_settings, "updated_at_ms": 111,
                                                                 "by": "test"}), encoding="utf-8")
    return RiskManager(C(), "REPLAY", run_id="r", limits_path=str(tmp_path / "risk_limits.json"))


def test_saved_record_and_runtime_are_reported_in_sync(tmp_path):
    rm = _rm(tmp_path, {"enabled": True, "daily_stop_limit": 8})
    v = rm.guards_view(0)
    assert v["sync"]["state"] == "IN_SYNC" and v["enabled"] is True and v["revision"] == 111
    (tmp_path / "x").mkdir()
    assert _rm(tmp_path / "x").guards_view(0)["sync"]["state"] == "CONFIG_ONLY"


def test_outside_edit_is_shown_and_applied_only_on_reload(tmp_path):
    rm = _rm(tmp_path, {"enabled": False})
    p = tmp_path / "entry_guards.json"
    import os
    import time
    time.sleep(0.01)
    p.write_text(json.dumps({"settings": {"enabled": True}, "updated_at_ms": 222, "by": "elle"}), encoding="utf-8")
    os.utime(p, ns=(time.time_ns(), time.time_ns() + 10_000_000))
    y = rm.guards_sync(0)
    assert y["state"] == "FILE_CHANGED_EXTERNALLY" and y["diff"] == [{"key": "enabled", "runtime": False, "saved": True}]
    assert rm.guards.enabled is False                                     # never applied silently
    code, out, recs = rm.guards_post({"confirm": True, "reload": True}, 5, by="op")
    assert code == 200 and rm.guards.enabled is True and recs[0]["kind"] == "ENTRY_GUARDS_RELOADED"
    assert out["entry_guards"]["sync"]["state"] == "IN_SYNC" and out["entry_guards"]["revision"] == 222


def test_stale_form_cannot_overwrite_a_newer_save(tmp_path):
    rm = _rm(tmp_path, {"enabled": True})
    code, _, _ = rm.guards_post({"confirm": True, "enabled": False, "base_revision": 111}, 1_000, by="laptop")
    assert code == 200 and rm.guards.enabled is False
    code, out, recs = rm.guards_post({"confirm": True, "enabled": True, "base_revision": 111}, 2_000, by="telefon")
    assert code == 409 and recs == [] and rm.guards.enabled is False and out["revision"] == 1_000
    saved = json.loads((tmp_path / "entry_guards.json").read_text(encoding="utf-8"))
    assert saved["settings"]["enabled"] is False and saved["updated_at_ms"] == 1_000
    code, _, _ = rm.guards_post({"confirm": True, "daily_stop_limit": 9}, 3_000, by="eski istemci")   # no revision
    assert code == 200 and rm.guards.s["daily_stop_limit"] == 9


def test_unreadable_record_keeps_runtime_and_reload_refuses(tmp_path):
    rm = _rm(tmp_path, {"enabled": True})
    (tmp_path / "entry_guards.json").write_text("{bozuk", encoding="utf-8")
    assert rm.guards_sync(0)["state"] == "FILE_UNREADABLE" and rm.guards.enabled is True
    code, _, recs = rm.guards_post({"confirm": True, "reload": True}, 5)
    assert code == 400 and recs == [] and rm.guards.enabled is True


# ------------------------------------------------------------------ 4. end of day + funnel
def test_eod_reconciliation_matches_ledger_and_exchange_and_checks_the_unrealized_sum():
    from reports.daily import eod_reconciliation
    to = 10 * 86_400_000
    open_end = [{"cycle_id": "cy-1", "symbol": "BTCUSDT", "direction": "LONG", "origin": "BOT"},
                {"cycle_id": "cy-2", "symbol": "ETHUSDT", "direction": "SHORT", "origin": "BOT"}]
    eod = {"positions_ms": to - 60_000, "unrealized_pnl_usdt": 3.0, "positions": [
        {"symbol": "BTCUSDT", "direction": "LONG", "amount": 0.01, "unrealized_pnl": 5.0},
        {"symbol": "SOLUSDT", "direction": "LONG", "amount": 1.0, "unrealized_pnl": -2.0}]}
    r = eod_reconciliation(open_end, eod, to)
    assert r["status"] == "MISMATCH" and [x["symbol"] for x in r["matched"]] == ["BTCUSDT"]
    assert [x["cycle_ids"] for x in r["ledger_only"]] == [["cy-2"]] and r["exchange_only"][0]["symbol"] == "SOLUSDT"
    assert r["unrealized_sum_usdt"] == 3.0 and r["unrealized_identity_difference_usdt"] == 0
    assert r["unrealized_bot_usdt"] == 5.0 and r["unrealized_manual_usdt"] == -2.0
    ok = eod_reconciliation(open_end[:1], {**eod, "positions": eod["positions"][:1], "unrealized_pnl_usdt": 5.0}, to)
    assert ok["status"] == "OK" and ok["reasons"] == []


def test_eod_reconciliation_never_counts_missing_data_as_zero():
    from reports.daily import eod_reconciliation
    to = 10 * 86_400_000
    assert eod_reconciliation([], None, to)["status"] == "UNRATED"
    r = eod_reconciliation([], {"positions_ms": None, "positions_error": "timeout"}, to)
    assert r["status"] == "UNRATED" and "POSITIONS_NOT_READ" in r["reasons"] and r["exchange_open"] is None
    r = eod_reconciliation([{"symbol": "BTCUSDT", "direction": "LONG", "origin": "BOT", "cycle_id": "c"}],
                           {"positions_ms": to - 3_600_000, "unrealized_pnl_usdt": None,
                            "positions": [{"symbol": "BTCUSDT", "direction": "LONG", "amount": 1, "unrealized_pnl": None}]}, to)
    assert r["status"] == "UNRATED" and r["unrealized_sum_usdt"] is None
    assert {"EOD_READING_STALE", "UNREALIZED_VALUE_MISSING"} <= set(r["reasons"])


def test_cycle_funnel_joins_by_signal_id_and_lists_orphans():
    from reports.daily import cycle_funnel
    runs = [{"counts": {"raw_candidates": 5, "risk_approved": 3, "orders_simulated": 3}}]
    snaps = [{"ids": {"signal_id": s}, "decision": {"symbol": "BTCUSDT", "strategy_id": "S01"}, "at_ms": 10}
             for s in ("a", "b", "c")]
    trades = {"t1": {"trade_id": "t1", "signal_id": "a", "state": "CLOSED", "entry_qty": 1},
              "t2": {"trade_id": "t2", "signal_id": "b", "state": "SKIPPED", "blockers": ["SYMBOL_NOT_TRADING:X"]}}
    cycles = [{"cycle_id": "cy-a", "signal_id": "a", "origin": "BOT", "status": "CLOSED", "opened_ms": 20, "symbol": "BTCUSDT"},
              {"cycle_id": "cy-z", "signal_id": "zz", "origin": "BOT", "status": "OPEN", "opened_ms": 30, "symbol": "ETHUSDT"},
              {"cycle_id": "cy-m", "signal_id": None, "origin": "MANUAL", "status": "OPEN", "opened_ms": 30, "symbol": "X"}]
    f = cycle_funnel(runs, snaps, [], trades, cycles, 0, 100)
    assert f["stages"] == {"signals": 5, "risk_approved": 3, "orders_in_runs": 3, "order_submitted": 3,
                           "adapter_recorded": 2, "exchange_filled": 1, "cycle_opened": 1, "cycle_closed": 1}
    assert f["stopped_at"] == {"NOT_FILLED": 1, "ADAPTER_RECORD_MISSING": 1}
    assert [r["cycle_id"] for r in f["rows"] if r["signal_id"] == "a"] == ["cy-a"]
    assert f["orphan_cycles_n"] == 1 and f["orphan_cycles"][0]["cycle_id"] == "cy-z"
    f2 = cycle_funnel(runs, snaps, [{"ref_id": "zz"}], trades, cycles, 0, 100)     # decided the day before
    assert f2["orphan_cycles_n"] == 0


def test_daily_report_carries_both_new_sections():
    from datetime import date

    from reports import daily as D
    d = date(2026, 12, 4)
    body, md, _, _ = D.build(SimpleNamespace(), d, D.day_bounds(d)[1] + 1)
    assert body["summary"]["eod_reconciliation"]["status"] == "UNRATED"
    assert "stages" in body["cycle_funnel"] and "Sinyal → dolum hunisi" in md
    assert "Gün sonu açık pozisyon mutabakatı" in md
