"""Tests 1, 2, 3, 5, 8, 9: bar closing, duplicates, UTC bounds, history, late data, cutoff."""
import copy

from data_agent import common as C
from data_agent.features import contiguous, kline_features

from .helpers import (BASE, IV, SYM, Feed, agg, book_ticker, candle, drive_bar, history, mark,
                      prepared_engine, rest_row, ws_kline)


def bars(pkts, typ="bar_closed"):
    return [p for p in pkts if p["event_type"] == typ]


def close_msg(feed, eng, bar_open, recv_delta=100, **kw):
    c = candle(bar_open, **kw)
    return c, eng.process(feed.rec("ws.kline", ws_kline(c), bar_open + IV + recv_delta))


def test_1_open_bar_never_produces_closing_packet():
    f = Feed()
    eng = prepared_engine(f, BASE - IV)
    c = candle(BASE)
    out = eng.process(f.rec("ws.kline", ws_kline(c, closed=False), BASE + 5000))
    out += eng.tick(BASE + IV + 60_000)
    assert bars(out) == []
    assert eng.syms[SYM].open_bar is not None and not eng.syms[SYM].open_bar.closed
    assert BASE not in eng.syms[SYM].candles           # open candle is not a closed feature input


def test_2_duplicate_close_message_yields_one_packet():
    f = Feed()
    eng = prepared_engine(f, BASE - IV)
    out = []
    c, o1 = close_msg(f, eng, BASE)
    _, o2 = close_msg(f, eng, BASE, recv_delta=150)
    out += o1 + o2 + eng.tick(BASE + IV + 5000)
    out += close_msg(f, eng, BASE, recv_delta=9000)[1]
    out += eng.tick(BASE + IV + 20_000)
    assert len(bars(out)) == 1
    assert eng.syms[SYM].dup_closed == 2


def test_3_utc_bar_boundaries():
    assert C.align_bar_open(BASE + 1) == BASE
    assert C.align_bar_open(BASE + IV - 1) == BASE
    assert C.align_bar_open(BASE + IV) == BASE + IV
    assert (BASE // 60000) % 15 == 0
    f = Feed()
    eng = prepared_engine(f, BASE - IV)
    bad = candle(BASE + 60_000)                         # not aligned to :00/:15/:30/:45
    eng.process(f.rec("ws.kline", ws_kline(bad), BASE + IV + 100))
    out = eng.tick(BASE + 2 * IV)
    pk = bars(out)[0]
    assert C.OHLC_INVALID in pk["quality"]["reason_codes"] and pk["quality"]["state"] == C.INVALID
    good = candle(BASE)
    assert good.open_time_ms % IV == 0 and good.to_dict()["bar_end_time_exclusive_ms"] == BASE + IV


def test_5_insufficient_history_and_gaps():
    short = {c.open_time_ms: c for c in history(BASE, 10)}
    kf = kline_features(short, BASE)
    assert kf["returns"]["value"]["log_return_96"]["reason"] == C.INSUFFICIENT_HISTORY
    assert not kf["volume_ratio"]["valid"] and kf["volume_ratio"]["reason"] == C.INSUFFICIENT_HISTORY
    f = Feed()
    eng = prepared_engine(f, BASE - IV, n_hist=10)
    eng.syms[SYM].backfill_done = False
    close_msg(f, eng, BASE)
    pk = bars(eng.tick(BASE + IV + 5000))[0]
    assert pk["quality"]["state"] == C.WARMING_UP       # history still loading
    # a hole inside the 97-bar window after backfill is a gap, not warm-up
    full = history(BASE, 100)
    del_bar = BASE - 5 * IV
    cs = {c.open_time_ms: c for c in full if c.open_time_ms != del_bar}
    assert contiguous(cs, BASE, 97) is None
    f2 = Feed()
    eng2 = prepared_engine(f2, BASE - IV)
    eng2.syms[SYM].candles.pop(del_bar)
    eng2.syms[SYM].kline_gap_seen = True
    close_msg(f2, eng2, BASE)
    pk2 = bars(eng2.tick(BASE + IV + 5000))[0]
    assert C.KLINE_GAP in pk2["quality"]["reason_codes"]
    assert pk2["quality"]["state"] != C.READY


def test_8_late_data_creates_correction_not_mutation():
    f = Feed()
    eng = prepared_engine(f, BASE - IV)
    drive_bar(f, eng, BASE, until=BASE + IV)
    close_msg(f, eng, BASE)
    pk = bars(eng.tick(BASE + IV + 5000))[0]
    frozen = copy.deepcopy(pk)
    assert not pk["features"]["open_interest_change_15m"]["valid"]
    # OI history observations for t0 and t1 arrive long after the cutoff
    rows = [{"symbol": SYM, "sumOpenInterest": "1000", "sumOpenInterestValue": "1", "timestamp": BASE},
            {"symbol": SYM, "sumOpenInterest": "1100", "sumOpenInterestValue": "1", "timestamp": BASE + IV}]
    late = eng.process(f.rec("rest.openInterestHist", rows, BASE + IV + 600_000))
    corr = [p for p in late if p["event_type"] == "data_correction"]
    assert len(corr) == 1 and corr[0]["corrects_snapshot_id"] == pk["snapshot_id"]
    assert abs(corr[0]["corrected_fields"]["open_interest_change_15m"]["value"] - 0.1) < 1e-12
    assert corr[0]["available_at_ms"] > pk["available_at_ms"]
    assert pk == frozen                                   # the published packet is untouched
    # a differing REST kline for the same bar is also a separate correction
    changed = candle(BASE, close="101")
    out = eng.process(f.rec("rest.klines", [rest_row(changed)], BASE + IV + 700_000))
    assert [p["event_type"] for p in out] == ["data_correction"] and pk == frozen


def test_9_future_data_cannot_enter_decision_packet():
    f = Feed()
    eng = prepared_engine(f, BASE - IV)
    drive_bar(f, eng, BASE, until=BASE + IV)
    _, _ = close_msg(f, eng, BASE)                       # cutoff = BASE+IV+100+2000
    cutoff = BASE + IV + 100 + 2000
    # delayed ticker: the engine only sees the next record after the cutoff has passed
    out = eng.process(f.rec("ws.markPrice", mark(p="555.00", i="500.00", t=cutoff + 10), cutoff + 10))
    pk = bars(out)[0]
    assert pk["decision_cutoff_at_ms"] == cutoff
    mb = pk["features"]["mark_basis"]
    assert mb["value"] is None or str(mb["value"]["mark_price"]) != "555.00"
    assert str(eng.syms[SYM].mark["mark"]) == "555.00"    # applied only AFTER the freeze
    assert all(v["recv_ms"] < cutoff for v in [eng.syms[SYM].bt] if v)
    assert pk["bar_end_time_exclusive_ms"] == BASE + IV and pk["available_at_ms"] == cutoff
