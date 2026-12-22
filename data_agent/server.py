"""Tiny asyncio HTTP + Server-Sent-Events server for the UI (stdlib only)."""
from __future__ import annotations

import asyncio
import json
import os
import time
from urllib.parse import parse_qs, urlsplit

from .metrics import METRICS
from . import common as C
from .view import candles_view, symbol_view



def _route(path):
    import re
    return re.sub(r"/S\d\d_[A-Z0-9_]+", "/<id>", path).strip("/").replace("/", ".") or "root"


class UiServer:
    def __init__(self, cfg, engine, storage, ui_dir: str, now_fn=None):
        self.cfg, self.engine, self.storage, self.ui_dir = cfg, engine, storage, ui_dir
        self.now = now_fn or (lambda: int(time.time() * 1000))
        self.subs: set[asyncio.Queue] = set()
        self.news = None                                   # optional NewsEngine
        self.strategy = None                               # optional StrategyAgent
        self.risk = None                                   # optional RiskManager
        self.execution = None                              # optional ExecutionAgent (simulated orders)
        self.orchestrator = None                           # optional Orchestrator
        self.settings = None                               # optional SUITE10 SettingsStore
        self.market = None                                 # optional memobot MarketService (charts)
        self.backtest = None                               # optional memobot BacktestService
        self.link = None                                   # optional binance_link LinkService
        self.coordinator = None                            # optional Strategy Coordinator
        self.runner = None                                 # optional LiveRunner (read-only, observability)
        self.server = None

    def on_packet(self, p: dict) -> None:
        summary = {"event_type": p["event_type"], "symbol": p.get("symbol"),
                   "bar_open_time_ms": p.get("bar_open_time_ms"), "snapshot_id": p.get("snapshot_id") or p.get("record_id"),
                   "available_at_ms": p.get("available_at_ms"),
                   "quality_state": (p.get("quality") or {}).get("state"),
                   "reason_codes": (p.get("quality") or {}).get("reason_codes", [])}
        if p["event_type"].startswith("risk_"):
            summary.update({"record_kind": p.get("record_kind"), "decision": p.get("decision"),
                            "reason_codes": p.get("reason_codes") or [], "side": p.get("side"),
                            "kind": p.get("kind"), "why": p.get("why"), "risk_mode": p.get("risk_mode"),
                            "quantity": p.get("quantity")})
        if p["event_type"].startswith("orchestrator_"):
            summary.update({"record_kind": p.get("record_kind"), "event": p.get("event"), "outcome": p.get("outcome"),
                            "outcome_reasons": p.get("outcome_reasons"), "candle_id": p.get("candle_id"),
                            "counts": p.get("counts"), "to_mode": p.get("to_mode"), "engaged": p.get("engaged")})
        if p["event_type"].startswith("execution_"):
            summary.update({"record_kind": p.get("record_kind"), "order_kind": p.get("order_kind"),
                            "to_state": p.get("to_state"), "from_state": p.get("from_state"),
                            "reason": p.get("reason"), "code": p.get("code"), "event": p.get("event"),
                            "qty": p.get("qty"), "price": p.get("price"), "side": p.get("side"),
                            "execution_mode": p.get("execution_mode"), "engaged": p.get("engaged")})
        if p["event_type"].startswith("strategy_"):
            summary.update({"record_kind": p.get("record_kind"), "final_result": p.get("final_result"),
                            "entry_permission": p.get("entry_permission"), "to_mode": p.get("to_mode"),
                            "from_mode": p.get("from_mode"), "status": p.get("status"), "result": p.get("result"),
                            "check": p.get("check"), "reason": p.get("reason"), "direction": p.get("direction"),
                            "net_r": p.get("net_r"), "exit_reason": p.get("exit_reason"),
                            "reason_codes": p.get("reason_codes") or [], "bar_open_ms": p.get("bar_open_ms")})
        if p["event_type"] in ("news_event", "news_source_health"):
            from news_agent.view import packet_summary
            summary.update(packet_summary(p))
        for q in list(self.subs):
            try:
                q.put_nowait(summary)
            except asyncio.QueueFull:
                pass

    async def start(self):
        self.server = await asyncio.start_server(self._handle, self.cfg.server.host, self.cfg.server.port)

    async def stop(self):
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    # ------------------------------------------------------------------ http
    async def _handle(self, reader, writer):
        t_req = time.perf_counter()
        try:
            return await self._handle_inner(reader, writer)
        finally:
            METRICS.timing("api.request_total", (time.perf_counter() - t_req) * 1000)

    async def _handle_inner(self, reader, writer):
        try:
            line = await asyncio.wait_for(reader.readline(), 10)
            headers = {}
            while True:
                h = (await asyncio.wait_for(reader.readline(), 10)).decode("latin-1")
                if not h.strip():
                    break
                if ":" in h:
                    k, v = h.split(":", 1)
                    headers[k.strip().lower()] = v.strip()
            parts = line.decode("latin-1").split()
            if len(parts) < 2 or parts[0] not in ("GET", "POST"):
                return await self._send(writer, 405, b"method not allowed", "text/plain")
            method = parts[0]
            u = urlsplit(parts[1])
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            path = u.path
            body = None
            if method == "POST":
                # paper settings / backtest only; a custom header blocks cross-site form posts
                if headers.get("x-memobot") != "1" or "application/json" not in headers.get("content-type", ""):
                    return await self._json(writer, 403, {"error": "POST için X-Memobot: 1 ve JSON gövde gerekli"})
                try:
                    n = int(headers.get("content-length", "0"))
                except ValueError:
                    n = -1
                if n < 0 or n > 65536:
                    return await self._json(writer, 413, {"error": "gövde çok büyük"})
                raw = await asyncio.wait_for(reader.readexactly(n), 10) if n else b""
                try:
                    body = json.loads(raw.decode("utf-8")) if raw else None
                except ValueError:
                    return await self._json(writer, 400, {"error": "geçersiz JSON"})
            try:
                peer = writer.get_extra_info("peername")
            except AttributeError:
                peer = None
            from memobot.api import Ctx, handle as memobot_handle
            ctx = Ctx(self)
            ctx.req = {"headers": headers, "peer": peer[0] if isinstance(peer, (tuple, list)) and peer else None}
            t0 = time.perf_counter()
            res = await memobot_handle(ctx, method, path, q, body, self.now())
            if res is not None:
                METRICS.timing("api.handler." + _route(path), (time.perf_counter() - t0) * 1000)
                return await self._json(writer, res[0], res[1])
            if method != "GET":
                return await self._json(writer, 405, {"error": "method not allowed"})
            sym = q.get("symbol", self.cfg.symbols[0]).upper()
            if path in ("/", "/index.html", "/klasik", "/klasik.html", "/v2", "/v2.html"):
                # UI-V2: eski arayüz (/, /klasik) varsayılan kalır; /v2 ayrı, isteyerek açılan bir önizlemedir
                # (henüz varsayılan değildir, onay olmadan değiştirilmez).
                name = "klasik.html" if path.startswith("/klasik") else ("v2.html" if path.startswith("/v2") else "index.html")
                with open(os.path.join(self.ui_dir, name), "rb") as fh:
                    return await self._send(writer, 200, fh.read(), "text/html; charset=utf-8")
            if path.startswith("/api/") and path != "/api/events" and sym not in self.engine.syms \
                    and path != "/api/state" and not path.startswith(("/api/news/", "/api/strategy/", "/api/risk/",
                                                                          "/api/execution/", "/api/orchestrator/")):
                return await self._json(writer, 404, {"error": f"unknown symbol {sym}"})
            if path == "/api/state":
                now = self.now()
                # scanned top-100 coins: summary via /api/scan (or ?scope=all for the full view)
                return await self._json(writer, 200, {s: symbol_view(self.engine, s, now)
                                                      for s, st in self.engine.syms.items()
                                                      if not st.scan or q.get("scope") == "all"})
            if path == "/api/candles":
                return await self._json(writer, 200, candles_view(self.engine, sym, int(q.get("limit", 200))))
            if path == "/api/packets":
                types = tuple(q.get("types", "bar_closed").split(","))
                pk = self.storage.recent_packets(sym, types, int(q.get("limit", 20))) if self.storage else []
                return await self._json(writer, 200, pk)
            if path == "/api/quality_events":
                ev = self.storage.recent_quality_events(sym, 50) if self.storage else []
                return await self._json(writer, 200, ev)
            if path.startswith("/api/orchestrator/"):
                from orchestrator.view import handle_orchestrator_api
                code, obj = handle_orchestrator_api(self.orchestrator, path, q, self.now())
                return await self._json(writer, code, obj)
            if path.startswith("/api/execution/"):
                from execution_agent.view import handle_execution_api
                code, obj = handle_execution_api(self.execution, path, q, self.now())
                return await self._json(writer, code, obj)
            if path.startswith("/api/risk/"):
                from risk_agent.view import handle_risk_api
                code, obj = handle_risk_api(self.risk, path, q, self.now())
                return await self._json(writer, code, obj)
            if path.startswith("/api/strategy/"):
                from strategy_agent.view import handle_strategy_api
                code, obj = handle_strategy_api(self.strategy, path, q, self.now())
                return await self._json(writer, code, obj)
            if path.startswith("/api/news/"):
                from news_agent.view import handle_news_api
                code, obj = handle_news_api(self.news, path, q, self.now())
                return await self._json(writer, code, obj)
            if path == "/api/events":
                return await self._sse(writer)
            await self._send(writer, 404, b"not found", "text/plain")
        except (asyncio.TimeoutError, ConnectionError):
            pass
        except Exception as e:                        # never crash the server on a bad request
            try:
                await self._json(writer, 500, {"error": repr(e)})
            except Exception:
                pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    async def _send(self, writer, status, body: bytes, ctype: str):
        reason = {200: "OK", 202: "Accepted", 400: "Bad Request", 403: "Forbidden", 404: "Not Found",
                  405: "Method Not Allowed", 409: "Conflict", 413: "Payload Too Large", 500: "Internal Server Error",
                  502: "Bad Gateway", 503: "Service Unavailable"}.get(status, "OK")
        writer.write((f"HTTP/1.1 {status} {reason}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n"
                      "Cache-Control: no-store\r\nConnection: close\r\n\r\n").encode() + body)
        await writer.drain()

    async def _json(self, writer, status, obj):
        await self._send(writer, status, C.dumps(obj).encode(), "application/json")

    async def _sse(self, writer):
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-store\r\n"
                     b"Connection: keep-alive\r\n\r\n")
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self.subs.add(q)
        try:
            while True:
                try:
                    item = await asyncio.wait_for(q.get(), 1.0)
                    writer.write(b"event: packet\ndata: " + C.dumps(item).encode() + b"\n\n")
                except asyncio.TimeoutError:
                    pass
                now = self.now()
                state = {s: symbol_view(self.engine, s, now) for s in self.engine.syms}
                writer.write(b"event: state\ndata: " + C.dumps(state).encode() + b"\n\n")
                await writer.drain()
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            self.subs.discard(q)
