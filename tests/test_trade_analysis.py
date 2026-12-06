"""İşlem Analizi tests.  Positions / fills come from the real Execution Agent driven by synthetic
TEST FIXTURE candles; nothing here is market data."""
import asyncio

import pytest

from memobot import trades as TR

from .fixtures_market import IV


@pytest.fixture
def paper(monkeypatch):
    # the candle simulator stands in for the paper engine in tests (the page lists PAPER_REALTIME only)
    monkeypatch.setattr(TR, "PAPER_MODES", ("PAPER_REALTIME", "CANDLE_APPROXIMATION"))


def _rig():
    from strategy_agent.indicators import Bar
    from .test_memobot import _open_position
    ok, ex, mk, rm, b1 = _open_position()
    assert ok
    return ex, mk, b1, Bar


def test_one_position_is_one_trade_with_entry_and_exit_fills(paper):
    ex, mk, b1, Bar = _rig()
    p = list(ex.positions.values())[0]
    t = b1.close_ms + 5
    ts = TR.build_trades(ex, t)
    assert len(ts) == 1 and ts[0]["status"] == "OPEN" and ts[0]["exit_ms"] is None and ts[0]["exit_price"] is None
    assert ts[0]["direction"] == "LONG" and ts[0]["entry_action"] == "BUY" and ts[0]["exit_action"] == "SELL"
    ex.close_position("BTCUSDT", t, "TEST", p["strategy_id"])
    b2 = Bar(b1.open_ms + IV, 100.3, 100.9, 100.1, 100.6)
    ex.on_candle("BTCUSDT", b2, b2.close_ms)
    ts = TR.build_trades(ex, b2.close_ms + 1)
    assert len(ts) == 1                                      # entry + exit orders are ONE trade
    x = ts[0]
    assert x["status"] == "CLOSED" and x["exit_ms"] is not None
    assert x["exit_price"] == pytest.approx(ex.fills[p["exit_fill_ids"][0]]["price"])
    assert x["entry_price"] == pytest.approx(ex.fills[p["entry_fill_ids"][0]]["price"])
    assert [f["role"] for f in x["fills"]] == ["ENTRY", "EXIT"] and [f["action"] for f in x["fills"]] == ["BUY", "SELL"]
    assert x["realized_usdt"] is not None and x["fees_usdt"] > 0
    s = TR.summarize(ts)
    assert (s["completed"], s["open"], s["long"], s["short"]) == (1, 0, 1, 0)


def test_weighted_average_of_partial_fills():
    avg, q = TR._avg([{"qty": 1.0, "price": 100.0}, {"qty": 3.0, "price": 104.0}])
    assert q == 4.0 and avg == pytest.approx(103.0)
    assert TR._avg([]) == (None, 0)


def test_live_is_empty_never_invented_and_filters(paper):
    ex, mk, b1, Bar = _rig()
    t = b1.close_ms + 5
    code, v = TR.view(ex, {"mode": "LIVE"}, t)
    assert code == 200 and v["available"] is False and v["trades"] == [] and "live işlem kaydı yok" in v["empty_reason"]
    code, v = TR.view(None, {"mode": "PAPER"}, t, archive=ex)
    assert v["pairs"][0]["symbol"] == "BTCUSDT" and v["pairs"][0]["total"] == 1 and v["pairs"][0]["open"] == 1
    assert TR.view(None, {"mode": "PAPER", "direction": "SHORT"}, t, archive=ex)[1]["pairs"] == []      # pairs without trades hidden
    assert TR.view(None, {"mode": "PAPER", "status": "CLOSED"}, t, archive=ex)[1]["summary"]["total"] == 0
    assert TR.view(None, {"mode": "PAPER", "from_ms": str(t + 10 * 86_400_000)}, t, archive=ex)[1]["trades"] == []
    assert TR.view(None, {"mode": "PAPER", "direction": "UP"}, t, archive=ex)[0] == 400


def test_unknown_execution_state_is_shown_as_verifying(paper):
    ex, mk, b1, Bar = _rig()
    ts = TR.build_trades(ex, b1.close_ms + 5, uncertain={"since_ms": 1, "detail": "x"})
    assert ts[0]["status"] == "VERIFYING"


def test_test_fixture_positions_are_never_listed_as_paper():
    ex, mk, b1, Bar = _rig()                                     # candle-approximation engine, not PAPER_REALTIME
    assert TR.build_trades(ex, b1.close_ms + 5) == []


def test_candle_aggregation_skips_incomplete_buckets():
    from .fixtures_market import series
    T0 = 1_760_000_000_000 - 1_760_000_000_000 % 3_600_000
    cs = series(1, 8, 100.0, T0)                                  # two full hours
    del cs[5]                                                     # hour 2 now incomplete
    rows, skipped = TR.aggregate(cs, 3_600_000)
    assert len(rows) == 1 and skipped == 1
    assert rows[0]["o"] == float(cs[0].o) and rows[0]["c"] == float(cs[3].c)


def test_candle_range_limit_suggests_bigger_interval():
    run = asyncio.new_event_loop().run_until_complete
    code, r = run(TR.candles(None, None, {"symbol": "BTCUSDT", "interval": "1m", "from_ms": "0",
                                          "to_ms": str(90 * 86_400_000)}, 90 * 86_400_000))
    assert code == 400 and r["suggested_interval"] in ("1h", "4h", "1d")


# ---------------------------------------------------- chart levels (position tool)
def test_levels_are_recorded_segments_never_back_dated():
    from .test_execution import LAT, TS, filled_long, openpos, step
    r = filled_long()
    p = openpos(r)[0]
    stop0, target0 = p["stop"], p["target"]
    t1 = TS + 60_000
    r.ex.update_stop("BTCUSDT", stop0 + 0.5, t1)                 # trailing stop in favour (LONG)
    segs, src, notes = TR.levels(r.ex, p)
    assert src == "LEVEL_HISTORY" and not notes
    assert [s_["stop"] for s_ in segs] == [stop0, stop0 + 0.5]
    assert segs[0]["to_ms"] == segs[1]["from_ms"] == t1 and segs[1]["to_ms"] is None   # open: until now
    assert all(s_["target"] == target0 for s_ in segs)
    t2 = TS + 120_000
    r.m.snap("BTCUSDT", t2, bids=[(100.40, 50)], asks=[(100.45, 50)], u=400)
    r.ex.manual_close(p["position_id"], t2, "tester")
    step(r, t2 + LAT + 1)
    segs, _, _ = TR.levels(r.ex, p)
    assert segs[-1]["to_ms"] == p["closed_ms"]                     # closed: ends at the real close


def test_levels_of_old_records_are_not_invented():
    from .test_execution import TS, filled_long, openpos
    r = filled_long()
    p = openpos(r)[0]
    p.pop("level_history")                                         # a position recorded before the history
    segs, src, _ = TR.levels(r.ex, p)
    assert src == "RECONSTRUCTED_FROM_EVENTS" and segs[0]["stop"] == p["stop"]
    r.ex.update_stop("BTCUSDT", p["stop"] + 0.5, TS + 60_000)
    p.pop("level_history")
    r.ex.records = [x for x in r.ex.records if x.get("event") != "STOP_UPDATED"]   # change time not known
    segs, src, notes = TR.levels(r.ex, p)
    assert segs == [] and src == "INCOMPLETE" and "STOP_CHANGE_TIME_UNKNOWN" in notes
