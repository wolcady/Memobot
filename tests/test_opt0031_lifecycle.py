"""OPT-003.1 B3/B4 - lifecycle vocabulary, duplicate-signal detection, symbol status cache refresh, net PnL identity."""
import pytest

from binance_link import lifecycle as LC


def test_spec_states_and_submitted_never_opened():
    cases = [({"state": "SKIPPED", "blockers": ["SYMBOL_NOT_TRADING:PENDING_TRADING"]}, "RISK_APPROVED"),
             ({"state": "SENDING"}, "ORDER_SUBMITTED"), ({"state": "SENDING", "entry_order_id": 5}, "EXCHANGE_ACCEPTED"),
             ({"state": "NOT_OPENED", "entry_result": "EXPIRED"}, "EXPIRED"),
             ({"state": "NOT_OPENED", "entry_result": "REJECTED"}, "REJECTED"),
             ({"state": "OPEN", "entry_qty": 1}, "FILLED"), ({"state": "OPEN", "entry_qty": 1, "partial_entry": {"status": "EXPIRED"}}, "PARTIALLY_FILLED"),
             ({"state": "WEIRD"}, "UNKNOWN")]
    for tr, want in cases:
        assert LC.spec_state(tr) == want and want in LC.SPEC_STATES
    assert "ORDER_SUBMITTED" not in LC.OPENED_STATES and "EXCHANGE_ACCEPTED" not in LC.OPENED_STATES
    lc = LC.lifecycle([{"strategy_id": "S11", "state": "SKIPPED", "blockers": ["SYMBOL_NOT_TRADING:PENDING_TRADING"],
                        "symbol": "EVAAUSDT", "created_ms": 1}])
    assert lc["S11"]["UNSUPPORTED_IN_ENVIRONMENT"] == 1 and lc["S11"].get("opened", 0) == 0
    assert lc["S11"]["unsupported_symbols"] == {"EVAAUSDT": 1}


def test_duplicate_signal_in_same_window_listed():
    tr = [{"trade_id": "a", "symbol": "X", "strategy_id": "S11", "direction": "LONG", "created_ms": 1000},
          {"trade_id": "b", "symbol": "X", "strategy_id": "S11", "direction": "LONG", "created_ms": 1500},
          {"trade_id": "c", "symbol": "X", "strategy_id": "S11", "direction": "LONG", "created_ms": 700_000}]
    d = LC.duplicate_signals(tr, 600_000)
    assert len(d) == 1 and d[0]["first"] == "a" and d[0]["second"] == "b"


def test_pending_trading_symbol_refused_from_cache_and_cache_refreshes():
    import binance_link.testnet_exec as TE
    from .test_testnet_exec import FakeDemo, _svc
    fake = FakeDemo()
    ex = _svc(fake).testnet
    ex.filters(ex.client(), "BTCUSDT")
    assert ex.symbol_unavailable("BTCUSDT") is None and ex.symbol_unavailable("EVAAUSDT") == "SYMBOL_NOT_ON_TESTNET"
    ex._filters["BTCUSDT"]["status"] = "PENDING_TRADING"
    assert ex.symbol_unavailable("BTCUSDT") == "SYMBOL_NOT_TRADING:PENDING_TRADING"
    n0 = fake.n("GET", "/fapi/v1/exchangeInfo")
    orig = TE.now_ms
    try:
        TE.now_ms = lambda: orig() + 11 * 60_000                    # cache older than 10 minutes -> re-read
        ex.filters(ex.client(), "BTCUSDT")
    finally:
        TE.now_ms = orig
    assert fake.n("GET", "/fapi/v1/exchangeInfo") == n0 + 1 and ex.symbol_unavailable("BTCUSDT") is None
