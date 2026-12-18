"""MQTP RES-006: model aileleri - belge (statik) ve gerçek veride kanıt.

  python -m tools.res_families --static
      MQTP_MODEL_FAMILIES.md'yi kayıt + envanterden üretir (veri gerekmez; CI güncelliğini denetler).
  python -m tools.res_families --lake G:\\BotArchive\\Kripto\\lake --symbols BTCUSDT,ETHUSDT --interval 15m
                               --start 2025-01-01 --end 2026-12-01 [--out data/research/families]
      Gölden (Parquet, DuckDB: bellek ≤ 2 GB, 4 iş parçacığı) kapanışları okur, research.families.evaluate,
      çıktı: families_YYYYMMDD_HHMM.json + .md.  Bot çalışırken güvenli (yalnız göl dosyalarını okur).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOC = "MQTP_MODEL_FAMILIES.md"
LABEL_TR = {"KEEP_ALL": "hepsi kalsın", "CANDIDATE_REDUNDANT": "mükerrer adayı", "CANDIDATE_DOMINATED": "geride kalan var",
            "NEED_TARGET": "hedef gerekli", "STRUCTURAL": "yapısal (tamamlayıcı)", "NEED_DATA": "gerçek veri bekleniyor"}


def render(static: list, recs: list, evidence: dict | None = None, title_note: str = "") -> str:
    by = {r["family"]: r for r in recs}
    L = ["# MQTP model aileleri (RES-006; üretilir: `python -m tools.res_families`)", ""]
    if title_note:
        L += [title_note, ""]
    L += ["35 model 15 ailede. Öneri **karar değildir**: model silinmez/kapatılmaz; karar kullanıcıyla (RES-007).",
          "Kanıt türleri: tahmin (kayıp + Model Confidence Set), mükerrerlik (çıktı sıra korelasyonu), yapısal, hedef gerekli.",
          "", "| Aile | Modeller | Kanıt | Öneri | Not |", "|---|---|---|---|---|"]
    for f in static:
        r = by[f["family"]]
        ms = ", ".join(m["model_id"] for m in f["members"])
        L.append(f"| {f['family']} | {ms} | {f['evidence']} | {LABEL_TR[r['label']]} | {r['detail']} |")
    L += ["", "## Kullanım (envanter)", "", "| Model | Ad | Maliyet | Doğrudan çağıran | Plan görevi |", "|---|---|---|---|---|"]
    for f in static:
        for m in f["members"]:
            L.append(f"| {m['model_id']} | {m['name'] or '?'} | {m['cost'] or '?'} | "
                     f"{', '.join(m['direct_callers']) or '—'} | {m['plan_task'] or '—'} |")
    if evidence:
        L += ["", "## Kanıt ayrıntısı", "", "```json", json.dumps(
            {k: evidence[k] for k in ("symbols", "settings", "volatility", "covariance", "correlation", "descriptive")
             if k in evidence}, ensure_ascii=False, indent=1, default=str)[:20000], "```"]
    return "\n".join(L).rstrip() + "\n"


def static_doc() -> str:
    sys.path.insert(0, str(ROOT))
    from research import families as F
    from tools.model_inventory import build
    st = F.static_view(build())
    return render(st, F.recommendations(st, None),
                  title_note="Bu belge veri içermez. Tahmin/mükerrerlik ailelerinin kanıtı hedef PC'de gerçek göl verisiyle "
                             "üretilir ve `data/research/families/` altına yazılır:\n\n"
                             "`python -m tools.res_families --lake G:\\BotArchive\\Kripto\\lake --symbols BTCUSDT,ETHUSDT "
                             "--interval 15m --start 2025-01-01 --end 2026-12-01`")


def load_closes(lake: str, symbols: list, interval: str, start_ms: int, end_ms: int) -> dict:
    sys.path.insert(0, str(ROOT))
    from data_agent import lake as LK
    from data_agent.resample import TF_MS
    con = LK.connect(lake)
    raw, source = {}, {}
    try:
        for s in symbols:
            rows = LK.klines(con, lake, s, interval, start_ms, end_ms)
            source[s] = interval
            if not rows and interval != "1m" and interval in TF_MS:
                # gölde yalnız 1m varsa: aralık kapanışı = o aralıktaki son 1m barın kapanışı (bar açılışı aralığa hizalı)
                step = TF_MS[interval]
                agg = {}
                for row in LK.klines(con, lake, s, "1m", start_ms, end_ms):
                    agg[row[0] - row[0] % step] = float(row[5])
                raw[s] = agg
                source[s] = "1m->" + interval
            else:
                raw[s] = {row[0]: float(row[5]) for row in rows}
    finally:
        con.close()
    load_closes.source = source
    common = sorted(set.intersection(*[set(v) for v in raw.values()])) if raw else []
    return {s: [raw[s][t] for t in common] for s in symbols}, len(common)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--static", action="store_true")
    ap.add_argument("--lake")
    ap.add_argument("--symbols", default="BTCUSDT,ETHUSDT")
    ap.add_argument("--interval", default="15m")
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--out", default=os.path.join("data", "research", "families"))
    ap.add_argument("--max-origins", type=int, default=300)
    ap.add_argument("--reps", type=int, default=1000)
    a = ap.parse_args(argv)
    if a.static:
        (ROOT / DOC).write_text(static_doc(), encoding="utf-8")
        print(f"-> {DOC}")
        return 0
    if not (a.lake and a.start and a.end):
        ap.error("--lake, --start, --end gerekli (ya da --static)")
    ms = lambda d: int(datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)  # noqa: E731
    syms = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
    prices, n = load_closes(a.lake, syms, a.interval, ms(a.start), ms(a.end))
    if n < 600:
        print(f"ortak bar {n} < 600: yetersiz veri")
        return 1
    from research import families as F
    from tools.model_inventory import build
    t0 = time.time()
    ev = F.evaluate(prices, max_origins=a.max_origins, reps=a.reps)
    st = F.static_view(build())
    recs = F.recommendations(st, ev)
    stamp = time.strftime("%Y%m%d_%H%M", time.gmtime())
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    meta = {"lake": a.lake, "symbols": syms, "interval": a.interval, "source": getattr(load_closes, "source", None), "start": a.start, "end": a.end, "bars": n,
            "runtime_s": round(time.time() - t0, 1)}
    (out / f"families_{stamp}.json").write_text(json.dumps({"meta": meta, "evidence": ev, "recommendations": recs},
                                                           ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    (out / f"families_{stamp}.md").write_text(render(st, recs, ev, title_note=f"Veri: {json.dumps(meta, ensure_ascii=False)}"),
                                              encoding="utf-8")
    for r in recs:
        print(f"{r['family']}: {LABEL_TR[r['label']]} - {r['detail']}")
    print(f"-> {out / f'families_{stamp}.md'} ({meta['runtime_s']} sn)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
