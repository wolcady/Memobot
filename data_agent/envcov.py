"""Order-environment symbol coverage (read-only, public endpoint, no API key).

The bot decides on MAINNET public market data (config market_data.source_environment) and sends orders only to
Binance Demo (binance_link.environments.TESTNET).  A coin can exist in the data environment and still be missing
or not TRADING on Demo: that is an environment coverage fact (UNSUPPORTED_IN_ENVIRONMENT), not a data error.
This reads the Demo host's own GET /fapi/v1/exchangeInfo periodically and hands a compact symbol map to the
engine as a recorded system record (sys.order_env_info), so REPLAY sees the same coverage.
If the Demo exchangeInfo cannot be read the coverage is UNKNOWN (shown), never assumed supported.
"""
from __future__ import annotations

import asyncio
import time
from urllib.parse import urlsplit

from .rest import RateGate, RestClient, RestError


def now_ms() -> int:
    return int(time.time() * 1000)


class OrderEnvCoverage:
    ENV = "BINANCE_DEMO"

    def __init__(self, runner):
        self.r = runner
        cfg = runner.cfg
        env = getattr(getattr(getattr(cfg, "binance_link", None), "environments", None), "TESTNET", None)
        self.base = getattr(env, "rest_url", None)
        allowed = set(getattr(env, "allowed_hosts", None) or [])
        host = urlsplit(self.base or "").hostname
        self.error = None
        self.client = None
        if not self.base or host not in allowed:
            self.error = f"emir ortamı REST adresi izinli değil / yok: {host!r}"
        else:
            gate = RateGate(cfg.rest.default_weight_limit_1m, cfg.rest.weight_budget_ratio,
                            source="config (Demo host; ayrı bütçe)")
            self.client = RestClient(self.base, cfg.rest.timeout_s, gate, 1, name="order-env")
        self.refresh_s = float(getattr(getattr(cfg, "market_data", None), "order_env_info_refresh_s", 3600) or 3600)
        self.last: dict | None = None
        self.attempts = 0

    def view(self) -> dict:
        x = self.last or {}
        return {"env": self.ENV, "rest_url": self.base, "fetched_ms": x.get("fetched_ms"),
                "symbols": None if x.get("symbols") is None else len(x["symbols"]),
                "error": x.get("error") or self.error, "attempts": self.attempts}

    async def refresh(self) -> dict:
        self.attempts += 1
        if self.client is None:
            payload = {"env": self.ENV, "host": None, "fetched_ms": None, "symbols": None, "error": self.error}
        else:
            try:
                data, _t, _s, recv = await self.client.get("/fapi/v1/exchangeInfo", None, 1)
                syms = {x["symbol"]: {"status": x.get("status"), "contract_type": x.get("contractType"),
                                      "quote_asset": x.get("quoteAsset")}
                        for x in (data.get("symbols") or []) if isinstance(x, dict) and x.get("symbol")}
                payload = {"env": self.ENV, "host": urlsplit(self.base).hostname, "fetched_ms": recv,
                           "symbols": syms, "error": None}
            except RestError as e:
                prev = self.last or {}
                # keep the previous successful map (with its time) and show the error; no map -> UNKNOWN
                payload = {"env": self.ENV, "host": urlsplit(self.base).hostname,
                           "fetched_ms": prev.get("fetched_ms"), "symbols": prev.get("symbols"),
                           "error": f"{e.error_class} stage={e.stage} http={e.status} proxy={e.proxy_status} "
                                    f"code={e.binance_code}"}
        self.last = payload
        self.r.sys_rec("sys.order_env_info", payload)
        return payload

    async def loop(self, stop: asyncio.Event) -> None:
        delay = 60.0
        while not stop.is_set():
            p = await self.refresh()
            wait = self.refresh_s if p.get("error") is None else min(self.refresh_s, delay)
            delay = min(self.refresh_s, delay * 2) if p.get("error") else 60.0
            try:
                await asyncio.wait_for(stop.wait(), wait)
            except asyncio.TimeoutError:
                pass
