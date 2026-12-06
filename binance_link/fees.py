"""Per-symbol commission rates of the connected Binance (Demo) account.

Binance charges a different rate per symbol (measured 30.11.2026 on the demo account: BTC / ETH / SOL / XRP / NEAR /
ZEC 0.04 %, HYPE / PORTAL 0.05 %, WLFI 0 %).  The bot's ESTIMATES (Risk sizing cost, break-even of the trailing
stop, the fee booked when a real commission is not known yet) used one configured rate for every coin.

Source: GET /fapi/v1/commissionRate?symbol=  (USER_DATA, signed) -> makerCommissionRate / takerCommissionRate.
A rate that could not be read is None (the caller then uses the configured rate and says so) - never 0.
Realised commissions always come from the fills themselves, not from these rates.
"""
from __future__ import annotations

import threading
import time

REFRESH_MS = 6 * 3_600_000          # re-read every 6 h
MAX_AGE_MS = 24 * 3_600_000         # a rate older than this is not used (configured rate instead)
RETRY_MS = 10 * 60_000              # a failed read is retried after 10 min
MAX_RATE = 0.01                     # sanity bound: a rate >= 1 % is not accepted


def now_ms() -> int:
    return int(time.time() * 1000)


class FeeBook:
    def __init__(self, clock=now_ms):
        self.clock = clock
        self._lock = threading.Lock()
        self.rates: dict[str, dict] = {}
        self.errors: dict[str, dict] = {}

    # ------------------------------------------------------------------ reads (any thread)
    def get(self, sym: str) -> dict | None:
        with self._lock:
            r = self.rates.get(sym)
        if r is None or self.clock() - r["fetched_ms"] > MAX_AGE_MS:
            return None
        return r

    def taker(self, sym: str) -> float | None:
        r = self.get(sym)
        return None if r is None else r["taker"]

    def due(self, symbols) -> list[str]:
        t = self.clock()
        out = []
        with self._lock:
            for s in symbols:
                r, e = self.rates.get(s), self.errors.get(s)
                if e is not None and t - e["at_ms"] < RETRY_MS:
                    continue
                if r is None or t - r["fetched_ms"] >= REFRESH_MS:
                    out.append(s)
        return out

    # ------------------------------------------------------------------ writes
    def put_response(self, sym: str, resp) -> dict | None:
        """Validate one commissionRate answer; an invalid answer is recorded as an error (rate stays unknown)."""
        try:
            mk = float((resp or {})["makerCommissionRate"])
            tk = float((resp or {})["takerCommissionRate"])
            if (resp or {}).get("symbol") not in (None, sym):
                raise ValueError(f"symbol {resp.get('symbol')} != {sym}")
            if not (0 <= mk < MAX_RATE and 0 <= tk < MAX_RATE):
                raise ValueError(f"rate out of range maker={mk} taker={tk}")
        except (KeyError, TypeError, ValueError) as e:
            self.error(sym, f"geçersiz yanıt: {type(e).__name__}: {e}"[:200])
            return None
        r = {"symbol": sym, "maker": mk, "taker": tk, "fetched_ms": self.clock(), "source": "GET /fapi/v1/commissionRate"}
        with self._lock:
            self.rates[sym] = r
            self.errors.pop(sym, None)
        return r

    def error(self, sym: str, detail: str) -> None:
        with self._lock:
            self.errors[sym] = {"at_ms": self.clock(), "detail": detail[:200]}

    def view(self) -> dict:
        with self._lock:
            return {"rates": {s: dict(r) for s, r in sorted(self.rates.items())},
                    "errors": {s: dict(e) for s, e in sorted(self.errors.items())},
                    "note": "coin bazlı komisyon oranı (Binance hesabından); okunamayan coinde ayardaki oran kullanılır"}
