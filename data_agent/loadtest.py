"""Memobot veri yükü değerlendirmesi - 10 / 25 / 50 / 75 / 100 sembol.  EMİR GÖNDERMEZ, API ANAHTARI KULLANMAZ.

    python -m data_agent.loadtest offline            # yerel, SENTETİK test verisiyle (ağ yok)
    python -m data_agent.loadtest live --duration 120 # Binance USDⓈ-M halka açık veri, salt okunur

offline  The REAL code paths (LiveRunner: engine, features, strategies, orchestrator; ScanManager's warm-up loop;
         the action coalescing of the runner) driven by SYNTHETIC candles / messages that are labelled as test data
         ("data_origin": "SYNTHETIC_TEST_FIXTURE").  It measures what does not depend on the network: CPU per
         message type, the longest event-loop stretch while coins are added, the 15m close, and the REST weight
         that the engine's own repair requests demand (old vs new request rules).  It does NOT claim anything
         about Binance's behaviour.
live     Real public market data (no key, read-only GETs + market WebSockets, the bot's stream set and grouping).
         Per symbol: REST success / latency / retries / HTTP status + Binance code, missing candles, messages and
         gaps per stream, event latency, connection close codes, and a per-symbol data status with the bot's own
         freshness limits.  If the source cannot be reached that is written as such (SOURCE_UNAVAILABLE with the
         failing stage); no result is produced as if the connection had worked.
Results: <storage.dir>/loadtest/<mode>_<UTC time>.json and latest_<mode>.json (shown on the Veri / Ajan Durumu page).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import random
import statistics
import sys
import tempfile
import time

from . import common as C

LEVELS = (10, 25, 50, 75, 100)
SYNTH_LABEL = "SYNTHETIC_TEST_FIXTURE - gerçek piyasa verisi DEĞİL; yalnızca yerel işlem maliyetini ölçmek için"


def now_ms() -> int:
    return int(time.time() * 1000)


def pct(xs, q):
    if not xs:
        return None
    s = sorted(xs)
    return s[min(len(s) - 1, max(0, int(math.ceil(q * len(s))) - 1))]


def _save(cfg, mode: str, result: dict) -> str:
    d = os.path.join(cfg.storage.dir, "loadtest")
    os.makedirs(d, exist_ok=True)
    ts = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    path = os.path.join(d, f"{mode}_{ts}.json")
    for p in (path, os.path.join(d, f"latest_{mode}.json")):
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(result, fh, ensure_ascii=False, indent=1, default=str)
    return path


def load_latest(data_dir: str) -> dict:
    out = {}
    for mode in ("offline", "live"):
        p = os.path.join(data_dir, "loadtest", f"latest_{mode}.json")
        try:
            with open(p, encoding="utf-8") as fh:
                out[mode] = json.load(fh)
        except (OSError, ValueError):
            out[mode] = None
    return out


# =============================================================================================== OFFLINE
def _synthetic_rows(n_bars: int, end_open: int, seed: int):
    rnd = random.Random(seed)
    p, rows = 100.0 + seed % 50, []
    for k in range(n_bars):
        t = end_open - (n_bars - 1 - k) * C.INTERVAL_MS
        c = p * (1 + rnd.gauss(0, 0.004))
        rows.append((t, t + C.INTERVAL_MS - 1, f"{p:.4f}", f"{max(p, c) * 1.002:.4f}", f"{min(p, c) * 0.998:.4f}",
                     f"{c:.4f}", "1000", "100000", 500, "500", "50000"))
        p = c
    return rows


def _msgs(sym, i, now, bo):
    return {
        "bookTicker": {"e": "bookTicker", "u": 1000 + i, "s": sym, "b": "100.1", "B": "5", "a": "100.2", "A": "3",
                       "T": now + i, "E": now + i},
        "aggTrade": {"e": "aggTrade", "E": now + i, "a": 5000 + i, "s": sym, "p": "100.15", "q": "0.3", "f": 1,
                     "l": 2, "T": now + i, "m": i % 2 == 0},
        "markPrice": {"e": "markPriceUpdate", "E": now + i, "s": sym, "p": "100.12", "i": "100.1", "P": "100.13",
                      "r": "0.0001", "T": now + 3_600_000},
        "kline": {"e": "kline", "E": now + i, "s": sym, "k": {"t": bo, "T": bo + C.INTERVAL_MS - 1, "s": sym, "i": "15m",
                  "f": 1, "L": 2, "o": "100", "c": "100.1", "h": "100.3", "l": "99.9", "v": "10", "n": 5, "x": False,
                  "q": "1000", "V": "5", "Q": "500", "B": "0"}},
        "depth": {"e": "depthUpdate", "E": now + i, "T": now + i, "s": sym, "U": 101 + i, "u": 101 + i, "pu": 100 + i,
                  "b": [["100.1", "5"], ["100.0", "2"]], "a": [["100.2", "3"], ["100.3", "1"]]},
    }


def old_weight(a: dict) -> int:
    """REST weight of one engine action under the PREVIOUS rules (limit 1500 for any gap, aggTrade repair on)."""
    from .rest import WEIGHTS, depth_weight, klines_weight
    k = a["kind"]
    if k == "fetch_klines":
        return klines_weight(3 if a.get("verify") else 1500)
    if k == "fetch_aggtrades":
        return WEIGHTS["aggTrades"]
    if k == "fetch_snapshot":
        return depth_weight(100)
    return 1


def new_weight(a: dict, st) -> int:
    from .rest import WEIGHTS, depth_weight, klines_weight
    k = a["kind"]
    if k == "fetch_klines":
        if a.get("verify"):
            return klines_weight(3)
        start, end = a["start"], a["end"]
        while start <= end and start in st.candles:
            start += C.INTERVAL_MS
        while end >= start and end in st.candles:
            end -= C.INTERVAL_MS
        if start > end:
            return 0
        return klines_weight(min(1500, (end - start) // C.INTERVAL_MS + 1))
    if k == "fetch_aggtrades":
        return WEIGHTS["aggTrades"]
    if k == "fetch_snapshot":
        return depth_weight(100)
    return 1


def startup_rest_plan(cfg, n: int, warm_bars: int) -> dict:
    """Requests / weight that ONE coin's first start needs, old vs new rules (formulas over the code's own
    request sizes; endpoint weights and windows from the Binance REST reference / config)."""
    from .rest import WEIGHTS, depth_weight, klines_weight
    days = math.ceil(warm_bars * C.INTERVAL_MS / 86_400_000) + 1
    bars = days * 96
    full, rem = divmod(bars, 1500)
    old_k = (full + (1 if rem else 0)) * klines_weight(1500)
    new_k = full * klines_weight(1500) + (klines_weight(rem) if rem else 0)
    fund_entries = days * 3
    lim = int(cfg.rest.funding_page_limit)
    per = {"klines_weight_old": old_k, "klines_weight_new": new_k, "klines_requests": full + (1 if rem else 0),
           "funding_requests_old": 1, "funding_window_old": "100/5dk (limit 1000 > 200)",
           "funding_requests_new": max(1, math.ceil((fund_entries + 1) / lim)),
           "funding_window_new": f"{cfg.rest.endpoint_limits.funding.requests}/{int(cfg.rest.endpoint_limits.funding.window_s)}sn",
           "fundinginfo_requests_old": 1, "snapshot_weight": depth_weight(int(cfg.scanner.snapshot_limit)),
           "premium_weight": WEIGHTS["premiumIndex_symbol"], "oi_weight": WEIGHTS["openInterest"],
           "history_days": days, "history_bars": bars}
    per["weight_old"] = old_k + per["snapshot_weight"] + per["premium_weight"] + per["oi_weight"]
    per["weight_new"] = new_k + per["snapshot_weight"] + per["premium_weight"] + per["oi_weight"]
    return per


def offline_level(n: int, bars: int | None, msgs_per_type: int = 20) -> dict:
    import logging
    logging.disable(logging.WARNING)
    from .config import load_config
    from .normalize import Rec, ws_to_rec
    from .runner import LiveRunner
    tmp = tempfile.mkdtemp(prefix="memobot_loadtest_")
    cfg = load_config("config.yaml", {"storage": {"dir": tmp}, "news": {"enabled": False},
                                      "archive": {"enabled": False}})
    r = LiveRunner(cfg)
    assert r.link is None                              # no Binance link attached: no order path exists here
    warm = r.warm_bars() if bars is None else bars
    now = now_ms()
    end_open = C.align_bar_open(now) - C.INTERVAL_MS
    syms = [f"LT{i:03d}USDT" for i in range(n)]       # synthetic names, not real contracts
    db = r.storage.db
    for i, s in enumerate(syms):                       # stored history as a previous session would have left it
        db.executemany("INSERT OR IGNORE INTO klines VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       [(s, C.INTERVAL) + row + ("rest", "[]") for row in _synthetic_rows(warm, end_open, i)])
    db.commit()
    orch, strat = r.orchestrator, r.pipeline.strategy
    for s in syms:
        orch.add_symbol(s)
    r.sys_rec("sys.scan_set", {"symbols": {s: {"market": f"scan{1 + i // 20}-market", "public": f"scan{1 + i // 20}-public"}
                                           for i, s in enumerate(syms)}, "added": syms, "removed": []})
    # ---- warm-up as ScanManager.apply does it (per coin: restore + load + warm)
    per_warm = {}
    for s in syms:
        a = time.perf_counter()
        r.pipeline.restore_symbol(s)
        strat.warm(s, r.storage.load_candles(s, r.warm_bars()))
        per_warm[s] = (time.perf_counter() - a) * 1000
    for s in syms:                                     # history final marker (backfill done) for every coin
        r.pipeline.handle(Rec(r._seq(), "local", "rest.klines", s, now, payload=[], payload_text="[]",
                              meta={"final": True, "backfill": True, "send_ms": now}))
    # ---- per message type cost (book synced first so depth diffs take the real apply path)
    for s in syms:
        snap = {"lastUpdateId": 100, "E": now, "T": now, "bids": [["100.1", "5"], ["100.0", "2"]],
                "asks": [["100.2", "3"], ["100.3", "1"]]}
        r.ingest_rest("rest.depth", s, snap, json.dumps(snap), now, now)
    cost = {}
    bo_open = end_open + C.INTERVAL_MS
    per_sym_us = {s: 0.0 for s in syms}
    for typ in ("bookTicker", "aggTrade", "markPrice", "kline", "depth"):
        texts = [(s, json.dumps({"stream": f"{s.lower()}@{typ}", "data": _msgs(s, i, now + 1000, bo_open)[typ]}))
                 for i in range(msgs_per_type) for s in syms]
        t0 = time.perf_counter()
        for s, tx in texts:
            a = time.perf_counter()
            rec = ws_to_rec(tx, now + 1000, r._seq(), "scan1-public")
            if rec is not None:
                r.pipeline.handle(rec)
            per_sym_us[s] += (time.perf_counter() - a) * 1e6
        cost[typ] = round((time.perf_counter() - t0) / len(texts) * 1e6, 1)
    acts_steady = r.engine.drain_actions()
    avg_us = statistics.mean(cost.values())
    # ---- 15m close for every coin at once
    ct = bo_open + C.INTERVAL_MS
    t0 = time.perf_counter()
    for s in syms:
        k = _msgs(s, 0, ct, bo_open)["kline"]
        k["k"].update(x=True, c="100.2")
        k["E"] = ct + 5
        rec = ws_to_rec(json.dumps({"stream": "x", "data": k}), ct + 50, r._seq(), "scan1-market")
        r.pipeline.handle(rec)
    ws_close_ms = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    r.pipeline.tick(ct + 50 + cfg.close_grace_ms + 10)
    tick_ms = (time.perf_counter() - t0) * 1000
    acts_close = r.engine.drain_actions()
    published = sum(1 for s in syms if bo_open in r.engine.syms[s].published)
    # ---- every connection drops and comes back: what the engine asks REST for
    t_down = ct + 60_000
    conns = sorted({c for s in syms for c in (r.engine.syms[s].conn_market, r.engine.syms[s].conn_public)})
    for c in conns:
        r.pipeline.handle(Rec(r._seq(), "local", "sys.ws_state", None, t_down,
                              payload={"conn": c, "state": "down"}, payload_text="{}"))
    t_up = t_down + 5_000                                # short drop (network blip / 24 h renewal of every connection)
    for c in conns:
        r.pipeline.handle(Rec(r._seq(), "local", "sys.ws_state", None, t_up,
                              payload={"conn": c, "state": "up"}, payload_text="{}"))
    for i, s in enumerate(syms):                         # first messages after the reconnect
        ag = _msgs(s, 0, t_up, bo_open)["aggTrade"]
        ag["a"] = 5000 + msgs_per_type + 50              # trades missed while disconnected
        r.pipeline.handle(ws_to_rec(json.dumps({"stream": "x", "data": ag}), t_up + 10, r._seq(), "scan1-market"))
        dp = _msgs(s, 0, t_up, bo_open)["depth"]
        dp.update(U=9000, u=9001, pu=8999)
        r.pipeline.handle(ws_to_rec(json.dumps({"stream": "x", "data": dp}), t_up + 10, r._seq(), "scan1-public"))
    acts_rc = r.engine.drain_actions()
    old_keys = {json.dumps({k: v for k, v in a.items() if k != "not_before_ms"}, sort_keys=True) for a in acts_rc}
    w_old = sum(old_weight(a) for a in acts_rc)
    merged = r.coalesce(list(acts_rc), t_up)
    w_new = sum(new_weight(a, r.engine.syms[a["symbol"]]) for a in merged.values())
    budget = int(cfg.rest.default_weight_limit_1m * cfg.rest.weight_budget_ratio)
    kinds = {}
    for a in acts_rc:
        kinds[a["kind"]] = kinds.get(a["kind"], 0) + 1
    plan = startup_rest_plan(cfg, n, r.warm_bars())
    bf_cpu = _backfill_cpu_ms(r, syms[0], warm)
    conc = int(getattr(cfg.scanner, "backfill_concurrency", 2))
    startup_s = n * bf_cpu / 1000.0 / conc
    funding_cap_old = 100                                 # Binance: fundingRate limit > 200 -> 100 / 5 min / IP
    res = {
        "symbols": n, "warm_bars": warm,
        "warm_up": {"per_symbol_ms_p50": round(pct(list(per_warm.values()), 0.5), 1),
                    "per_symbol_ms_max": round(max(per_warm.values()), 1),
                    "old_single_block_ms": round(sum(per_warm.values()), 0),
                    "new_longest_stretch_ms": round(max(per_warm.values()), 1),
                    "note": "eski: tüm coinler tek döngüde (olay döngüsü bu süre boyunca kilitli); yeni: her coinden sonra yield"},
        "message_cost_us": cost,
        "loop_saturation_msgs_per_s": int(1e6 / avg_us),
        "bar_close": {"ws_close_msgs_ms": round(ws_close_ms, 1), "freeze_tick_ms": round(tick_ms, 1),
                      "packets_published": published, "verify_requests": sum(1 for a in acts_close if a.get("verify")),
                      "verify_spread_s": float(cfg.rest.verify_spread_s)},
        "reconnect_all": {"outage_ms": t_up - t_down, "engine_actions": len(acts_rc), "by_kind": kinds,
                          "old_requests": len(old_keys), "old_weight": w_old,
                          "new_requests": len(merged), "new_weight": w_new, "weight_budget_1m": budget,
                          "old_minutes_to_serve": round(w_old / budget, 2), "new_minutes_to_serve": round(w_new / budget, 2)},
        "startup": {"per_symbol": plan, "backfill_cpu_ms_per_symbol": round(bf_cpu, 0),
                    "estimated_startup_s": round(startup_s, 0),
                    "funding_requests_old_in_window": n, "funding_window_cap_old": funding_cap_old,
                    "funding_old_over_cap": n > funding_cap_old or (startup_s < 300 and n + 2 > funding_cap_old),
                    "fundinginfo_requests_old": n, "fundinginfo_requests_new": 1,
                    "total_weight_old": n * plan["weight_old"], "total_weight_new": n * plan["weight_new"]},
        "steady_weight_per_min": {"old": n * 1 + n / 5 + n / 15, "new": n * 1 + (10 if n > 10 else n) / 5 + n / 15,
                                  "note": "OI 1/dk/sembol + premiumIndex 5 dk (eski: sembol başına, yeni: toplu 10) + 15m doğrulama"},
        "per_symbol": [{"symbol": s, "warm_ms": round(per_warm[s], 1), "messages": 5 * msgs_per_type,
                        "avg_us_per_msg": round(per_sym_us[s] / (5 * msgs_per_type), 1),
                        "bar_close_packet": bo_open in r.engine.syms[s].published,
                        "missing_candles": "N/A (sentetik)", "retries": "N/A (ağ yok)", "source_errors": "N/A (ağ yok)"}
                       for s in syms],
        "steady_actions": len(acts_steady),
    }
    r.recorder.close()
    return res


def _backfill_cpu_ms(r, sym_like: str, bars: int) -> float:
    """CPU of pushing one coin's REST history through engine + features + strategies (chunks of 100 bars)."""
    from .normalize import Rec
    s = "LTBFUSDT"
    r.orchestrator.add_symbol(s)
    r.sys_rec("sys.scan_set", {"symbols": {s: {"market": "scanX-market", "public": "scanX-public"}}, "added": [s]})
    r.pipeline.restore_symbol(s)
    r.pipeline.strategy.warm(s, [])
    now = now_ms()
    rows = [[t, o, h, low, c, v, ct, q, n, tb, tq, "0"] for (t, ct, o, h, low, c, v, q, n, tb, tq)
            in _synthetic_rows(bars, C.align_bar_open(now) - C.INTERVAL_MS, 999)]
    t0 = time.perf_counter()
    for i in range(0, len(rows), 100):
        part = rows[i:i + 100]
        r.ingest_rest("rest.klines", s, part, json.dumps(part), now, now, {"backfill": True})
    r.pipeline.handle(Rec(r._seq(), "local", "rest.klines", s, now, payload=[], payload_text="[]",
                          meta={"final": True, "backfill": True, "send_ms": now}))
    return (time.perf_counter() - t0) * 1000


def run_offline(levels, bars=None) -> dict:
    from .config import load_config
    cfg = load_config("config.yaml")
    out = {"mode": "offline", "data_origin": SYNTH_LABEL, "started_ms": now_ms(), "levels": {},
           "machine": {"cpu_count": os.cpu_count(), "python": sys.version.split()[0]},
           "orders_sent": 0, "api_key_used": False}
    for n in levels:
        t0 = time.perf_counter()
        print(f"[offline] {n} sembol ...", flush=True)
        out["levels"][str(n)] = offline_level(n, bars)
        out["levels"][str(n)]["wall_s"] = round(time.perf_counter() - t0, 1)
    out["finished_ms"] = now_ms()
    out["saved_to"] = _save(cfg, "offline", out)
    return out


# ================================================================================================== LIVE
async def _get(client, path, params, weight, cfg, stats):
    """GET with the bot's retry rules: transient -> capped exponential back-off + jitter, never 4XX / 401 / 403."""
    from .netdiag import backoff_s
    from .rest import RestError
    attempt = 0
    while True:
        t0 = time.perf_counter()
        try:
            data, _text, s_ms, r_ms = await client.get(path, params, weight)
            stats["latency_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            stats["attempts"] = attempt + 1
            return data
        except RestError as e:
            stats.setdefault("errors", []).append({k: v for k, v in e.to_payload().items() if k in (
                "error_class", "http_status", "binance_code", "binance_msg", "stage", "proxy_status",
                "retry_after_s", "retry_after_source", "used_weight_1m", "detail")})
            stats["attempts"] = attempt + 1
            if not e.retryable or attempt >= int(cfg.rest.max_retries):
                raise
            attempt += 1
            stats["retries"] = stats.get("retries", 0) + 1
            await asyncio.sleep(backoff_s(attempt, float(cfg.rest.retry_base_s), float(cfg.rest.retry_cap_s))
                                * random.uniform(0.75, 1.25))


async def _probe(cfg, client):
    from .rest import RestError
    st = {}
    try:
        t0 = now_ms()
        tm = await _get(client, "/fapi/v1/time", None, 1, cfg, st)
        t1 = now_ms()
        offset = int(tm["serverTime"]) - (t0 + t1) // 2
        info = await _get(client, "/fapi/v1/exchangeInfo", None, 1, cfg, st)
        tick = await _get(client, "/fapi/v1/ticker/24hr", None, 40, cfg, st)
    except RestError as e:
        return None, {"stage": e.stage, "http_status": e.status, "proxy_status": e.proxy_status,
                      "error_class": e.error_class, "binance_code": e.binance_code, "detail": e.detail[:300],
                      "attempts": st.get("attempts"), "errors": st.get("errors")}
    ok = {x["symbol"] for x in info.get("symbols", []) if x.get("status") == "TRADING"
          and x.get("contractType") == "PERPETUAL" and x.get("quoteAsset") == "USDT"}
    vol = sorted(((float(t.get("quoteVolume") or 0), t["symbol"]) for t in tick if t.get("symbol") in ok), reverse=True)
    wl = next((r for r in info.get("rateLimits", []) if r.get("rateLimitType") == "REQUEST_WEIGHT"), None)
    return {"clock_offset_ms": offset, "ranked": [s for _, s in vol], "weight_limit": wl,
            "rate_limits": info.get("rateLimits")}, None


async def _demo_symbols(cfg):
    from urllib.parse import urlsplit
    from .rest import RateGate, RestClient, RestError
    env = cfg.binance_link.environments.TESTNET
    if urlsplit(env.rest_url).hostname not in set(env.allowed_hosts):
        return None, "Demo REST adresi izinli değil"
    c = RestClient(env.rest_url, cfg.rest.timeout_s, RateGate(cfg.rest.default_weight_limit_1m, cfg.rest.weight_budget_ratio), 1,
                   name="loadtest-demo")
    try:
        data, _t, _s, _r = await c.get("/fapi/v1/exchangeInfo", None, 1)
    except RestError as e:
        return None, f"{e.error_class} stage={e.stage} http={e.status} proxy={e.proxy_status}"
    return {x["symbol"]: x.get("status") for x in data.get("symbols", [])}, None


async def live_level(cfg, n, symbols, duration, offset, demo, demo_err, wl):
    from .engine import Engine
    from .config import load_config
    from .normalize import ws_to_rec
    from .rest import RateGate, RestClient, RestError, klines_weight
    from .ws import WSClient, WSError
    syms = symbols[:n]
    limit = wl["limit"] if wl else cfg.rest.default_weight_limit_1m
    gate = RateGate(limit, cfg.rest.weight_budget_ratio, source="exchangeInfo" if wl else "config")
    client = RestClient(cfg.rest.base_url, cfg.rest.timeout_s, gate, int(cfg.rest.max_concurrent_requests), name="loadtest")
    rows = {s: {"symbol": s, "rest": {}, "streams": {}, "kline_open_times": set(), "agg_gaps": 0, "late_closes": 0}
            for s in syms}
    # ---- REST history (200 x 15m, weight 2 each), bounded parallelism
    sem = asyncio.Semaphore(int(cfg.rest.max_concurrent_requests))
    lim = 200

    async def hist(s):
        async with sem:
            st = rows[s]["rest"]
            end = C.align_bar_open(now_ms() + offset)
            try:
                data = await _get(client, "/fapi/v1/klines", {"symbol": s, "interval": C.INTERVAL,
                                                              "endTime": end - 1, "limit": lim}, klines_weight(lim), cfg, st)
                ts = sorted(int(k[0]) for k in data)
                st["bars"] = len(ts)
                st["span_bars"] = ((ts[-1] - ts[0]) // C.INTERVAL_MS + 1) if ts else 0
                st["missing_candles"] = (lim - len(ts)) + sum(1 for a, b in zip(ts, ts[1:]) if b - a != C.INTERVAL_MS)
                st["ok"] = True
            except RestError:
                st["ok"] = False
    t_rest = time.perf_counter()
    await asyncio.gather(*(hist(s) for s in syms))
    rest_s = time.perf_counter() - t_rest
    # ---- WebSocket: the bot's stream set and grouping, data engine only (no strategies, no orders)
    ecfg = load_config("config.yaml", {"symbols": syms, "storage": {"dir": tempfile.mkdtemp(prefix="memobot_lt_")}})
    eng = Engine(ecfg, "LIVE")
    per = int(cfg.scanner.symbols_per_connection)
    depth = str(cfg.scanner.depth_speed)
    conns, cstat = [], {}
    for g in range(0, len(syms), per):
        grp = syms[g:g + per]
        conns.append((f"g{g // per + 1}-market", cfg.ws.market_url,
                      [f"{s.lower()}@{x}" for s in grp for x in (f"kline_{C.INTERVAL}", "aggTrade", "markPrice@1s")]))
        conns.append((f"g{g // per + 1}-public", cfg.ws.public_url,
                      [f"{s.lower()}@{x}" for s in grp for x in ("bookTicker", f"depth@{depth}")]))
    proc_us = []
    deadline = time.monotonic() + duration
    agg_last = {}

    async def run_conn(i, name, base, streams):
        await asyncio.sleep(i // 2 * float(cfg.ws.connect_stagger_s))
        cs = cstat[name] = {"connects": 0, "disconnects": 0, "errors": [], "messages": 0, "streams": len(streams),
                            "close_codes": []}
        while time.monotonic() < deadline:
            ws = WSClient(f"{base}/stream?streams={'/'.join(streams)}", cfg.ws.max_message_bytes)
            try:
                t0 = time.perf_counter()
                await ws.connect()
                cs["connects"] += 1
                cs.setdefault("connect_ms", round((time.perf_counter() - t0) * 1000, 1))
                while time.monotonic() < deadline:
                    text = await asyncio.wait_for(ws.recv(), timeout=max(0.1, min(cfg.ws.stall_timeout_s,
                                                                              deadline - time.monotonic())))
                    t = now_ms()
                    cs["messages"] += 1
                    a = time.perf_counter()
                    rec = ws_to_rec(text, t, cs["messages"], "market" if name.endswith("market") else "public")
                    if rec is not None and rec.symbol in rows:
                        eng.process(rec)
                        r = rows[rec.symbol]
                        sk = rec.channel
                        x = r["streams"].setdefault(sk, {"count": 0, "first": t, "last": t, "max_gap_ms": 0, "lat": []})
                        x["max_gap_ms"] = max(x["max_gap_ms"], t - x["last"])
                        x["count"] += 1
                        x["last"] = t
                        if rec.event_ms and len(x["lat"]) < 2000:
                            x["lat"].append(t + offset - rec.event_ms)
                        p = rec.payload or {}
                        if sk == "ws.aggTrade":
                            aid = p.get("a")
                            if rec.symbol in agg_last and aid and aid > agg_last[rec.symbol] + 1:
                                r["agg_gaps"] += 1
                            agg_last[rec.symbol] = aid
                        if sk == "ws.kline":
                            k = p.get("k") or {}
                            if k.get("x"):
                                r["kline_open_times"].add(int(k["t"]))
                                if t + offset - (int(k["t"]) + C.INTERVAL_MS) > 5000:
                                    r["late_closes"] += 1
                    proc_us.append((time.perf_counter() - a) * 1e6)
            except asyncio.TimeoutError:
                if time.monotonic() < deadline:
                    cs["errors"].append({"stage": "timeout", "detail": f"{cfg.ws.stall_timeout_s}s veri yok"})
            except WSError as e:
                cs["errors"].append({**e.to_payload(), "close_code": getattr(e, "close_code", None)})
                if getattr(e, "close_code", None) is not None:
                    cs["close_codes"].append(e.close_code)
                await asyncio.sleep(min(5.0, max(0.0, deadline - time.monotonic())))
            finally:
                await ws.close()
                if cs["connects"]:
                    cs["disconnects"] += 1
    t_ws = time.perf_counter()
    await asyncio.gather(*(run_conn(i, *c) for i, c in enumerate(conns)))
    ws_s = time.perf_counter() - t_ws
    end = now_ms()
    fr = cfg.freshness_ms
    limits = {"ws.bookTicker": fr.book_ticker, "ws.markPrice": fr.mark_price, "ws.depth": fr.depth,
              "ws.kline": fr.kline_stream, "ws.aggTrade": fr.agg_trade}
    out_rows = []
    for s in syms:
        r = rows[s]
        rest = r["rest"]
        streams = {}
        stale = []
        for ch, lim_ms in limits.items():
            x = r["streams"].get(ch)
            if x is None:
                streams[ch] = {"count": 0, "rate_per_s": 0.0, "max_gap_ms": None, "last_age_ms": None,
                               "event_latency_p50_ms": None, "event_latency_p95_ms": None}
                stale.append(f"{ch}:NO_MESSAGE")
                continue
            age = end - x["last"]
            streams[ch] = {"count": x["count"], "rate_per_s": round(x["count"] / max(1.0, ws_s), 2),
                           "max_gap_ms": x["max_gap_ms"], "last_age_ms": age,
                           "event_latency_p50_ms": pct(x["lat"], 0.5), "event_latency_p95_ms": pct(x["lat"], 0.95)}
            if age > lim_ms or x["max_gap_ms"] > lim_ms:
                stale.append(f"{ch}:{'AGE' if age > lim_ms else 'GAP'}>{lim_ms}ms")
        invalid = any((e or {}).get("binance_code") == -1121 for e in rest.get("errors", []))
        rest_net = rest.get("ok") is False and not invalid
        demo_state = None if demo is None else demo.get(s, "NOT_LISTED")
        if invalid or (demo is not None and demo_state != "TRADING"):
            status, why = C.DS_UNSUPPORTED, [f"DEMO:{demo_state}"] if not invalid else ["INVALID_SYMBOL:-1121"]
        elif rest_net or all(streams[ch]["count"] == 0 for ch in limits):
            status, why = C.DS_SOURCE_UNAVAILABLE, [e.get("error_class") for e in rest.get("errors", [])][-1:] or ["NO_WS_DATA"]
        elif (rest.get("span_bars") or 0) < lim:                     # history shorter than requested
            status, why = C.DS_INSUFFICIENT_HISTORY, [f"BARS:{rest.get('span_bars')}<{lim}"]
        elif stale:
            status, why = C.DS_STALE, stale
        elif (rest.get("missing_candles") or 0) or r["agg_gaps"] or r["late_closes"]:
            status, why = C.DS_DEGRADED, [f"missing={rest.get('missing_candles')}", f"agg_gaps={r['agg_gaps']}",
                                          f"late_closes={r['late_closes']}"]
        else:
            status, why = C.DS_READY, []
        h = eng.health(eng.syms[s], end)
        out_rows.append({"symbol": s, "status": status, "why": why, "demo_status": demo_state,
                         "rest_ok": rest.get("ok"), "rest_latency_ms": rest.get("latency_ms"),
                         "rest_attempts": rest.get("attempts"), "retries": rest.get("retries", 0),
                         "rest_errors": rest.get("errors", []), "missing_candles": rest.get("missing_candles"),
                         "late_closes": r["late_closes"], "agg_id_gaps": r["agg_gaps"], "streams": streams,
                         "engine_quality_state": h["state"], "engine_reason_codes": h["reason_codes"]})
    counts = {}
    for x in out_rows:
        counts[x["status"]] = counts.get(x["status"], 0) + 1
    lat = [x["rest_latency_ms"] for x in out_rows if x["rest_latency_ms"] is not None]
    total_msgs = sum(c["messages"] for c in cstat.values())
    return {"symbols": n, "rest_seconds": round(rest_s, 1), "ws_seconds": round(ws_s, 1),
            "status_counts": counts,
            "rest_ok": sum(1 for x in out_rows if x["rest_ok"]), "rest_latency_p50_ms": pct(lat, 0.5),
            "rest_latency_p95_ms": pct(lat, 0.95), "retries": sum(x["retries"] for x in out_rows),
            "rest_error_classes": sorted({e.get("error_class") for x in out_rows for e in x["rest_errors"]}),
            "server_used_weight_1m": client.last_used_weight, "rate_headers": client.last_headers,
            "ws_messages": total_msgs, "ws_msgs_per_s": round(total_msgs / max(1.0, ws_s), 1),
            "processing_us_p50": pct(proc_us, 0.5), "processing_us_p95": pct(proc_us, 0.95),
            "processing_cpu_share": round(sum(proc_us) / 1e6 / max(1.0, ws_s), 4),
            "connections": cstat, "demo_coverage_error": demo_err, "per_symbol": out_rows}


async def run_live_async(levels, duration) -> dict:
    from .config import load_config
    from .rest import RateGate, RestClient
    cfg = load_config("config.yaml")
    out = {"mode": "live", "data_origin": f"Binance USDⓈ-M halka açık piyasa verisi ({cfg.market_data.source_environment}: "
                                          f"{cfg.rest.base_url}, {cfg.ws.market_url}, {cfg.ws.public_url})",
           "started_ms": now_ms(), "duration_s_per_level": duration, "levels": {}, "orders_sent": 0,
           "api_key_used": False}
    client = RestClient(cfg.rest.base_url, cfg.rest.timeout_s,
                        RateGate(cfg.rest.default_weight_limit_1m, cfg.rest.weight_budget_ratio), 2, name="loadtest-probe")
    probe, err = await _probe(cfg, client)
    if probe is None:
        out["source_reachable"] = False
        out["source_error"] = err
        out["summary_tr"] = ("KAYNAĞA ERİŞİLEMEDİ: Binance REST'e bağlantı kurulamadı / yanıt alınamadı "
                             f"(aşama {err.get('stage')}, HTTP {err.get('http_status')}, proxy {err.get('proxy_status')}). "
                             "Hiçbir seviye ölçülmedi; sonuç üretilmedi.")
        for n in levels:
            out["levels"][str(n)] = {"symbols": n, "measured": False, "status_counts": {C.DS_SOURCE_UNAVAILABLE: n},
                                     "reason": "probe failed: " + str(err.get("stage"))}
    else:
        out["source_reachable"] = True
        out["clock_offset_ms"] = probe["clock_offset_ms"]
        out["rate_limits"] = probe["rate_limits"]
        demo, demo_err = await _demo_symbols(cfg)
        out["demo_coverage"] = {"error": demo_err, "symbols": None if demo is None else len(demo)}
        for n in levels:
            print(f"[live] {n} sembol, {duration} sn ...", flush=True)
            out["levels"][str(n)] = await live_level(cfg, n, probe["ranked"], duration, probe["clock_offset_ms"],
                                                     demo, demo_err, probe["weight_limit"])
            out["levels"][str(n)]["measured"] = True
            await asyncio.sleep(5)
    out["finished_ms"] = now_ms()
    out["saved_to"] = _save(cfg, "live", out)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("mode", choices=("offline", "live"))
    ap.add_argument("--levels", default=",".join(map(str, LEVELS)))
    ap.add_argument("--duration", type=int, default=120, help="live: seconds of WebSocket data per level")
    ap.add_argument("--bars", type=int, default=None, help="offline: history bars per coin (default: warm need)")
    a = ap.parse_args(argv)
    levels = [int(x) for x in a.levels.split(",") if x.strip()]
    res = run_offline(levels, a.bars) if a.mode == "offline" else asyncio.run(run_live_async(levels, a.duration))
    print(json.dumps({k: v for k, v in res.items() if k != "levels"}, ensure_ascii=False, indent=1, default=str))
    for n, lv in res["levels"].items():
        print(n, json.dumps({k: v for k, v in lv.items() if k not in ("per_symbol", "connections")},
                            ensure_ascii=False, default=str)[:1500])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
