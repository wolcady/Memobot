"""OPT-004 T13 - profit-protection measurements (stop fill report + daily 'Kâr koruma').
ALL trades / candles / events below are SYNTHETIC TEST FIXTURES (no Binance, no orders).  Values are measurements of the
fixtures, not results of any strategy."""
from datetime import date
from types import SimpleNamespace

import pytest

from binance_link import protection_metrics as PM
from binance_link import testnet_exec as TX
from reports import daily as D
from strategy_agent.store import StrategyStore

DAY = date(2026, 11, 28)
F, T = D.day_bounds(DAY)
O = F + 3_600_000
X = O + 1_800_000
IV = D.IV15


def candles(hi, lo):
    """three 15m bars covering [O, X]; the extreme sits in the middle bar"""
    return [(O, 100.0, 99.5), (O + IV, hi, lo), (O + 2 * IV, 100.0, 99.5)]


def cyc(i=1, direction="LONG", net=0.5, rec="COMPLETE", r=1.0, close_source="STOP_LOSS", tid=None, pid=None):
    long_ = direction == "LONG"
    return {"cycle_id": f"c{i}", "symbol": "XUSDT", "direction": direction, "status": "CLOSED", "origin": "BOT",
            "strategy_id": "S02_EMA_TREND", "opened_ms": O, "closed_ms": X, "entry_avg": 100.0, "exit_avg": 101.0,
            "close_source": close_source, "net_pnl_usdt": net, "reconciliation": rec, "r_multiple": r,
            "rating_status": "RATED", "bot_trade_id": tid or f"t{i}", "position_id": pid or f"p{i}",
            "risk_basis": {"entry": 100.0, "initial_stop": 99.0 if long_ else 101.0}}


def row(c, exit_reason="TRAILING_STOP", cand=None, hi=103.0, lo=99.5):
    if cand is None:
        cand = candles(hi, lo) if c["direction"] == "LONG" else candles(100.0, lo)
    return D.trade_row(c, {"exit_reason": exit_reason} if exit_reason else None, cand)


def ev(pid, kind, at=X - 1000, best=None):
    return {"event": "STOP_UPDATED", "position_id": pid, "bot_trade_id": None, "change_kind": kind, "at_ms": at,
            "trail_update": None if best is None else {"best_price": best}}


# ------------------------------------------------------------------ capture / giveback
def test_capture_giveback_long_and_short():
    long_ = row(cyc(1, "LONG", r=1.0), hi=103.0)                         # mfe (103-100)/1 = 3.0
    short = row(cyc(2, "SHORT", r=-0.5), lo=97.0)                        # mfe (100-97)/1 = 3.0
    assert long_["excursion"]["mfe_r"] == 3.0 and short["excursion"]["mfe_r"] == 3.0
    p = D.profit_protection([long_, short], [])
    assert p["status"] == "OK" and p["capture"]["n"] == 2 and p["giveback"]["n"] == 2
    only_long = D.profit_protection([long_], [])
    assert only_long["capture"]["median"] == pytest.approx(0.3333, abs=1e-4)
    assert only_long["giveback"]["median"] == pytest.approx(0.6667, abs=1e-4)
    only_short = D.profit_protection([short], [])
    assert only_short["capture"]["median"] == pytest.approx(-0.1667, abs=1e-4)
    assert only_short["giveback"]["median"] == pytest.approx(1.1667, abs=1e-4)
    assert only_long["measurement"] is True and only_long["high_mfe_r"] == 1.0


# ------------------------------------------------------------------ net-negative after high MFE
def test_net_negative_after_high_mfe_caught_positive_not_and_paths_separate():
    neg_p1 = row(cyc(1, net=-0.2, r=-0.2), hi=102.0)                      # path EXIT_REASON, mfe 2.0
    pos_p1 = row(cyc(2, net=0.4, r=0.4), hi=102.0)                        # positive: not counted
    neg_p2 = row(cyc(3, net=-0.1, r=-0.1), exit_reason="STOP", hi=102.0)  # path LAST_STOP_KIND only
    low_mfe = row(cyc(4, net=-0.3, r=-0.3), hi=100.5)                     # mfe 0.5 < 1.0: not high
    both = row(cyc(5, net=-0.05, r=-0.05), hi=101.5)                      # both paths
    events = [ev("p3", "ATR_TRAILING"), ev("p5", "PROFIT_LOCK")]
    p = D.profit_protection([neg_p1, pos_p1, neg_p2, low_mfe, both], events)
    nn = p["net_negative_after_high_mfe"]
    assert p["trailing_exits"] == {"n": 5, "exit_reason_n": 4, "last_stop_kind_n": 2, "both_n": 1}
    assert p["high_mfe_n"] == 4 and nn["n"] == 3
    assert nn["exit_reason_n"] == 2 and nn["last_stop_kind_n"] == 2 and nn["both_n"] == 1
    assert {x["cycle_id"] for x in nn["rows"]} == {"c1", "c3", "c5"}


def test_last_stop_kind_requires_stop_type_exit_and_last_event():
    target_hit = row(cyc(1, net=-0.2, close_source="TARGET"), exit_reason="TARGET", hi=102.0)
    moved_later = row(cyc(2, net=-0.2), exit_reason="STOP", hi=102.0)
    p = D.profit_protection([target_hit, moved_later], [ev("p1", "ATR_TRAILING"), ev("p2", "ATR_TRAILING", at=X - 2000),
                                                       ev("p2", "BREAKEVEN", at=X - 1000)])
    assert p["trailing_exits"]["n"] == 0 and "NO_TRAILING_EXITS" in p["reasons"] and p["status"] == "UNRATED"


def test_net_incomplete_is_unrated_never_zero():
    inc = row(cyc(1, net=None, rec="INCOMPLETE", r=None), hi=102.0)
    p = D.profit_protection([inc], [])
    assert p["net_negative_after_high_mfe"]["n"] == 0 and p["unrated_reasons"]["NET_INCOMPLETE"] == 1
    assert p["unrated_reasons"]["R_MULTIPLE_MISSING"] == 1 and p["capture"]["n"] == 0 and p["capture"]["median"] is None
    assert p["status"] == "UNRATED"


def test_missing_candles_mfe_unavailable():
    r = row(cyc(1, net=-0.2), cand=[])
    assert r["excursion"] is None
    p = D.profit_protection([r], [])
    assert p["unrated_reasons"] == {"MFE_UNAVAILABLE": 1} and p["high_mfe_n"] == 0 and p["capture"]["n"] == 0


def test_mfe_not_positive_excluded_from_capture():
    r = row(cyc(1, net=-0.2, r=-1.0), cand=candles(100.0, 99.0))           # LONG: high == entry -> mfe 0.0
    assert r["excursion"]["mfe_r"] == 0.0
    p = D.profit_protection([r], [])
    assert p["unrated_reasons"] == {"MFE_NOT_POSITIVE": 1} and p["capture"]["n"] == 0 and p["giveback"]["n"] == 0


def test_mfe_cross_check_against_event_best_price_is_informational():
    r = row(cyc(1, net=-0.2, r=-0.2), hi=102.0)
    p = D.profit_protection([r], [ev("p1", "ATR_TRAILING", best=102.0)])
    assert p["mfe_cross_check"]["n"] == 1 and p["mfe_cross_check"]["max_abs_diff_r"] == 0.0


def test_empty_and_event_store_unavailable():
    p = D.profit_protection([], [])
    assert p["status"] == "UNRATED" and p["reasons"] == ["NO_TRAILING_EXITS"] and p["closed_n"] == 0
    assert p["capture"]["median"] is None
    p2 = D.profit_protection([row(cyc(1), hi=102.0)], None)
    assert "EVENT_STORE_UNAVAILABLE" in p2["reasons"] and p2["trailing_exits"]["n"] == 1


# ------------------------------------------------------------------ stop fill report
def _closed(sym, direction, stop, exit_avg, reason="STOP", closed=X, **kw):
    tr = {"trade_id": f"{sym}-{direction}-{exit_avg}", "symbol": sym, "direction": direction, "state": "CLOSED",
          "exit_reason": reason, "exit_avg": exit_avg, "closed_ms": closed, "stop": {"price": stop}}
    tr.update(kw)
    TX._slippage(tr)                                       # the stored per-trade value, as the adapter writes it
    return tr


def test_stop_fill_adverse_sign_long_and_short():
    trs = [_closed("A", "LONG", 100.0, 99.5),              # sold below the stop: adverse +50 bps
           _closed("B", "SHORT", 100.0, 100.5),            # bought back above the stop: adverse +50 bps
           _closed("C", "LONG", 100.0, 100.2, reason="TRAILING_STOP"),   # better than the trigger: -20 bps
           _closed("D", "SHORT", 100.0, 99.9)]             # better: -10 bps
    r = PM.stop_fill_report(trs, F, T)
    assert r["status"] == "OK" and r["n"] == 4 and r["adverse_n"] == 2
    assert r["worst_bps"] == pytest.approx(50.0) and r["measurement"] is True
    assert r["median_bps"] is not None and -20.0 <= r["median_bps"] <= 50.0
    assert r["p90_bps"] == pytest.approx(50.0)
    assert r["by_symbol_top"][0]["worst_bps"] == pytest.approx(50.0)
    assert {t["symbol"] for t in r["by_symbol_top"][:2]} == {"A", "B"}


def test_stop_fill_legacy_missing_and_empty():
    legacy = {"trade_id": "L", "symbol": "L", "direction": "LONG", "state": "CLOSED", "exit_reason": "STOP",
              "exit_avg": 99.0, "closed_ms": X, "stop": {"price": 100.0}}          # no exit_slippage_bps (older record)
    no_stop = {"trade_id": "S", "symbol": "S", "direction": "LONG", "state": "CLOSED", "exit_reason": "STOP",
               "exit_avg": 99.0, "closed_ms": X, "exit_slippage_bps": None}
    no_fill = {"trade_id": "N", "symbol": "N", "direction": "LONG", "state": "CLOSED", "exit_reason": "TRAILING_STOP",
               "closed_ms": X, "stop": {"price": 100.0}, "exit_slippage_bps": None}
    r = PM.stop_fill_report([legacy, no_stop, no_fill], F, T)
    assert r["status"] == "UNRATED" and r["n"] == 0 and r["median_bps"] is None and r["worst_bps"] is None
    assert r["unrated_reasons"] == {"SLIPPAGE_NOT_COMPUTED": 1, "STOP_PRICE_MISSING": 1, "EXIT_FILL_MISSING": 1}
    ok = _closed("A", "LONG", 100.0, 99.0)
    mixed = PM.stop_fill_report([legacy, ok], F, T)
    assert mixed["status"] == "OK" and mixed["n"] == 1 and mixed["unrated_n"] == 1
    empty = PM.stop_fill_report([_closed("T", "LONG", 100.0, 101.0, reason="TARGET"), {}], F, T)
    assert empty["status"] == "UNRATED" and empty["reasons"] == ["NO_STOP_EXITS"] and empty["stop_exits"] == 0
    # outside the window / test trades are not counted
    assert PM.stop_fill_report([ok], T, T + 1)["reasons"] == ["NO_STOP_EXITS"]
    assert PM.stop_fill_report([{**ok, "test": True}], F, T)["reasons"] == ["NO_STOP_EXITS"]


# ------------------------------------------------------------------ build() smoke (SYNTHETIC)
def test_build_smoke_json_key_and_markdown_section():
    c = cyc(1, net=-0.2, r=-0.2)
    tr = _closed("XUSDT", "LONG", 100.0, 99.5, reason="TRAILING_STOP")
    ledger = SimpleNamespace(db=SimpleNamespace(cycles=lambda env: [c]), env="TESTNET", positions=[], positions_ms=None)
    ctx = SimpleNamespace(link=SimpleNamespace(ledger=ledger, testnet=SimpleNamespace(trades={"t1": tr})),
                          orchestrator=SimpleNamespace(store=StrategyStore()), engine=None, storage=None, cfg=None,
                          runner=None, scan=None)
    body, md, _, _ = D.build(ctx, DAY, T + 1000)
    pp = body["summary"]["profit_protection"]
    assert {"day", "last30", "stop_fill"} <= set(pp)
    assert pp["day"]["trailing_exits"]["n"] == 1 and pp["day"]["unrated_reasons"] == {"MFE_UNAVAILABLE": 1}   # no candles
    assert pp["stop_fill"]["day"]["n"] == 1 and pp["stop_fill"]["day"]["worst_bps"] == pytest.approx(50.0)
    assert "### Kâr koruma" in md and "MFE_UNAVAILABLE" in md and "UNRATED" in md
    assert "kârlılık iddiası değildir" in md


def test_build_smoke_empty_day():
    ledger = SimpleNamespace(db=SimpleNamespace(cycles=lambda env: []), env="TESTNET", positions=[], positions_ms=None)
    ctx = SimpleNamespace(link=SimpleNamespace(ledger=ledger, testnet=SimpleNamespace(trades={})),
                          orchestrator=SimpleNamespace(store=StrategyStore()), engine=None, storage=None, cfg=None,
                          runner=None, scan=None)
    body, md, _, _ = D.build(ctx, DAY, T + 1000)
    pp = body["summary"]["profit_protection"]
    assert pp["day"]["status"] == "UNRATED" and "NO_TRAILING_EXITS" in pp["day"]["reasons"]
    assert pp["stop_fill"]["day"]["reasons"] == ["NO_STOP_EXITS"]
    assert "### Kâr koruma" in md
