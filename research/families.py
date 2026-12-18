"""MQTP RES-006: model aileleri karşılaştırması ve gereksiz model adaylarının ayrıştırılması.

35 model 15 aileye ayrılır (her model tam bir ailede).  Aile başına kanıt türü:
  forecast    aynı hedefi tahmin eden modeller: kayan başlangıçlı (rolling origin) tahmin + kayıp fonksiyonu;
              Model Confidence Set (Hansen-Lunde-Nason 2011, arch.bootstrap.MCS) "en iyiler kümesi" + şampiyona
              karşı eşli karşılaştırma (RES-003).  volatility: QLIKE (Patton 2011) · covariance: Gauss NLL.
  redundancy  aynı şeyi ölçen modeller: aynı serideki başlık çıktılarının Spearman sıra korelasyonu;
              |rho| >= eşik ise ADAY_MUKERRER (sağlamlık farkı için ayrıca bakılır - silme kararı değildir).
  structural  birbirini tamamlayan / zincir (bağımlılık) / farklı soru: veriyle karşılaştırılmaz, gerekçe yazılır.
  need_target karşılaştırma için hedef (etiket, işlem sonucu) gerekir -> ilgili faz görevi.
Bütün model çağrıları StatEngine.run üzerinden (sözleşme; source="research").  Hiçbir model silinmez, kapatılmaz:
çıktı bir rapor ve öneridir; karar kullanıcıyla (RES-007).  Kanıt hedef PC'de gerçek veriyle üretilir
(tools/res_families.py); CI'da sentetik veriyle yalnız düzenek test edilir.
"""
from __future__ import annotations

import math

VERSION = "families-1.0.0"
FAMILIES = [
    {"family": "descriptive", "members": ["SM01", "SM02", "SM03", "SM04"], "evidence": "redundancy",
     "compare": ["SM02", "SM03", "SM04"],
     "why": "SM01 ortalama/std tabanı (SM02 ona bağlı); SM02 z, SM03 sağlam z, SM04 yüzdelik aynı soruyu sorar: "
            "değer dağılımın neresinde"},
    {"family": "trend", "members": ["SM05", "SM06", "SM17"], "evidence": "structural",
     "why": "SM06 (eğim) ve SM17 (beta) SM05 OLS'nin ince sarmalayıcıları; farklı soru (zamana / BTC'ye eğim)"},
    {"family": "correlation", "members": ["SM07", "SM08"], "evidence": "redundancy", "compare": ["SM07", "SM08"],
     "why": "Pearson doğrusal, Spearman sıra ilişkisi; aynı çift üzerinde"},
    {"family": "lead_lag", "members": ["SM09", "SM29", "SM30"], "evidence": "need_target", "task": "STAT-002",
     "why": "çapraz korelasyon, VAR, Granger: öncü-gecikmeli ilişki; değerlendirme hedefi S11 araştırmasında"},
    {"family": "mean_reversion", "members": ["SM10", "SM11", "SM12"], "evidence": "structural",
     "why": "zincir: SM10 Engle-Granger = OLS + SM11 ADF; SM12 yarı ömür farklı soru"},
    {"family": "volatility", "members": ["SM13", "SM14", "SM27"], "evidence": "forecast", "target": "volatility",
     "compare": ["SM13", "SM14", "SM27"], "champion": "SM13",
     "why": "tarihsel, EWMA, GARCH(1,1): bir sonraki h barın gerçekleşen varyansı"},
    {"family": "covariance", "members": ["SM15", "SM16"], "evidence": "forecast", "target": "covariance",
     "compare": ["SM15", "SM16"], "champion": "SM15",
     "why": "örnek ve Ledoit-Wolf kovaryansı: bir sonraki h barın getiri dağılımı"},
    {"family": "regime", "members": ["SM18", "SM28"], "evidence": "need_target", "task": "REG-001",
     "why": "kural tabanlı rejim (etiket) ve HMM (gizli durum olasılığı): çıktılar aynı türde değil; rejimin "
            "faydası strateji sonucuyla ölçülür"},
    {"family": "probability", "members": ["SM19", "SM20", "SM21"], "evidence": "structural",
     "why": "zincir: ham koşullu oran -> Bayes büzme -> güven aralığı"},
    {"family": "calibration", "members": ["SM22", "SM23"], "evidence": "need_target", "task": "PROB-002",
     "why": "lojistik ve izotonik kalibrasyon; hedef işlem sonucu (kâr/zarar) etiketi; SM23 zaten lojistikle "
            "test Brier karşılaştırması verir"},
    {"family": "cross_section", "members": ["SM24"], "evidence": "structural", "why": "tek üye"},
    {"family": "risk_simulation", "members": ["SM25", "SM26"], "evidence": "need_target", "task": "VAL-005",
     "why": "Monte Carlo (sermaye yolu) ve blok bootstrap (ortalama GA): farklı soru; backtest/proof.py kopyaları "
            "(AUD-005 T3) VAL-004/005'te"},
    {"family": "validation", "members": ["SM31", "SM32"], "evidence": "structural",
     "why": "DSR (tek strateji) ve PBO (çoklu konfigürasyon) birbirini tamamlar"},
    {"family": "anomaly", "members": ["SM33", "SM34"], "evidence": "structural",
     "why": "CUSUM (tek seride kalıcı kayma) ve Mahalanobis (çok boyutlu aykırılık): farklı soru"},
    {"family": "portfolio_risk", "members": ["SM35"], "evidence": "structural", "why": "tek üye"},
]
EVIDENCE = ("forecast", "redundancy", "structural", "need_target")
REDUNDANT_RHO = 0.95


def _engine(engine):
    if engine is None:
        from statlib.engine import StatEngine
        engine = StatEngine()
    return engine


def _run(e, mid, *args):
    return e.run(mid, *args, force=True, source="research")


# ------------------------------------------------------------------ forecast: volatility
def vol_forecasts(prices, members=("SM13", "SM14", "SM27"), window=500, horizon=4, step=8, max_origins=300,
                  engine=None) -> dict:
    """Her başlangıçta yalnız o ana kadarki veriyle (prices[:t+1]) bar başı varyans tahmini; gerçekleşen =
    sonraki `horizon` barın log getiri karelerinin ortalaması.  QLIKE = RV/F - ln(RV/F) - 1 (RV tabanı 1e-12)."""
    import numpy as np
    e = _engine(engine)
    p = np.asarray(prices, dtype=float)
    r = np.diff(np.log(p))
    origins = list(range(window, len(r) - horizon, step))[-max_origins:]
    keys, F, RV, fails = [], [], [], {m: 0 for m in members}
    for t in origins:
        hist_p, hist_r = p[t - window: t + 1], r[t - window: t]
        row = []
        for m in members:
            if m == "SM13":
                out = _run(e, m, hist_p)
                v = out.get("headline")
            elif m == "SM14":
                out = _run(e, m, hist_r)
                v = out.get("headline")
            elif m == "SM27":
                out = _run(e, m, hist_r)
                v = out.get("headline")
            else:
                raise ValueError(f"{m} oynaklık ailesinde değil")
            row.append(None if out["status"] != "OK" or v is None or not v > 0 else float(v) ** 2)
        if any(x is None for x in row):
            for m, x in zip(members, row):
                fails[m] += x is None
            continue
        keys.append(str(t))
        F.append(row)
        RV.append(max(float(np.mean(r[t: t + horizon] ** 2)), 1e-12))
    return {"keys": keys, "forecasts": F, "realized": RV, "members": list(members), "fails": fails,
            "origins_tried": len(origins), "loss_name": "QLIKE"}


def qlike(F, RV) -> list:
    out = []
    for row, rv in zip(F, RV):
        out.append([rv / f - math.log(rv / f) - 1.0 for f in row])
    return out


# ------------------------------------------------------------------ forecast: covariance
def cov_forecasts(returns_matrix, members=("SM15", "SM16"), window=240, horizon=4, step=8, max_origins=300,
                  engine=None) -> dict:
    """Kayıp: sonraki `horizon` getiri satırının tahmin kovaryansı altındaki ortalama Gauss negatif log olabilirliği
    (sabit terim hariç): 0.5·(ln det S + xᵀS⁻¹x)."""
    import numpy as np
    e = _engine(engine)
    X = np.asarray(returns_matrix, dtype=float)
    origins = list(range(window, X.shape[0] - horizon, step))[-max_origins:]
    keys, L, fails = [], [], {m: 0 for m in members}
    for t in origins:
        hist, nxt = X[t - window: t], X[t: t + horizon]
        row = []
        for m in members:
            out = _run(e, m, hist)
            if out["status"] != "OK":
                row.append(None)
                continue
            S = np.asarray(out["cov"], dtype=float)
            sign, logdet = np.linalg.slogdet(S)
            if sign <= 0:
                row.append(None)
                continue
            Si = np.linalg.inv(S)
            row.append(float(np.mean([0.5 * (logdet + x @ Si @ x) for x in nxt])))
        if any(x is None for x in row):
            for m, x in zip(members, row):
                fails[m] += x is None
            continue
        keys.append(str(t))
        L.append(row)
    return {"keys": keys, "losses": L, "members": list(members), "fails": fails, "origins_tried": len(origins),
            "loss_name": "Gauss NLL"}


def forecast_verdict(keys, losses, members, champion, alpha=0.10, reps=1000, seed=7, min_pairs=30) -> dict:
    """MCS (en iyiler kümesi, düzey alpha) + şampiyona karşı eşli kayıp karşılaştırması."""
    import numpy as np
    if len(keys) < min_pairs:
        return {"status": "INSUFFICIENT_SAMPLE", "reason": f"tahmin noktası {len(keys)} < {min_pairs}"}
    try:
        from arch.bootstrap import MCS
    except ImportError:
        return {"status": "LIBRARY_MISSING", "reason": "arch kurulu değil"}
    from . import champion as C
    Lm = np.asarray(losses, dtype=float)
    mcs = MCS(Lm, size=alpha, reps=reps, method="R", seed=np.random.default_rng(seed))
    mcs.compute()
    included = sorted(members[int(i)] for i in mcs.included)
    pv = {members[int(i)]: float(v) for i, v in mcs.pvalues.iloc[:, 0].items()}
    j = members.index(champion)
    cmp_ = C.compare({k: Lm[i, j] for i, k in enumerate(keys)},
                     {m: {k: Lm[i, members.index(m)] for i, k in enumerate(keys)} for m in members if m != champion},
                     kind="loss", champion_name=champion, reps=reps, seed=seed, min_pairs=min_pairs)
    mean_loss = {m: float(Lm[:, i].mean()) for i, m in enumerate(members)}
    return {"status": "OK", "n": len(keys), "mean_loss": mean_loss, "best": min(mean_loss, key=mean_loss.get),
            "mcs_alpha": alpha, "mcs_included": included, "mcs_excluded": sorted(set(members) - set(included)),
            "mcs_pvalues": pv, "vs_champion": cmp_}


# ------------------------------------------------------------------ redundancy
def _spearman(a, b):
    import numpy as np
    ra = np.argsort(np.argsort(a)).astype(float)
    rb = np.argsort(np.argsort(b)).astype(float)
    if ra.std() == 0 or rb.std() == 0:
        return None
    return float(np.corrcoef(ra, rb)[0, 1])


def headline_series(members, inputs_at, origins, engine=None) -> dict:
    """inputs_at(mid, t) -> argüman demeti; her başlangıçta her modelin başlık çıktısı."""
    e = _engine(engine)
    keys, rows, fails = [], [], {m: 0 for m in members}
    for t in origins:
        row = []
        for m in members:
            out = _run(e, m, *inputs_at(m, t))
            v = out.get("headline")
            row.append(float(v) if out["status"] == "OK" and isinstance(v, (int, float)) and not isinstance(v, bool)
                       and math.isfinite(v) else None)
        if any(x is None for x in row):
            for m, x in zip(members, row):
                fails[m] += x is None
            continue
        keys.append(str(t))
        rows.append(row)
    return {"keys": keys, "values": rows, "members": list(members), "fails": fails}


def redundancy_verdict(series: dict, threshold=REDUNDANT_RHO, min_obs=30) -> dict:
    import numpy as np
    n = len(series["keys"])
    if n < min_obs:
        return {"status": "INSUFFICIENT_SAMPLE", "reason": f"gözlem {n} < {min_obs}"}
    V = np.asarray(series["values"], dtype=float)
    ms = series["members"]
    pairs = []
    for i in range(len(ms)):
        for j in range(i + 1, len(ms)):
            rho = _spearman(V[:, i], V[:, j])
            pairs.append({"a": ms[i], "b": ms[j], "spearman": rho,
                          "candidate_redundant": rho is not None and abs(rho) >= threshold})
    return {"status": "OK", "n": n, "threshold": threshold, "pairs": pairs,
            "candidates": [(p["a"], p["b"]) for p in pairs if p["candidate_redundant"]],
            "note": "yüksek sıra korelasyonu = aynı bilgiyi taşıyor olabilir; aykırı değer davranışı (ör. sağlam z) "
                    "ayrı gerekçe olabilir. Silme kararı değildir."}


# ------------------------------------------------------------------ rapor
def static_view(inventory: dict | None = None) -> list:
    """Aile tablosu + kullanım (envanter: doğrudan çağıranlar, maliyet, plan görevi)."""
    inv = {m["model_id"]: m for m in (inventory or {}).get("models", [])}
    out = []
    for f in FAMILIES:
        members = []
        for mid in f["members"]:
            m = inv.get(mid) or {}
            members.append({"model_id": mid, "name": m.get("name"), "cost": m.get("cost"),
                            "direct_callers": [c["module"] for c in m.get("direct_callers") or []],
                            "plan_task": m.get("plan_task")})
        out.append({**{k: f.get(k) for k in ("family", "evidence", "why", "task", "compare", "champion")},
                    "members": members})
    return out


def evaluate(prices: dict, engine=None, *, vol_symbol=None, window=500, horizon=4, step=8, max_origins=300,
             reps=1000, alpha=0.10) -> dict:
    """prices {sembol: kapanış dizisi (aynı zaman ekseni)}.  Veriye dayalı aileler: volatility, covariance,
    descriptive, correlation.  Diğerleri structural / need_target olarak static_view'da."""
    import numpy as np
    e = _engine(engine)
    syms = sorted(prices)
    vol_symbol = vol_symbol or syms[0]
    res = {"version": VERSION, "symbols": syms, "settings": {"window": window, "horizon": horizon, "step": step,
                                                             "max_origins": max_origins, "alpha": alpha}}
    v = vol_forecasts(prices[vol_symbol], window=window, horizon=horizon, step=step, max_origins=max_origins,
                      engine=e)
    res["volatility"] = {**{k: v[k] for k in ("members", "fails", "origins_tried", "loss_name")},
                         "symbol": vol_symbol, "verdict": forecast_verdict(
                             v["keys"], qlike(v["forecasts"], v["realized"]), v["members"], "SM13", alpha, reps)}
    n = min(len(prices[s]) for s in syms)
    P = np.column_stack([np.asarray(prices[s], dtype=float)[-n:] for s in syms])
    R = np.diff(np.log(P), axis=0)
    if len(syms) >= 2:
        c = cov_forecasts(R, window=min(240, window), horizon=horizon, step=step, max_origins=max_origins, engine=e)
        res["covariance"] = {**{k: c[k] for k in ("members", "fails", "origins_tried", "loss_name")},
                             "verdict": forecast_verdict(c["keys"], c["losses"], c["members"], "SM15", alpha, reps)}
        w = min(240, window)
        origins = list(range(w, R.shape[0], step))[-max_origins:]
        cs = headline_series(["SM07", "SM08"], lambda m, t: (R[t - w: t, 0], R[t - w: t, 1]), origins, e)
        res["correlation"] = {"pair": syms[:2], "fails": cs["fails"], "verdict": redundancy_verdict(cs)}
    else:
        res["covariance"] = res["correlation"] = {"verdict": {"status": "INSUFFICIENT_SAMPLE",
                                                              "reason": "en az iki sembol gerekir"}}
    p0 = np.asarray(prices[vol_symbol], dtype=float)
    origins = list(range(window, len(p0), step))[-max_origins:]
    ds = headline_series(["SM02", "SM03", "SM04"], lambda m, t: (p0[: t + 1],), origins, e)
    res["descriptive"] = {"symbol": vol_symbol, "fails": ds["fails"], "verdict": redundancy_verdict(ds)}
    return res


def recommendations(static: list, evidence: dict | None) -> list:
    """Aile başına öneri etiketi: KEEP_ALL / CANDIDATE_REDUNDANT / CANDIDATE_DOMINATED / NEED_TARGET /
    STRUCTURAL / NEED_DATA.  Öneri, karar değildir."""
    ev = evidence or {}
    out = []
    for f in static:
        fam, kind = f["family"], f["evidence"]
        rec = {"family": fam, "members": [m["model_id"] for m in f["members"]], "evidence": kind}
        if kind == "structural":
            rec.update(label="STRUCTURAL", detail=f["why"])
        elif kind == "need_target":
            rec.update(label="NEED_TARGET", detail=f"{f['why']} -> {f.get('task')}", task=f.get("task"))
        else:
            vd = (ev.get(fam) or {}).get("verdict")
            if not vd or vd.get("status") != "OK":
                rec.update(label="NEED_DATA", detail=(vd or {}).get("reason") or "kanıt hedef PC'de üretilecek")
            elif kind == "forecast":
                ex = vd["mcs_excluded"]
                rec.update(label="CANDIDATE_DOMINATED" if ex else "KEEP_ALL",
                           detail=f"MCS(%{int(vd['mcs_alpha'] * 100)}) içinde: {vd['mcs_included']}; dışında: {ex}; "
                                  f"en düşük ortalama kayıp: {vd['best']}", dominated=ex)
            else:
                cands = vd["candidates"]
                rec.update(label="CANDIDATE_REDUNDANT" if cands else "KEEP_ALL",
                           detail=f"|Spearman| >= {vd['threshold']}: {cands}" if cands else "çıktılar yeterince farklı",
                           redundant_pairs=cands)
        out.append(rec)
    return out
