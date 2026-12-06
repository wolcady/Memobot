"""Read-only state views for the UI (JSON-ready dicts)."""
from __future__ import annotations

from . import common as C

CHANNELS = ["ws.kline", "ws.aggTrade", "ws.markPrice", "ws.bookTicker", "ws.depth",
            "rest.openInterest", "rest.premiumIndex"]
LABELS = {"ws.kline": "kline_15m", "ws.aggTrade": "aggTrade", "ws.markPrice": "markPrice@1s",
          "ws.bookTicker": "bookTicker", "ws.depth": "depth@100ms", "rest.openInterest": "openInterest",
          "rest.premiumIndex": "premiumIndex"}
THRESH = {"ws.bookTicker": "book_ticker", "ws.markPrice": "mark_price", "rest.openInterest": "open_interest",
          "ws.depth": "depth", "ws.kline": "kline_stream", "ws.aggTrade": "agg_trade"}


def _px(d):
    return None if d is None else format(d, "f")


def symbol_view(engine, symbol: str, now_ms: int) -> dict:
    st = engine.syms[symbol]
    cfg = engine.cfg
    q = engine.health(st, now_ms)
    q.pop("_features", None)
    ages = {}
    for ch in CHANNELS:
        last = st.chan_last.get(ch)
        th = getattr(cfg.freshness_ms, THRESH.get(ch, ""), None) if ch in THRESH else None
        age = None if last is None else now_ms - last
        ages[LABELS[ch]] = {"last_recv_ms": last, "age_ms": age, "threshold_ms": th,
                            "fresh": (age is not None and (th is None or age <= th))}
    last_closed = st.candles.get(max(st.candles)) if st.candles else None
    bt, lt, m = st.bt, st.last_trade, st.mark
    spread = None
    if bt:
        mid = (bt["bid"] + bt["ask"]) / 2
        spread = {"bid": _px(bt["bid"]), "ask": _px(bt["ask"]), "mid": _px(mid),
                  "spread_bps": float(10000 * (bt["ask"] - bt["bid"]) / mid),
                  "age_ms": now_ms - bt["recv_ms"], "fresh": now_ms - bt["recv_ms"] <= cfg.freshness_ms.book_ticker}
    conns = {k: dict(v) for k, v in engine.conn_state.items()}
    return {
        "states": list(C.STATES),
        "symbol": symbol, "venue": "Binance", "market_label": "Binance USD-M Perpetual (USDT-margined)",
        "interval": C.INTERVAL, "data_mode": engine.mode, "now_ms": now_ms,
        "last_price": None if lt is None else {"price": _px(lt["price"]), "trade_ms": lt["trade_ms"], "aggressor_side": lt.get("aggressor_side"),
                                               "age_ms": now_ms - lt["recv_ms"],
                                               "fresh": now_ms - lt["recv_ms"] <= cfg.freshness_ms.agg_trade},
        "mark": None if m is None else {"mark_price": _px(m["mark"]), "index_price": _px(m["index"]),
                                        "age_ms": now_ms - m["recv_ms"],
                                        "fresh": now_ms - m["recv_ms"] <= cfg.freshness_ms.mark_price},
        "spread": spread,
        "last_closed_candle": last_closed.to_dict() if last_closed else None,
        "open_candle": st.open_bar.to_dict() if st.open_bar else None,
        "quality": q,
        "channel_age": ages,
        "book": st.book.status(),
        "missing": {"kline_gaps": st.gap_count, "agg_trade_records_missing": st.agg_missing,
                    "duplicate_close_messages": st.dup_closed, "duplicate_agg_trades": st.dup_agg,
                    "late_corrections": st.late_count, "source_conflicts": st.source_conflicts,
                    "cross_source_confirmed": st.cross_source_confirmed},
        "archive": st.archive,
        "history": {"closed_candles_in_memory": len(st.candles), "backfill_done": st.backfill_done,
                    "funding_history_ready": st.funding_history_ready},
        "contract": st.info, "connections": conns,
        "clock": {"offset_ms": engine.clock_offset_ms, "rtt_ms": engine.rtt_ms, "synced": engine.clock_synced},
        "incidents": engine.incidents_view(now_ms, symbol, 20),
        "errors": {"source_error": st.source_error, "engine_source_error": engine.source_error,
                   "rest_errors": st.rest_errors,
                   "rate_limited_until_ms": engine.rate_limited_until if engine.rate_limited_until > now_ms else None,
                   "last_rate_limit": engine.last_rate_limit,
                   "storage_failed": engine.storage_failed},
    }


def candles_view(engine, symbol: str, limit: int = 200) -> dict:
    st = engine.syms[symbol]
    keys = sorted(st.candles)[-limit:]
    return {"symbol": symbol, "interval": C.INTERVAL,
            "closed": [st.candles[k].to_dict() for k in keys],
            "open": st.open_bar.to_dict() if st.open_bar else None}
