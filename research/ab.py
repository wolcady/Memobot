"""MQTP RES-005: aynı veri ve koşullarda kontrollü A/B deneyi (backtest; canlı yola dokunmaz).

Kurgu:
  * Veri (mumlar, filtreler, funding) BİR kez yüklenir; bütün kollar aynı nesnelerle koşar.  Veri parmak izi koşudan
    önce ve sonra alınır: bir kol veriyi değiştirdiyse deney DATA_MUTATED olur (sonuç yok).
  * Koşullar (pencere, semboller, sermaye, ücret, kayma, funding, trailing, risk ayarı = `p` + `base_cfg`) ortaktır.
    Kollar yalnız şunlarda ayrışabilir: `active` (açık stratejiler), `entries` (strateji ayarları) ve deneyin ilan
    ettiği `factor_keys` içindeki `p` anahtarları (ör. "trailing").  İlan edilmemiş bir `p` farkı -> INVALID_DESIGN.
  * A/A kontrolü (varsayılan açık): kontrol kolu iki kez koşulur; özsermaye eğrisi ve işlemlerin ekonomik içeriği
    (etiketten türeyen *_id alanları hariç) birebir aynı değilse motor aynı koşulda
    aynı sonucu vermiyor demektir -> NON_DETERMINISTIC (karşılaştırma yapılmaz).
  * Karşılaştırma: kolların günlük getirileri gün anahtarıyla (UTC) eşlenir, RES-003 compare() (durağan bootstrap,
    SPA/StepM).  Ayrıca kol başına backtest metrikleri.  Terfi yok (RES-007 + kullanıcı onayı).
  * Kayıt: experiment_id = veri parmak izi + koşullar + kol tanımları + sürüm özeti; record() JSONL.
"""
from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import os
import time

VERSION = "ab-1.0.0"
STATUSES = ("OK", "INVALID_DESIGN", "DATA_MUTATED", "NON_DETERMINISTIC", "RUN_FAILED", "COMPARE_FAILED")
ARM_KEYS = ("name", "active", "entries", "p_overrides")


def _canon(o):
    if dataclasses.is_dataclass(o) and not isinstance(o, type):
        return {f.name: _canon(getattr(o, f.name)) for f in dataclasses.fields(o)}
    if isinstance(o, dict):
        return {str(k): _canon(v) for k, v in sorted(o.items(), key=lambda kv: str(kv[0]))}
    if isinstance(o, (list, tuple, set, frozenset)):
        seq = sorted(o, key=repr) if isinstance(o, (set, frozenset)) else o
        return [_canon(v) for v in seq]
    if hasattr(o, "__dict__") and not isinstance(o, type):
        return {k: _canon(v) for k, v in sorted(vars(o).items()) if not k.startswith("_")}
    return o


def fingerprint(*objs) -> str:
    h = hashlib.sha256()
    for o in objs:
        h.update(json.dumps(_canon(o), sort_keys=True, default=repr, separators=(",", ":")).encode())
        h.update(b"|")
    return h.hexdigest()[:16]


def daily_returns_keyed(curve, capital) -> dict:
    """curve [(t_ms, özsermaye), ...] -> {"YYYY-MM-DD" (UTC): günlük getiri}.  İlk gün sermayeye göre."""
    by_day = {}
    for t, e in curve or []:
        by_day[time.strftime("%Y-%m-%d", time.gmtime(t / 1000))] = float(e)
    out, prev = {}, float(capital)
    for d in sorted(by_day):
        e = by_day[d]
        if prev > 0:
            out[d] = e / prev - 1.0
        prev = e
    return out


def _arm_ok(arm) -> list[str]:
    err = []
    if not isinstance(arm, dict) or not arm.get("name"):
        return ["kol: name gerekli"]
    for k in arm:
        if k not in ARM_KEYS:
            err.append(f"kol {arm['name']}: bilinmeyen alan {k}")
    if not arm.get("active"):
        err.append(f"kol {arm['name']}: en az bir açık strateji (active)")
    if not isinstance(arm.get("entries"), dict):
        err.append(f"kol {arm['name']}: entries (strateji ayarları) gerekli")
    return err


def diff(a, b, prefix="") -> dict:
    """{yol: [a, b]} yalnız farklı yapraklar (kollar arası ayar farkı kaydı)."""
    out = {}
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b), key=str):
            out.update(diff(a.get(k), b.get(k), f"{prefix}{k}."))
        return out
    if _canon(a) != _canon(b):
        out[prefix.rstrip(".")] = [a, b]
    return out


def _economic(trades) -> list:
    """A/A için işlemlerin ekonomik içeriği: koşu etiketinden türeyen kimlik alanları (*_id, *_ids) hariç."""
    return [{k: v for k, v in (t or {}).items() if not (k.endswith("_id") or k.endswith("_ids"))}
            for t in trades or []]


def _metrics_view(res) -> dict:
    m = res.get("metrics") or {}
    keep = ("trades", "net_return_pct", "max_drawdown_pct", "win_rate", "profit_factor", "expectancy_r",
            "net_pnl", "fees", "funding")
    return {k: m.get(k) for k in keep if k in m}


def run_ab(base_cfg, p, candles, market, filters, funding, arms: list, *, hypothesis: str = "",
           factor_keys=(), aa_check: bool = True, runner=None, register_code: str | None = None,
           **compare_opts) -> dict:
    """arms[0] kontrol (A), diğerleri varyant.  runner(base_cfg, p, candles, market, filters, funding, active,
    entries, label) -> run_one sonucu; verilmezse backtest.engine.run_one."""
    if runner is None:
        from backtest.engine import run_one as runner
    meta = {"version": VERSION, "hypothesis": hypothesis, "register_code": register_code,
            "factor_keys": list(factor_keys), "promotion": "NONE"}
    errs = []
    if not isinstance(arms, list) or len(arms) < 2:
        errs.append("en az iki kol (kontrol + varyant)")
    else:
        for a in arms:
            errs += _arm_ok(a)
        names = [a.get("name") for a in arms]
        if len(set(names)) != len(names):
            errs.append("kol adları benzersiz olmalı")
        for a in arms:
            bad = [k for k in (a.get("p_overrides") or {}) if k not in factor_keys]
            if bad:
                errs.append(f"kol {a.get('name')}: ilan edilmemiş koşul farkı {bad} (factor_keys'e ekle)")
    if errs:
        return {"status": "INVALID_DESIGN", "errors": errs, **meta}
    ctrl = arms[0]
    data_fp = fingerprint(candles, filters, funding, market)
    cond = {k: v for k, v in p.items() if k not in ("run_id",) and k not in factor_keys}
    cond_fp = fingerprint(cond, base_cfg)
    arms_view = [{"name": a["name"], "active": sorted(a["active"]), "p_overrides": a.get("p_overrides") or {},
                  "entries_fp": fingerprint(a["entries"]),
                  "diff_vs_control": {} if a is ctrl else {
                      **{f"entries.{k}": v for k, v in diff(ctrl["entries"], a["entries"]).items()},
                      **({"active": [sorted(ctrl["active"]), sorted(a["active"])]}
                         if sorted(ctrl["active"]) != sorted(a["active"]) else {}),
                      **{f"p.{k}": v for k, v in diff(ctrl.get("p_overrides") or {},
                                                      a.get("p_overrides") or {}).items()}}}
                 for a in arms]
    exp_id = fingerprint(data_fp, cond_fp, arms_view, hypothesis, VERSION)
    meta.update({"experiment_id": exp_id, "data_fingerprint": data_fp, "conditions_fingerprint": cond_fp,
                 "conditions": cond, "arms": arms_view})

    def one(a, label):
        pp = copy.deepcopy(p)
        pp.update(copy.deepcopy(a.get("p_overrides") or {}))
        pp["run_id"] = f"ab-{exp_id[:8]}"
        return runner(base_cfg, pp, candles, market, filters, funding, set(a["active"]),
                      copy.deepcopy(a["entries"]), label)

    t0 = time.perf_counter()
    results = {}
    try:
        for a in arms:
            results[a["name"]] = one(a, f"ab-{a['name']}")
        aa = one(ctrl, f"ab-{ctrl['name']}-aa") if aa_check else None
    except Exception as e:                                       # noqa: BLE001 - deney hatası raporlanır
        return {"status": "RUN_FAILED", "reason": f"{type(e).__name__}: {e}"[:300], **meta}
    meta["runtime_s"] = round(time.perf_counter() - t0, 3)
    if fingerprint(candles, filters, funding, market) != data_fp:
        return {"status": "DATA_MUTATED", "reason": "bir kol ortak veriyi değiştirdi; sonuç geçersiz", **meta}
    if aa_check:
        same = fingerprint(_economic(results[ctrl["name"]].get("trades")), results[ctrl["name"]].get("curve")) == \
            fingerprint(_economic(aa.get("trades")), aa.get("curve"))
        meta["aa_check"] = {"ran": True, "identical": same}
        if not same:
            return {"status": "NON_DETERMINISTIC", "reason": "kontrol kolu aynı koşulda farklı sonuç verdi", **meta}
    else:
        meta["aa_check"] = {"ran": False}
    cap = float(p["capital"])
    daily = {n: daily_returns_keyed(r.get("curve"), cap) for n, r in results.items()}
    per_arm = {n: {"metrics": _metrics_view(r), "days": len(daily[n]), "trades": len(r.get("trades") or [])}
               for n, r in results.items()}
    from . import champion as C
    cmp_res = C.compare(daily[ctrl["name"]], {a["name"]: daily[a["name"]] for a in arms[1:]},
                        champion_name=ctrl["name"], kind="returns",
                        data_ref=f"ab {exp_id} data {data_fp}", **compare_opts)
    status = "OK" if cmp_res.get("status") == "OK" else "COMPARE_FAILED"
    return {"status": status, **meta, "per_arm": per_arm, "comparison": cmp_res,
            **({"reason": cmp_res.get("reason")} if status != "OK" else {}),
            "note": "backtest A/B; canlıya etkisi yok. Terfi RES-007 + kullanıcı onayı."}


def record(directory: str, result: dict, at_ms: int | None = None) -> str:
    at = at_ms if at_ms is not None else int(time.time() * 1000)
    os.makedirs(directory, exist_ok=True)
    pth = os.path.join(directory, f"ab_{time.strftime('%Y%m%d', time.gmtime(at / 1000))}.jsonl")
    with open(pth, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at_ms": at, **result}, ensure_ascii=False, default=str, separators=(",", ":")) + "\n")
    return pth
