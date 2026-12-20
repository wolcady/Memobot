"""Binance USD-M futures REST client (stdlib, blocking calls run in a thread).

Rate handling follows the official general-info page: IP request weight is
read from ``X-MBX-USED-WEIGHT-*`` headers, HTTP 429 means back off, repeated
requests after 429 lead to HTTP 418 bans.  ``Retry-After`` is honoured when
the server sends it (the fetched docs page does not describe it, so a
conservative default is used otherwise).
"""
from __future__ import annotations

import asyncio
import random
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from .metrics import METRICS
from .netdiag import backoff_s, classify_exception, parse_retry_after

# Request weights from the Binance USDⓈ-M REST API reference (market data section, checked 2026-11-28).
# These are per-REQUEST costs, not limits: the limit (REQUEST_WEIGHT per minute) comes from exchangeInfo
# rateLimits and the server's X-MBX-USED-WEIGHT-1M header.
WEIGHTS = {"aggTrades": 20, "openInterest": 1, "premiumIndex_symbol": 1, "premiumIndex_all": 10,
           "exchangeInfo": 1, "time": 1}


def klines_weight(limit: int) -> int:
    """Docs: [1,100)=1, [100,500)=2, [500,1000]=5, >1000=10."""
    if limit < 100:
        return 1
    if limit < 500:
        return 2
    return 5 if limit <= 1000 else 10


def depth_weight(limit: int) -> int:
    return {5: 2, 10: 2, 20: 2, 50: 2, 100: 5, 500: 10, 1000: 20}.get(limit, 20)


def binance_error(body: str):
    """Binance error body {"code": -1121, "msg": "Invalid symbol."} -> (code, msg); (None, None) otherwise."""
    try:
        d = json.loads(body)
    except (ValueError, TypeError):
        return None, None
    if isinstance(d, dict) and isinstance(d.get("code"), int):
        return d["code"], str(d.get("msg", ""))[:200]
    return None, None


# Binance error codes that mean "this symbol does not exist here" (General Info: -1121 Invalid symbol.)
INVALID_SYMBOL_CODES = {-1121}


def classify_error(kind: str, status: int | None, code: int | None, stage: str = "source_http",
                   proxy_status: int | None = None) -> tuple[str, bool]:
    """(error_class, retryable).  Retry ONLY what can succeed on its own: rate limits (after the ban /
    Retry-After), 5XX, timeouts and network failures.  401/403/451, invalid symbol, other 4XX (bad request,
    permanent configuration) and a proxy that refuses the target are never retried in a loop."""
    if kind == "rate_limited" or status in (429, 418):
        return "RATE_LIMITED", True
    if status is None:
        if stage == "proxy_connect" and proxy_status in (403, 407):
            return "PROXY_REFUSED", False
        if stage == "malformed":
            return "MALFORMED_RESPONSE", True
        return "NETWORK", True
    if code in INVALID_SYMBOL_CODES:
        return "INVALID_SYMBOL", False
    if status == 401:
        return "AUTH", False
    if status in (403, 451):
        return "FORBIDDEN", False
    if 500 <= status < 600:
        return "SERVER_ERROR", True
    if 400 <= status < 500:
        return "BAD_REQUEST", False
    if stage == "malformed":
        return "MALFORMED_RESPONSE", True
    return "HTTP_OTHER", False


class RestError(Exception):
    """kind: rate_limited | source_unavailable | http_error | malformed.
    ``status`` is ONLY an HTTP status answered by the source (Binance); a proxy refusal
    is reported with stage="proxy_connect" and ``proxy_status`` instead.  ``binance_code`` / ``binance_msg``
    come from the Binance error body when it has one; ``error_class`` / ``retryable`` from classify_error."""

    def __init__(self, kind: str, status: int | None, detail: str, retry_after_s: float | None = None,
                 stage: str = "source_http", proxy_status: int | None = None,
                 retry_after_source: str | None = None, binance_code: int | None = None,
                 binance_msg: str | None = None, used_weight_1m: int | None = None):
        super().__init__(f"{kind} stage={stage} status={status} proxy_status={proxy_status} {detail}")
        self.kind, self.status, self.detail, self.retry_after_s = kind, status, detail, retry_after_s
        self.stage, self.proxy_status, self.retry_after_source = stage, proxy_status, retry_after_source
        self.binance_code, self.binance_msg, self.used_weight_1m = binance_code, binance_msg, used_weight_1m
        self.error_class, self.retryable = classify_error(kind, status, binance_code, stage, proxy_status)

    def to_payload(self) -> dict:
        return {"kind": self.kind, "stage": self.stage, "http_status": self.status,
                "proxy_status": self.proxy_status, "detail": self.detail,
                "retry_after_s": self.retry_after_s, "retry_after_source": self.retry_after_source,
                "binance_code": self.binance_code, "binance_msg": self.binance_msg,
                "used_weight_1m": self.used_weight_1m,
                "error_class": self.error_class, "retryable": self.retryable}


class RateGate:
    """Sliding one-minute weight budget plus per-group request windows."""

    def __init__(self, limit_1m: int, ratio: float, source: str = "config"):
        self.budget = max(10, int(limit_1m * ratio))
        self.limit_1m, self.ratio, self.source = limit_1m, ratio, source
        self.events: list[tuple[float, int]] = []
        self.blocked_until = 0.0
        self.groups: dict[str, list[float]] = {}
        self.group_caps: dict[str, tuple[int, float]] = {}

    def set_limit(self, limit_1m: int, ratio: float, source: str = "exchangeInfo rateLimits") -> None:
        self.budget = max(10, int(limit_1m * ratio))
        self.limit_1m, self.ratio, self.source = limit_1m, ratio, source

    def used_1m(self) -> int:
        now = time.monotonic()
        return sum(w for t, w in self.events if now - t < 60)

    def view(self) -> dict:
        now = time.monotonic()
        return {"budget_1m": self.budget, "limit_1m": self.limit_1m, "ratio": self.ratio, "source": self.source,
                "booked_1m": self.used_1m(), "waiting": self.waiting,
                "banned_for_s": round(max(0.0, self.blocked_until - now), 1),
                "groups": {n: {"used": len([t for t in ev if now - t < self.group_caps.get(n, (0, 300.0))[1]]),
                               "cap": self.group_caps.get(n, (None, None))[0],
                               "window_s": self.group_caps.get(n, (None, None))[1]}
                           for n, ev in self.groups.items()}}

    waiting = 0

    def observe_server_weight(self, used_1m: int) -> None:
        """Binance reports the IP's real used weight (other programs on the same IP count too):
        when it is above what this process booked, book the difference so the budget holds."""
        now = time.monotonic()
        self.events = [(t, w) for t, w in self.events if now - t < 60]
        mine = sum(w for _, w in self.events)
        if used_1m > mine:
            self.events.append((now, used_1m - mine))

    async def acquire(self, weight: int, group: tuple[str, int, float] | None = None) -> None:
        self.waiting += 1
        try:
            await self._acquire(weight, group)
        finally:
            self.waiting -= 1

    async def _acquire(self, weight: int, group: tuple[str, int, float] | None = None) -> None:
        while True:
            now = time.monotonic()
            if now < self.blocked_until:
                await asyncio.sleep(min(1.0, self.blocked_until - now))
                continue
            self.events = [(t, w) for t, w in self.events if now - t < 60]
            used = sum(w for _, w in self.events)
            wait = 0.0
            if used + weight > self.budget and self.events:
                wait = max(wait, 60 - (now - self.events[0][0]) + 0.05)
            if group:
                name, cap, window = group
                self.group_caps[name] = (cap, window)
                ev = [t for t in self.groups.get(name, []) if now - t < window]
                self.groups[name] = ev
                if len(ev) >= cap:
                    wait = max(wait, window - (now - ev[0]) + 0.05)
            if wait <= 0:
                self.events.append((now, weight))
                if group:
                    self.groups[group[0]].append(now)
                return
            await asyncio.sleep(min(wait, 5.0))

    def ban(self, seconds: float) -> None:
        self.blocked_until = max(self.blocked_until, time.monotonic() + seconds)


class RestClient:
    """max_concurrent: requests on the wire at once (own thread pool, so REST never exhausts the loop's default
    executor and the wait for a free slot is MEASURED: rest.pool_wait / pool_waiting).  The blocking urllib
    call opens one TLS connection per request; without this bound a burst of N requests queued invisibly in
    asyncio's default executor (min(32, cpu+4) threads) and its wait time was not part of any metric."""

    def __init__(self, base_url: str, timeout_s: float, gate: RateGate, max_concurrent: int = 8,
                 name: str = "data"):
        from concurrent.futures import ThreadPoolExecutor
        self.base, self.timeout, self.gate = base_url.rstrip("/"), timeout_s, gate
        self.last_used_weight: int | None = None
        self.last_used_weight_ms: int | None = None
        self.rate_attempts = 0
        self.name = name
        self.max_concurrent = max(1, int(max_concurrent))
        self._sem = None
        self._pool = ThreadPoolExecutor(max_workers=self.max_concurrent, thread_name_prefix=f"rest-{name}")
        self.inflight = 0
        self.pool_waiting = 0
        self.endpoints: dict[str, dict] = {}
        self.last_headers: dict = {}
        from collections import deque
        self.rate_events = deque(maxlen=200)     # every 429 / 418 / 5xx with Retry-After and weight (no URL query)

    def _ep(self, path: str) -> dict:
        e = self.endpoints.get(path)
        if e is None:
            e = self.endpoints[path] = {"requests": 0, "ok": 0, "errors": 0, "weight_booked": 0,
                                        "last_status": None, "last_error": None, "last_ms": None,
                                        "last_latency_ms": None}
        return e

    def view(self) -> dict:
        return {"base_url": self.base, "max_concurrent": self.max_concurrent, "inflight": self.inflight,
                "pool_waiting": self.pool_waiting, "server_used_weight_1m": self.last_used_weight,
                "server_used_weight_at_ms": self.last_used_weight_ms,
                "last_rate_headers": dict(self.last_headers), "endpoints": {k: dict(v) for k, v in self.endpoints.items()},
                "rate_events": list(self.rate_events)}

    def _fetch(self, url: str):
        req = urllib.request.Request(url, headers={"User-Agent": "data-agent/1.0", "Accept": "application/json"})
        send_ms = int(time.time() * 1000)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                body = r.read().decode("utf-8", errors="replace")
                return r.status, dict(r.headers), body, send_ms, int(time.time() * 1000)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="replace") if hasattr(e, "read") else ""
            return e.code, dict(e.headers or {}), body, send_ms, int(time.time() * 1000)
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            f = classify_exception(e)
            raise RestError("source_unavailable", None, f["detail"], stage=f["stage"],
                            proxy_status=f["proxy_status"]) from e

    def _time_probe(self):
        """Saat ölçümü (DATA-012): aynı bağlantı üzerinden iki /fapi/v1/time; İKİNCİSİ ölçülür.  urllib her istekte
        yeni TCP+TLS bağlantısı açar ve gönderim anı el sıkışmayı da içerir -> saat farkı tahmini kayar (hedef PC:
        NTP 27 ms iken tahmin ~500 ms).  Açık bağlantıda gidiş-dönüş yalnız istek + cevaptır."""
        import http.client
        u = urllib.parse.urlparse(self.base)
        conn = (http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection)(
            u.hostname, u.port, timeout=self.timeout)
        path = (u.path.rstrip("/") or "") + "/fapi/v1/time"
        hdr = {"User-Agent": "data-agent/1.0", "Accept": "application/json", "Connection": "keep-alive"}
        try:
            conn.request("GET", path, headers=hdr)
            conn.getresponse().read()                      # ısınma: DNS + TCP + TLS burada
            send_ms = int(time.time() * 1000)
            conn.request("GET", path, headers=hdr)
            r = conn.getresponse()
            body = r.read().decode("utf-8", errors="replace")
            recv_ms = int(time.time() * 1000)
            return r.status, dict(r.getheaders()), body, send_ms, recv_ms
        finally:
            conn.close()

    async def time_probe(self):
        """(veri, metin, gönderim, alım) - ağırlık 2 (iki istek), aynı oran sınırı kapısından."""
        await self.gate.acquire(2, None)
        try:
            status, headers, body, send_ms, recv_ms = await asyncio.get_running_loop().run_in_executor(
                None, self._time_probe)
        except (OSError, TimeoutError) as e:
            f = classify_exception(e)
            raise RestError("source_unavailable", None, f["detail"], stage=f["stage"],
                            proxy_status=f["proxy_status"]) from e
        if status != 200:
            raise RestError("http_error", status, body[:300])
        return json.loads(body), body, send_ms, recv_ms

    async def get(self, path: str, params: dict | None = None, weight: int = 1,
                  group: tuple[str, int, float] | None = None):
        """Returns (parsed_json, raw_text, send_ms, recv_ms)."""
        ep = self._ep(path)
        q0 = time.monotonic()
        await self.gate.acquire(weight, group)
        METRICS.timing("rest.queue_wait", (time.monotonic() - q0) * 1000)
        METRICS.gauge("rest.waiting_requests", self.gate.waiting)
        if self._sem is None:
            self._sem = asyncio.Semaphore(self.max_concurrent)
        p0 = time.monotonic()
        self.pool_waiting += 1
        try:
            await self._sem.acquire()
        finally:
            self.pool_waiting -= 1
        METRICS.timing("rest.pool_wait", (time.monotonic() - p0) * 1000)
        url = self.base + path + (("?" + urllib.parse.urlencode(params)) if params else "")
        METRICS.inc("rest.requests")
        ep["requests"] += 1
        ep["weight_booked"] += weight
        self.inflight += 1
        try:
            status, headers, body, send_ms, recv_ms = await asyncio.get_running_loop().run_in_executor(
                self._pool, self._fetch, url)
        except RestError as e:
            METRICS.inc("rest.network_errors")
            ep.update(errors=ep["errors"] + 1, last_status=None, last_ms=int(time.time() * 1000),
                      last_error={k: v for k, v in e.to_payload().items() if k in (
                          "error_class", "stage", "proxy_status", "detail")})
            raise
        finally:
            self.inflight -= 1
            self._sem.release()
        METRICS.timing("rest.latency", recv_ms - send_ms)
        ep.update(last_status=status, last_ms=recv_ms, last_latency_ms=recv_ms - send_ms)
        low = {k.lower(): v for k, v in headers.items()}
        used = None
        for k, v in low.items():
            if k.startswith("x-mbx-used-weight-1m") or k == "x-mbx-used-weight":
                try:
                    used = self.last_used_weight = int(v)
                    self.last_used_weight_ms = recv_ms
                    self.gate.observe_server_weight(self.last_used_weight)
                    METRICS.gauge("rest.server_used_weight_1m", self.last_used_weight)
                except ValueError:
                    pass
        # only rate headers are kept (never request URLs with signatures, never keys)
        rh = {k: v for k, v in low.items() if k.startswith("x-mbx-used-weight") or k == "retry-after"}
        if rh:
            self.last_headers = {**rh, "at_ms": recv_ms, "path": path}
        if status == 200:
            try:
                parsed = json.loads(body)
            except ValueError as e:
                ep["errors"] += 1
                raise RestError("malformed", status, "invalid JSON body", stage="malformed") from e
            self.rate_attempts = 0
            ep["ok"] += 1
            return parsed, body, send_ms, recv_ms
        ep["errors"] += 1
        code, msg = binance_error(body)
        retry = parse_retry_after(low.get("retry-after"))
        if status in (429, 418):
            METRICS.inc(f"rest.http_{status}")
            if retry is not None:
                src = "retry-after-header"
            else:                                   # no header: bounded exponential backoff + jitter
                retry, src = backoff_s(self.rate_attempts, 2.0, 300.0) * random.uniform(1.0, 1.25), "exponential-backoff"
            self.rate_attempts += 1
            self.gate.ban(retry)
            self.rate_events.append({"at_ms": recv_ms, "client": self.name, "path": path, "status": status,
                                     "retry_after_s": round(retry, 3), "retry_after_source": src,
                                     "retry_after_header": low.get("retry-after"), "used_weight_1m": used,
                                     "binance_code": code})
            err = RestError("rate_limited", status, body[:200], retry, retry_after_source=src,
                            binance_code=code, binance_msg=msg, used_weight_1m=used)
        elif status in (403, 451):
            # Observed status and body are preserved verbatim; no interpretation of the
            # cause is asserted because it is not documented for every case.
            err = RestError("source_unavailable", status, f"HTTP {status} from source; body: {body[:200]}",
                            binance_code=code, binance_msg=msg, used_weight_1m=used)
        else:
            METRICS.inc(f"rest.http_{status}")
            if 500 <= status < 600:
                METRICS.inc("rest.http_5xx")
                self.rate_events.append({"at_ms": recv_ms, "client": self.name, "path": path, "status": status,
                                         "retry_after_s": retry, "retry_after_source": "retry-after-header" if retry is not None else None,
                                         "retry_after_header": low.get("retry-after"), "used_weight_1m": used,
                                         "binance_code": code})
            err = RestError("http_error", status, body[:200], binance_code=code, binance_msg=msg,
                            used_weight_1m=used)
        ep["last_error"] = {k: v for k, v in err.to_payload().items() if k in (
            "error_class", "http_status", "binance_code", "binance_msg", "retry_after_s")}
        raise err
