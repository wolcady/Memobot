"""MQTP DATA-001: REST/WS ve BTC/ETH veri hataları raporu (SALT OKUNUR; bot açıkken de çalışır).

1) reports.db incidents : son N günde sembol başına veri olayı (READY'den çıkış) sayısı, toplam/en uzun süre,
                          neden ve kaynak dağılımı, REST deneme / WS yeniden bağlanma toplamı. BTC/ETH ayrı.
2) reports.db rate_events: 429 / 418 / 5xx olayları (yol ve durum kodu başına).
3) risk.db              : ACCOUNT_STATE_UNKNOWN reddinde eksik fiyatların yaşı (missing_price_age_ms; DATA-001 sonrası).
4) bot açıksa /api/metrics: latency (mum kapanışı -> karar, kuyruk), summary, rest, websocket.

Kullanım (tradebot klasörü dışında):  python data001_report.py --data tradebot\\data [--days 7]
Çıktı: MQTP_DATA001_<tarih>.json  -> Claude'a gönder.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import time
import urllib.request
from collections import Counter, defaultdict
from pathlib import Path

VERSION = "1.4.0"
DAY_MS = 86_400_000
CORE = ("BTCUSDT", "ETHUSDT")


def _ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=10)


def incidents_report(db: Path, days: int, now: int) -> dict:
    if not db.exists():
        return {"error": f"yok: {db}"}
    con = _ro(db)
    inc = con.execute("SELECT symbol, body FROM incidents WHERE start_ms>=?", (now - days * DAY_MS,)).fetchall()
    try:
        rate = con.execute("SELECT path, status FROM rate_events WHERE at_ms>=?", (now - days * DAY_MS,)).fetchall()
    except sqlite3.Error:
        rate = []
    con.close()
    agg = defaultdict(lambda: {"count": 0, "total_s": 0.0, "max_s": 0.0, "open": 0, "rest_retries": 0,
                               "ws_reconnects": 0, "reasons": Counter(), "sources": Counter(), "worst": Counter(),
                               "by_hour_utc": Counter(), "by_day": Counter(), "dur": []})
    samples, hot = defaultdict(list), Counter()
    for sym, body in inc:
        try:
            d = json.loads(body)
        except ValueError:
            continue
        a = agg[sym]
        a["count"] += 1
        dur = (d.get("duration_ms") or 0) / 1000
        a["total_s"] += dur
        a["max_s"] = max(a["max_s"], dur)
        a["open"] += d.get("status") == "OPEN"
        a["rest_retries"] += d.get("rest_retries") or 0
        a["ws_reconnects"] += d.get("ws_reconnects") or 0
        a["reasons"].update(d.get("reasons") or [])
        a["sources"][str(d.get("source"))] += 1
        a["worst"][str(d.get("worst_state"))] += 1
        g = time.gmtime((d.get("start_ms") or 0) / 1000)
        a["by_hour_utc"][g.tm_hour] += 1
        a["by_day"][time.strftime("%m-%d", g)] += 1
        if sym in CORE:
            a["dur"].append(dur)
            hot[(time.strftime("%m-%d %H", g))] += 1
        if sym in CORE and len(samples[sym]) < 10:
            samples[sym].append({k: d.get(k) for k in ("start_ms", "duration_ms", "status", "worst_state",
                                                        "first_reasons", "source", "rest_retries", "ws_reconnects")})
    out = {}
    for sym, a in agg.items():
        out[sym] = {**{k: a[k] for k in ("count", "open", "rest_retries", "ws_reconnects")},
                    "total_s": round(a["total_s"], 1), "max_s": round(a["max_s"], 1),
                    **{k: dict(a[k].most_common(10)) for k in ("reasons", "sources", "worst")},
                    "by_hour_utc": dict(sorted(a["by_hour_utc"].items())),
                    "by_day_utc": dict(sorted(a["by_day"].items()))}
        if a["dur"]:
            v = sorted(a["dur"])
            q = lambda f: round(v[min(len(v) - 1, int(len(v) * f))], 1)
            out[sym]["duration_s"] = {"p50": q(.5), "p90": q(.9), "p99": q(.99), "under_5s": sum(x < 5 for x in v),
                                      "over_60s": sum(x > 60 for x in v), "over_1h": [round(x) for x in v if x > 3600]}
    core = {s: out.get(s, {"count": 0}) for s in CORE}
    others = sorted(((s, v["count"]) for s, v in out.items() if s not in CORE), key=lambda x: -x[1])
    return {"days": days, "core": core, "core_hot_hours_utc": dict(hot.most_common(12)), "core_samples": dict(samples), "others_top": others[:15],
            "others_total": sum(c for _, c in others),
            "rate_events": {f"{p} {s}": n for (p, s), n in Counter(rate).most_common(20)}}


def risk_ages(db: Path, days: int, now: int) -> dict:
    if not db.exists():
        return {"error": f"yok: {db}"}
    con = _ro(db)
    rows = con.execute("SELECT body FROM records WHERE kind='decision' AND at_ms>=?", (now - days * DAY_MS,)).fetchall()
    con.close()
    n, ages, never = 0, defaultdict(list), Counter()
    for (body,) in rows:
        try:
            d = json.loads(body)
        except ValueError:
            continue
        if "ACCOUNT_STATE_UNKNOWN" not in (d.get("reason_codes") or []):
            continue
        n += 1
        comp = d.get("equity_components") or {}
        for sym, age in (comp.get("missing_price_age_ms") or {}).items():
            if age is None:
                never[sym] += 1
            else:
                ages[sym].append(age)
    return {"account_state_unknown": n, "never_priced": dict(never),
            "age_ms": {s: {"n": len(v), "max": max(v), "min": min(v)} for s, v in ages.items()}}


def live_metrics(url: str) -> dict:
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/api/metrics", timeout=30) as r:
            m = json.loads(r.read().decode("utf-8"))
    except Exception as e:                      # bot kapalı olabilir
        return {"error": str(e)[:200]}
    from reports.diagnostic import acceptance_subset
    out = acceptance_subset(m)
    out["source"] = "api"
    out["ws_disconnect_kinds"] = disconnect_kinds(out.get("ws_disconnects") or [])
    try:                                        # DATA-012 sağlık özeti (saat, bellek, işçiler, diskler)
        with urllib.request.urlopen(url.rstrip("/") + "/api/health", timeout=30) as r:
            out["health"] = json.loads(r.read().decode("utf-8"))
    except Exception as e:                      # eski sürüm: uç nokta yok
        out["health"] = {"error": str(e)[:200]}
    return out


def stored_metrics(db: Path, now: int) -> dict:
    """Bot kapalıyken: rapor deposundaki son kabul görüntüsü (5 dk'da bir ve kapanışta yazılır)."""
    if not db.exists():
        return {"error": "reports.db yok"}
    try:
        from reports.store import ReportStore
        st = ReportStore(str(db))
        snap = st.last_accept()
        st.db.close()
    except Exception as e:                      # noqa: BLE001
        return {"error": f"reports.db: {str(e)[:200]}"}
    if snap is None:
        return {"error": "kayıtlı kabul görüntüsü yok (eski sürüm)"}
    snap["source"] = "reports.db"
    snap["age_s"] = round((now - snap["at_ms"]) / 1000, 1)
    snap["covered_s"] = round((snap["at_ms"] - (snap.get("process_started_ms") or snap["at_ms"])) / 1000, 1)
    snap["ws_disconnect_kinds"] = disconnect_kinds(snap.get("ws_disconnects") or [])
    return snap


def disconnect_kinds(downs: list) -> dict:
    """Kopmaları türe göre say: planlı (iptal / 24 sa), protokol (karşı taraf kesti), sessizlik, diğer."""
    c = Counter()
    for d in downs:
        det, stage = str(d.get("detail") or ""), d.get("stage")
        kind = ("planned" if stage == "cancelled" or det.startswith("cancelled") or "proactive" in det
                else "unlabelled(old)" if not det and stage is None
                else "stalled" if stage == "timeout"
                else det.split(":")[-1].strip() or "other")
        c[f"{d.get('conn')}|{kind}"] += 1
    return dict(c.most_common())


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--url", default="http://127.0.0.1:8787")
    ap.add_argument("--no-api", action="store_true")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    now = int(time.time() * 1000)
    d = Path(a.data)
    rep = {"tool": "data001_report", "version": VERSION, "at_ms": now,
           "incidents": incidents_report(d / "reports.db", a.days, now),
           "risk": risk_ages(d / "risk.db", a.days, now),
           "metrics": {"skipped": True} if a.no_api else live_metrics(a.url)}
    if a.no_api or "error" in rep["metrics"]:   # bot kapalı: son kayıtlı kabul görüntüsü
        rep["metrics_stored"] = stored_metrics(d / "reports.db", now)
    out = Path(a.out or f"MQTP_DATA001_{time.strftime('%Y%m%d_%H%M')}.json")
    out.write_text(json.dumps(rep, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(f"yazıldı: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
