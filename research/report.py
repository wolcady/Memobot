"""MQTP RES-008: araştırma özeti (panel + günlük rapor bölümü).  Yalnız OKUR; hiçbir şeyi değiştirmez.

Kaynaklar (hepsi {data}/research altında ya da StatEngine'de; yoksa bölüm "kayıt yok" der, tahmin etmez):
  shadow/shadow_summary.json        RES-004 gölge politikaları (tools/res_shadow.py)
  families/families_*.json          RES-006 model aileleri (en yenisi; tools/res_families.py)
  ab/ab_*.jsonl                     RES-005 A/B deneyleri (son N)
  lifecycle/lifecycle_history.jsonl RES-007 yaşam döngüsü (durum sayıları, sıradaki doğrulanmamış değişiklik, bütünlük)
  StatEngine                        config_version, emekli modeller, son sürümler, çalıştırma kaydı durumu
Her bölüm ayrı try: biri bozuksa diğerleri yine gelir (status ERROR + neden).
"""
from __future__ import annotations

import glob
import json
import os

VERSION = "research-report-1.0.0"
AB_LAST = 10


def _safe(fn):
    try:
        return fn()
    except Exception as e:                                       # noqa: BLE001 - rapor bölümü asla düşmez
        return {"status": "ERROR", "reason": f"{type(e).__name__}: {e}"[:300]}


def _latest(pattern):
    files = sorted(glob.glob(pattern))
    return files[-1] if files else None


def _shadow(rdir):
    p = os.path.join(rdir, "shadow", "shadow_summary.json")
    if not os.path.exists(p):
        return {"status": "NO_RECORD", "reason": "gölge koşusu henüz yok (python -m tools.res_shadow)"}
    with open(p, encoding="utf-8") as fh:
        s = json.load(fh)
    return {"status": "OK", **s}


def _families(rdir):
    p = _latest(os.path.join(rdir, "families", "families_*.json"))
    if not p:
        return {"status": "NO_RECORD", "reason": "aile koşusu henüz yok (python -m tools.res_families --lake ...)"}
    with open(p, encoding="utf-8") as fh:
        d = json.load(fh)
    return {"status": "OK", "file": os.path.basename(p), "meta": d.get("meta"),
            "recommendations": [{k: r.get(k) for k in ("family", "members", "label", "detail")}
                                for r in d.get("recommendations") or []]}


def _ab(rdir, n=AB_LAST):
    rows = []
    for p in sorted(glob.glob(os.path.join(rdir, "ab", "ab_*.jsonl"))):
        with open(p, encoding="utf-8") as fh:
            rows += [json.loads(x) for x in fh if x.strip()]
    if not rows:
        return {"status": "NO_RECORD", "reason": "A/B deneyi kaydı yok"}
    out = []
    for r in rows[-n:]:
        ch = ((r.get("comparison") or {}).get("challengers") or {})
        out.append({"at_ms": r.get("at_ms"), "experiment_id": r.get("experiment_id"), "status": r.get("status"),
                    "hypothesis": r.get("hypothesis"), "arms": [a.get("name") for a in r.get("arms") or []],
                    "verdicts": {k: v.get("verdict") for k, v in ch.items()}, "reason": r.get("reason")})
    return {"status": "OK", "total": len(rows), "last": out}


def _lifecycle(rdir):
    from . import lifecycle as L
    d = os.path.join(rdir, "lifecycle")
    if not os.path.exists(os.path.join(d, "lifecycle_history.jsonl")):
        return {"status": "NO_RECORD", "reason": "yaşam döngüsü kaydı yok"}
    v = L.Registry(d).view()
    return {"status": "OK", "by_state": v["by_state"], "unvalidated_live": v["unvalidated_live"],
            "integrity": v["integrity"],
            "items": [{k: x.get(k) for k in ("item_id", "kind", "state", "updated_ms")} for x in v["items"][:20]]}


def _engine(engine):
    if engine is None:
        return {"status": "NO_RECORD", "reason": "istatistik motoru bu süreçte yok"}
    v = engine.view()
    return {"status": "OK", "config_version": v.get("config_version"), "global_enabled": v.get("global_enabled"),
            "enabled": v["summary"]["enabled"], "running": v["summary"]["running"], "retired": v.get("retired"),
            "versions": engine.versions(10), "run_log": {k: (v.get("run_log") or {}).get(k) for k in
                                                         ("enabled", "files", "today_bytes", "written", "errors")}}


def summary(data_dir: str | None, engine=None) -> dict:
    rdir = os.path.join(data_dir, "research") if data_dir else None
    none = {"status": "NO_RECORD", "reason": "veri klasörü yok"}
    return {"version": VERSION,
            "shadow": _safe(lambda: _shadow(rdir)) if rdir else none,
            "families": _safe(lambda: _families(rdir)) if rdir else none,
            "ab": _safe(lambda: _ab(rdir)) if rdir else none,
            "lifecycle": _safe(lambda: _lifecycle(rdir)) if rdir else none,
            "engine": _safe(lambda: _engine(engine)),
            "policy": "Araştırma hiçbir işlem kararını değiştirmez; terfi yalnız kanıt + kullanıcı onayıyla (RES-007)."}


def lines(s: dict | None) -> list:
    """Günlük rapor Markdown bölümü."""
    if not s:
        return []
    L = ["## Araştırma laboratuvarı (RES · gölge/araştırma; işlem kararına girmez)", ""]
    sh = s.get("shadow") or {}
    if sh.get("status") == "OK":
        L.append(f"**Gölge politikalar** ({sh.get('at_utc')}): {sh.get('snapshots')} karar, {sh.get('outcomes')} kapanmış işlem.")
        for n, p in (sh.get("policies") or {}).items():
            c = p.get("counts") or {}
            md = p.get("mean_diff_r")
            L.append(f"- {n}: eşli {c.get('paired')} · {p.get('verdict') or p.get('status')}"
                     + (f" · ortalama R farkı {md:+.3f}" if isinstance(md, (int, float)) else "")
                     + (f" · {p.get('reason')}" if p.get("reason") else ""))
    else:
        L.append(f"**Gölge politikalar:** {sh.get('reason') or sh.get('status')}")
    L.append("")
    fa = s.get("families") or {}
    if fa.get("status") == "OK":
        L.append(f"**Model aileleri** ({fa.get('file')}):")
        for r in fa.get("recommendations") or []:
            if r.get("label") in ("CANDIDATE_REDUNDANT", "CANDIDATE_DOMINATED", "KEEP_ALL"):
                L.append(f"- {r['family']} ({', '.join(r.get('members') or [])}): {r['label']} · {r.get('detail')}")
    else:
        L.append(f"**Model aileleri:** {fa.get('reason') or fa.get('status')}")
    L.append("")
    ab = s.get("ab") or {}
    if ab.get("status") == "OK":
        L.append(f"**A/B deneyleri:** toplam {ab['total']}; son {len(ab['last'])}:")
        for r in ab["last"]:
            L.append(f"- {r['experiment_id']} {r['status']} · {r.get('hypothesis') or ''} · {r.get('verdicts')}")
    else:
        L.append(f"**A/B deneyleri:** {ab.get('reason') or ab.get('status')}")
    L.append("")
    lc = s.get("lifecycle") or {}
    if lc.get("status") == "OK":
        bs = {k: v for k, v in (lc.get("by_state") or {}).items() if v}
        L.append(f"**Yaşam döngüsü:** {bs or 'kalem yok'} · canlıya aday (doğrulanmamış): "
                 f"{lc.get('unvalidated_live') or 'yok'} · kayıt bütünlüğü "
                 f"{'sağlam' if (lc.get('integrity') or {}).get('ok') else 'BOZUK'}")
    else:
        L.append(f"**Yaşam döngüsü:** {lc.get('reason') or lc.get('status')}")
    en = s.get("engine") or {}
    if en.get("status") == "OK":
        L.append(f"**İstatistik motoru:** ayar sürümü {str(en.get('config_version'))[:12]} · açık {en.get('enabled')} · "
                 f"çalışan {en.get('running')} · emekli {en.get('retired') or 'yok'} · çalıştırma kaydı "
                 f"{'açık' if (en.get('run_log') or {}).get('enabled') else 'kapalı'}")
    L += ["", f"_{s.get('policy')}_", ""]
    return L


def run_daily_shadow(data_dir: str, since_days: int = 90, reps: int = 1000, now_ms: int | None = None) -> dict:
    """Günlük gölge koşusu (rapor üretiminden önce; research.daily_shadow açıksa).  Salt-okunur yükleyici."""
    import sys
    import time
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from tools import res_shadow as T
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    return T.run(data_dir, os.path.join(data_dir, "research", "shadow"), now - since_days * 86_400_000, reps=reps)
