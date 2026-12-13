"""Raw record model and payload normalisation (WebSocket + REST)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field

from . import common as C
from .features import Candle


@dataclass
class Rec:
    """One raw ingest record.  ``payload_text`` is the original payload."""
    seq: int
    source: str                  # binance_usdm_ws | binance_usdm_rest | local
    channel: str                 # ws.kline, ws.depth, rest.klines, sys.ws_state ...
    symbol: str | None
    recv_ms: int                 # local receive time (UTC ms)
    event_ms: int | None = None  # source event time (E / serverTime / response time)
    trade_ms: int | None = None  # trade/transaction time when the channel has one
    source_id: object = None     # u / aggregate id / lastUpdateId / k.t ...
    payload: object = None
    payload_text: str = ""
    meta: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"seq": self.seq, "venue": C.VENUE, "market": C.MARKET, "source": self.source,
                "channel": self.channel, "symbol": self.symbol, "recv_ms": self.recv_ms,
                "event_ms": self.event_ms, "trade_ms": self.trade_ms,
                "source_id": self.source_id, "payload_text": self.payload_text, "meta": self.meta}

    @staticmethod
    def from_dict(d: dict) -> "Rec":
        text = d.get("payload_text", "")
        payload = None
        if text:
            try:
                payload = json.loads(text)
                if isinstance(payload, dict) and "stream" in payload and "data" in payload:
                    payload = payload["data"]
            except ValueError:
                payload = None
        return Rec(d["seq"], d["source"], d["channel"], d.get("symbol"), d["recv_ms"],
                   d.get("event_ms"), d.get("trade_ms"), d.get("source_id"), payload, text,
                   d.get("meta") or {})


_EVENT_CHANNEL = {"kline": "ws.kline", "aggTrade": "ws.aggTrade", "markPriceUpdate": "ws.markPrice",
                  "bookTicker": "ws.bookTicker", "depthUpdate": "ws.depth", "forceOrder": "ws.forceOrder"}
_REQUIRED = {
    "ws.kline": ("E", "k"), "ws.aggTrade": ("a", "p", "q", "T", "m"),
    "ws.markPrice": ("E", "p", "i", "r", "T"), "ws.bookTicker": ("u", "b", "B", "a", "A"),
    "ws.depth": ("U", "u", "pu", "b", "a"),
    "ws.forceOrder": ("E", "o"),                 # DATA-010 likidasyon (o: s, S, ap, z, T ...)
}


def ws_to_rec(text: str, recv_ms: int, seq: int, conn: str) -> Rec | None:
    """Parse one WebSocket text frame. Returns None for non-data frames."""
    try:
        msg = json.loads(text)
    except ValueError:
        return Rec(seq, "binance_usdm_ws", "sys.malformed", None, recv_ms, payload_text=text[:4000],
                   meta={"conn": conn, "error": "invalid_json"})
    data = msg.get("data", msg) if isinstance(msg, dict) else None
    if not isinstance(data, dict):
        return Rec(seq, "binance_usdm_ws", "sys.malformed", None, recv_ms, payload_text=text[:4000],
                   meta={"conn": conn, "error": "not_an_object"})
    ev = data.get("e")
    channel = _EVENT_CHANNEL.get(ev)
    if channel is None and "u" in data and "b" in data and "a" in data and "s" in data:
        channel, ev = "ws.bookTicker", "bookTicker"       # bookTicker may omit "e"
    if channel is None:
        return None                                          # subscription ack etc.
    miss = [f for f in _REQUIRED[channel] if f not in data]
    sym = ((data.get("k") or {}).get("s") if channel == "ws.kline"
           else (data.get("o") or {}).get("s") if channel == "ws.forceOrder" else data.get("s"))
    if miss or not sym:
        return Rec(seq, "binance_usdm_ws", "sys.malformed", sym, recv_ms, payload_text=text[:4000],
                   meta={"conn": conn, "error": "missing_fields", "missing": miss, "channel": channel})
    sid = {"ws.depth": data.get("u"), "ws.aggTrade": data.get("a"), "ws.bookTicker": data.get("u"),
           "ws.kline": data["k"].get("t") if channel == "ws.kline" else None}.get(channel)
    trade_ms = (data.get("T") if channel in ("ws.aggTrade", "ws.depth", "ws.bookTicker")
                else (data.get("o") or {}).get("T") if channel == "ws.forceOrder" else None)
    # NOTE: markPrice "T" is the NEXT FUNDING TIME, not an event time.
    return Rec(seq, "binance_usdm_ws", channel, sym, recv_ms, data.get("E"), trade_ms, sid,
               data, text, {"conn": conn})


def candle_from_ws(k: dict, source: str = "ws") -> Candle:
    return Candle(int(k["t"]), int(k["T"]), C.D(k["o"]), C.D(k["h"]), C.D(k["l"]), C.D(k["c"]),
                  C.D(k["v"]), C.D(k["q"]), int(k["n"]), C.D(k["V"]), C.D(k["Q"]),
                  closed=bool(k["x"]), source=source)


def candle_from_rest(row: list, source: str = "rest") -> Candle:
    """Row layout (docs): 0 open time, 1 o, 2 h, 3 l, 4 c, 5 volume(base), 6 close time,
    7 quote volume, 8 number of trades, 9 taker buy base, 10 taker buy quote, 11 ignore."""
    return Candle(int(row[0]), int(row[6]), C.D(row[1]), C.D(row[2]), C.D(row[3]), C.D(row[4]),
                  C.D(row[5]), C.D(row[7]), int(row[8]), C.D(row[9]), C.D(row[10]),
                  closed=True, source=source)


def parse_exchange_info(payload: dict, symbols: list[str]) -> dict:
    """Extract contract facts and tick/step filters; report problems explicitly."""
    out = {}
    by = {s.get("symbol"): s for s in payload.get("symbols", [])}
    for sym in symbols:
        s = by.get(sym)
        if s is None:
            # absent from THIS environment's exchangeInfo: not a data error, an environment coverage fact
            out[sym] = {"ok": False, "problems": [C.NOT_IN_ENVIRONMENT], "found": False}
            continue
        filters = {f.get("filterType"): f for f in s.get("filters", [])}
        problems = []
        if s.get("contractType") != "PERPETUAL" or s.get("quoteAsset") != "USDT":
            problems.append(C.CONTRACT_MISMATCH)
        if s.get("status") != "TRADING":
            problems.append(C.SYMBOL_NOT_TRADING)
        out[sym] = {
            "ok": not problems, "found": True, "problems": problems,
            "status": s.get("status"), "contract_type": s.get("contractType"),
            "quote_asset": s.get("quoteAsset"), "margin_asset": s.get("marginAsset"),
            "tick_size": (filters.get("PRICE_FILTER") or {}).get("tickSize"),
            "step_size": (filters.get("LOT_SIZE") or {}).get("stepSize"),
            "min_qty": (filters.get("LOT_SIZE") or {}).get("minQty"),
            "max_qty": (filters.get("LOT_SIZE") or {}).get("maxQty"),
            "market_step_size": (filters.get("MARKET_LOT_SIZE") or {}).get("stepSize"),
            "market_min_qty": (filters.get("MARKET_LOT_SIZE") or {}).get("minQty"),
            "market_max_qty": (filters.get("MARKET_LOT_SIZE") or {}).get("maxQty"),
            "min_notional": (filters.get("MIN_NOTIONAL") or {}).get("notional"),
        }
    limits = {r.get("rateLimitType"): r for r in payload.get("rateLimits", [])}
    out["_rate_limits"] = payload.get("rateLimits", [])
    w = limits.get("REQUEST_WEIGHT")
    out["_weight_limit"] = (int(w["limit"]), w.get("interval"), w.get("intervalNum")) if w else None
    return out
