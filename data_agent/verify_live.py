"""Live integration check against the real Binance USD-M public endpoints.

    python -m data_agent.verify_live --config config.yaml --minutes 20 --report verify_report.json

What PASS means (all from real network data, no mocks, no synthetic records):
  1. REST: time, exchangeInfo, klines, depth, aggTrades, premiumIndex, fundingRate,
     fundingInfo, openInterest, openInterestHist answered with well-formed bodies.
  2. Both WebSocket groups (/market and /public) delivered real data messages.
  3. The local order books of every symbol reached SYNCED.
  4. Every symbol produced at least one ``bar_closed`` packet from a real, live 15m
     close (kline x=true received over the WebSocket), and that packet validates
     against schema/data_packet.schema.json.
  5. /api/state and /api/candles of the agent's own HTTP server answer and agree with
     the packet (same symbol, same closed candle).
Exit codes: 0 PASS, 1 FAIL/TIMEOUT, 2 BLOCKED (connection refused before any data).
A blocked start ends immediately with the observed stage (proxy / dns / tls / http).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from . import common as C
from .config import load_config
from .rest import RateGate, RestClient, RestError

ROOT = Path(__file__).resolve().parent.parent


def now_ms() -> int:
    return int(time.time() * 1000)


class Report:
    def __init__(self, cfg, minutes):
        self.d = {
            "tool": "data_agent.verify_live", "schema_version": C.SCHEMA_VERSION,
            "started_at_utc": C.iso(now_ms()), "ended_at_utc": None, "result": None,
            "max_minutes": minutes, "symbols": list(cfg.symbols),
            "environment": {"python": sys.version.split()[0], "platform": platform.platform(),
                            "https_proxy_env_set": any(os.environ.get(k) for k in
                                                       ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"))},
            "sources": {"rest": cfg.rest.base_url, "ws_market": cfg.ws.market_url, "ws_public": cfg.ws.public_url},
            "checks": [], "errors": [], "ws": {}, "books": {}, "packets": [], "api": {},
            "synthetic_data_used": False,
        }

    def check(self, name, ok, **info):
        self.d["checks"].append({"name": name, "ok": bool(ok), "at_utc": C.iso(now_ms()), **info})
        return ok

    def error(self, where, **info):
        self.d["errors"].append({"where": where, "at_utc": C.iso(now_ms()), **info})

    def finish(self, result, path):
        self.d["result"] = result
        self.d["ended_at_utc"] = C.iso(now_ms())
        Path(path).write_text(json.dumps(self.d, indent=2, default=str))
        return result


# --------------------------------------------------------------------- REST
async def rest_checks(cfg, rep: Report) -> bool:
    rest = RestClient(cfg.rest.base_url, cfg.rest.timeout_s, RateGate(cfg.rest.default_weight_limit_1m, 0.25))

    async def get(name, path, params=None, weight=1, check=lambda d: True):
        t0 = now_ms()
        try:
            data, text, send_ms, recv_ms = await rest.get(path, params, weight)
        except RestError as e:
            rep.check(name, False, path=path, params=params, failure=e.to_payload())
            return None
        ok = False
        try:
            ok = bool(check(data))
        except Exception as e:                           # shape mismatch is a failure, not a crash
            rep.error(name, detail=repr(e))
        rep.check(name, ok, path=path, params=params, send_ms=send_ms, recv_ms=recv_ms,
                  rtt_ms=recv_ms - send_ms, used_weight=rest.last_used_weight, bytes=len(text),
                  elapsed_ms=now_ms() - t0)
        return data if ok else None

    t = await get("rest.time", "/fapi/v1/time", check=lambda d: isinstance(d["serverTime"], int))
    if t is None:
        return False                                   # blocked at the very first request
    rep.d["clock"] = {"server_time_ms": t["serverTime"], "local_ms": now_ms()}
    ok = True

    def info_ok(d):
        by = {s["symbol"]: s for s in d["symbols"]}
        return all(by[s]["contractType"] == "PERPETUAL" and by[s]["status"] == "TRADING"
                   and by[s]["quoteAsset"] == "USDT" for s in cfg.symbols)
    ok &= await get("rest.exchangeInfo", "/fapi/v1/exchangeInfo", check=info_ok) is not None
    for s in cfg.symbols:
        ok &= await get(f"rest.klines.{s}", "/fapi/v1/klines", {"symbol": s, "interval": "15m", "limit": 3}, 1,
                        lambda d: len(d) >= 2 and all(len(r) == 12 and r[0] % C.INTERVAL_MS == 0 for r in d)) \
            is not None
        ok &= await get(f"rest.depth.{s}", "/fapi/v1/depth", {"symbol": s, "limit": 5}, 2,
                        lambda d: isinstance(d["lastUpdateId"], int) and d["bids"] and d["asks"]) is not None
        ok &= await get(f"rest.aggTrades.{s}", "/fapi/v1/aggTrades", {"symbol": s, "limit": 2}, 20,
                        lambda d: all(isinstance(x["m"], bool) for x in d)) is not None
        ok &= await get(f"rest.premiumIndex.{s}", "/fapi/v1/premiumIndex", {"symbol": s}, 1,
                        lambda d: float(d["markPrice"]) > 0 and float(d["indexPrice"]) > 0) is not None
        ok &= await get(f"rest.fundingRate.{s}", "/fapi/v1/fundingRate", {"symbol": s, "limit": 3}, 1,
                        lambda d: len(d) >= 1 and "fundingRate" in d[0] and "fundingTime" in d[0]) is not None
        ok &= await get(f"rest.openInterest.{s}", "/fapi/v1/openInterest", {"symbol": s}, 1,
                        lambda d: float(d["openInterest"]) >= 0) is not None
        ok &= await get(f"rest.openInterestHist.{s}", "/futures/data/openInterestHist",
                        {"symbol": s, "period": "15m", "limit": 2}, 1,
                        lambda d: len(d) >= 1 and "sumOpenInterest" in d[0]) is not None
    ok &= await get("rest.fundingInfo", "/fapi/v1/fundingInfo", None, 1, lambda d: isinstance(d, list)) is not None
    return bool(ok)


def http_json(url, timeout=10):
    with urllib.request.urlopen(urllib.request.Request(url), timeout=timeout) as r:
        return json.loads(r.read().decode())


# ------------------------------------------------------------------ live run
async def live_run(cfg, rep: Report, deadline: float) -> str:
    import jsonschema
    from .runner import LiveRunner
    from .server import UiServer

    schema = json.loads((ROOT / "schema" / "data_packet.schema.json").read_text(encoding="utf-8"))
    runner = LiveRunner(cfg)
    assert runner.engine.mode == "LIVE"
    ui = UiServer(cfg, runner.engine, runner.storage, str(ROOT / "ui"))
    captured: list[dict] = []
    runner.pipeline.listener = lambda p: (captured.append(p), ui.on_packet(p))
    await ui.start()
    port = ui.server.sockets[0].getsockname()[1]
    rep.d["api"]["base"] = f"http://127.0.0.1:{port}"
    task = asyncio.create_task(runner.run())
    eng = runner.engine
    market_ch = ("ws.kline", "ws.aggTrade", "ws.markPrice")
    public_ch = ("ws.bookTicker", "ws.depth")
    started = time.monotonic()
    result = "TIMEOUT"
    try:
        while time.monotonic() < deadline:
            await asyncio.sleep(1.0)
            first = {}
            for s, st in eng.syms.items():
                for ch in market_ch + public_ch:
                    if ch in st.chan_last:
                        first.setdefault(ch, st.chan_last[ch])
            got_market = any(c in first for c in market_ch)
            got_public = any(c in first for c in public_ch)
            rep.d["ws"] = {"conn_state": {k: dict(v) for k, v in eng.conn_state.items()},
                           "channels_seen": sorted(first), "market_ok": got_market, "public_ok": got_public}
            # blocked before any data: stop at once instead of waiting 20 minutes
            never_up = all(v.get("state") == "down" and not (v.get("diag") or {}).get("was_connected")
                           for v in eng.conn_state.values())
            if never_up and not first and time.monotonic() - started > 20:
                rep.error("websocket", detail="both WebSocket groups refused before any data",
                          conn_state=rep.d["ws"]["conn_state"])
                result = "BLOCKED"
                break
            books = {s: st.book.status() for s, st in eng.syms.items()}
            rep.d["books"] = books
            live_bars = {}
            for p in captured:
                if p["event_type"] == "bar_closed" and p["data_mode"] == "LIVE" \
                        and (p.get("candle") or {}).get("source") == "ws" \
                        and (p.get("raw_refs") or {}).get("kline_close_seq") is not None:
                    live_bars.setdefault(p["symbol"], p)
            if got_market and got_public and all(b["state"] == "SYNCED" or b.get("synced_at_ms")
                                                 for b in books.values()) \
                    and set(live_bars) == set(cfg.symbols):
                result = await final_checks(rep, live_bars, books, schema, jsonschema, port)
                break
    finally:
        runner.stop.set()
        await runner.shutdown()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await ui.stop()
    rep.d["packets"] = [{"symbol": p["symbol"], "event_type": p["event_type"], "snapshot_id": p["snapshot_id"],
                         "bar_open_time_utc": p.get("bar_open_time_utc"),
                         "available_at_utc": p.get("available_at_utc"),
                         "quality": p.get("quality", {}).get("state"),
                         "reason_codes": p.get("quality", {}).get("reason_codes")}
                        for p in captured if p["event_type"] in ("bar_closed", "data_correction",
                                                                 "source_inconsistency")]
    rep.d["counts"] = {"historical_backfill": sum(1 for p in captured if p["event_type"] == "historical_backfill"),
                       "bar_closed": sum(1 for p in captured if p["event_type"] == "bar_closed")}
    return result


async def final_checks(rep, live_bars, books, schema, jsonschema, port) -> str:
    ok = True
    for s, p in live_bars.items():
        try:
            jsonschema.validate(json.loads(C.dumps(p)), schema)
            ok &= rep.check(f"packet.schema.{s}", True, snapshot_id=p["snapshot_id"])
        except jsonschema.ValidationError as e:
            ok &= rep.check(f"packet.schema.{s}", False, detail=e.message)
        ok &= rep.check(f"packet.live_close.{s}", True, bar_open_time_utc=p["bar_open_time_utc"],
                        quality=p["quality"], close=p["candle"]["close"])
        ok &= rep.check(f"book.synced.{s}", books[s]["state"] == "SYNCED" or books[s].get("synced_at_ms"),
                        book=books[s])
    base = f"http://127.0.0.1:{port}"
    try:
        state = await asyncio.to_thread(http_json, base + "/api/state")
        for s, p in live_bars.items():
            v = state[s]
            q = v["quality"]
            ok &= rep.check(f"api.state.{s}", q["state"] in C.STATES and q["state"] not in q["reason_codes"]
                            and v["data_mode"] == "LIVE", quality=q, channel_age=v["channel_age"])
            cs = await asyncio.to_thread(http_json, base + f"/api/candles?symbol={s}&limit=5")
            match = [c for c in cs["closed"] if c["open_time_ms"] == p["bar_open_time_ms"]]
            ok &= rep.check(f"api.candles.{s}", bool(match) and match[0]["close"] == p["candle"]["close"],
                            bar=p["bar_open_time_utc"])
    except Exception as e:
        ok = False
        rep.error("api", detail=repr(e))
    return "PASS" if ok else "FAIL"


async def amain(a) -> int:
    over = {"storage": {"dir": a.data_dir}, "history_days": a.history_days, "archive": {"enabled": a.archive},
            "server": {"host": "127.0.0.1", "port": 0}}
    cfg = load_config(a.config, over)
    rep = Report(cfg, a.minutes)
    deadline = time.monotonic() + a.minutes * 60
    if not await rest_checks(cfg, rep):
        failed = [c for c in rep.d["checks"] if not c["ok"]]
        blocked = failed and failed[0]["name"] == "rest.time"
        if blocked:
            # still record what the WebSocket stage looks like, then stop right away
            from .ws import WSClient, WSError
            for name, url in (("market", cfg.ws.market_url), ("public", cfg.ws.public_url)):
                try:
                    w = WSClient(url + "/stream?streams=btcusdt@aggTrade")
                    await w.connect(10)
                    await w.close()
                    rep.check(f"ws.probe.{name}", True)
                except WSError as e:
                    rep.check(f"ws.probe.{name}", False, failure=e.to_payload())
            return 2 if rep.finish("BLOCKED", a.report) else 2
        rep.finish("FAIL", a.report)
        return 1
    res = await live_run(cfg, rep, deadline)
    rep.finish(res, a.report)
    return {"PASS": 0, "BLOCKED": 2}.get(res, 1)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="data_agent.verify_live")
    ap.add_argument("--config", default=None)
    ap.add_argument("--minutes", type=float, default=20.0)
    ap.add_argument("--report", default="verify_report.json")
    ap.add_argument("--history-days", type=int, default=2, help="REST backfill depth for the check (>=2 for 97 closes)")
    ap.add_argument("--archive", action="store_true", help="also exercise the Public Data archive loader")
    ap.add_argument("--data-dir", default=None, help="storage dir (default: a fresh temp dir)")
    a = ap.parse_args(argv)
    a.data_dir = a.data_dir or tempfile.mkdtemp(prefix="verify_live_")
    code = asyncio.run(amain(a))
    d = json.loads(Path(a.report).read_text(encoding="utf-8"))
    print(json.dumps({"result": d["result"], "report": str(Path(a.report).resolve()),
                      "failed_checks": [c["name"] for c in d["checks"] if not c["ok"]],
                      "errors": d["errors"][:3]}, indent=2, default=str))
    return code


if __name__ == "__main__":
    sys.exit(main())
