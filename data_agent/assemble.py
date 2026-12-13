"""Assembly of live (non-kline) features and quality context.

Everything here reads only state that was built from records with
``recv_ms < cutoff`` (the Engine freezes a packet before it applies any later
record), so a decision packet cannot see data that became available after its
``decision_cutoff_at``.
"""
from __future__ import annotations

from . import common as C
from .book import SYNCED, SYNCING
from .features import basis_bps, book_bands, feat, mid_spread


def _age(cutoff: int, recv_ms: int | None):
    return None if recv_ms is None else cutoff - recv_ms


def funding_interval(st):
    """Funding interval in hours: published parameter, else derived, never assumed."""
    fi = st.funding_info
    if fi and fi.get("fundingIntervalHours"):
        return int(fi["fundingIntervalHours"]), "fundingInfo"
    times = sorted(st.funding_hist)
    if len(times) >= 2:
        h = (times[-1] - times[-2]) / 3_600_000
        if h > 0:
            return h, "derived_from_settled_history"
    return None, "unknown"


def oi_change(st, bar_open: int, cutoff: int) -> dict:
    t0, t1 = bar_open, bar_open + C.INTERVAL_MS
    a, b = st.oi_hist.get(t0), st.oi_hist.get(t1)
    if not a or not b or a["recv_ms"] >= cutoff or b["recv_ms"] >= cutoff:
        return feat(reason=C.OI_HIST_UNAVAILABLE, from_ts_ms=t0, to_ts_ms=t1,
                    note="needs matching 15m observations; not back-filled when absent")
    if a["sum_oi"] == 0:
        return feat(reason=C.ZERO_DENOMINATOR, from_ts_ms=t0, to_ts_ms=t1)
    return feat(float((b["sum_oi"] - a["sum_oi"]) / a["sum_oi"]), True, from_ts_ms=t0, to_ts_ms=t1,
                unit="ratio of sumOpenInterest (unit of sumOpenInterest unverified)",
                source="GET /futures/data/openInterestHist", raw_from=a.get("raw"), raw_to=b.get("raw"),
                note="size change only; carries no long/short meaning")


def live_features(eng, st, cutoff: int, bar_open: int) -> dict:
    cfg, fr = eng.cfg, eng.cfg.freshness_ms
    f: dict = {}
    # ---- quote -----------------------------------------------------------
    bt, lt = st.bt, st.last_trade
    if bt is None or lt is None:
        f["quote"] = feat(reason=C.NOT_OBSERVED)
    else:
        ages = {"bid_ask_age_ms": _age(cutoff, bt["recv_ms"]), "last_trade_age_ms": _age(cutoff, lt["recv_ms"])}
        times = {"bid_ask": {"event_ms": bt.get("event_ms"), "transaction_ms": bt.get("trade_ms"),
                             "recv_ms": bt["recv_ms"]},
                 "last_trade": {"trade_ms": lt["trade_ms"], "recv_ms": lt["recv_ms"]}}
        ms = mid_spread(bt["bid"], bt["ask"])
        if ms is None:
            f["quote"] = feat(reason=C.CROSSED_BOOK, source_times=times, **ages)
        elif ages["bid_ask_age_ms"] > fr.book_ticker or ages["last_trade_age_ms"] > fr.agg_trade:
            f["quote"] = feat(reason=C.QUOTE_STALE, source_times=times, **ages)
        else:
            f["quote"] = feat({"last_trade_price": lt["price"], "bid": bt["bid"], "bid_qty": bt["bid_qty"],
                               "ask": bt["ask"], "ask_qty": bt["ask_qty"], "mid": ms[0],
                               "spread_bps": ms[1]}, True, source_times=times, **ages,
                              note="instantaneous values at cutoff, not bar statistics")
    # ---- time-weighted spread over the bar ------------------------------
    st.spread.flush_to(bar_open + C.INTERVAL_MS)
    sb = st.spread.bar(bar_open)
    f["spread_bar"] = feat(sb if sb["valid"] or sb.get("observed_ms") else None, sb["valid"],
                           sb["reason"], **({k: sb[k] for k in ("coverage", "complete", "observed_ms")}
                                            if "coverage" in sb else {}),
                           note="time weighted; unobserved time is not filled")
    # ---- local order book bands -----------------------------------------
    bk = st.book
    bstat = bk.status()
    if bk.state != SYNCED:
        code = bk.invalid_reason
        if code == "DISCONNECT":
            code = C.BOOK_STALE
        elif code not in (C.BOOK_SEQUENCE_GAP, C.CROSSED_BOOK, C.BUFFER_OVERFLOW):
            code = C.BOOK_SYNCING
        f["book_bands"] = feat(reason=code, book=bstat)
    elif bk.last_event_recv_ms is None or cutoff - bk.last_event_recv_ms > fr.depth:
        f["book_bands"] = feat(reason=C.BOOK_STALE, book=bstat, age_ms=_age(cutoff, bk.last_event_recv_ms))
    else:
        bids, asks = bk.levels()
        bands = book_bands(bids, asks, cfg.book.bands_bps)
        ok = all(b["valid"] for b in bands.values())
        bad = next((b["reason"] for b in bands.values() if not b["valid"]), None)
        f["book_bands"] = feat(bands, ok, bad, book=bstat, age_ms=_age(cutoff, bk.last_event_recv_ms),
                               snapshot_seq=st.snapshot_seq, source="local book (snapshot+diff)")
    # ---- mark / index / funding -----------------------------------------
    m = st.mark
    if m is None:
        for k in ("mark_basis", "funding_current"):
            f[k] = feat(reason=C.NOT_OBSERVED)
    elif cutoff - m["recv_ms"] > fr.mark_price:
        for k in ("mark_basis", "funding_current"):
            f[k] = feat(reason=C.MARK_STALE, age_ms=_age(cutoff, m["recv_ms"]))
    else:
        t = {"event_ms": m.get("event_ms"), "recv_ms": m["recv_ms"], "source": m.get("source", "ws")}
        f["mark_basis"] = feat({"mark_price": m["mark"], "index_price": m["index"],
                                "basis_bps": basis_bps(m["mark"], m["index"])},
                               basis_bps(m["mark"], m["index"]) is not None,
                               None if basis_bps(m["mark"], m["index"]) is not None else C.ZERO_DENOMINATOR,
                               source_times=t)
        hours, hsrc = funding_interval(st)
        nf = m["next_funding_ms"]
        f["funding_current"] = feat(
            {"published_rate": m["rate"], "next_funding_time_ms": nf,
             "remaining_ms": nf - (cutoff + eng.clock_offset_ms),
             "interval_hours": hours, "interval_source": hsrc},
            True, source_times=t,
            note="published (current) rate; the stream's T field is next funding time, not an event time")
    if not st.funding_history_ready:
        f["funding_settled"] = feat(reason=C.FUNDING_HISTORY_PENDING)
    else:
        exch_now = cutoff + eng.clock_offset_ms
        rows = [r for ts, r in sorted(st.funding_hist.items()) if ts <= exch_now and r["recv_ms"] < cutoff]
        if not rows:
            f["funding_settled"] = feat(reason=C.NOT_OBSERVED)
        else:
            r = rows[-1]
            f["funding_settled"] = feat({"rate": r["rate"], "funding_time_ms": r["funding_time_ms"],
                                         "mark_price_at_funding": r.get("mark_price"),
                                         "rate_type": r.get("rate_type")}, True,
                                        source_times={"recv_ms": r["recv_ms"]})
    # ---- open interest ----------------------------------------------------
    o = st.oi
    if o is None:
        f["open_interest"] = feat(reason=C.NOT_OBSERVED)
    elif cutoff - o["recv_ms"] > fr.open_interest:
        f["open_interest"] = feat(reason=C.OI_STALE, age_ms=_age(cutoff, o["recv_ms"]))
    else:
        f["open_interest"] = feat({"value": o["value"], "time_ms": o["time_ms"], "raw": o.get("raw"),
                                   "source": o.get("source")}, True,
                                  unit="UNVERIFIED: the official endpoint page does not state a unit; "
                                       "value passed through as reported, no conversion applied",
                                  source_times={"time_ms": o["time_ms"], "recv_ms": o["recv_ms"]},
                                  note="no long/short meaning implied")
    f["open_interest_change_15m"] = oi_change(st, bar_open, cutoff)
    f["liquidations"] = liquidations(eng, st, bar_open)
    f["trade_flow"] = trade_flow(st, bar_open)
    return f


def trade_flow(st, bar_open: int) -> dict:
    """DATA-010: aggTrade tabanlı bar delta'sı + kesintisiz CVD.  Yalnız bar kline ile birebir uyuştuysa geçerli."""
    fl = st.flow_last
    if fl is None or fl["bar_open_ms"] != bar_open:
        return feat(reason=C.NOT_OBSERVED, note="bar not reconciled")
    if fl["recon"] != "MATCH":
        return feat(reason=C.PARTIAL_INTERVAL if fl["recon"] == "PARTIAL" else C.NOT_OBSERVED,
                    note=f"trade reconcile {fl['recon']}")
    return feat({"delta_base": fl["delta"], "cvd_base": fl["cvd"], "cvd_bars": fl["cvd_bars"]}, True,
                source="WS aggTrade (reconciled with kline)")


def liquidations(eng, st, bar_open: int) -> dict:
    """DATA-010: bar içindeki tasfiyeler.  Yalnız likidasyon akışı barın TAMAMINDA açıksa geçerli (0 da geçerli
    değerdir); aksi halde PARTIAL_INTERVAL / NOT_OBSERVED.  Binance anlık görüntüsü -> alt sınır."""
    if not getattr(getattr(eng.cfg, "market_data", None), "liquidations", True):
        return feat(reason=C.NOT_OBSERVED, note="liquidations stream disabled")
    cs = eng.conn_state.get("market") or {}
    if cs.get("state") != "up" or cs.get("since_ms") is None:
        return feat(reason=C.NOT_OBSERVED, note="market connection not up")
    if cs["since_ms"] > bar_open:
        return feat(reason=C.PARTIAL_INTERVAL, connected_since_ms=cs["since_ms"])
    a = st.liq_bars.get(bar_open) or [0, C.D("0"), 0, C.D("0")]
    return feat({"long_liq_count": a[0], "long_liq_usdt": a[1], "short_liq_count": a[2], "short_liq_usdt": a[3]},
                True, source="WS !forceOrder@arr",
                note="LOWER BOUND: Binance pushes only the latest liquidation per symbol per 1000 ms; "
                     "long = SELL side (long positions closed), short = BUY side")


def make_ctx(eng, st, cutoff: int) -> dict:
    cfg = eng.cfg
    conns_down = [c for c in (st.conn_market, st.conn_public)
                  if (eng.conn_state.get(c) or {}).get("state") == "down"]
    return {
        "backfill_done": st.backfill_done,
        "kline_gap_seen": st.kline_gap_seen,
        "book_ever_synced": st.book.synced_at_ms is not None,
        "any_live_data": bool(st.chan_last),
        # an IP-wide REST rate limit only matters for a symbol that is waiting on REST right now (history,
        # book snapshot, gap repair); live WebSocket data of a healthy symbol stays valid
        "rate_limited": eng.rate_limited_until > cutoff and (
            not st.backfill_done or st.book.synced_at_ms is None or getattr(st.book, "state", "SYNCED") != "SYNCED"
            or any(b not in st.candles for b in st.gap_requested)),
        "clock_skew": eng.clock_synced and abs(eng.clock_offset_ms) > cfg.clock.max_skew_ms,
        # per symbol: its own connections down or its own REST source failing (root-cause fix: no global flag)
        "source_unavailable": bool(conns_down) or (getattr(st, "source_error", None) is not None),
        "storage_failed": eng.storage_failed,
        "malformed_recent": any(
            ts is not None and cutoff - ts < 60000 for ts in (st.malformed_last_ms, eng.global_malformed_ms)),
        "contract_problems": (st.info or {}).get("problems", []),
        # the engine clock is held at the oldest received-but-unprocessed message and loop stalls are measured
        # (runner.ticker): local lag >= 1 s explains stale codes; a backlog older than the freshness limit is
        # itself stale.  Neither is the source's fault.
        "processing_lag": (getattr(eng, "processing_lag_ms", 0) or 0) >= 1000,
        "processing_lag_stale": (getattr(eng, "processing_backlog_ms", 0) or 0) > max(
            cfg.freshness_ms.book_ticker, cfg.freshness_ms.mark_price, cfg.freshness_ms.depth),
    }
