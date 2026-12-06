"""OPT-004 T09: protection latency - clock basis, methods, segments, UNRATED.  Synthetic records (tests only)."""
from binance_link import protection_metrics as PM
from binance_link import testnet_exec as TE


def _tr(tid, fill, off, req, ack, active, exch_ack=None):
    """fill = Binance clock; the rest local; offset = exchange - local."""
    tl = {"first_fill_at": fill, "final_fill_at": fill, "protection_requested_at": req,
          "protection_acknowledged_at": ack, "protection_active_at": active}
    if off is not None:
        tl["clock_offset_ms"] = off
    return {"trade_id": tid, "symbol": "BTCUSDT", "state": "CLOSED", "opened_ms": fill, "timeline": tl}


def test_timeline_clock_corrected_and_segments():
    # offset +500: exchange clock is ahead; local fill = fill - 500 = 10_000
    t = _tr("a", 10_500, 500, 10_800, 11_900, 12_400)
    r = PM.latency_report([t])
    tm = r["by_method"]["TIMELINE"]
    assert tm["count"] == 1 and tm["median_ms"] == 2400
    sg = r["segments"]
    assert sg["fill_to_request"]["median_ms"] == 800
    assert sg["request_to_ack"]["median_ms"] == 1100
    assert sg["ack_to_active"]["median_ms"] == 500
    assert sg["fill_to_active"]["median_ms"] == 2400
    assert r["by_method"]["VERIFIED_FIRST"]["count"] == 0 and r["unrated"]["count"] == 0


def test_missing_offset_is_unrated_not_zero():
    t = _tr("b", 10_000, None, 10_100, 10_900, 11_000)
    r = PM.latency_report([t])
    assert r["by_method"]["TIMELINE"]["count"] == 0
    assert r["unrated_reasons"] == {"CLOCK_OFFSET_MISSING": 1}
    assert r["unrated"]["items"][0]["trade_id"] == "b"
    assert r["count"] == 1                      # legacy keys unchanged (offset-less formula)


def test_no_fill_and_no_active_reasons():
    t1 = {"trade_id": "c", "symbol": "X", "state": "OPEN", "opened_ms": 1000, "timeline": {"clock_offset_ms": 0}}
    t2 = {"trade_id": "d", "symbol": "X", "state": "OPEN", "timeline": {"protection_active_at": 5, "clock_offset_ms": 0}}
    r = PM.latency_report([t1, t2])
    assert r["unrated_reasons"] == {"NO_ACTIVE_TIME": 1, "NO_FILL_TIME": 1}
    assert r["unrated"]["count"] == 2 and all(v["count"] == 0 for v in r["by_method"].values())


def test_methods_are_separate():
    legacy = {"trade_id": "l", "symbol": "X", "state": "CLOSED", "opened_ms": 1000,
              "timeline": {"clock_offset_ms": 0}, "stop": {"version": 1, "accepted_ms": 5000}}
    vf = {"trade_id": "v", "symbol": "X", "state": "CLOSED", "opened_ms": 1000,
          "timeline": {"clock_offset_ms": 0}, "stop": {"version": 1, "first_verified_ms": 3000, "accepted_ms": 2000}}
    tl = _tr("t", 1000, 0, 1100, 1500, 1800)
    r = PM.latency_report([legacy, vf, tl])
    bm = r["by_method"]
    assert bm["ACCEPTED_LEGACY"]["median_ms"] == 4000
    assert bm["VERIFIED_FIRST"]["median_ms"] == 2000
    assert bm["TIMELINE"]["median_ms"] == 800
    assert r["segments"]["fill_to_active"]["count"] == 1          # only TIMELINE feeds segments
    for k in ("count", "min_ms", "median_ms", "p95_ms", "max_ms", "methods", "unprotected_total_ms"):
        assert k in r


def test_negative_not_hidden():
    # stop "active" before the (clock-corrected) fill: legacy keys clip to 0, new tables keep the raw value
    t = _tr("n", 10_000, 0, 9_000, 9_100, 9_500)
    r = PM.latency_report([t])
    assert r["min_ms"] == 0 and r["clipped_negative_count"] == 1 and r["clipped_negative_min_ms"] == -500
    assert r["by_method"]["TIMELINE"]["min_ms"] == -500


def test_stop_ack_helpers_only_new_records():
    old = {"trade_id": "o", "stop": {"verified_ms": 5, "exchange_update_ms": 7}}
    TE._tl_stop_active(old, old["stop"])
    assert "timeline" not in old                                   # old record untouched
    new = {"timeline": {"protection_requested_at": 100}}
    st = {"verified_ms": 400, "accepted_ms": 300, "exchange_update_ms": 250}
    TE._tl_stop_active(new, st)
    tl = new["timeline"]
    assert tl["protection_active_at"] == 400 and tl["protection_exchange_ack_at"] == 250
    assert tl["clock_basis"]["first_fill_at"] == "EXCHANGE" and tl["clock_basis"]["other_fields"] == "LOCAL"
    TE._tl_stop_active(new, {"verified_ms": 999, "accepted_ms": 900, "exchange_update_ms": 800})
    assert tl["protection_active_at"] == 400 and tl["protection_exchange_ack_at"] == 250   # written once


def test_daily_lines_render():
    from reports import daily
    t = _tr("a", 10_500, 500, 10_800, 11_900, 12_400)
    u = _tr("u", 10_000, None, 10_100, 10_900, 11_000)
    d = PM.latency_report([t, u])
    p = {"day": d, "last30": {k: v for k, v in d.items() if k not in ("failures", "slowest", "unrated")}}
    txt = "\n".join(daily._protection_lines(p))
    assert "Yöntem bazında" in txt and "TIMELINE" in txt and "dolum → aktif" in txt and "UNRATED: 1" in txt
    assert "CLOCK_OFFSET_MISSING" in txt
