"""MQTP DATA-012: tek bakışta sistem sağlığı (salt okunur).

/api/metrics çıktısından (system_metrics) ve süreçten okunur; hiçbir şeyi değiştirmez.  Her kontrol:
  {"name", "state": OK | WARN | FAIL | UNKNOWN, "detail", "value"}
Genel durum = en kötü kontrol (UNKNOWN genel durumu bozmaz; ölçülmeyen değer 0 sayılmaz).

Eşikler MQTP kabul ölçütleridir (DATA-001: paket -> karar P95 < 1 sn, kapanış -> karar P95 < 3 sn; DATA-007 MATCH
>= %99,9; saat sapması config clock.max_skew_ms) ve hedef PC bütçesidir (MQTP_DONANIM: canlı RAM <= 4 GB).
"""
from __future__ import annotations

import os
import shutil

ORDER = {"OK": 0, "UNKNOWN": 0, "WARN": 1, "FAIL": 2}
CORE_CONNS = ("market", "public")
LIVE_RAM_BUDGET_MB = 4096
DISK_FAIL_GB, DISK_WARN_GB = 20, 50
MIN_RECON_BARS = 100


def _c(name, state, detail, value=None):
    return {"name": name, "state": state, "detail": detail, "value": value}


def _p95(tv):
    return (tv or {}).get("p95_recent_ms") if (tv or {}).get("count") else None


def clock(eng, max_skew_ms) -> dict:
    if not getattr(eng, "clock_synced", False):
        return _c("saat (Binance)", "UNKNOWN", "Binance sunucu saati henüz okunmadı")
    off, rtt = int(eng.clock_offset_ms), getattr(eng, "rtt_ms", None)
    unc = (rtt or 0) / 2                              # one measurement can be off by up to rtt/2
    v = {"offset_ms": off, "rtt_ms": rtt, "uncertainty_ms": round(unc)}
    if abs(off) - unc > max_skew_ms:
        return _c("saat (Binance)", "FAIL", f"sapma {off} ms (±{unc:.0f}) > sınır {max_skew_ms} ms", v)
    if abs(off) > max_skew_ms / 2:
        return _c("saat (Binance)", "WARN", f"sapma {off} ms (±{unc:.0f}); sınır {max_skew_ms} ms", v)
    return _c("saat (Binance)", "OK", f"sapma {off} ms (±{unc:.0f})", v)


def connections(ws: list) -> dict:
    down_core = [w["conn"] for w in ws if w["conn"] in CORE_CONNS and w.get("state") != "up"]
    down_other = [w["conn"] for w in ws if w["conn"] not in CORE_CONNS and w.get("state") != "up"]
    if not ws:
        return _c("WebSocket bağlantıları", "UNKNOWN", "bağlantı bilgisi yok")
    v = {"down_core": down_core, "down_other": down_other, "total": len(ws)}
    if down_core:
        return _c("WebSocket bağlantıları", "FAIL", "çekirdek bağlantı kapalı: " + ", ".join(down_core), v)
    if down_other:
        return _c("WebSocket bağlantıları", "WARN", "tarama bağlantısı kapalı: " + ", ".join(down_other), v)
    return _c("WebSocket bağlantıları", "OK", f"{len(ws)} bağlantı açık", v)


def latency(lat: dict) -> dict:
    """Kabul ölçütü A (kullanıcı, 20.12.2026): Binance kapanış mesajı alındı -> karar P95 < 3 sn ve paket -> karar
    P95 < 1 sn.  Binance'in kapanış mesajını geç göndermesi (bar_close_to_kline) bilgi olarak gösterilir."""
    a, k = _p95(lat.get("packet_to_decision")), _p95(lat.get("kline_to_decision"))
    b, x = _p95(lat.get("bar_close_to_decision")), _p95(lat.get("bar_close_to_kline"))
    if a is None and k is None:
        return _c("karar gecikmesi", "UNKNOWN", "henüz kapanan bar yok")
    v = {"packet_to_decision_p95_ms": a, "kline_to_decision_p95_ms": k, "bar_close_to_decision_p95_ms": b,
         "binance_close_delay_p95_ms": x}
    bad = []
    if a is not None and a >= 1000:
        bad.append(f"paket->karar P95 {a:.0f} ms (hedef < 1000)")
    if k is not None and k >= 3000:
        bad.append(f"kapanış mesajı->karar P95 {k:.0f} ms (hedef < 3000)")
    info = f"; Binance kapanış gecikmesi P95 {x:.0f} ms" if x is not None else ""
    if bad:
        return _c("karar gecikmesi", "WARN", "; ".join(bad) + info, v)
    return _c("karar gecikmesi", "OK", f"paket->karar P95 {a} ms, kapanış mesajı->karar P95 {k} ms" + info, v)


def loop(summary: dict) -> dict:
    p = _p95(summary.get("loop_lag"))
    gc = (summary.get("gc_gen2_pause") or {}).get("max_ms")
    if p is None:
        return _c("olay döngüsü", "UNKNOWN", "ölçüm yok")
    v = {"loop_lag_p95_ms": p, "gc_gen2_max_ms": gc, "lag_over_500ms": summary.get("loop_lag_over_500ms")}
    if p >= 500 or (gc is not None and gc >= 1000):
        return _c("olay döngüsü", "WARN", f"gecikme P95 {p:.0f} ms, en uzun GC {gc} ms", v)
    return _c("olay döngüsü", "OK", f"gecikme P95 {p:.0f} ms, en uzun GC {gc} ms", v)


def readiness(summary: dict, n_symbols: int) -> dict:
    nr, bh = summary.get("not_ready_symbols") or [], summary.get("behind_symbols") or []
    v = {"not_ready": nr[:20], "behind": bh[:20], "symbols": n_symbols}
    if nr or bh:
        return _c("sembol verisi", "WARN", f"{len(nr)} hazır değil, {len(bh)} geride (toplam {n_symbols})", v)
    return _c("sembol verisi", "OK", f"{n_symbols} sembol hazır", v)


def reconcile(rc: dict | None) -> dict:
    if not rc or rc.get("match_ratio") is None:
        return _c("işlem mutabakatı", "UNKNOWN", "henüz karşılaştırılan bar yok")
    done = rc["MATCH"] + rc["MISMATCH"]
    v = {"match_ratio": rc["match_ratio"], "bars": done, "mismatch": rc["MISMATCH"]}
    if done < MIN_RECON_BARS:
        return _c("işlem mutabakatı", "UNKNOWN", f"az bar ({done} < {MIN_RECON_BARS}); oran {rc['match_ratio']}", v)
    if rc["match_ratio"] < 0.999:
        return _c("işlem mutabakatı", "WARN", f"MATCH %{rc['match_ratio'] * 100:.2f} (hedef >= %99,9)", v)
    return _c("işlem mutabakatı", "OK", f"MATCH %{rc['match_ratio'] * 100:.2f} ({done} bar)", v)


def bus(bv: dict | None) -> dict:
    if not bv:
        return _c("veri yolu (EventBus)", "UNKNOWN", "yok")
    err = {s["name"]: s["errors"] for s in bv["subscribers"] if s["errors"]}
    hw = [s["name"] for s in bv["subscribers"] if s["high_water_hits"]]
    v = {"published": bv["published"], "errors": err, "high_water": hw}
    if err or hw:
        return _c("veri yolu (EventBus)", "WARN", f"abone hatası {err or '-'}; dolan kuyruk {hw or '-'}", v)
    return _c("veri yolu (EventBus)", "OK", f"{bv['published']} kayıt, {len(bv['subscribers'])} abone, hata yok", v)


def workers(wv) -> dict:
    """DATA-011 veri işçileri: hepsi canlı mı, yeniden başlayan var mı, her birinin çekirdek kullanımı."""
    if not wv:
        return _c("veri işçileri", "UNKNOWN", "tek motor (data_workers 0)")
    dead = [w["worker"] for w in wv if not w.get("alive")]
    rs = sum(int(w.get("restarts") or 0) for w in wv)
    to = sum(int(w.get("reply_timeouts") or 0) for w in wv)
    v = {"workers": len(wv), "dead": dead, "restarts": rs, "reply_timeouts": to,
         "rss_mb": [(w.get("heartbeat") or {}).get("rss_mb") for w in wv]}
    if dead:
        return _c("veri işçileri", "FAIL", f"çalışmayan işçi: {dead}", v)
    if rs or to:
        return _c("veri işçileri", "WARN", f"{len(wv)} işçi; yeniden başlama {rs}, yanıt zaman aşımı {to}", v)
    return _c("veri işçileri", "OK", f"{len(wv)} işçi çalışıyor", v)


def disks(paths: dict) -> list[dict]:
    out = []
    for label, p in paths.items():
        if not p:
            continue
        if not os.path.isdir(p):
            # yedek USB disk takılı/uyanık değil olabilir: canlı yol buna bağlı değil -> uyarı
            out.append(_c(f"disk: {label}", "WARN" if label != "canlı veri" else "FAIL", f"klasör yok: {p}"))
            continue
        free = shutil.disk_usage(p).free / 1e9
        st = "FAIL" if free < DISK_FAIL_GB else "WARN" if free < DISK_WARN_GB else "OK"
        out.append(_c(f"disk: {label}", st, f"{free:.0f} GB boş ({p})", {"free_gb": round(free, 1), "path": p}))
    return out


def memory() -> dict:
    try:
        import psutil
    except ImportError:
        return _c("bellek (canlı süreçler)", "UNKNOWN", "psutil kurulu değil")
    try:
        me = psutil.Process()
        procs = [me] + me.children(recursive=True)
        mb = sum(p.memory_info().rss for p in procs if p.is_running()) / 2**20
    except Exception as e:                            # noqa: BLE001 - a process may exit while we read it
        return _c("bellek (canlı süreçler)", "UNKNOWN", f"okunamadı: {type(e).__name__}")
    v = {"rss_mb": round(mb), "processes": len(procs), "budget_mb": LIVE_RAM_BUDGET_MB}
    st = "WARN" if mb > LIVE_RAM_BUDGET_MB else "OK"
    return _c("bellek (canlı süreçler)", st, f"{mb:.0f} MB / bütçe {LIVE_RAM_BUDGET_MB} MB ({len(procs)} süreç)", v)


def health(metrics: dict, eng, cfg) -> dict:
    st = getattr(cfg, "storage", None)
    checks = [clock(eng, cfg.clock.max_skew_ms), connections(metrics.get("websocket") or []),
              latency(metrics.get("latency") or {}), loop(metrics.get("summary") or {}),
              readiness(metrics.get("summary") or {}, (metrics.get("coverage") or {}).get("symbols", 0)),
              reconcile(metrics.get("trade_reconcile")), bus(metrics.get("eventbus")), memory(),
              workers(metrics.get("data_workers"))]
    checks += disks({"canlı veri": getattr(st, "dir", None), "soğuk arşiv": getattr(st, "raw_cold_dir", None),
                     "yedek": getattr(st, "backup_dir", None)})
    worst = max(checks, key=lambda c: ORDER[c["state"]])["state"] if checks else "UNKNOWN"
    state = {"OK": "OK", "UNKNOWN": "OK", "WARN": "WARN", "FAIL": "FAIL"}[worst]
    return {"state": state, "checks": checks,
            "note": "Salt okunur. UNKNOWN = ölçülmedi (0 sayılmaz). Eşikler: DATA-001/007 kabul ölçütleri, MQTP_DONANIM bütçesi."}
