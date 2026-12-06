"""MEMOBOT-OPT-003.1 Bölüm M / N - statistical composite score (SHADOW only) and portfolio risk statistics
(OBSERVE only).  Nothing here changes a trade decision, a size or a risk limit: the raw signal score stays the
decision score; these values are recorded next to it for later out-of-sample evaluation.

M1 composite = raw score adjusted by shrunk conditional win rate and expected value - SHADOW.
M3 missing input -> the component is null and listed; it is never replaced by 0 or a guess.
M4/M5 conditional performance with Beta-Binomial shrinkage (SM20) and Wilson interval (SM21).
M6 expected value in R = p*avg_win_R - (1-p)*avg_loss_R - cost_R.
N1 portfolio volatility sqrt(w' S w) with Ledoit-Wolf covariance (SM16); N2 risk contributions (SM35);
N3 correlation of a candidate to open positions; N4 volatility-scaled size SUGGESTION (never applied).
"""
from __future__ import annotations

import math

import numpy as np

VERSION = "stat-shadow-1.0.0"
MODE = "SHADOW"


def conditional_performance(outcomes_r: list, prior_mean=0.5, prior_strength=20) -> dict:
    """outcomes_r: realised R of past trades in the SAME condition (strategy x regime x direction)."""
    from statlib.core import beta_binomial_shrink, wilson_interval
    r = [x for x in outcomes_r if x is not None]
    n = len(r)
    if n == 0:
        return {"status": "INSUFFICIENT_SAMPLE", "n": 0}
    w = sum(1 for x in r if x > 0)
    sh = beta_binomial_shrink(w, n, prior_mean, prior_strength)
    wi = wilson_interval(w, n)
    wins, losses = [x for x in r if x > 0], [-x for x in r if x <= 0]
    return {"status": "OK", "n": n, "raw_win_rate": w / n, "shrunk_win_rate": sh.get("shrunk"),
            "wilson": [wi.get("lo"), wi.get("hi")], "avg_win_r": (sum(wins) / len(wins)) if wins else None,
            "avg_loss_r": (sum(losses) / len(losses)) if losses else None}


def expected_value_r(cp: dict, cost_r: float | None) -> float | None:
    if cp.get("status") != "OK" or cp.get("avg_win_r") is None or cp.get("avg_loss_r") is None or cost_r is None:
        return None
    p = cp["shrunk_win_rate"]
    return p * cp["avg_win_r"] - (1 - p) * cp["avg_loss_r"] - cost_r


def composite_shadow(raw_score: float | None, cp: dict, cost_r: float | None) -> dict:
    missing = []
    if raw_score is None:
        missing.append("raw_score")
    if cp.get("status") != "OK":
        missing.append("conditional_performance")
    ev = expected_value_r(cp, cost_r)
    if ev is None:
        missing.append("expected_value")
    comp = None
    if not missing:
        adj = 20 * (cp["shrunk_win_rate"] - 0.5) + 10 * max(-1.0, min(1.0, ev))
        comp = max(0.0, min(100.0, raw_score + adj))
    return {"mode": MODE, "version": VERSION, "raw_score": raw_score, "composite_score": comp,
            "expected_value_r": ev, "conditional": cp, "missing": missing,
            "applied_to_decision": False, "note": "yalnızca gölge kayıt; karar ham puanla verilir"}


# ------------------------------------------------------------------------------------------------ N
def portfolio_stats(weights: dict, returns: dict, min_obs=60) -> dict:
    """weights: {symbol: signed notional weight}; returns: {symbol: aligned per-bar log returns}."""
    from statlib.core import ledoit_wolf, risk_contribution
    syms = [s for s in weights if s in returns]
    miss = sorted(set(weights) - set(syms))
    if not syms:
        return {"status": "NO_DATA", "missing": miss}
    n = min(len(returns[s]) for s in syms)
    if n < min_obs:
        return {"status": "INSUFFICIENT_SAMPLE", "n": n, "missing": miss}
    X = np.column_stack([np.asarray(returns[s][-n:], float) for s in syms])
    lw = ledoit_wolf(X)
    S = np.array(lw["cov"])
    w = np.array([weights[s] for s in syms], float)
    vol = float(math.sqrt(max(w @ S @ w, 0.0)))
    rc = risk_contribution(w.tolist(), S.tolist())
    C = np.corrcoef(X, rowvar=False) if len(syms) > 1 else np.array([[1.0]])
    return {"status": "OK", "mode": "OBSERVE", "symbols": syms, "missing": miss, "portfolio_vol_per_bar": vol,
            "risk_contribution": rc, "shrinkage": lw.get("shrinkage"), "correlation": C.tolist(), "n": n}


def candidate_correlation(cand_returns, open_returns: dict, max_corr=0.8) -> dict:
    out = {}
    for s, r in open_returns.items():
        k = min(len(cand_returns), len(r))
        if k < 30:
            out[s] = None
            continue
        out[s] = float(np.corrcoef(np.asarray(cand_returns[-k:], float), np.asarray(r[-k:], float))[0, 1])
    hi = {s: c for s, c in out.items() if c is not None and abs(c) >= max_corr}
    return {"mode": "OBSERVE", "correlations": out, "above_threshold": hi, "would_block": bool(hi),
            "applied_to_decision": False}


def vol_scaled_size_suggestion(base_qty, sigma_now, sigma_target) -> dict:
    """N4: suggestion only; the Risk Manager's size is never changed and never increased by this."""
    if not sigma_now or sigma_now <= 0 or not sigma_target:
        return {"suggested_qty": None, "reason": "VOLATILITY_UNKNOWN"}
    return {"suggested_qty": base_qty * min(1.0, sigma_target / sigma_now), "applied": False}
