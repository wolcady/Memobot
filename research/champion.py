"""MQTP RES-003: Champion–Challenger karşılaştırması (saf hesap; karar ve terfi YOK).

Ne yapar: bir şampiyonun (mevcut ayar / model / karar kuralı) ve bir ya da daha çok adayın AYNI gözlemlerdeki
performans serilerini (getiri ya da kayıp) eşleştirir ve eşli istatistikle karşılaştırır.

  1. Eşleştirme (aynı veri): seriler anahtarlıdır ({gözlem anahtarı: değer}; anahtar = bar/gün/işlem kimliği).
     Yalnız hepsinde ortak anahtarlar kullanılır; ortak oran `min_coverage`'ın altındaysa NOT_COMPARABLE
     (farklı veri/dönem karşılaştırılmaz).  Anahtarsız liste yalnız `positional=True` ile ve eşit boyda kabul edilir.
  2. Her seri için özet: n, ortalama, std, gözlem başı Sharpe, isabet oranı, toplam.
  3. Her aday için eşli fark d_t = aday_t - şampiyon_t (kayıp serisinde ters): ortalama, durağan blok bootstrap
     güven aralığı (arch.bootstrap.StationaryBootstrap; blok boyu Politis-White `optimal_block_length`).
  4. Çoklu aday düzeltmesi: Hansen SPA p-değerleri (en az bir aday şampiyonu geçiyor mu) ve Romano-Wolf StepM
     (aile hata oranı `alpha` ile şampiyondan üstün adaylar).  Kaynak: bashtage/arch (REPO-018, öneri AL).
  5. Hüküm (bilgi amaçlı): CHALLENGER_BETTER (StepM üstün + GA alt sınırı > 0) · CHAMPION_BETTER (GA üst sınırı < 0)
     · INCONCLUSIVE · IDENTICAL (fark hep 0).  Farkı sabit (varyansı 0) aday SPA/StepM'e girmez (studentize
     edilemez; arch uyarısı): hükmü farkın işaretidir, `constant_difference: true`.  `promotion` her zaman "NONE": terfi / devreden çıkarma RES-007 ve kullanıcı onayıdır.

Çıktı sözleşmesi statlib ile aynı ruhta: status OK değilse sayı yok.  Aynı girdi + aynı ayar + aynı seed -> aynı
sonuç (comparison_id = girdilerin ve ayarların özeti).  `record()` sonucu JSONL'e ekler (çağıran isterse).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import time

VERSION = "champion-1.0.0"
KINDS = ("returns", "loss")                 # returns: büyük iyi · loss: küçük iyi
STATUSES = ("OK", "INSUFFICIENT_SAMPLE", "INVALID_INPUT", "NOT_COMPARABLE", "LIBRARY_MISSING")
VERDICTS = ("CHALLENGER_BETTER", "CHAMPION_BETTER", "INCONCLUSIVE", "IDENTICAL")
DEFAULTS = {"kind": "returns", "min_pairs": 30, "min_coverage": 0.95, "alpha": 0.05, "reps": 2000, "seed": 11,
            "block_size": None, "positional": False}


def _fail(status, reason, **extra) -> dict:
    return {"status": status, "reason": reason, "version": VERSION, "promotion": "NONE", **extra}


def _as_map(name, s, positional, n_ref):
    if isinstance(s, dict):
        return {str(k): v for k, v in s.items()}, None
    if isinstance(s, (list, tuple)) or hasattr(s, "tolist"):
        vals = list(s.tolist() if hasattr(s, "tolist") else s)
        if not positional:
            return None, f"{name}: anahtarsız liste; anahtar ver ya da positional=True"
        if n_ref is not None and len(vals) != n_ref:
            return None, f"{name}: positional karşılaştırmada boylar eşit olmalı ({len(vals)} != {n_ref})"
        return {str(i): v for i, v in enumerate(vals)}, None
    return None, f"{name}: dict ya da liste bekleniyor"


def _summary(x) -> dict:
    import numpy as np
    n = int(x.size)
    sd = float(x.std(ddof=1)) if n > 1 else None
    mu = float(x.mean())
    return {"n": n, "mean": mu, "std": sd, "sharpe_per_obs": (mu / sd) if sd else None,
            "hit_rate": float((x > 0).mean()), "total": float(x.sum()), "median": float(np.median(x))}


def compare(champion, challengers: dict, **opts) -> dict:
    """champion: {anahtar: değer} · challengers: {ad: {anahtar: değer}}.  opts: DEFAULTS anahtarları + data_ref
    (çağıranın veri kimliği, örn. 'BTCUSDT 15m 2026-11-01..2026-12-01 lake v3') ve champion_name."""
    o = {**DEFAULTS, **{k: v for k, v in opts.items() if k in DEFAULTS}}
    meta = {"data_ref": opts.get("data_ref"), "champion_name": opts.get("champion_name") or "champion"}
    if o["kind"] not in KINDS:
        return _fail("INVALID_INPUT", f"kind {KINDS} olmalı", **meta)
    if not isinstance(challengers, dict) or not challengers:
        return _fail("INVALID_INPUT", "en az bir aday gerekir", **meta)
    if meta["champion_name"] in challengers:
        return _fail("INVALID_INPUT", "aday adı şampiyon adıyla aynı olamaz", **meta)
    try:
        import numpy as np
        from arch import __version__ as arch_version
        from arch.bootstrap import SPA, StationaryBootstrap, StepM, optimal_block_length
    except ImportError as e:
        return _fail("LIBRARY_MISSING", f"arch kurulu değil ({e.name}); pip install arch", **meta)

    ref_len = len(champion) if not isinstance(champion, dict) and hasattr(champion, "__len__") else None
    cmap, err = _as_map(meta["champion_name"], champion, o["positional"], None)
    if err:
        return _fail("INVALID_INPUT", err, **meta)
    names = sorted(challengers)
    maps = {}
    for nm in names:
        m, err = _as_map(nm, challengers[nm], o["positional"], ref_len)
        if err:
            return _fail("INVALID_INPUT", err, **meta)
        maps[nm] = m
    keys = set(cmap)
    for m in maps.values():
        keys &= set(m)
    union = set(cmap).union(*[set(m) for m in maps.values()])
    coverage = len(keys) / len(union) if union else 0.0
    align = {"n_champion": len(cmap), "n_challengers": {nm: len(maps[nm]) for nm in names},
             "n_aligned": len(keys), "n_union": len(union), "coverage": coverage}
    if coverage < o["min_coverage"]:
        return _fail("NOT_COMPARABLE", f"ortak gözlem oranı {coverage:.3f} < {o['min_coverage']} - aynı veri değil",
                     alignment=align, **meta)
    if len(keys) < o["min_pairs"]:
        return _fail("INSUFFICIENT_SAMPLE", f"eşli gözlem {len(keys)} < {o['min_pairs']}", alignment=align, **meta)
    order = sorted(keys)
    try:
        champ = np.array([float(cmap[k]) for k in order])
        chal = np.column_stack([[float(maps[nm][k]) for k in order] for nm in names])
    except (TypeError, ValueError):
        return _fail("INVALID_INPUT", "sayı olmayan değer", alignment=align, **meta)
    if not (np.isfinite(champ).all() and np.isfinite(chal).all()):
        return _fail("INVALID_INPUT", "NaN/sonsuz değer", alignment=align, **meta)

    sign = 1.0 if o["kind"] == "returns" else -1.0          # d > 0 = aday daha iyi
    diff = sign * (chal - champ[:, None])
    const = [j for j in range(len(names)) if float(diff[:, j].std()) <= 1e-15 * max(1.0, float(abs(diff[:, j]).max()))]
    var = [j for j in range(len(names)) if j not in const]
    if o["block_size"]:
        block = int(o["block_size"])
    elif var:                                                # sabit farkta blok boyu tanımsız (0/0): yalnız değişkenler
        bl = optimal_block_length(diff[:, var]).loc[:, "stationary"].to_numpy()
        block = max(1, int(math.ceil(float(np.nanmax(bl)) if np.isfinite(bl).any() else 1.0)))
    else:
        block = 1
    losses_b = -sign * champ                                 # arch: kayıp, küçük iyi
    superior, pv = set(), None
    if var:
        losses_m = -sign * chal[:, var]
        spa = SPA(losses_b, losses_m, block_size=block, reps=int(o["reps"]), seed=np.random.default_rng(int(o["seed"])))
        spa.compute()
        pv = {k: float(v) for k, v in spa.pvalues.to_dict().items()}
        stepm = StepM(losses_b, losses_m, size=float(o["alpha"]), block_size=block, reps=int(o["reps"]),
                      seed=np.random.default_rng(int(o["seed"]) + 1))
        stepm.compute()
        superior = {names[var[int(i)]] for i in stepm.superior_models}

    pair = {}
    for j, nm in enumerate(names):
        d = diff[:, j]
        if j in const:
            m0 = float(d.mean())
            pair[nm] = {"mean_diff": m0, "ci": [m0, m0], "ci_level": 1 - float(o["alpha"]),
                        "win_share": float((d > 0).mean()), "stepm_superior": False, "constant_difference": True,
                        "verdict": "IDENTICAL" if m0 == 0 else ("CHALLENGER_BETTER" if m0 > 0 else "CHAMPION_BETTER"),
                        "summary": _summary(chal[:, j])}
            continue
        bs = StationaryBootstrap(block, d, seed=np.random.default_rng(int(o["seed"]) + 2 + j))
        lo, hi = bs.conf_int(lambda x: x.mean(axis=0), reps=int(o["reps"]), size=1 - float(o["alpha"]),
                             method="percentile")[:, 0]
        lo, hi = float(lo), float(hi)
        if nm in superior and lo > 0:
            verdict = "CHALLENGER_BETTER"
        elif hi < 0:
            verdict = "CHAMPION_BETTER"
        else:
            verdict = "INCONCLUSIVE"
        pair[nm] = {"mean_diff": float(d.mean()), "ci": [lo, hi], "ci_level": 1 - float(o["alpha"]),
                    "win_share": float((d > 0).mean()), "stepm_superior": nm in superior,
                    "constant_difference": False, "verdict": verdict,
                    "summary": _summary(chal[:, j])}
    cid = hashlib.sha256(json.dumps({"c": [cmap[k] for k in order], "m": {nm: [maps[nm][k] for k in order]
                                    for nm in names}, "k": order, "o": o, "v": VERSION},
                                    sort_keys=True, default=str).encode()).hexdigest()[:16]
    return {"status": "OK", "version": VERSION, "comparison_id": cid, "kind": o["kind"], **meta,
            "options": o, "block_size": block, "alignment": align,
            "champion": _summary(champ), "challengers": pair,
            "spa_pvalues": pv, "any_challenger_better": (pv is not None and pv["consistent"] < float(o["alpha"])) or any(
                pair[names[j]]["verdict"] == "CHALLENGER_BETTER" for j in const),
            "stepm_superior": sorted(superior), "best_challenger": max(names, key=lambda n: pair[n]["mean_diff"]),
            "promotion": "NONE",
            "note": "bilgi amaçlı; terfi/devreden çıkarma RES-007 akışı ve kullanıcı onayıyla",
            "library": {"arch": arch_version}}


def record(directory: str, result: dict, at_ms: int | None = None) -> str:
    """Sonucu {directory}/comparisons_YYYYMMDD.jsonl dosyasına ekler (UTC); yolu döner."""
    at = at_ms if at_ms is not None else int(time.time() * 1000)
    os.makedirs(directory, exist_ok=True)
    p = os.path.join(directory, f"comparisons_{time.strftime('%Y%m%d', time.gmtime(at / 1000))}.jsonl")
    with open(p, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at_ms": at, **result}, ensure_ascii=False, default=str, separators=(",", ":")) + "\n")
    return p
