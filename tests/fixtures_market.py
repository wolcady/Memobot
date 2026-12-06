"""TEST FIXTURE ONLY - synthetic candles / REST answers to exercise code paths.
Never market data; never used by the production flow."""
from __future__ import annotations

import random
from decimal import Decimal

from data_agent.features import Candle

IV = 900_000
FIXTURE_LABEL = "TEST_FIXTURE (sentetik, piyasa verisi değil)"


def series(seed, n, p0, start, vol=0.0025):
    rnd = random.Random(seed)
    out, p = [], p0
    for i in range(n):
        o = p
        c = max(1.0, o + rnd.gauss(0, p * vol))
        h = max(o, c) + abs(rnd.gauss(0, p * 0.001))
        l = min(o, c) - abs(rnd.gauss(0, p * 0.001))
        v = abs(rnd.gauss(1000, 300)) + 1
        q = v * (o + c) / 2
        tb = v * min(0.95, max(0.05, 0.5 + rnd.gauss(0, 0.1)))
        D = lambda x: Decimal(f"{x:.4f}")          # noqa: E731
        out.append(Candle(start + i * IV, start + (i + 1) * IV - 1, D(o), D(h), D(l), D(c), D(v), D(q), 100, D(tb),
                          D(tb * (o + c) / 2), source="test_fixture"))
        p = c
    return out


def kline_row(c):
    return [c.open_time_ms, str(c.o), str(c.h), str(c.l), str(c.c), str(c.v_base), c.close_time_ms, str(c.v_quote),
            c.trades, str(c.taker_buy_base), str(c.taker_buy_quote), "0"]


FILTERS = {"BTCUSDT": {"ok": True, "status": "TRADING", "tick_size": "0.1", "step_size": "0.001", "min_qty": "0.001",
                       "max_qty": "1000", "min_notional": "5"},
           "ETHUSDT": {"ok": True, "status": "TRADING", "tick_size": "0.01", "step_size": "0.001", "min_qty": "0.001",
                       "max_qty": "10000", "min_notional": "5"}}


def exchange_info(extra=()):
    syms = []
    for s, f in FILTERS.items():
        syms.append({"symbol": s, "status": "TRADING", "contractType": "PERPETUAL", "quoteAsset": "USDT",
                     "marginAsset": "USDT", "baseAsset": s[:-4],
                     "filters": [{"filterType": "PRICE_FILTER", "tickSize": f["tick_size"]},
                                 {"filterType": "LOT_SIZE", "stepSize": f["step_size"], "minQty": f["min_qty"],
                                  "maxQty": f["max_qty"]},
                                 {"filterType": "MIN_NOTIONAL", "notional": f["min_notional"]}]})
    syms += list(extra)
    return {"symbols": syms, "rateLimits": []}


class FakeRest:
    """Answers like the public Binance REST endpoints, from fixture data.  fail=True simulates an
    unreachable source (raises like RestClient)."""

    def __init__(self, candles=None, tickers=None, info=None, funding=None, fail=False, now=None):
        self.candles, self.tickers, self.info, self.funding = candles or {}, tickers, info, funding or {}
        self.fail, self.calls, self.now = fail, [], now

    async def get(self, path, params=None, weight=1, group=None):
        from data_agent.rest import RestError
        self.calls.append((path, dict(params or {})))
        if self.fail:
            raise RestError("source_unavailable", None, "fixture: unreachable", stage="proxy_connect", proxy_status=403)
        recv = self.now or 4_000_000_000_000
        if path == "/fapi/v1/exchangeInfo":
            return self.info or exchange_info(), "", 0, recv
        if path == "/fapi/v1/ticker/24hr":
            return self.tickers or [], "", 0, recv
        if path == "/fapi/v1/klines":
            cs = self.candles.get(params["symbol"], [])
            lo, hi = params.get("startTime", 0), params.get("endTime", 1 << 62)
            rows = [kline_row(c) for c in cs if lo <= c.open_time_ms <= hi][: params.get("limit", 500)]
            if "startTime" not in params:
                rows = [kline_row(c) for c in cs][-params.get("limit", 500):]
            return rows, "", 0, recv
        if path == "/fapi/v1/fundingRate":
            lo, hi = params.get("startTime", 0), params.get("endTime", 1 << 62)
            rows = [r for r in self.funding.get(params["symbol"], []) if lo <= r["fundingTime"] <= hi][:params.get("limit", 100)]
            return rows, "", 0, recv
        if path == "/futures/data/openInterestHist":
            return [], "", 0, recv
        raise AssertionError(f"unexpected path {path}")
