"""MEMOBOT-OPT-004 T01 - order lifecycle over the adapter's {trade_id: record} MAPPING.

`reports.daily.demo_trades` returns a dict, not a list.  Before this fix `lifecycle()` iterated the trade-id strings
and the daily report's 'Emir yaşam döngüsü' section died with
`AttributeError: 'str' object has no attribute 'get'`.  Legacy / corrupt rows and string blockers must not raise.
"""
from binance_link import lifecycle as LC


def _tr(**kw):
    base = {"strategy_id": "S11", "symbol": "EVAAUSDT", "created_ms": 1000}
    base.update(kw)
    return base


def test_lifecycle_accepts_the_adapter_mapping():
    recs = {"t1": _tr(state="SKIPPED", blockers=["SYMBOL_NOT_TRADING:PENDING_TRADING"]),
            "t2": _tr(state="OPEN", entry_qty=1, entry_order_id=7, symbol="BTCUSDT")}
    lc = LC.lifecycle(recs, 0, 2000)
    assert lc["S11"]["submitted_to_adapter"] == 2
    assert lc["S11"]["UNSUPPORTED_IN_ENVIRONMENT"] == 1 and lc["S11"]["opened"] == 1
    assert lc["S11"]["unsupported_symbols"] == {"EVAAUSDT": 1}
    assert LC.duplicate_signals(recs, 600_000) == []


def test_legacy_and_malformed_records_never_raise():
    # a string row (corrupt legacy export), a string blocker and a dict blocker
    recs = {"a": "GARBAGE", "b": _tr(state="SKIPPED", blockers="SYMBOL_NOT_ON_TESTNET:EVAAUSDT"),
            "c": _tr(state="SKIPPED", blockers=[{"code": "CANCELLED_BEFORE_SEND"}], symbol="XUSDT")}
    lc = LC.lifecycle(recs)
    assert lc["S11"]["UNSUPPORTED_IN_ENVIRONMENT"] == 1 and lc["S11"]["CANCELLED_BEFORE_SEND"] == 1
    assert LC.classify("GARBAGE") == "UNKNOWN" and LC.spec_state("GARBAGE") == "UNKNOWN"
    assert LC.records(None) == [] and LC.records(123) == []


def test_daily_report_lifecycle_section_no_longer_errors():
    from reports.daily import _lifecycle
    out = _lifecycle({"t1": _tr(state="OPEN", entry_qty=1, entry_order_id=1)}, 0, 2000)
    assert "error" not in out and out["S11"]["opened"] == 1


# ---------------------------------------------------------------- OPT-004 Adım 2 (SYNTHETIC TEST FIXTURES only)
def test_t30_error_classes():
    from binance_link.lifecycle import error_class
    assert error_class({"state": "OPEN", "entry_qty": 1}) is None
    assert error_class({"state": "SKIPPED", "blockers": ["SYMBOL_NOT_ON_TESTNET"]}) == "DEMO_UNSUPPORTED"
    assert error_class({"state": "SKIPPED", "blockers": ["CANCELLED_BEFORE_SEND:KILL_SWITCH"]}) == "CANCELLED"
    assert error_class({"state": "SKIPPED", "blockers": ["RISK_HALT"]}) == "RISK_REJECT"
    assert error_class({"state": "SKIPPED", "blockers": ["MARK_STALE"]}) == "DATA_MISSING"
    assert error_class({"state": "NOT_OPENED", "entry_result": "REJECTED"}) == "API_ERROR"
    assert error_class("legacy-string") == "OTHER"


def test_t14_economic_record_is_shadow_and_never_assumes():
    from orchestrator import signal_score as SS
    e = SS.economic_observe("LONG", 100.0, 98.0, target_r=2.0, cost_ratio=0.002)
    assert e["mode"] == "SHADOW" and e["used_in_score"] is False and e["blocks"] is False
    assert e["movement_cost_ratio"] == 20.0 and e["expected_net_return_r"] == 1.9 and e["would_block"] is False
    assert SS.economic_observe("LONG", 100.0, 99.9, target_r=1.0, cost_ratio=0.002)["would_block"] is True
    assert SS.economic_observe("LONG", 100.0, 98.0, target_r=2.0, cost_ratio=None)["status"] == "UNRATED"
    assert SS.economic_observe("LONG", 100.0, 98.0, cost_ratio=0.002)["status"] == "UNRATED"


def test_t17_score_monotonicity_unrated_below_sample_and_measured_above():
    from reports.daily import score_monotonicity
    few = [{"origin": "BOT", "status": "CLOSED", "signal_score": 70, "r_multiple": 1.0}] * 5
    assert score_monotonicity(few)["status"] == "UNRATED"
    rows = [{"origin": "BOT", "status": "CLOSED", "signal_score": s, "r_multiple": (s - 60) / 20}
            for s in range(40, 100, 2)] + [{"origin": "BOT", "status": "CLOSED", "signal_score": None, "r_multiple": 1}]
    m = score_monotonicity(rows)
    assert m["status"] == "MEASURED" and m["spearman"] == 1.0 and m["monotonic"] is True
    assert m["excluded_unscored_or_unrated"] == 1
