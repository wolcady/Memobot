"""Claude için Tanılama Raporu: veri akışı sorunlarını bir yazılım geliştiricisinin (Claude) inceleyebileceği,
gizli bilgilerden arındırılmış bir pakete dönüştürür.  Kullanıcı kopyalar / indirir; HİÇBİR YERE otomatik gönderilmez.

Veri kaynağı mevcut Veri / Ajan Durumu arka ucudur (memobot.pipeline_view, METRICS, engine.incidents) - o arayüz
yeniden yapılmaz, yalnızca okunur.  Dönem için geçmiş, ReportStore.telemetry'deki periyodik özetlerden gelir.

Kurallar: ölçülmüş bulgu ile doğrulanmamış hipotez ayrı; eksik değer None -> "N/A" ve 'eksik telemetri' listesine
yazılır (sıfır varsayılmaz, tahmin edilmez); çalıştırılmamış 10/25/50/75/100 senaryosu "bu senaryo ölçülmedi".
"""
from __future__ import annotations

import json
import platform
import sys

from .redact import redact, redact_text

ERROR_CLASSES = ("ALL", "REST", "RATE_LIMIT", "WS", "DATA_GAP", "STALE", "QUEUE")
LEVELS = ("10", "25", "50", "75", "100")
NOT_MEASURED = "bu senaryo ölçülmedi"


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


# ------------------------------------------------------------------------------------------- telemetry snapshot
ACCEPT_KEYS = ("since_s", "latency", "ws_disconnects", "summary", "rest", "websocket", "agent_timeouts",
               "trade_reconcile", "storage_tiers", "data_workers", "eventbus")


def acceptance_subset(m: dict) -> dict:
    """DATA-001 kabul raporunun /api/metrics'ten kullandığı alanlar (rapor aracı ve kalıcı kayıt aynı alanları kullanır)."""
    return {k: m.get(k) for k in ACCEPT_KEYS}


def acceptance_snapshot(ctx, t) -> dict:
    """Kabul ölçümleri: canlı /api/metrics alt kümesi + /api/health.  Salt okunur; hata veri akışını bozmaz."""
    from memobot.health import health
    from memobot.metrics_view import system_metrics
    m = system_metrics(ctx, t)
    out = acceptance_subset(m)
    try:
        out["health"] = health(m, getattr(ctx, "engine", None), getattr(ctx, "cfg", None))
    except Exception as e:                                   # noqa: BLE001
        out["health"] = {"error": f"{type(e).__name__}: {str(e)[:150]}"}
    return out


def telemetry_snapshot(ctx, t) -> dict | None:
    """Compact periodic record (stored every few minutes) so a period report survives restarts.  Read-only."""
    from memobot.pipeline_view import pipeline_view
    try:
        pv = pipeline_view(ctx, t)
    except Exception as e:                                   # noqa: BLE001 - never disturbs the data flow
        return {"at_ms": t, "error": f"pipeline_view: {type(e).__name__}"}
    rest = pv.get("rest") or {}
    bad = [{k: r.get(k) for k in ("symbol", "data_status", "data_status_why", "quality_state", "last_message_ms",
                                  "last_closed_candle_open_ms", "kline_gaps", "late_closes", "rest_errors", "last_error")}
           for r in pv.get("symbols") or [] if r.get("data_status") != "READY"][:60]
    eng = getattr(ctx, "engine", None)
    inc = []
    if eng is not None and hasattr(eng, "incidents_view"):
        try:
            inc = eng.incidents_view(t, limit=60)
        except Exception:                                    # noqa: BLE001
            inc = []
    q = pv.get("queues") or {}
    return redact({
        "at_ms": t, "active_symbols": pv.get("active_symbols"), "status_counts": pv.get("status_counts"),
        "unique_streams": (pv.get("subscriptions") or {}).get("unique_streams"),
        "connections": [{k: c.get(k) for k in ("conn", "state", "reconnects", "connects", "disconnects", "close_code",
                                               "last_message_ms", "streams")} for c in pv.get("connections") or []],
        "ws_totals": pv.get("ws_totals"),
        "rest": {k: rest.get(k) for k in ("requests", "retries", "http_429", "http_418", "errors_by_class",
                                          "server_used_weight_1m", "server_used_weight_at_ms", "last_rate_headers",
                                          "inflight", "pool_waiting", "queue_wait", "latency")},
        "queues": {"ingest": q.get("ingest"), "actions": q.get("actions"), "history_backfill": q.get("history_backfill")},
        "event_to_processed": pv.get("event_to_processed"), "processing_delay": pv.get("processing_delay"),
        "not_ready": bad, "incidents": inc, "process_since_s": None, "load": _load_compact(ctx)})


def _load_compact(ctx):
    runner = getattr(ctx, "runner", None)
    lm = getattr(runner, "load", None)
    if lm is None:
        return None
    try:
        out = lm.compact()
        rec = getattr(runner, "recorder", None)
        out["raw_recorder"] = rec.view() if rec is not None and hasattr(rec, "view") else None
        return out
    except Exception as e:                                   # noqa: BLE001 - observability only
        return {"error": type(e).__name__}


# ------------------------------------------------------------------------------------------- helpers
def _deltas(snaps, path):
    """Sum of positive increments of a process counter across snapshots; a decrease = process restart (the counter
    restarted from 0, so the new value itself is the increment).  None if no snapshot has the value."""
    vals = []
    for s in snaps:
        v = s
        for k in path:
            v = (v or {}).get(k) if isinstance(v, dict) else None
        vals.append(_num(v))
    vals = [v for v in vals if v is not None]
    if not vals:
        return None, 0
    total, restarts = 0, 0
    for a, b in zip(vals, vals[1:]):
        if b >= a:
            total += b - a
        else:
            total += b
            restarts += 1
    return total, restarts


COUNTER_KEYS = ("rest_requests", "rest_retries", "http_429", "http_418", "http_5xx", "network_errors",
                "ws_reconnects", "ws_connects", "ws_disconnects", "loop_stalls", "loop_lag_over_500ms")


def period_counts(rows, from_ms):
    """Exact period increments from the per-minute counter rows.  Counters are per process: a row with another
    process_started_ms is a restart, and the new process counted from 0 (its value itself is the increment).  A
    process whose last row is not its shutdown row ended without one (crash / kill): at most one minute of its
    counts is missing - reported, never estimated."""
    if not rows:
        return None
    tot = {k: 0 for k in COUNTER_KEYS}
    restarts, unclean = 0, 0
    for a, b in zip(rows, rows[1:]):
        same = a.get("process_started_ms") == b.get("process_started_ms")
        if not same:
            restarts += 1
            if not a.get("final"):
                unclean += 1
        for k in COUNTER_KEYS:
            va, vb = _num(a.get(k)), _num(b.get(k))
            if vb is None:
                continue
            if same and va is not None:
                tot[k] += max(0, vb - va)
            elif not same and (b.get("process_started_ms") or 0) >= from_ms:
                tot[k] += vb
    first = rows[0]
    start_gap = not first.get("baseline")
    return {**tot, "process_restarts": restarts, "processes_ended_without_final_row": unclean,
            "rows": len(rows), "first_row_ms": first["at_ms"], "last_row_ms": rows[-1]["at_ms"],
            "starts_at_period_start": not start_gap}


def _matches(err_class, row) -> bool:
    if err_class in (None, "", "ALL"):
        return True
    le = row.get("last_error") or {}
    why = " ".join(row.get("data_status_why") or [])
    if err_class == "REST":
        return bool(le) or (row.get("rest_errors") or 0) > 0
    if err_class == "RATE_LIMIT":
        return le.get("http_status") in (418, 429) or le.get("kind") == "rate_limited"
    if err_class == "WS":
        return "WS" in why.upper() or "STREAM" in why.upper()
    if err_class == "DATA_GAP":
        return (row.get("kline_gaps") or 0) > 0 or "GAP" in why.upper() or "MISSING" in why.upper()
    if err_class == "STALE":
        return row.get("quality_state") == "STALE" or "STALE" in why.upper()
    return True


def _hist_symbols(snaps, symbol, err_class):
    agg = {}
    for s in snaps:
        for r in s.get("not_ready") or []:
            if symbol and r.get("symbol") != symbol:
                continue
            if not _matches(err_class, r):
                continue
            a = agg.setdefault(r["symbol"], {"symbol": r["symbol"], "snapshots_not_ready": 0, "statuses": {},
                                              "reasons": {}, "last_error_sample": None})
            a["snapshots_not_ready"] += 1
            a["statuses"][r.get("data_status") or "N/A"] = a["statuses"].get(r.get("data_status") or "N/A", 0) + 1
            for w in r.get("data_status_why") or []:
                a["reasons"][w] = a["reasons"].get(w, 0) + 1
            if r.get("last_error"):
                a["last_error_sample"] = r["last_error"]
    return sorted(agg.values(), key=lambda x: -x["snapshots_not_ready"])


# ------------------------------------------------------------------------------------------- build
def build(ctx, store, t, from_ms, to_ms, symbol=None, error_class=None) -> tuple[dict, str]:
    from memobot.pipeline_view import pipeline_view
    from memobot.version import APP_VERSION
    symbol = (symbol or "").upper() or None
    error_class = (error_class or "ALL").upper()
    if error_class not in ERROR_CLASSES:
        raise ValueError(f"hata türü {error_class}: {', '.join(ERROR_CLASSES)}")
    missing: list[str] = []
    try:
        pv = pipeline_view(ctx, t)
    except Exception as e:                                   # noqa: BLE001
        pv = None
        missing.append(f"güncel veri hattı görünümü alınamadı ({type(e).__name__})")
    snaps = store.telemetry(from_ms, to_ms) if store is not None else []
    if not snaps:
        missing.append("seçilen dönem için 10 dakikalık telemetri özeti yok (bu sürümle başlar; "
                       "geçmişte READY olmayan semboller listesi boş kalır)")
    from data_agent.metrics import METRICS
    since_s = METRICS.view()["since_s"]
    rows = [r for r in (pv or {}).get("symbols") or [] if (not symbol or r["symbol"] == symbol) and _matches(error_class, r)]
    per_symbol = [{"symbol": r["symbol"], "interval": r.get("interval"), "data_status": r.get("data_status"),
                   "why": r.get("data_status_why"), "last_event_ms": r.get("last_message_ms"),
                   "last_closed_candle_open_ms": r.get("last_closed_candle_open_ms"),
                   "delay_ms": (t - r["last_message_ms"]) if r.get("last_message_ms") else None,
                   "missing_candles": r.get("kline_gaps"), "late_closes": r.get("late_closes"),
                   "duplicate_closes": r.get("duplicate_closes"), "agg_trade_missing": r.get("agg_trade_missing"),
                   "rest_errors": r.get("rest_errors"), "last_error": r.get("last_error"),
                   "backfill_error": r.get("backfill_error")} for r in rows]
    rest = (pv or {}).get("rest") or {}
    crow = store.counters(from_ms, to_ms) if store is not None and hasattr(store, "counters") else []
    pc = period_counts(crow, from_ms)
    if pc is not None:
        hist = {**pc, "source": "dakikalık kalıcı sayaç kayıtları (reports.db counters)"}
        if pc["processes_ended_without_final_row"]:
            missing.append(f"{pc['processes_ended_without_final_row']} süreç kapanış kaydı yazamadan sona erdi (çökme / "
                           "zorla kapatma): her biri için en fazla son ~1 dakikanın sayaçları eksik (tahmin edilmedi)")
        if not pc["starts_at_period_start"]:
            missing.append(f"dönemin başından ilk sayaç kaydına ({_ts(pc['first_row_ms'])}) kadar sayaç kaydı yok")
    else:
        hist = {}
        for name, path in (("rest_requests", ("rest", "requests")), ("rest_retries", ("rest", "retries")),
                           ("http_429", ("rest", "http_429")), ("http_418", ("rest", "http_418")),
                           ("ws_reconnects", ("ws_totals", "reconnects")), ("ws_disconnects", ("ws_totals", "disconnects"))):
            v, rs = _deltas(snaps, path)
            hist[name] = v
            hist["process_restarts"] = max(hist.get("process_restarts") or 0, rs)
        hist["source"] = "10 dakikalık telemetri özetleri (dakikalık sayaç kaydı yok)" if snaps else None
        missing.append("seçilen dönem için dakikalık sayaç kaydı yok (bu sürümle başlar)")
    hist["http_5xx_by_status"] = {}
    err_classes = {}
    for s_ in snaps[-1:]:
        err_classes = ((s_.get("rest") or {}).get("errors_by_class")) or {}
    http5xx = {k: v for k, v in (rest.get("errors_by_class") or {}).items() if "5" in k[:2] or "SERVER" in k.upper()}
    # ---------------- rate-limit / 5xx events (Retry-After history): stored + this process' not yet stored
    ev, seen_ev = [], set()
    live_ev = list(rest.get("rate_events") or [])
    for x in (store.rate_events(from_ms, to_ms) if store is not None and hasattr(store, "rate_events") else []) + live_ev:
        k = (x.get("at_ms"), x.get("client"), x.get("path"), x.get("status"))
        if k in seen_ev or not (from_ms <= (x.get("at_ms") or 0) < to_ms):
            continue
        seen_ev.add(k)
        ev.append(x)
    ev.sort(key=lambda x: x["at_ms"])
    for x in ev:
        if (x.get("status") or 0) >= 500:
            hist["http_5xx_by_status"][str(x["status"])] = hist["http_5xx_by_status"].get(str(x["status"]), 0) + 1
    # ---------------- data incidents: durable table + this process' live list
    incidents, seen = [], set()
    stored_inc = store.incidents(from_ms, to_ms, symbol) if store is not None and hasattr(store, "incidents") else []
    eng = getattr(ctx, "engine", None)
    live_inc = eng.incidents_view(t, symbol=symbol, limit=300) if eng is not None and hasattr(eng, "incidents_view") else []
    for x in live_inc + stored_inc:                         # live first: freshest state of an open incident
        k = (x.get("symbol"), x.get("start_ms"))
        if k in seen or (symbol and x.get("symbol") != symbol):
            continue
        if (x.get("start_ms") or 0) >= to_ms or (x.get("end_ms") is not None and x["end_ms"] < from_ms):
            continue
        seen.add(k)
        incidents.append(x)
    incidents.sort(key=lambda x: x.get("start_ms") or 0)
    # ---------------- event loop stalls (a blocked loop makes every live feed look stale at once)
    runner = getattr(ctx, "runner", None)
    stalls, seen_st = [], set()
    for x in (store.stalls(from_ms, to_ms) if store is not None and hasattr(store, "stalls") else []) + \
            list(getattr(runner, "stalls", None) or []):
        if x["at_ms"] in seen_st or not (from_ms <= x["at_ms"] < to_ms):
            continue
        seen_st.add(x["at_ms"])
        stalls.append(x)
    stalls.sort(key=lambda x: x["at_ms"])
    mt = METRICS.view()
    eloop = {"stalls_in_period": len(stalls), "stall_max_ms": max((x["ms"] for x in stalls), default=None),
             "stalls": stalls[-100:], "loop_lag_now": mt["timings"].get("loop.lag"),
             "loop_lag_over_500ms_process": mt["counters"].get("loop.lag_over_500ms", 0),
             "engine_clock_behind_wall": mt["timings"].get("engine.clock_behind_wall"),
             "local_lag_ms_now": getattr(getattr(ctx, "engine", None), "processing_lag_ms", None)}
    # message rates per connection (same process, first -> last counter row in the period)
    rates = {}
    same = [r_ for r_ in crow if r_.get("process_started_ms") == (crow[-1].get("process_started_ms") if crow else None)]
    if len(same) >= 2 and same[-1]["at_ms"] > same[0]["at_ms"]:
        dt = (same[-1]["at_ms"] - same[0]["at_ms"]) / 1000
        a0, a1 = same[0].get("msgs_by_conn") or {}, same[-1].get("msgs_by_conn") or {}
        rates = {k: round((v - a0.get(k, 0)) / dt, 1) for k, v in sorted(a1.items())}
        e0, e1 = same[0].get("ingest_enqueued"), same[-1].get("ingest_enqueued")
        if e0 is not None and e1 is not None:
            rates["_toplam_alim_kuyrugu"] = round((e1 - e0) / dt, 1)
    from data_agent.metrics import GC_PAUSES
    gcp = [g for g in list(GC_PAUSES) if from_ms <= g["at_ms"] < to_ms]
    eloop["msgs_per_s_by_conn"] = rates or None
    eloop["gc_pauses_ge_100ms"] = {"count": len(gcp), "max_ms": max((g["ms"] for g in gcp), default=None),
                                   "total_ms": round(sum(g["ms"] for g in gcp), 1), "note": "yalnızca bu süreç (bellekte)"}
    eloop["gen2_pause"] = mt["timings"].get("gc.gen2_pause")
    stale_inc = [x for x in incidents if set(x.get("reasons") or []) & {"BOOK_STALE", "MARK_STALE", "QUOTE_STALE"}]
    stale_near_stall = [x for x in stale_inc if any(abs((x.get("start_ms") or 0) - s_["at_ms"]) <= 6000 for s_ in stalls)
                        or "LOCAL_PROCESSING_LAG" in (x.get("reasons") or [])]
    # ---------------- CPU load (live measurement of this process + the network process; 10-minute history rows)
    lm = getattr(runner, "load", None)
    load_now = None
    if lm is not None:
        try:
            load_now = lm.view()
        except Exception:                                    # noqa: BLE001
            load_now = None
    load_hist = [{"at_ms": s_.get("at_ms"), **{k: (s_.get("load") or {}).get(k) for k in
                                               ("consumer_busy_pct_process", "loop_busy_pct_process", "last_600s")},
                  "feed_cpu_pct": ((s_.get("load") or {}).get("feed_process") or {}).get("cpu_pct_last_s")}
                 for s_ in snaps if s_.get("load")]
    eloop["load_now"] = load_now
    eloop["load_history"] = load_hist[-150:]
    eloop["feed_error"] = getattr(runner, "feed_error", None)
    rec_ = getattr(runner, "recorder", None)
    eloop["raw_recorder"] = rec_.view() if rec_ is not None and hasattr(rec_, "view") else None
    eloop["stale_incidents"] = len(stale_inc)
    eloop["stale_incidents_with_local_lag"] = len(stale_near_stall)
    lt = ((pv or {}).get("load_tests")) or {}
    live = lt.get("live") or {}
    offline = lt.get("offline") or {}
    scenarios = {}
    for n in LEVELS:
        lv = (live.get("levels") or {}).get(n)
        if live and lv and lv.get("measured"):
            scenarios[n] = {"status": "ÖLÇÜLDÜ (canlı)", "at_ms": live.get("finished_ms"), **{k: lv.get(k) for k in
                            ("status_counts", "rest_ok", "rest_latency_p95_ms", "retries", "rest_error_classes",
                             "server_used_weight_1m", "ws_msgs_per_s", "processing_us_p95")}}
        else:
            scenarios[n] = {"status": NOT_MEASURED, "reason": (lv or {}).get("reason") or (live.get("source_error") if live else None)
                            or ("canlı ölçüm çalıştırılmadı" if not live else "bu seviye çalıştırılmadı")}
            if offline and (offline.get("levels") or {}).get(n):
                scenarios[n]["offline_synthetic"] = {"note": "ÇEVRİMDIŞI SENTETİK (test fikstürü) - canlı ölçüm DEĞİLDİR",
                                                     **offline["levels"][n]}
    q = (pv or {}).get("queues") or {}
    # ---------------- measured findings (only from values that exist)
    measured = []
    sc = (pv or {}).get("status_counts") or {}
    if pv:
        measured.append(f"Şu an {pv.get('active_symbols')} aktif sembol; veri durumu dağılımı {sc}.")
    if hist.get("http_429"):
        measured.append(f"Dönemde {hist['http_429']} adet HTTP 429 sayıldı (telemetri özetleri arası fark).")
    if hist.get("http_418"):
        measured.append(f"Dönemde {hist['http_418']} adet HTTP 418 (IP yasağı) sayıldı.")
    if hist.get("http_5xx"):
        measured.append(f"Dönemde {hist['http_5xx']} adet HTTP 5xx yanıtı sayıldı {hist.get('http_5xx_by_status') or ''}.")
    rl = [x for x in ev if x.get("status") in (429, 418)]
    if rl:
        ra = [x["retry_after_s"] for x in rl if x.get("retry_after_s") is not None]
        hdr = sum(1 for x in rl if x.get("retry_after_source") == "retry-after-header")
        measured.append(f"{len(rl)} oran sınırı olayı kaydı: Retry-After başlığı {hdr} yanıtta vardı; uygulanan bekleme "
                        f"en az {min(ra) if ra else 'N/A'} sn, en çok {max(ra) if ra else 'N/A'} sn.")
    if load_now and load_now.get("last_600s", {}).get("seconds"):
        l6 = load_now["last_600s"]
        cp = (l6.get("consumer_pct") or {})
        lp = (l6.get("loop_busy_pct") or {})
        fd = (load_now.get("feed_process") or {})
        measured.append(f"Son {l6['seconds']} sn: saniyede ortalama {l6.get('msgs_per_s')} mesaj işlendi; tüketici meşguliyeti "
                        f"ort. %{cp.get('avg')} (en yüksek %{cp.get('max')}), olay döngüsü meşguliyeti ort. %{lp.get('avg', 'N/A')} "
                        f"(en yüksek %{lp.get('max', 'N/A')}); ağ süreci CPU %{_v(fd.get('cpu_pct_last_s'))} (%100 = bir çekirdek).")
    if eloop["stalls_in_period"]:
        measured.append(f"Olay döngüsü dönemde {eloop['stalls_in_period']} kez ≥1,2 sn bloke oldu (en uzun {eloop['stall_max_ms']} ms).")
    if stale_inc:
        measured.append(f"BOOK/MARK/QUOTE_STALE içeren {len(stale_inc)} veri olayının {len(stale_near_stall)} tanesi yerel gecikmeyle "
                        "(LOCAL_PROCESSING_LAG veya ±6 sn içinde döngü blokajı) çakışıyor.")
    if hist.get("ws_reconnects"):
        measured.append(f"Dönemde {hist['ws_reconnects']} WebSocket yeniden bağlanması sayıldı.")
    gaps = [p for p in per_symbol if (p["missing_candles"] or 0) > 0]
    if gaps:
        measured.append(f"{len(gaps)} sembolde eksik mum (kline boşluğu) sayacı > 0: " +
                        ", ".join(f"{p['symbol']} {p['missing_candles']}" for p in gaps[:10]))
    ing = q.get("ingest") or {}
    if _num(ing.get("full_events")):
        measured.append(f"Alım kuyruğu {ing['full_events']} kez doldu (geri basınç; toplam bekleme {ing.get('blocked_ms_total')} ms).")
    if incidents:
        measured.append(f"Dönemde {len(incidents)} veri olayı (READY dışına çıkış) kaydı var.")
    if not measured:
        measured.append("Seçilen filtrelerle ölçülmüş bir sorun kaydı bulunamadı (bu 'sorun yok' kanıtı değildir; "
                        "eksik telemetri listesine bakın).")
    # ---------------- unverified hypotheses (rule based; each says what would verify it)
    hyps = []
    if hist.get("http_429") or any((p.get("last_error") or {}).get("http_status") == 429 for p in per_symbol):
        hyps.append({"hypothesis": "REST istek bütçesi / ağırlık sınırı aşılıyor olabilir.",
                     "verify": "X-MBX-USED-WEIGHT-1m başlıklarının zaman serisi ile 429 zamanlarını karşılaştır; "
                               "aynı anda başlayan geri doldurma (backfill) işlerini say."})
    if hist.get("ws_reconnects"):
        hyps.append({"hypothesis": "WebSocket bağlantı kopmaları eksik mum / gecikmeye yol açıyor olabilir.",
                     "verify": "Kopma zamanlarını olay (incident) başlangıçlarıyla eşleştir; close_code değerlerine bak."})
    if any((p.get("last_error") or {}).get("proxy_status") for p in per_symbol):
        hyps.append({"hypothesis": "Ara vekil sunucu (proxy) Binance'e erişimi engelliyor olabilir.",
                     "verify": "Aynı ağdan proxy olmadan /fapi/v1/time isteği; proxy_status kodunu kaydet."})
    if _num(ing.get("full_events")):
        hyps.append({"hypothesis": "İşleme döngüsü mesaj hızına yetişemiyor olabilir.",
                     "verify": "ws.delay_event_to_processed p95 ve süreç CPU kullanımını sembol sayısıyla birlikte ölç."})
    if stale_inc and len(stale_near_stall) >= max(1, len(stale_inc) // 2):
        hyps.append({"hypothesis": "Bayat veri olaylarının çoğu Binance akışından değil, botun kendi olay döngüsünün bloke "
                                   "olmasından / işlem kuyruğunun gerisinde kalmasından kaynaklanıyor olabilir.",
                     "verify": "Blokaj zamanlarını mum kapanışı (xx:00/15/30/45), rapor üretimi ve arayüz isteği zamanlarıyla "
                               "karşılaştır; ws.delay_event_to_processed ve engine.clock_behind_wall değerlerine bak."})
    elif stale_inc:
        hyps.append({"hypothesis": "Bayat veri olayları yerel gecikmeyle çakışmıyor: bağlantı / ağ veya kaynak tarafı olabilir.",
                     "verify": "Olay zamanlarında WebSocket bağlantı durumuna, close kodlarına ve son mesaj zamanına bak."})
    hyps.append({"hypothesis": "Kesin kök neden bu rapordan çıkarılamaz.", "verify": "Aşağıdaki yeniden üretim adımları."})
    # ---------------- missing telemetry
    if rest.get("server_used_weight_1m") is None:
        missing.append("X-MBX-USED-WEIGHT-1m başlığı henüz alınmadı (server_used_weight_1m = N/A)")
    if not rest.get("last_rate_headers"):
        missing.append("son oran sınırı başlıkları yok")
    if ((pv or {}).get("event_to_processed") or {}).get("count") in (None, 0):
        missing.append("olay→işlenme gecikmesi (ws.delay_event_to_processed) ölçümü yok")
    if ing.get("processing_delay_p95_ms") is None:
        missing.append("alım kuyruğu gecikme p95 değeri yok (20'den az örnek)")
    if not (store is not None and hasattr(store, "counters")):
        missing.append(f"süreç sayaçları süreç başlangıcından beri ({since_s} sn) sayılır")
    cfg = getattr(ctx, "cfg", None)
    env = (pv or {}).get("environment") or {}
    body = {
        "report_type": "CLAUDE_DIAGNOSTIC", "period": {"from_ms": from_ms, "to_ms": to_ms}, "created_ms": t,
        "filters": {"symbol": symbol, "error_class": error_class},
        "app": {"version": APP_VERSION, "python": sys.version.split()[0], "platform": platform.system(),
                "data_source_environment": env.get("data_source_environment"), "order_environment": env.get("order_environment"),
                "execution": "BINANCE_DEMO (LIVE kilitli)"},
        "scale": {"active_symbols": (pv or {}).get("active_symbols"),
                  "unique_streams": ((pv or {}).get("subscriptions") or {}).get("unique_streams"),
                  "total_streams": ((pv or {}).get("subscriptions") or {}).get("total_streams"),
                  "duplicate_streams": len(((pv or {}).get("subscriptions") or {}).get("duplicate_streams") or [])},
        "status_counts_now": sc, "per_symbol": per_symbol[:200],
        "connections_now": [{k: c.get(k) for k in ("conn", "state", "reconnects", "connects", "disconnects", "close_code",
                                                   "last_message_ms", "streams")} for c in (pv or {}).get("connections") or []],
        "period_counts": hist, "telemetry_snapshots": len(snaps),
        "rate_limit_and_5xx_events": ev[-300:],
        "rest_now": {"requests": rest.get("requests"), "retries": rest.get("retries"), "http_429": rest.get("http_429"),
                     "http_418": rest.get("http_418"), "http_5xx": rest.get("http_5xx"), "errors_by_class": rest.get("errors_by_class") or err_classes,
                     "http_5xx_classes": http5xx or None, "server_used_weight_1m": rest.get("server_used_weight_1m"),
                     "last_rate_headers": rest.get("last_rate_headers"), "latency": rest.get("latency"),
                     "queue_wait": rest.get("queue_wait"), "inflight": rest.get("inflight"),
                     "budget": rest.get("budget")},
        "queues_now": {"ingest": ing or None, "actions": q.get("actions"), "history_backfill": q.get("history_backfill")},
        "event_loop": eloop,
        "delays_now": {"event_to_processed": (pv or {}).get("event_to_processed"),
                       "processing_delay": (pv or {}).get("processing_delay")},
        "incidents": incidents[:100], "historical_not_ready": _hist_symbols(snaps, symbol, error_class)[:50],
        "affected_symbols": sorted({p["symbol"] for p in per_symbol if p["data_status"] != "READY"} |
                                   {x.get("symbol") for x in incidents if x.get("symbol")}),
        "load_scenarios": scenarios,
        "findings_measured": measured, "hypotheses_unverified": hyps, "missing_telemetry": missing,
        "repro_steps": [
            "1) Botu aynı config ile başlat: python -m data_agent.main --config config.yaml",
            "2) Veri / Ajan Durumu sayfasında aynı sembolleri izle; sorun dönemini not et",
            "3) Yük ölçümü (canlı, salt okunur): python -m data_agent.loadtest live --levels 10,25,50,75,100",
            "4) Bu raporu aynı dönem ve filtre ile yeniden oluştur; iki raporu karşılaştır",
            f"5) Ortam: Python {sys.version.split()[0]} · {platform.system()} · veri {env.get('data_source_environment')}"],
        "config_excerpt": redact({"symbols_count": len(getattr(cfg, "symbols", []) or []) if cfg is not None else None,
                                  "rest_base_url": getattr(getattr(cfg, "rest", None), "base_url", None),
                                  "ws_market_url": getattr(getattr(cfg, "ws", None), "market_url", None)}),
        "privacy": "API anahtarı / secret / imza, e-posta parolası, OAuth tokenı, çerez ve kişisel bilgiler <REDACTED>. "
                   "Bu rapor hiçbir yere otomatik gönderilmez.",
    }
    body = redact(body)
    md = redact_text(render(body))
    return body, md


def _ts(ms):
    from .daily import fmt_ts
    return fmt_ts(ms)


def _v(x):
    return "N/A" if x is None else x


def render(b) -> str:
    a, s = b["app"], b["scale"]
    L = ["# Memobot Veri Akışı Tanılama Raporu (Claude için)", "",
         f"- Dönem: {_ts(b['period']['from_ms'])} → {_ts(b['period']['to_ms'])} (Europe/Istanbul) · oluşturma {_ts(b['created_ms'])}",
         f"- Filtre: sembol {b['filters']['symbol'] or 'tümü'} · hata türü {b['filters']['error_class']}",
         f"- Uygulama: {a['version']} · Python {a['python']} · {a['platform']} · veri {_v(a['data_source_environment'])} · emir {_v(a['order_environment'])} · {a['execution']}",
         f"- Ölçek: {_v(s['active_symbols'])} sembol · {_v(s['unique_streams'])} benzersiz akış ({_v(s['total_streams'])} toplam, {s['duplicate_streams']} yinelenen)",
         f"- Telemetri özeti: {b['telemetry_snapshots']} kayıt", "",
         "## Ölçülmüş bulgular", ""] + [f"- {x}" for x in b["findings_measured"]] + [
         "", "## Doğrulanmamış hipotezler (kök neden kararı DEĞİL)", ""] + [
         f"- {h['hypothesis']} — doğrulama: {h['verify']}" for h in b["hypotheses_unverified"]] + [
         "", "## Dönem sayaçları", "", "```json", json.dumps(b["period_counts"], ensure_ascii=False), "```",
         "", "## REST (şimdi)", "", "```json", json.dumps(b["rest_now"], ensure_ascii=False, default=str)[:6000], "```",
         "", "## Kuyruk ve gecikme (şimdi)", "", "```json",
         json.dumps({"queues": b["queues_now"], "delays": b["delays_now"]}, ensure_ascii=False, default=str)[:6000], "```",
         "", "## Bağlantılar (şimdi)", ""]
    L += [f"- {c['conn']}: {c['state']} · yeniden bağlanma {_v(c['reconnects'])} · kopma {_v(c['disconnects'])} · "
          f"son mesaj {_ts(c['last_message_ms'])} · close {_v(c['close_code'])}" for c in b["connections_now"]] or ["- kayıt yok"]
    L += ["", "## Sembol durumu", "", "| Sembol | Durum | Neden | Son olay | Son kapanmış mum | Gecikme ms | Eksik mum | REST hata | Son hata |",
          "|---|---|---|---|---|---|---|---|---|"]
    for p in b["per_symbol"][:120]:
        le = p.get("last_error") or {}
        L.append(f"| {p['symbol']} | {_v(p['data_status'])} | {', '.join(p['why'] or []) or '—'} | {_ts(p['last_event_ms'])} | "
                 f"{_ts(p['last_closed_candle_open_ms'])} | {_v(p['delay_ms'])} | {_v(p['missing_candles'])} | {_v(p['rest_errors'])} | "
                 + (f"{le.get('kind')} {le.get('http_status') or ''} {le.get('error_class') or ''} RA={le.get('retry_after_s')}" if le else "—")
                 + " |")
    L += ["", "## Oran sınırı (429/418) ve 5xx olayları — Retry-After geçmişi", ""]
    L += [f"- {_ts(x.get('at_ms'))} · {x.get('client')} {x.get('path')} · HTTP {x.get('status')} · Retry-After başlığı "
          f"{_v(x.get('retry_after_header'))} · uygulanan bekleme {_v(x.get('retry_after_s'))} sn ({_v(x.get('retry_after_source'))}) · "
          f"ağırlık {_v(x.get('used_weight_1m'))}" for x in b["rate_limit_and_5xx_events"][-80:]] or ["- kayıt yok"]
    e = b["event_loop"]
    L += ["", "## Olay döngüsü ve yerel gecikme", "",
          f"- Dönemde döngü blokajı (≥1,2 sn): {e['stalls_in_period']} · en uzun {_v(e['stall_max_ms'])} ms",
          f"- BOOK/MARK/QUOTE bayat olayları: {e['stale_incidents']} · yerel gecikmeyle çakışan: {e['stale_incidents_with_local_lag']}",
          f"- Döngü gecikmesi (süreç): {json.dumps(e['loop_lag_now'], ensure_ascii=False)} · >500 ms: {e['loop_lag_over_500ms_process']}",
          f"- Motor saatinin duvar saatinin gerisinde kalması (işlenmemiş kuyruk): {json.dumps(e['engine_clock_behind_wall'], ensure_ascii=False)}",
          f"- Şu anki yerel gecikme: {_v(e['local_lag_ms_now'])} ms"]
    L += [f"- Saniyedeki mesaj (bağlantı başına): {json.dumps(e.get('msgs_per_s_by_conn'), ensure_ascii=False)}",
          f"- Tam çöp toplama (≥100 ms): {json.dumps(e.get('gc_pauses_ge_100ms'), ensure_ascii=False)} · gen2: {json.dumps(e.get('gen2_pause'), ensure_ascii=False)}"]
    L += [f"  - {_ts(x['at_ms'])} · {x['ms']} ms · kuyruk {_v(x.get('ingest_backlog'))} · GC {_v(x.get('gc_ms'))} ms"
          for x in e["stalls"][-40:]]
    L += _render_load(e)
    withstack = [x for x in e["stalls"] if x.get("loop_stack")][-6:]
    if withstack:
        L += ["", "### Blokaj anındaki kod (izleyici iş parçacığının yakaladığı yığın)", ""]
        for x in withstack:
            L += [f"- {_ts(x['at_ms'])} · {x['ms']} ms · GC {_v(x.get('gc_ms'))} ms", "```"] + x["loop_stack"][-10:] + ["```"]
            for name, st_ in (x.get("busy_threads") or {}).items():
                L += [f"  meşgul iş parçacığı `{name}`: " + " ← ".join(reversed(st_[-4:]))]
    L += ["", "## Etkilenen semboller", "", ", ".join(b["affected_symbols"]) or "—", "",
          "## Veri olayları", ""]
    L += [f"- {x.get('symbol')} {_ts(x.get('start_ms'))} → {_ts(x.get('end_ms'))} · {x.get('status')} · en kötü {x.get('worst_state')} "
          f"· {', '.join(x.get('reasons') or [])} · kaynak {x.get('source')}" for x in b["incidents"][:60]] or ["- kayıt yok"]
    L += ["", "## Geçmişte READY olmayan semboller (telemetri özetlerinden)", ""]
    L += [f"- {h['symbol']}: {h['snapshots_not_ready']} özet · {h['statuses']} · {h['reasons']}" for h in b["historical_not_ready"]] or ["- kayıt yok"]
    L += ["", "## 10 / 25 / 50 / 75 / 100 sembol senaryoları", ""]
    for n, v in b["load_scenarios"].items():
        L.append(f"- {n}: {v['status']}" + (f" ({v['reason']})" if v.get("reason") else "") +
                 (" · çevrimdışı sentetik ölçüm var (canlı DEĞİL)" if v.get("offline_synthetic") else ""))
    L += ["", "## Eksik telemetri", ""] + [f"- {x}" for x in b["missing_telemetry"]]
    L += ["", "## Yeniden üretim adımları", ""] + [f"- {x}" for x in b["repro_steps"]]
    L += ["", f"> {b['privacy']}", "", "<details><summary>Tam JSON</summary>", "", "```json",
          json.dumps(b, ensure_ascii=False, default=str)[:150000], "```", "</details>"]
    return "\n".join(L)


def _render_load(e) -> list:
    """'İşlemci yükü' section: live per-stream cost, busy shares, network process (only measured values)."""
    ld = e.get("load_now")
    L = ["", "## İşlemci yükü (canlı ölçüm; %100 = bir çekirdeğin tamamı)", ""]
    if not ld:
        return L + ["- ölçüm yok (bu sürüm öncesi başlatılmış süreç ya da yük ölçer kapalı)"]
    for lab, k in (("son 10 sn", "last_10s"), ("son 60 sn", "last_60s"), ("son 10 dk", "last_600s")):
        w = ld.get(k) or {}
        if not w.get("seconds"):
            L.append(f"- {lab}: ölçüm yok")
            continue
        def f(x):
            return f"ort. %{x['avg']} / en yüksek %{x['max']}" if x else "ölçülmedi"
        L.append(f"- {lab}: {w.get('msgs_per_s')} mesaj/sn · tüketici {f(w.get('consumer_pct'))} · 200 ms tick "
                 f"{f(w.get('timer_pct'))} · olay döngüsü {f(w.get('loop_busy_pct'))}")
    L.append(f"- Süreç başından beri: tüketici %{ld.get('consumer_busy_pct_process')} · tick %{ld.get('timer_busy_pct_process')} · "
             f"olay döngüsü %{_v(ld.get('loop_busy_pct_process'))} (ölçüm: {_v(ld.get('loop_probe'))})")
    fd = ld.get("feed_process")
    if fd:
        L.append(f"- Ağ süreci ({fd.get('mode')}): canlı {fd.get('alive')} · son 1 sn CPU %{_v(fd.get('cpu_pct_last_s'))} · "
                 f"toplam CPU {_v(fd.get('cpu_s_total'))} sn · yeniden başlatma {fd.get('restarts')} · bağlantı "
                 f"{len(fd.get('connections') or [])} · gönderilmemiş kayıt {_v(fd.get('unsent'))}")
    elif e.get("feed_error"):
        L.append(f"- Ağ süreci BAŞLATILAMADI: {e['feed_error'].get('detail')} (bağlantılar ana süreçte okunuyor)")
    else:
        L.append("- Ağ süreci kapalı (performance.feed_process: off) ya da henüz kalp atışı gelmedi")
    rr = e.get("raw_recorder")
    if rr:
        L.append(f"- Ham kayıt yazıcısı: ayrı iş parçacığı {rr.get('background')} · satır {rr.get('lines')} · bekleyen "
                 f"{rr.get('pending')} · geri basınç {rr.get('backpressure_waits')} · kayıp {rr.get('dropped')} · yazıcı CPU "
                 f"{rr.get('writer_cpu_s')} sn")
    rows = ld.get("by_stream") or []
    if rows:
        L += ["", "| Kaynak | Akış | Adet | Ort. µs | En uzun ms | Toplam sn | Duvar saati payı % |", "|---|---|---|---|---|---|---|"]
        L += [f"| {x['source']} | {x['stream']} | {x['count']} | {_v(x['avg_us'])} | {x['max_ms']} | {x['total_s']} | "
              f"{x['share_of_wall_pct']} |" for x in rows[:25]]
    hist = e.get("load_history") or []
    if hist:
        L += ["", "Geçmiş (10 dakikalık telemetri satırları, son 10 dk ortalamaları):", ""]
        for h in hist[-36:]:
            w = h.get("last_600s") or {}
            cp, lp = w.get("consumer_pct") or {}, w.get("loop_busy_pct") or {}
            L.append(f"- {_ts(h.get('at_ms'))} · {w.get('msgs_per_s', 'N/A')} mesaj/sn · tüketici ort. %{cp.get('avg', 'N/A')} "
                     f"(en yüksek %{cp.get('max', 'N/A')}) · döngü ort. %{lp.get('avg', 'N/A')} · ağ süreci CPU %{_v(h.get('feed_cpu_pct'))}")
    L.append("")
    L.append(f"_{ld.get('note')}_")
    return L
