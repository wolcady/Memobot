"""Kabul kapıları: bir optimizasyon sonucundaki en iyi aday, mevcut ayarın yerine geçmeye LAYIK mı?

Hepsi aynı anda sağlanmalı (biri bile kalırsa REDDEDİLİR, neden yazılır):
  1. DSR (çok deneme düzeltmeli Sharpe güveni)            >= min_dsr
  2. PBO (aşırı uyum olasılığı)                           <= max_pbo
  3. Dilim tutarlılığı                                   >= min_consistency
  4. İşlem sayısı (optimizasyon dönemi)                   >= min_trades
  5. Optimizasyon döneminde mevcut ayardan iyi (Sharpe)   aday > mevcut + min_sharpe_gain
  6. Görülmemiş son dönemde (holdout) mevcut ayardan kötü değil: net getiri ve Sharpe
  7. Holdout'ta en az min_holdout_trades işlem
Eşikler data/tuning/gates.json ile değiştirilebilir.  Bu modül hiçbir şey yazmaz; yalnızca karar verir."""
from __future__ import annotations

DEFAULTS = {"min_dsr": 0.95, "max_pbo": 0.5, "min_consistency": 0.75, "min_trades": 30, "min_sharpe_gain": 0.1,
            "min_holdout_trades": 3}
LIMITS = {"min_dsr": (0.0, 1.0), "max_pbo": (0.0, 1.0), "min_consistency": (0.0, 1.0), "min_trades": (1, 10_000),
          "min_sharpe_gain": (0.0, 10.0), "min_holdout_trades": (0, 1000)}


def validate_gates(raw) -> tuple[dict | None, list[str]]:
    if not isinstance(raw, dict):
        return None, ["JSON nesnesi bekleniyor"]
    out, err = dict(DEFAULTS), []
    for k, v in raw.items():
        if k not in DEFAULTS:
            err.append(f"bilinmeyen eşik: {k}")
            continue
        lo, hi = LIMITS[k]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            err.append(f"{k}: {lo}-{hi} arası sayı")
            continue
        out[k] = int(v) if isinstance(DEFAULTS[k], int) else float(v)
    return (None, err) if err else (out, [])


def _num(x):
    return None if x is None else float(x)


def param_diff(old: dict, new: dict) -> dict:
    """{param: [eski, yeni]} yalnızca değişenler."""
    keys = sorted(set(old or {}) | set(new or {}))
    return {k: [(old or {}).get(k), (new or {}).get(k)] for k in keys if (old or {}).get(k) != (new or {}).get(k)}


def evaluate(res: dict, gates: dict | None = None) -> dict:
    """res: bir stratejinin optimizasyon sonucu (summarize + bulut 'baseline'/'holdout').
    Döner: {status: PASSED|REJECTED|NO_DATA, checks: [...], reasons: [...], candidate: {...}|None}."""
    g = {**DEFAULTS, **(gates or {})}
    if not isinstance(res, dict) or res.get("error") or not res.get("best"):
        why = (res or {}).get("error") or ((res or {}).get("diagnostics") or {}).get("reason") or "aday yok"
        return {"status": "NO_DATA", "checks": [], "reasons": [str(why)], "candidate": None}
    best = res["best"][0]
    base = res.get("baseline") or {}
    hold = res.get("holdout") or None
    pbo = res.get("pbo") or {}
    dsr = best.get("dsr") or {}
    cons = (best.get("fold_consistency") or {}).get("consistency")
    m = best.get("metrics") or {}
    qs = best.get("quantstats") or {}
    sh = qs.get("sharpe") if qs.get("status") == "OK" else None
    b_in = base.get("in_sample") or {}
    checks = []

    def chk(name, ok, value, threshold, label):
        checks.append({"name": name, "ok": bool(ok), "value": value, "threshold": threshold, "label": label})

    d = dsr.get("dsr") if dsr.get("status") == "OK" else None
    chk("dsr", d is not None and d >= g["min_dsr"], d, g["min_dsr"], "DSR (çok deneme düzeltmeli güven)")
    p = pbo.get("pbo") if pbo.get("status") == "OK" else None
    chk("pbo", p is not None and p <= g["max_pbo"], p, g["max_pbo"], "PBO (aşırı uyum olasılığı)")
    chk("consistency", cons is not None and cons >= g["min_consistency"], cons, g["min_consistency"],
        "dilim tutarlılığı")
    chk("trades", (m.get("trades") or 0) >= g["min_trades"], m.get("trades"), g["min_trades"], "işlem sayısı")
    bsh = b_in.get("sharpe")
    if b_in.get("error") or not b_in:
        chk("beats_baseline", False, sh, None, "mevcut ayar optimizasyon döneminde ölçülemedi")
    else:
        chk("beats_baseline", sh is not None and (bsh is None or sh >= bsh + g["min_sharpe_gain"]), sh,
            None if bsh is None else round(bsh + g["min_sharpe_gain"], 4), "optimizasyon döneminde mevcut ayardan iyi")
    hc = None
    if hold:
        hc = next((c for c in hold.get("candidates") or [] if c.get("rank") == best.get("rank")), None)
    hb = base.get("holdout") or {}
    if not hold or hc is None or hc.get("error") or hb.get("error") or not hb:
        chk("holdout", False, None, None, "görülmemiş son dönem testi yok / ölçülemedi")
    else:
        hm, bm = hc.get("metrics") or {}, hb.get("metrics") or {}
        ret_ok = _num(hm.get("net_return_pct")) is not None and \
            _num(hm.get("net_return_pct")) >= (_num(bm.get("net_return_pct")) or 0.0)
        hsh, bhs = hc.get("sharpe"), hb.get("sharpe")
        sh_ok = hsh is not None and (bhs is None or hsh >= bhs)
        chk("holdout_return", ret_ok, hm.get("net_return_pct"), bm.get("net_return_pct"),
            f"görülmemiş {hold.get('days')} günde net getiri ≥ mevcut ayar")
        chk("holdout_sharpe", sh_ok, hsh, bhs, "görülmemiş dönemde Sharpe ≥ mevcut ayar")
        chk("holdout_trades", (hm.get("trades") or 0) >= g["min_holdout_trades"], hm.get("trades"),
            g["min_holdout_trades"], "görülmemiş dönemde işlem sayısı")
    failed = [c for c in checks if not c["ok"]]
    cand = {"rank": best.get("rank"), "params": best.get("params"), "metrics": m, "sharpe": sh, "dsr": d, "pbo": p,
            "consistency": cons, "verdict": best.get("verdict"),
            "diff": param_diff(base.get("params") or {}, best.get("params") or {}),
            "baseline_params": base.get("params"), "baseline_in_sample": b_in, "holdout": hc,
            "baseline_holdout": hb if hold else None, "holdout_window": None if not hold else
            {"start": hold.get("start"), "end": hold.get("end"), "days": hold.get("days")}}
    if not cand["diff"]:
        return {"status": "REJECTED", "checks": checks, "reasons": ["en iyi aday zaten mevcut ayar"], "candidate": cand}
    return {"status": "REJECTED" if failed else "PASSED", "checks": checks,
            "reasons": [c["label"] for c in failed], "candidate": cand}
