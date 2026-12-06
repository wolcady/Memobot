"""Synthetic fixtures. Used ONLY by tests; the agent never generates data."""
from __future__ import annotations

import json
from decimal import Decimal

from data_agent import common as C
from data_agent.config import load_config
from data_agent.engine import Engine
from data_agent.features import Candle
from data_agent.normalize import Rec

SYM = "BTCUSDT"
BASE = C.align_bar_open(1_760_000_000_000)          # a UTC aligned bar open
IV = C.INTERVAL_MS


def cfg(**over):
    o = {"symbols": [SYM]}
    o.update(over)
    return load_config(None, o)


class Feed:
    """Builds raw records with increasing ingest_sequence."""

    def __init__(self):
        self.seq = 0

    def rec(self, channel, payload, recv_ms, symbol=SYM, meta=None, **kw):
        self.seq += 1
        text = json.dumps(payload)
        src = "binance_usdm_ws" if channel.startswith("ws.") else (
            "binance_usdm_rest" if channel.startswith("rest.") else "local")
        return Rec(self.seq, src, channel, symbol, recv_ms, payload=payload, payload_text=text,
                   meta=meta or {}, **kw)


def candle(bo, close="100", vol_quote="1000", taker_buy_quote="500", o=None, h=None, l=None, source="test"):
    c = Decimal(close)
    o = Decimal(o) if o is not None else c
    h = Decimal(h) if h is not None else max(o, c)
    l = Decimal(l) if l is not None else min(o, c)
    q = Decimal(vol_quote)
    return Candle(bo, bo + IV - 1, o, h, l, c, q / c, q, 10, Decimal(taker_buy_quote) / c,
                  Decimal(taker_buy_quote), True, source)


def history(last_open, n, close_fn=lambda i: "100", vol_fn=lambda i: "1000"):
    """n contiguous closed candles ending at last_open."""
    out = []
    for i in range(n):
        bo = last_open - (n - 1 - i) * IV
        out.append(candle(bo, close_fn(i), vol_fn(i)))
    return out


def ws_kline(c: Candle, closed=True, sym=SYM):
    return {"e": "kline", "E": c.close_time_ms, "s": sym, "k": {
        "t": c.open_time_ms, "T": c.close_time_ms, "s": sym, "i": "15m", "f": 1, "L": 2,
        "o": str(c.o), "c": str(c.c), "h": str(c.h), "l": str(c.l), "v": str(c.v_base),
        "n": c.trades, "x": closed, "q": str(c.v_quote), "V": str(c.taker_buy_base),
        "Q": str(c.taker_buy_quote), "B": "0"}}


def rest_row(c: Candle):
    return [c.open_time_ms, str(c.o), str(c.h), str(c.l), str(c.c), str(c.v_base), c.close_time_ms,
            str(c.v_quote), c.trades, str(c.taker_buy_base), str(c.taker_buy_quote), "0"]


def book_ticker(bid="99.99", ask="100.01", u=1, t=0):
    return {"e": "bookTicker", "u": u, "E": t, "T": t, "s": SYM, "b": bid, "B": "5", "a": ask, "A": "6"}


def mark(p="100.02", i="100.00", r="0.0001", nxt=BASE + 8 * 3600_000, t=0):
    return {"e": "markPriceUpdate", "E": t, "s": SYM, "p": p, "i": i, "P": p, "r": r, "T": nxt}


def agg(a, price="100.00", q="1", t=0, m=False):
    return {"e": "aggTrade", "E": t, "a": a, "s": SYM, "p": price, "q": q, "nq": q, "f": a, "l": a, "T": t, "m": m}


def depth_ev(U, u, pu, b=(), a=(), t=0):
    return {"e": "depthUpdate", "E": t, "T": t, "s": SYM, "U": U, "u": u, "pu": pu,
            "b": [list(x) for x in b], "a": [list(x) for x in a]}


def snapshot(last_id=100, levels=100):
    bids = [[str(Decimal("99.99") - Decimal("0.01") * i), "1"] for i in range(levels)]
    asks = [[str(Decimal("100.01") + Decimal("0.01") * i), "1"] for i in range(levels)]
    return {"lastUpdateId": last_id, "E": 0, "T": 0, "bids": bids, "asks": asks}


def prepared_engine(feed: Feed, last_closed_bar: int, mode="LIVE", n_hist=100, **cfg_over):
    """Engine with history, exchange info, clock, funding and OI loaded, book synced."""
    c = cfg(**cfg_over)
    eng = Engine(c, mode)
    eng.seed_closed_candles(SYM, history(last_closed_bar, n_hist))
    eng.syms[SYM].backfill_done = True
    t0 = last_closed_bar + IV
    eng.process(feed.rec("rest.exchangeInfo", {"symbols": [{
        "symbol": SYM, "contractType": "PERPETUAL", "status": "TRADING", "quoteAsset": "USDT",
        "marginAsset": "USDT", "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"}]}],
        "rateLimits": [{"rateLimitType": "REQUEST_WEIGHT", "interval": "MINUTE", "intervalNum": 1,
                        "limit": 2400}]}, t0 + 1, symbol=None))
    eng.process(feed.rec("rest.time", {"serverTime": t0 + 2}, t0 + 2, symbol=None, meta={"send_ms": t0 + 2}))
    eng.process(feed.rec("rest.fundingRate", [{"symbol": SYM, "fundingRate": "0.0001",
                                               "fundingTime": t0 - 3600_000, "markPrice": "100"}],
                         t0 + 3, meta={"initial": True}))
    return eng


def drive_bar(feed, eng, bar_open, step=1000, until=None, with_book=True):
    """Feed one bar of synthetic live data (quote, trades, mark, book) up to ``until``."""
    until = until if until is not None else bar_open + IV + 1000
    out = []
    t = bar_open
    if with_book:
        out += eng.process(feed.rec("ws.depth", depth_ev(99, 101, 98, t=t), t))
        out += eng.process(feed.rec("rest.depth", snapshot(100), t + 1, meta={}))
    a, u = 0, 101
    while t <= until:
        out += eng.process(feed.rec("ws.bookTicker", book_ticker(t=t), t))
        out += eng.process(feed.rec("ws.markPrice", mark(t=t), t))
        a += 1
        out += eng.process(feed.rec("ws.aggTrade", agg(a, t=t), t))
        if with_book:
            out += eng.process(feed.rec("ws.depth", depth_ev(u + 1, u + 1, u, a=[("100.50", str(1 + a % 3))], t=t), t))
            u += 1
        if (t - bar_open) % 60_000 == 0:
            out += eng.process(feed.rec("rest.openInterest", {"openInterest": "1000", "symbol": SYM, "time": t}, t))
        t += step
    return out
