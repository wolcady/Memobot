"""Strategy quality score (0-100) - NOT a win probability.

Context: (strategy, symbol, strategy config version, source).  A BTC result is never used for ETH
and a result of another config version is never used for the current one.  Sources are kept
apart: BACKTEST, PAPER (LIVE does not exist in this code base).

Only CLOSED trades count, net of fees, slippage and funding (funding must be complete unless the
configuration says otherwise).  Every weight, range and threshold comes from
`config.coordinator.scoring` - nothing is hidden in the code.  When the gates are not met the
result is UNRATED with the reasons; no score is invented.

Components (each normalised to 0..1 linearly between two configured bounds, clipped):
  expectancy_r        mean net R per trade                         [expectancy_r_min .. _max]
  cost_robustness     mean net R after an extra cost stress         [expectancy_r_min .. _max]
  drawdown            max drawdown of the cumulative R curve        [drawdown_r_best .. _worst] (inverted)
  tail                worst single trade in R                       [tail_r_best .. _worst]     (inverted)
  consistency         share of evaluable time windows with net R>0  [0 .. 1]
  sample              closed trades / full_sample_trades            [0 .. 1]
score = 100 * sum(weight_i * component_i)   (weights must sum to 1)
"""
from __future__ import annotations

import hashlib
import json
import math

COMPONENTS = ("expectancy_r", "cost_robustness", "drawdown", "tail", "consistency", "sample")


def config_version(entry: dict) -> str:
    """Strategy config version = hash of what defines the strategy's behaviour (time frame,
    parameters, working hours).  Symbols are not included: the score is per symbol anyway."""
    d = {"timeframe": entry.get("timeframe"), "params": entry.get("params") or {}, "hours": entry.get("hours") or {}}
    # OPT-003 D: enabled optional filters change the behaviour -> new version; while all are OFF the hash is unchanged
    of = {k: v for k, v in (entry.get("opt_filters") or {}).items() if isinstance(v, dict) and v.get("enabled") is True}
    if of:
        d["opt_filters"] = of
    return hashlib.sha256(json.dumps(d, sort_keys=True, default=str).encode()).hexdigest()[:12]


def scoring_version(sc: dict) -> str:
    return hashlib.sha256(json.dumps(sc, sort_keys=True, default=str).encode()).hexdigest()[:12]


def validate_scoring(sc: dict) -> list[str]:
    err = []
    w = sc.get("weights") or {}
    if set(w) != set(COMPONENTS):
        err.append(f"scoring.weights tam olarak {list(COMPONENTS)} olmalı")
    elif any(not isinstance(v, (int, float)) or v < 0 for v in w.values()) or abs(sum(w.values()) - 1.0) > 1e-6:
        err.append("scoring.weights negatif olamaz ve toplamı 1 olmalı")
    n = sc.get("normalization") or {}
    for a, b in (("expectancy_r_min", "expectancy_r_max"), ("drawdown_r_best", "drawdown_r_worst"),
                 ("tail_r_best", "tail_r_worst")):
        if not all(isinstance(n.get(k), (int, float)) for k in (a, b)) or n.get(a) == n.get(b):
            err.append(f"scoring.normalization.{a}/{b} sayı ve farklı olmalı")
    g = sc.get("gates") or {}
    for k in ("min_trades", "min_windows", "min_period_days", "full_sample_trades", "windows", "min_trades_per_window"):
        if not isinstance(g.get(k), int) or g.get(k) < 1:
            err.append(f"scoring.gates.{k} pozitif tam sayı olmalı")
    if not isinstance(sc.get("cost_stress_bps_per_side"), (int, float)) or sc.get("cost_stress_bps_per_side") < 0:
        err.append("scoring.cost_stress_bps_per_side >= 0 olmalı")
    if sc.get("source") not in ("BACKTEST", "PAPER"):
        err.append("scoring.source BACKTEST veya PAPER olmalı (LIVE sonucu yok)")
    c = sc.get("confidence") or {}
    if not (isinstance(c.get("medium_trades"), int) and isinstance(c.get("high_trades"), int)
            and 0 < c["medium_trades"] <= c["high_trades"]):
        err.append("scoring.confidence.medium_trades <= high_trades pozitif tam sayılar olmalı")
    return err


def _lin(x, lo, hi):
    if x is None:
        return None
    v = (x - lo) / (hi - lo)
    return max(0.0, min(1.0, v))


def trade_r(t):
    """(net R, stressed net R) for one closed trade, or None when its risk is unknown."""
    risk = t.get("risk_usdt")
    net = t.get("net_usdt")
    if not risk or risk <= 0 or net is None:
        return None
    return net / risk


def compute(trades: list, sc: dict, period: tuple, meta: dict) -> dict:
    """Pure function.  trades: closed trades of ONE (strategy, symbol, config version, source)
    with net_usdt, risk_usdt, notional_usdt, exit_ms, funding_status."""
    g, n = sc["gates"], sc["normalization"]
    out = {**meta, "status": "UNRATED", "score": None, "confidence": "UNRATED", "reasons": [], "metrics": {},
           "components": {}, "period": {"start_ms": period[0], "end_ms": period[1]},
           "scoring_version": scoring_version(sc), "label": "kalite puanı (olasılık değildir)"}
    closed = [t for t in trades if t.get("status", "CLOSED") == "CLOSED"]
    rs, stressed, unknown = [], [], 0
    extra = 2 * float(sc["cost_stress_bps_per_side"]) / 10000.0
    for t in sorted(closed, key=lambda x: (x.get("exit_ms") or 0)):
        r = trade_r(t)
        if r is None:
            unknown += 1
            continue
        rs.append((t.get("exit_ms") or 0, r))
        stressed.append(r - extra * float(t.get("notional_usdt") or 0) / t["risk_usdt"])
    m = out["metrics"]
    m.update(closed_trades=len(closed), trades_with_r=len(rs), risk_unknown=unknown)
    if sc.get("require_funding", True):
        nf = sum(1 for t in closed if t.get("funding_status") != "COMPLETE")
        m["funding_incomplete_trades"] = nf
        if nf:
            out["reasons"].append("FUNDING_NOT_INCLUDED")
    days = (period[1] - period[0]) / 86_400_000 if period[0] and period[1] else 0
    m["period_days"] = round(days, 2)
    if len(rs) < g["min_trades"]:
        out["reasons"].append(f"TOO_FEW_TRADES:{len(rs)}<{g['min_trades']}")
    if days < g["min_period_days"]:
        out["reasons"].append(f"PERIOD_TOO_SHORT:{days:.1f}<{g['min_period_days']}g")
    if unknown:
        out["reasons"].append(f"RISK_UNKNOWN_TRADES:{unknown}")
    # windows (walk-forward style split of the period; parameters are not re-fitted per window)
    k = g["windows"]
    wins = []
    if days > 0:
        span = (period[1] - period[0]) / k
        for i in range(k):
            a, b = period[0] + i * span, period[0] + (i + 1) * span
            w = [r for (x, r) in rs if a <= x < b or (i == k - 1 and x == period[1])]
            wins.append({"index": i, "trades": len(w), "net_r": round(sum(w), 4) if w else 0.0})
    ev = [w for w in wins if w["trades"] >= g["min_trades_per_window"]]
    m["windows"] = wins
    m["evaluable_windows"] = len(ev)
    if len(ev) < g["min_windows"]:
        out["reasons"].append(f"TOO_FEW_WINDOWS:{len(ev)}<{g['min_windows']}")
    if rs:
        vals = [r for _, r in rs]
        cum, peak, mdd = 0.0, 0.0, 0.0
        for v in vals:
            cum += v
            peak = max(peak, cum)
            mdd = max(mdd, peak - cum)
        m.update(expectancy_r=round(sum(vals) / len(vals), 4), stressed_expectancy_r=round(sum(stressed) / len(stressed), 4),
                 max_drawdown_r=round(mdd, 4), worst_trade_r=round(min(vals), 4), net_r=round(sum(vals), 4),
                 win_share=round(sum(1 for v in vals if v > 0) / len(vals), 4),
                 losses_below_minus_1r=sum(1 for v in vals if v < -1.0))
        # OPT-003 SM20/SM21 - OBSERVE ONLY: the raw win share of a small sample, shrunk towards 50 % (Beta prior,
        # strength 20 trades) with a Wilson interval.  Shown next to the raw value; NOT part of the score.
        try:
            from statlib.core import beta_binomial_shrink, wilson_interval
            nw = sum(1 for v in vals if v > 0)
            sh = beta_binomial_shrink(nw, len(vals), 0.5, 20)
            wi = wilson_interval(nw, len(vals))
            m["win_share_observe"] = {"raw": m["win_share"], "shrunk": round(sh["shrunk"], 4),
                                      "wilson95": [round(wi["lo"], 4), round(wi["hi"], 4)],
                                      "prior": "Beta(10,10) ≈ %50, güç 20 işlem", "used_in_score": False}
        except Exception:                                        # noqa: BLE001 - informational only
            pass
        comp = {"expectancy_r": _lin(m["expectancy_r"], n["expectancy_r_min"], n["expectancy_r_max"]),
                "cost_robustness": _lin(m["stressed_expectancy_r"], n["expectancy_r_min"], n["expectancy_r_max"]),
                "drawdown": _lin(mdd, n["drawdown_r_worst"], n["drawdown_r_best"]),
                "tail": _lin(min(vals), n["tail_r_worst"], n["tail_r_best"]),
                "consistency": (sum(1 for w in ev if w["net_r"] > 0) / len(ev)) if ev else None,
                "sample": min(1.0, len(rs) / g["full_sample_trades"])}
        out["components"] = {k2: (None if v is None else round(v, 4)) for k2, v in comp.items()}
    if out["reasons"] or not rs or any(v is None for v in out["components"].values()):
        if not out["reasons"]:
            out["reasons"].append("INSUFFICIENT_DATA")
        return out
    w = sc["weights"]
    s = 100.0 * sum(w[k2] * out["components"][k2] for k2 in COMPONENTS)
    out["score"] = round(s, 2)
    out["status"] = "RATED"
    c = sc["confidence"]
    out["confidence"] = "HIGH" if len(rs) >= c["high_trades"] and len(ev) >= g["windows"] else \
        "MEDIUM" if len(rs) >= c["medium_trades"] else "LOW"
    return out


def explain(sc: dict) -> dict:
    """Shown in the UI: the full formula with the configured numbers."""
    n, g = sc["normalization"], sc["gates"]
    return {"formula": "puan = 100 × Σ ağırlık × bileşen (bileşenler 0–1, doğrusal, kırpılmış)",
            "weights": sc["weights"], "normalization": n, "gates": g,
            "cost_stress_bps_per_side": sc["cost_stress_bps_per_side"], "source": sc["source"],
            "require_funding": sc.get("require_funding", True), "confidence": sc["confidence"],
            "notes": ["Puan kazanma olasılığı veya başarı garantisi DEĞİLDİR.",
                      "Yalnızca kapanmış işlemler; komisyon, kayma ve funding sonrası net sonuç (R = net USDT / girişteki "
                      "planlı risk USDT).",
                      f"Dönem {g['windows']} eşit zaman penceresine bölünür; en az {g['min_trades_per_window']} işlem "
                      "olan pencereler değerlendirilir. Memobot parametre optimizasyonu yapmaz, pencerelerde yeniden "
                      "uydurma yoktur; parametreleri bu sonuçlara bakarak elle değiştirdiyseniz sonuç örneklem içidir.",
                      "Puan (strateji, sembol, ayar sürümü, kaynak) bağlamındadır; BTC sonucu ETH'ye, eski ayar sürümü "
                      "yenisine aktarılmaz.",
                      "Kapılar sağlanmazsa strateji UNRATED olur; puan uydurulmaz.",
                      "Backtest koşuları içinde puanlar kullanılmaz (UNRATED): aynı dönemin puanını kullanmak "
                      "bakış-ileri olurdu."]}


def finite(x):
    return x if isinstance(x, (int, float)) and math.isfinite(x) else None
