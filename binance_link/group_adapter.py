"""MEMOBOT-OPT-003.1 C8 - the REAL Binance Demo adapter for the multi-leg group engine.

`GroupExecutor` (execution_agent/group_engine.py) talks to an exchange only through four methods; this class provides
them on top of the existing TestnetExecutor primitives (`_place`, `_wait_filled`, `_protect`, `_cancel_algo`,
`filters`, `symbol_state`), so there is ONE order-sending code path and one reconciliation rule for the whole app.

  submit(symbol, side, qty, client_order_id, reduce_only=False) -> {"status", "filled_qty", "avg_price", "commission"}
  query(symbol, client_order_id)                               -> same dict, or None if Binance does not know the id
  place_stop(symbol, side, qty, stop_price, client_order_id)    -> {"status"}   (reduce-only STOP_MARKET, algo order)
  cancel(symbol, client_order_id)                              -> {"status"}

Safety
  * MARKET orders only, quantity rounded DOWN to the exchange step; below minQty / minNotional -> REJECTED before
    anything is sent (never a blind order);
  * an unknown / timed-out POST is reconciled by client order id inside `_place`; `query` never guesses;
  * reduce_only is passed through, so a recovery / exit can only reduce a position, never reverse it;
  * the environment must be the demo one (BINANCE_DEMO / TESTNET): a live link is refused outright.
"""
from __future__ import annotations

from .signed import LinkError
from .testnet_exec import OPEN_ALGO, QUERY_ABSENT_CODES, _commission, _d, fmt, now_ms, round_step


class DemoGroupAdapter:
    """One instance per TestnetExecutor.  Called from the executor's worker thread (never the event loop)."""

    def __init__(self, ex):
        self.ex = ex
        self.calls: list[dict] = []                 # audit trail of what was sent (shown in the group view)

    # ------------------------------------------------------------------ helpers
    def _guard(self):
        if self.ex.link.environment != "TESTNET":
            raise RuntimeError("GRUP EMRİ REDDEDİLDİ: ortam Binance Demo değil")
        bl = self.ex.base_blockers()
        if bl:
            raise RuntimeError("GRUP EMRİ REDDEDİLDİ: " + ", ".join(bl))
        return self.ex.client()

    def _log(self, kind, **kw):
        self.calls.append({"at_ms": now_ms(), "kind": kind, **kw})
        if len(self.calls) > 400:
            del self.calls[:-400]

    @staticmethod
    def _out(o, f=None):
        return {"status": o.get("status"), "filled_qty": float(o.get("executedQty") or 0),
                "avg_price": float(o.get("avgPrice") or 0) or None,
                "commission": (_commission(f, "LEG")[0] if f else None)}

    # ------------------------------------------------------------------ adapter API
    def submit(self, symbol, side, qty, client_order_id, reduce_only=False):
        cl = self._guard()
        f = self.ex.filters(cl, symbol)
        if f.get("missing"):
            self._log("REJECTED", symbol=symbol, client_order_id=client_order_id, reason="FILTERS_MISSING")
            return {"status": "REJECTED", "filled_qty": 0.0, "reason": "FILTERS_MISSING"}
        q = round_step(qty, f["market_step"], "down")
        st = self.ex.symbol_state(cl, symbol)
        if q < _d(f["market_min_qty"]) or (st["mark"] and q * _d(st["mark"]) < _d(f["min_notional"])):
            self._log("REJECTED", symbol=symbol, client_order_id=client_order_id, reason="BELOW_MIN", qty=fmt(q))
            return {"status": "REJECTED", "filled_qty": 0.0, "reason": "BELOW_MIN"}
        if not reduce_only:
            bl = self.ex.symbol_blockers(cl, symbol, f, st)
            if bl:
                self._log("REJECTED", symbol=symbol, client_order_id=client_order_id, reason=";".join(bl))
                return {"status": "REJECTED", "filled_qty": 0.0, "reason": ";".join(bl)}
        params = {"symbol": symbol, "side": side, "type": "MARKET", "quantity": fmt(q),
                  "newClientOrderId": client_order_id, "newOrderRespType": "RESULT"}
        if reduce_only:
            params["reduceOnly"] = "true"
        stt, r = self.ex._place(cl, symbol, params, client_order_id)
        if stt == "ABSENT_AFTER_UNKNOWN":
            self._log("ABSENT", symbol=symbol, client_order_id=client_order_id)
            return {"status": "CANCELED", "filled_qty": 0.0, "reason": "ABSENT_AFTER_UNKNOWN"}
        if stt == "UNKNOWN":
            self._log("UNKNOWN", symbol=symbol, client_order_id=client_order_id)
            return {"status": "TIMEOUT", "filled_qty": 0.0}      # the engine reconciles with query()
        if stt == "REJECTED":
            self._log("REJECTED", symbol=symbol, client_order_id=client_order_id, detail=str(r)[:200])
            return {"status": "REJECTED", "filled_qty": 0.0, "reason": str(r)[:200]}
        o = self.ex._wait_filled(cl, symbol, client_order_id, r if isinstance(r, dict) else None)
        fills = self.ex._trades_of(cl, symbol, o.get("orderId"), "LEG") if float(o.get("executedQty") or 0) > 0 else None
        self._log("SENT", symbol=symbol, side=side, qty=fmt(q), client_order_id=client_order_id,
                  reduce_only=bool(reduce_only), status=o.get("status"), filled=o.get("executedQty"))
        return self._out(o, fills)

    def query(self, symbol, client_order_id):
        cl = self._guard()
        try:
            o = cl.get("/fapi/v1/order", {"symbol": symbol, "origClientOrderId": client_order_id}, signed=True) or {}
        except LinkError as e:
            if e.code in QUERY_ABSENT_CODES or "not exist" in str(e).lower():
                return None                                       # Binance does not know it: never sent
            self._log("QUERY_FAILED", symbol=symbol, client_order_id=client_order_id, detail=str(e)[:160])
            return {"status": "TIMEOUT", "filled_qty": 0.0}       # unreadable: never read as "no fill"
        if not o.get("status"):
            return None
        return self._out(o)

    def place_stop(self, symbol, side, qty, stop_price, client_order_id):
        """Reduce-only STOP_MARKET for one leg (catastrophic protection).  Reuses `_protect`, so the level is rounded
        toward the entry and the order is VERIFIED open on Binance before it is reported as accepted."""
        cl = self._guard()
        f = self.ex.filters(cl, symbol)
        tr = {"trade_id": client_order_id, "symbol": symbol, "direction": "SHORT" if side == "BUY" else "LONG",
              "qty_str": fmt(round_step(qty, f["market_step"], "down"))}
        out = self.ex._protect(cl, tr, "STOP", stop_price, f, 1, tr["qty_str"])
        self._log("STOP", symbol=symbol, client_order_id=client_order_id, level=stop_price,
                  verified=bool(out and out.get("verified_ms")))
        if out is None:
            return {"status": "REJECTED"}
        return {"status": "NEW" if out.get("verified_ms") else "UNVERIFIED", "client_id": out["client_id"],
                "price": out["price"]}

    def cancel(self, symbol, client_order_id):
        cl = self._guard()
        ok = self.ex._cancel_algo(cl, symbol, client_order_id)
        self._log("CANCEL", symbol=symbol, client_order_id=client_order_id, ok=ok)
        return {"status": "CANCELED" if ok else "UNKNOWN"}

    def positions(self) -> dict:
        """symbol -> signed quantity (restart recovery input for GroupExecutor.recover_on_start)."""
        cl = self._guard()
        return {s: v["amount"] for s, v in self.ex._positions_all(cl).items() if abs(v["amount"]) > 0}
