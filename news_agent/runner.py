"""Live collection: one independent asyncio task per source.

* conditional GET (ETag / If-Modified-Since, 304), timeout, Retry-After, bounded
  exponential backoff; one failing source never stops the others
* every fetch result (success, 304, HTTP error, network failure with stage) becomes a raw
  ``news.fetch`` record that is written to disk before the engine sees it, so REPLAY sees
  exactly the same inputs
* optional official Binance announcement WebSocket (API key from the environment only)
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import random
import time
import urllib.error
import urllib.parse
import urllib.request

from data_agent.netdiag import backoff_s, classify_exception, parse_retry_after
from data_agent.normalize import Rec

from .llm import make_provider, run_analysis
from .sources import enabled_sources, interval_s

MAX_BODY = 8 * 1024 * 1024


def now_ms() -> int:
    return int(time.time() * 1000)


def http_get(url: str, ua: str, timeout: float, etag=None, last_modified=None) -> dict:
    """Blocking GET (run in a thread).  Returns a payload dict for a news.fetch record."""
    hdr = {"User-Agent": ua, "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, "
                                      "text/calendar, text/html;q=0.8, */*;q=0.5"}
    if etag:
        hdr["If-None-Match"] = etag
    if last_modified:
        hdr["If-Modified-Since"] = last_modified
    t0 = time.monotonic()
    send = now_ms()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=timeout) as r:
            body = r.read(MAX_BODY + 1)
            status, headers = r.status, {k.lower(): v for k, v in r.headers.items()}
    except urllib.error.HTTPError as e:
        status, headers = e.code, {k.lower(): v for k, v in (e.headers or {}).items()}
        body = b""
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        f = classify_exception(e)
        return {"url": url, "send_ms": send, "latency_ms": int((time.monotonic() - t0) * 1000),
                "failure": {"stage": f["stage"], "detail": f["detail"], "proxy_status": f["proxy_status"],
                            "http_status": None}, "result": "CHECK_FAILED"}
    keep = {k: headers.get(k) for k in ("etag", "last-modified", "content-type", "retry-after", "cache-control",
                                        "age") if headers.get(k)}
    p = {"url": url, "send_ms": send, "latency_ms": int((time.monotonic() - t0) * 1000), "http_status": status,
         "headers": keep, "size": len(body)}
    if status == 200:
        if len(body) > MAX_BODY:
            p.update(failure={"stage": "malformed", "detail": "body larger than 8 MB", "http_status": 200},
                     result="CHECK_FAILED")
            return p
        p["body_sha256"] = hashlib.sha256(body).hexdigest()
        try:
            p["body"] = body.decode("utf-8")
        except UnicodeDecodeError:
            p["body_b64"] = base64.b64encode(body).decode()
    return p


class NewsRunner:
    def __init__(self, cfg, pipeline, seq_fn, stop: asyncio.Event, env=None):
        self.cfg, self.pipeline, self.seq, self.stop = cfg, pipeline, seq_fn, stop
        self.env = env if env is not None else os.environ
        self.engine = pipeline.news
        self.provider = make_provider(cfg)
        self.engine.llm_enabled = self.provider.available()
        self.tasks: list[asyncio.Task] = []

    def ua(self) -> str:
        c = self.cfg.news
        return c.user_agent + (f" {c.contact}" if c.contact else "")

    def _rec(self, channel, payload, recv=None):
        text = json.dumps(payload)
        return Rec(self.seq(), "news", channel, None, recv or now_ms(), payload=payload, payload_text=text)

    async def poll(self, src) -> None:
        fails = 0
        await asyncio.sleep(random.uniform(0, 3))             # spread the first requests
        while not self.stop.is_set():
            st = self.engine._src(src.id)
            p = await asyncio.to_thread(http_get, src.url, self.ua(), self.cfg.news.timeout_s,
                                        st.get("etag"), st.get("last_modified"))
            p["source_id"] = src.id
            if p.get("body_sha256") and p["body_sha256"] == st.get("body_sha256"):
                p.pop("body", None)
                p.pop("body_b64", None)
                p["unchanged"] = True                          # same bytes as last time: no re-parse
            p.setdefault("result", "FETCHED")
            self.pipeline.handle(self._rec("news.fetch", p))
            for tap in list(getattr(self, "taps", ())):         # news hub: same fetch re-used, never re-requested
                try:
                    tap(src.id, p)
                except Exception:                                # noqa: BLE001 - a tap never stops collection
                    pass
            failed = p.get("failure") is not None or p.get("http_status") not in (200, 304)
            fails = fails + 1 if failed else 0
            wait = interval_s(self.cfg, src)
            ra = parse_retry_after((p.get("headers") or {}).get("retry-after"))
            if failed:
                wait = max(wait, backoff_s(fails - 1, self.cfg.news.backoff_initial_s, self.cfg.news.backoff_max_s))
            if ra is not None:
                wait = max(wait, ra)
            try:
                await asyncio.wait_for(self.stop.wait(), timeout=wait)
            except asyncio.TimeoutError:
                pass

    async def binance_ws(self, src) -> None:
        from data_agent.ws import WSClient, WSError
        key, secret = self.env.get("BINANCE_API_KEY"), self.env.get("BINANCE_API_SECRET")
        attempt = 0
        while not self.stop.is_set():
            params = {"random": os.urandom(8).hex(), "topic": "com_announcement_en", "recvWindow": 30000,
                      "timestamp": now_ms()}
            q = urllib.parse.urlencode(sorted(params.items()))
            sig = hmac.new(secret.encode(), q.encode(), hashlib.sha256).hexdigest()
            ws = WSClient(f"{src.url}?{q}&signature={sig}", headers={"X-MBX-APIKEY": key})
            diag = None
            try:
                await ws.connect()
                await ws.send_text(json.dumps({"command": "SUBSCRIBE", "value": "com_announcement_en"}))
                self.pipeline.handle(self._rec("news.ws_state", {"state": "up"}))
                attempt = 0
                last_ping = time.monotonic()
                while not self.stop.is_set():
                    if time.monotonic() - last_ping >= 30:          # documented: PING every 30 s
                        await ws.send_ping()
                        last_ping = time.monotonic()
                    try:
                        text = await asyncio.wait_for(ws.recv(), timeout=5)
                    except asyncio.TimeoutError:
                        continue
                    self.pipeline.handle(self._rec("news.ws", {"raw": text}))
            except WSError as e:
                diag = e.to_payload()                             # contains no key, no signature
            finally:
                await ws.close()
                self.pipeline.handle(self._rec("news.ws_state", {"state": "down", "diag": diag,
                                                                 "detail": (diag or {}).get("detail")}))
            attempt += 1
            await asyncio.sleep(backoff_s(attempt, 2.0, 300.0))

    async def llm_worker(self) -> None:
        while not self.stop.is_set():
            if not self.engine.pending_llm:
                await asyncio.sleep(1.0)
                continue
            job = self.engine.pending_llm.pop(0)
            res = await asyncio.to_thread(run_analysis, self.provider, job)
            self.pipeline.handle(self._rec("news.analysis", res))

    def start(self) -> list[asyncio.Task]:
        for src in enabled_sources(self.cfg, self.env):
            fn = self.binance_ws(src) if src.kind == "binance_ws" else self.poll(src)
            self.tasks.append(asyncio.create_task(fn))
        if self.provider.available():
            self.tasks.append(asyncio.create_task(self.llm_worker()))
        return self.tasks
