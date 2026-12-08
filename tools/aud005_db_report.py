"""MQTP AUD-005: veritabanı raporu (SALT OKUNUR; bot açıkken de çalışır, hiçbir şeyi silmez/değiştirmez).

1) risk.db  : son N gündeki risk kararları -> karar x gerekçe sayıları (gün ve sembol kırılımı);
              ACCOUNT_STATE_UNKNOWN reddinde hangi pozisyonun fiyatı eksikti (equity_components.missing_prices),
              DATA_NOT_READY reddinde taze bid/ask yok mu.
2) news.db  : tablo başına satır sayısı, gövde boyutu, N günden eski satır -> saklama kararı için.

Kullanım (tradebot klasörü dışında):  python aud005_db_report.py --data tradebot\\data [--days 7]
Çıktı: MQTP_AUD005_DB_<tarih>.json  -> Claude'a gönder.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import time
from collections import Counter, defaultdict
from pathlib import Path

VERSION = "1.0.0"
DAY_MS = 86_400_000
NEWS_TABLES = {  # tablo -> (zaman sütunu, gövde sütunu)
    "contexts": ("cutoff_ms", "body"), "source_checks": ("ms", "detail"), "fetches": ("recv_ms", "detail"),
    "item_versions": ("available_ms", "body"), "event_versions": ("available_ms", "body"),
    "analyses": ("recv_ms", "body"), "items": ("first_seen_ms", None), "source_state": (None, "body"),
}


def _ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=10)


def risk_report(db: Path, days: int, now: int) -> dict:
    if not db.exists():
        return {"error": f"yok: {db}"}
    con = _ro(db)
    rows = con.execute("SELECT body FROM records WHERE kind='decision' AND at_ms>=?", (now - days * DAY_MS,)).fetchall()
    con.close()
    by_dec, by_reason, by_day, by_sym = Counter(), Counter(), defaultdict(Counter), defaultdict(Counter)
    missing_px, quote_missing, samples = Counter(), Counter(), []
    for (body,) in rows:
        try:
            d = json.loads(body)
        except ValueError:
            continue
        dec, rs = d.get("decision"), d.get("reason_codes") or []
        by_dec[dec] += 1
        for r in rs or ["-"]:
            by_reason[(dec, r)] += 1
            by_day[d.get("istanbul_day")][f"{dec}:{r}"] += 1
            by_sym[d.get("symbol")][f"{dec}:{r}"] += 1
        if "ACCOUNT_STATE_UNKNOWN" in rs:
            comp = d.get("equity_components") or {}
            for s in comp.get("missing_prices") or [comp.get("missing") or "?"]:
                missing_px[s] += 1
            if len(samples) < 10:
                samples.append({"at_utc": d.get("at_utc"), "symbol": d.get("symbol"), "owner": d.get("owner_strategy"),
                                "reasons": rs, "missing_prices": comp.get("missing_prices"),
                                "missing": comp.get("missing"), "quote": d.get("quote")})
        if "DATA_NOT_READY" in rs and d.get("quote"):
            quote_missing[d.get("symbol")] += 1
    return {"decisions": len(rows), "by_decision": dict(by_dec),
            "by_reason": [{"decision": k[0], "reason": k[1], "n": v} for k, v in by_reason.most_common()],
            "by_day": {k: dict(v) for k, v in sorted(by_day.items(), key=lambda kv: str(kv[0]))},
            "by_symbol": {k: dict(v) for k, v in sorted(by_sym.items(), key=lambda kv: str(kv[0]))},
            "account_unknown_missing_prices": dict(missing_px.most_common()),
            "data_not_ready_no_quote_by_symbol": dict(quote_missing), "account_unknown_samples": samples}


def news_report(db: Path, days: int, now: int) -> dict:
    if not db.exists():
        return {"error": f"yok: {db}"}
    con = _ro(db)
    out = {"file_mb": round(db.stat().st_size / 1e6, 1)}
    have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    tables = {}
    for t, (tcol, bcol) in NEWS_TABLES.items():
        if t not in have:
            continue
        e = {"rows": con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]}
        if bcol:
            e["body_mb"] = round((con.execute(f"SELECT COALESCE(SUM(LENGTH({bcol})),0) FROM {t}").fetchone()[0]) / 1e6, 1)
        if tcol:
            e[f"older_than_{days}d"] = con.execute(f"SELECT COUNT(*) FROM {t} WHERE {tcol}<?",
                                                   (now - days * DAY_MS,)).fetchone()[0]
            lo, hi = con.execute(f"SELECT MIN({tcol}), MAX({tcol}) FROM {t}").fetchone()
            e["span_days"] = round((hi - lo) / DAY_MS, 1) if lo and hi else None
        tables[t] = e
    out["tables"] = tables
    con.close()
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="data")
    ap.add_argument("--days", type=int, default=7, help="risk kararları için gün")
    ap.add_argument("--news-days", type=int, default=21, help="news.db 'eski' sınırı (config news.retention_days)")
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    now = int(time.time() * 1000)
    root = Path(a.data)
    res = {"tool": f"tools/aud005_db_report.py {VERSION}", "at": time.strftime("%Y-%m-%d %H:%M:%S %z"),
           "risk": risk_report(root / "risk.db", a.days, now),
           "news": news_report(root / "news.db", a.news_days, now)}
    out = a.out or time.strftime("MQTP_AUD005_DB_%Y%m%d_%H%M.json")
    Path(out).write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str) + "\n", encoding="utf-8")
    r = res["risk"]
    print(f"Yazıldı: {out}  (risk kararı {r.get('decisions')}, news.db {res['news'].get('file_mb')} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
