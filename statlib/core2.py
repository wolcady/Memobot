"""OPT-003.1 H1-H8 - the eight models OPT-003 left NOT_IMPLEMENTED (pure NumPy, see OPT003_TECHNICAL_DECISIONS #1).

SM22 logistic calibration · SM23 isotonic calibration · SM25 Monte Carlo risk · SM27 GARCH(1,1) · SM28 Gaussian HMM
(filtered probabilities only) · SM29 VAR(p) · SM30 Granger causality (+ BH FDR) · SM32 PBO (CSCV).
Every function returns {"status": ...}; nothing is invented when the sample is short (INSUFFICIENT_SAMPLE) or a fit
fails (FIT_FAILED).  These are mathematical tools: none of them proves profitability.
"""
from __future__ import annotations

import itertools
import math

import numpy as np

OK, INSUFFICIENT, INVALID, FIT_FAILED = "OK", "INSUFFICIENT_SAMPLE", "INVALID_INPUT", "FIT_FAILED"


def _a(x):
    return np.asarray(x, dtype=np.float64)


# ------------------------------------------------------------------ distributions (for p values)
def _betacf(a, b, x, itmax=300, eps=3e-14):
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > 1e-300 else 1e-300)
    h = d
    for m in range(1, itmax + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > 1e-300 else 1e-300)
        c = 1.0 + aa / c if abs(c) > 1e-300 else 1e-300
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > 1e-300 else 1e-300)
        c = 1.0 + aa / c if abs(c) > 1e-300 else 1e-300
        de = d * c
        h *= de
        if abs(de - 1.0) < eps:
            break
    return h


def betainc(a, b, x):
    """Regularized incomplete beta I_x(a, b) (Numerical Recipes 6.4)."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    lbt = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1 - x)
    if x < (a + 1) / (a + b + 2):
        return math.exp(lbt) * _betacf(a, b, x) / a
    return 1.0 - math.exp(lbt) * _betacf(b, a, 1 - x) / b


def f_sf(f, d1, d2):
    """P(F > f) for F(d1, d2)."""
    if not math.isfinite(f) or f <= 0:
        return 1.0
    return betainc(d2 / 2.0, d1 / 2.0, d2 / (d2 + d1 * f))


def bh_fdr(pvals, q=0.05) -> dict:
    """Benjamini-Hochberg: which hypotheses are rejected at FDR q (None p values are left out)."""
    idx = [i for i, p in enumerate(pvals) if p is not None]
    m = len(idx)
    if not m:
        return {"rejected": [False] * len(pvals), "threshold": None}
    order = sorted(idx, key=lambda i: pvals[i])
    k = 0
    for r, i in enumerate(order, 1):
        if pvals[i] <= q * r / m:
            k = r
    rej = [False] * len(pvals)
    for i in order[:k]:
        rej[i] = True
    adj = [None] * len(pvals)
    prev = 1.0
    for r in range(m, 0, -1):                                  # BH adjusted p values (monotone)
        i = order[r - 1]
        prev = min(prev, pvals[i] * m / r)
        adj[i] = prev
    return {"rejected": rej, "adjusted": adj, "threshold": (q * k / m) if k else None, "m": m}


# ------------------------------------------------------------------ calibration metrics
def _cal_metrics(p, y, bins=10):
    p = np.clip(p, 1e-12, 1 - 1e-12)
    brier = float(np.mean((p - y) ** 2))
    ll = float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p)))
    curve, ece = [], 0.0
    edges = np.linspace(0, 1, bins + 1)
    for i in range(bins):
        m = (p >= edges[i]) & ((p < edges[i + 1]) if i < bins - 1 else (p <= 1))
        if m.any():
            curve.append({"bin": [float(edges[i]), float(edges[i + 1])], "n": int(m.sum()),
                          "mean_pred": float(p[m].mean()), "observed": float(y[m].mean())})
            ece += m.sum() / len(p) * abs(p[m].mean() - y[m].mean())
    return {"brier": brier, "log_loss": ll, "calibration_error": float(ece), "reliability_curve": curve, "n": int(len(p))}


def _split(n, train_frac):
    k = int(n * train_frac)
    return k


def _check_calib(s, y, min_samples, min_class):
    if s.size != y.size or s.size == 0:
        return INVALID
    if s.size < min_samples:
        return INSUFFICIENT
    pos = int(y.sum())
    if pos < min_class or (y.size - pos) < min_class:
        return INSUFFICIENT                                    # also covers single-class data
    return None


# ------------------------------------------------------------------ SM22
def logistic_calibration(scores, outcomes, train_frac=0.7, min_samples=60, min_class_samples=15, l2=1.0,
                         max_iter=100) -> dict:
    """P(Y=1|s) = 1/(1+exp(-(a+b s))).  Chronological split: first train_frac fits, the rest is the OOS test.
    Scores are standardised on the TRAIN part only.  Ridge (l2) on b."""
    s, y = _a(scores), _a(outcomes)
    e = _check_calib(s, y, min_samples, min_class_samples)
    if e:
        return {"status": e}
    k = _split(s.size, train_frac)
    st, yt = s[:k], y[:k]
    if yt.sum() < min_class_samples or (k - yt.sum()) < min_class_samples or s.size - k < 10:
        return {"status": INSUFFICIENT, "reason": "TRAIN_OR_TEST_CLASS_SAMPLES"}
    mu, sd = float(st.mean()), float(st.std()) or 1.0
    X = np.column_stack([np.ones(k), (st - mu) / sd])
    w = np.zeros(2)
    R = np.diag([0.0, l2])
    for _ in range(max_iter):
        p = 1 / (1 + np.exp(-X @ w))
        g = X.T @ (p - yt) + R @ w
        H = X.T @ (X * (p * (1 - p))[:, None]) + R
        try:
            step = np.linalg.solve(H, g)
        except np.linalg.LinAlgError:
            return {"status": FIT_FAILED, "reason": "SINGULAR"}
        w -= step
        if np.max(np.abs(step)) < 1e-10:
            break
    a, b = float(w[0] - w[1] * mu / sd), float(w[1] / sd)
    pred = 1 / (1 + np.exp(-(a + b * s[k:])))
    return {"status": OK, "a": a, "b": b, "train_n": k, "test": _cal_metrics(pred, y[k:]),
            "train": _cal_metrics(1 / (1 + np.exp(-(a + b * st))), yt),
            "note": "ham puan olasılık değildir; bu kalibrasyon yalnızca test dönemindeki doğruluğu kadar güvenilirdir"}


def logistic_predict(model, s):
    return 1 / (1 + math.exp(-(model["a"] + model["b"] * float(s))))


# ------------------------------------------------------------------ SM23
def pav(y, w=None):
    """Pool-adjacent-violators: non-decreasing least squares fit."""
    y = list(map(float, y))
    w = list(map(float, w if w is not None else [1.0] * len(y)))
    blocks = []                                                 # [value, weight, count]
    for yi, wi in zip(y, w):
        blocks.append([yi, wi, 1])
        while len(blocks) > 1 and blocks[-2][0] > blocks[-1][0]:
            v2, w2, c2 = blocks.pop()
            v1, w1, c1 = blocks.pop()
            blocks.append([(v1 * w1 + v2 * w2) / (w1 + w2), w1 + w2, c1 + c2])
    out = []
    for v, _, c in blocks:
        out += [v] * c
    return np.array(out)


def isotonic_calibration(scores, outcomes, train_frac=0.7, min_samples=100, min_class_samples=20,
                         out_of_bounds="clip") -> dict:
    s, y = _a(scores), _a(outcomes)
    e = _check_calib(s, y, min_samples, min_class_samples)
    if e:
        return {"status": e}
    k = _split(s.size, train_frac)
    o = np.argsort(s[:k], kind="mergesort")
    xs, fit = s[:k][o], pav(y[:k][o])
    if s.size - k < 10:
        return {"status": INSUFFICIENT, "reason": "TEST_TOO_SMALL"}
    test = s[k:]
    if out_of_bounds == "nan" and ((test < xs[0]) | (test > xs[-1])).any():
        inb = (test >= xs[0]) & (test <= xs[-1])
    else:
        inb = np.ones(test.size, bool)
    pred = np.interp(test[inb], xs, fit)
    res = {"status": OK, "train_n": k, "knots": {"x": xs.tolist()[:: max(1, k // 50)], "y": fit.tolist()[:: max(1, k // 50)]},
           "test": _cal_metrics(pred, y[k:][inb]), "out_of_bounds_policy": out_of_bounds,
           "note": "küçük örneklemde basamaklı ve aşırı uyumlu olabilir; lojistik ile karşılaştırın"}
    lg = logistic_calibration(s, y, train_frac, min_samples, min_class_samples)
    if lg["status"] == OK:
        res["vs_logistic"] = {"isotonic_brier": res["test"]["brier"], "logistic_brier": lg["test"]["brier"]}
    return res


# ------------------------------------------------------------------ SM25
def _boot_idx(rng, n, horizon, method, block):
    if method == "iid":
        return rng.integers(0, n, horizon)
    if method == "block":
        starts = rng.integers(0, max(1, n - block + 1), math.ceil(horizon / block))
        return np.concatenate([np.arange(s, s + block) for s in starts])[:horizon] % n
    if method == "stationary":                                 # Politis-Romano: geometric block lengths
        idx = np.empty(horizon, dtype=int)
        cur = rng.integers(0, n)
        for t in range(horizon):
            if t and rng.random() < 1.0 / block:
                cur = rng.integers(0, n)
            idx[t] = cur % n
            cur += 1
        return idx
    raise ValueError(method)


def monte_carlo(pnls, simulation_count=1000, method="iid", block_length=5, horizon=None, starting_equity=1000.0,
                random_seed=11, ruin_threshold=0.5, loss_threshold=0.1, confidence_level=0.95) -> dict:
    """pnls: per-trade (or per-period) USDT results; a 2-D array (T x assets) is resampled by ROW (time index) so the
    cross-asset correlation of each period is preserved.  Results describe the resampled history, not the future."""
    x = _a(pnls) if np.ndim(pnls) == 1 else np.asarray(pnls, float)
    if x.shape[0] < 10:
        return {"status": INSUFFICIENT}
    if not np.isfinite(x).all():
        return {"status": INVALID}
    flat = x if x.ndim == 1 else x.sum(axis=1)
    n, h = flat.shape[0], int(horizon or flat.shape[0])
    rng = np.random.default_rng(random_seed)
    end, mdd, streak = np.empty(simulation_count), np.empty(simulation_count), np.empty(simulation_count)
    for i in range(simulation_count):
        path = flat[_boot_idx(rng, n, h, method, int(block_length))]
        eq = starting_equity + np.cumsum(path)
        peak = np.maximum.accumulate(np.concatenate([[starting_equity], eq]))[1:]
        mdd[i] = float(np.max((peak - eq) / peak)) if len(eq) else 0.0
        end[i] = eq[-1]
        s = best = 0
        for v in path:
            s = s + 1 if v < 0 else 0
            best = max(best, s)
        streak[i] = best
    a = (1 - confidence_level) / 2
    return {"status": OK, "method": method, "simulations": simulation_count, "horizon": h,
            "median_ending_equity": float(np.median(end)),
            "ending_equity_percentiles": {str(p): float(np.percentile(end, p)) for p in (1, 5, 25, 50, 75, 95, 99)},
            "max_drawdown_pct": {"median": float(np.median(mdd) * 100), "p95": float(np.percentile(mdd, 95) * 100),
                                 "ci": [float(np.percentile(mdd, a * 100) * 100), float(np.percentile(mdd, (1 - a) * 100) * 100)]},
            "max_losing_streak": {"median": float(np.median(streak)), "p95": float(np.percentile(streak, 95))},
            "prob_loss_above_threshold": float(np.mean(end <= starting_equity * (1 - loss_threshold))),
            "prob_ruin": float(np.mean(end <= starting_equity * (1 - ruin_threshold))),
            "correlation_preserving": x.ndim == 2,
            "note": "geçmiş sonuçların yeniden örneklenmesi; gelecek performansın tahmini değildir"}


# ------------------------------------------------------------------ Nelder-Mead (for GARCH)
def _nelder_mead(f, x0, step=0.5, max_iter=2000, tol=1e-9):
    n = len(x0)
    pts = [np.array(x0, float)] + [np.array(x0, float) + step * np.eye(n)[i] for i in range(n)]
    vals = [f(p) for p in pts]
    it = 0
    for it in range(max_iter):
        o = np.argsort(vals)
        pts, vals = [pts[i] for i in o], [vals[i] for i in o]
        if abs(vals[-1] - vals[0]) < tol * (1 + abs(vals[0])):
            return pts[0], vals[0], True, it
        c = np.mean(pts[:-1], axis=0)
        xr = c + (c - pts[-1])
        fr = f(xr)
        if fr < vals[0]:
            xe = c + 2 * (c - pts[-1])
            fe = f(xe)
            pts[-1], vals[-1] = (xe, fe) if fe < fr else (xr, fr)
        elif fr < vals[-2]:
            pts[-1], vals[-1] = xr, fr
        else:
            xc = c + 0.5 * (pts[-1] - c)
            fc = f(xc)
            if fc < vals[-1]:
                pts[-1], vals[-1] = xc, fc
            else:
                pts = [pts[0]] + [pts[0] + 0.5 * (p - pts[0]) for p in pts[1:]]
                vals = [vals[0]] + [f(p) for p in pts[1:]]
    return pts[int(np.argmin(vals))], min(vals), False, it


# ------------------------------------------------------------------ SM27
def garch11(returns, min_samples=250, forecast_horizon=1, max_iter=3000, ewma_fallback=False, lam=0.94) -> dict:
    """Gaussian GARCH(1,1) by maximum likelihood.  Constraints: omega > 0, alpha >= 0, beta >= 0, alpha+beta < 1
    (enforced by the parameterisation).  No fake value when the fit fails."""
    r = _a(returns)
    if r.size < min_samples:
        return {"status": INSUFFICIENT}
    if not np.isfinite(r).all():
        return {"status": INVALID}
    r = r - r.mean()
    v0 = float(r.var())
    if v0 <= 0:
        return {"status": INVALID, "reason": "ZERO_VARIANCE"}

    def unpack(z):
        persist = 1 / (1 + math.exp(-z[1]))                     # alpha+beta in (0,1)
        share = 1 / (1 + math.exp(-z[2]))                       # alpha share of it
        a, b = persist * share, persist * (1 - share)
        return math.exp(z[0]) * v0, a, b

    def nll(z):
        if np.max(np.abs(z)) > 50:
            return 1e300
        w, a, b = unpack(z)
        s2 = np.empty(r.size)
        s2[0] = v0
        for t in range(1, r.size):
            s2[t] = w + a * r[t - 1] ** 2 + b * s2[t - 1]
        if (s2 <= 0).any():
            return 1e300
        return 0.5 * float(np.sum(np.log(2 * np.pi * s2) + r ** 2 / s2))

    z, val, conv, it = _nelder_mead(nll, [math.log(0.05), 2.0, -1.5], step=0.8, max_iter=max_iter)
    w, a, b = unpack(z)
    if not conv or not (w > 0 and a >= 0 and b >= 0 and a + b < 1) or not math.isfinite(val):
        out = {"status": FIT_FAILED, "converged": conv, "iterations": it}
        if ewma_fallback:
            from .core import ewma_vol
            out["fallback"] = {"model": "EWMA", **ewma_vol(r, lam)}
        return out
    s2 = v0
    for t in range(1, r.size):
        s2 = w + a * r[t - 1] ** 2 + b * s2
    s2_next = w + a * r[-1] ** 2 + b * s2
    lr = w / (1 - a - b)
    fc = [lr + (a + b) ** (h - 1) * (s2_next - lr) for h in range(1, forecast_horizon + 1)]
    return {"status": OK, "omega": w, "alpha": a, "beta": b, "persistence": a + b, "long_run_var": lr,
            "forecast_var": fc, "forecast_vol": [math.sqrt(v) for v in fc], "log_likelihood": -val,
            "iterations": it, "distribution": "normal", "n": int(r.size)}


# ------------------------------------------------------------------ SM28
def hmm_gaussian(X, n_states=2, max_iter=200, tol=1e-6, random_seed=7, min_samples=200) -> dict:
    """Gaussian HMM with diagonal covariances (Baum-Welch, scaled).  Returns the FILTERED state probabilities
    (forward pass only: no future data) and states ordered by the variance of the first feature (stable labels)."""
    X = np.asarray(X, float)
    if X.ndim == 1:
        X = X[:, None]
    T, d = X.shape
    if T < min_samples:
        return {"status": INSUFFICIENT}
    if not np.isfinite(X).all():
        return {"status": INVALID}
    K = int(n_states)
    rng = np.random.default_rng(random_seed)
    q = np.quantile(X[:, 0], np.linspace(0.1, 0.9, K))
    mu = np.column_stack([q] + [np.full(K, X[:, j].mean()) for j in range(1, d)]) + rng.normal(0, 1e-6, (K, d))
    var = np.tile(X.var(axis=0) + 1e-12, (K, 1))
    A = np.full((K, K), 0.1 / max(K - 1, 1))
    np.fill_diagonal(A, 0.9)
    pi = np.full(K, 1.0 / K)

    def emis(mu, var):
        z = (X[:, None, :] - mu[None]) ** 2 / var[None]
        lp = -0.5 * (z + np.log(2 * np.pi * var[None])).sum(axis=2)
        return np.exp(lp - lp.max(axis=1, keepdims=True)), lp.max(axis=1)

    prev = -np.inf
    conv = False
    for it in range(max_iter):
        B, shift = emis(mu, var)
        al, c = np.empty((T, K)), np.empty(T)
        al[0] = pi * B[0]
        c[0] = al[0].sum()
        al[0] /= c[0]
        for t in range(1, T):
            al[t] = (al[t - 1] @ A) * B[t]
            c[t] = al[t].sum()
            al[t] /= c[t]
        ll = float(np.log(c).sum() + shift.sum())
        be = np.empty((T, K))
        be[-1] = 1.0
        for t in range(T - 2, -1, -1):
            be[t] = (A @ (B[t + 1] * be[t + 1])) / c[t + 1]
        g = al * be
        g /= g.sum(axis=1, keepdims=True)
        xi = np.zeros((K, K))
        for t in range(T - 1):
            m = al[t][:, None] * A * (B[t + 1] * be[t + 1])[None] / c[t + 1]
            xi += m / m.sum()
        pi = g[0]
        A = xi / xi.sum(axis=1, keepdims=True)
        w = g.sum(axis=0)
        mu = (g.T @ X) / w[:, None]
        var = np.maximum((g.T @ X ** 2) / w[:, None] - mu ** 2, 1e-10)
        if abs(ll - prev) < tol * (1 + abs(ll)):
            conv = True
            break
        prev = ll
    order = np.argsort(var[:, 0])                               # state 0 = lowest variance of feature 0
    B, _ = emis(mu, var)
    f = np.empty((T, K))                                        # filtered (forward) probabilities
    f[0] = pi * B[0] / (pi * B[0]).sum()
    for t in range(1, T):
        v = (f[t - 1] @ A) * B[t]
        f[t] = v / v.sum()
    f = f[:, order]
    return {"status": OK if conv else FIT_FAILED, "converged": conv, "iterations": it + 1, "log_likelihood": ll,
            "means": mu[order].tolist(), "variances": var[order].tolist(), "transition": A[np.ix_(order, order)].tolist(),
            "filtered_last": f[-1].tolist(), "filtered": f, "state_now": int(np.argmax(f[-1])),
            "labeling": "durumlar 1. özelliğin varyansına göre sıralı (0 = en sakin); refit sonrası numara değişebilir"}


# ------------------------------------------------------------------ SM29
def _lagmat(Y, p):
    T = Y.shape[0]
    return np.column_stack([np.ones(T - p)] + [Y[p - i - 1:T - i - 1] for i in range(p)]), Y[p:]


def var_fit(Y, max_lag=4, criterion="aic", test_frac=0.2, min_samples=100) -> dict:
    """VAR(p) by OLS per equation; p chosen by AIC/BIC on the training part; stability = all companion eigenvalues
    inside the unit circle; residual lag-1 autocorrelation; out-of-sample one-step RMSE vs a zero-return forecast."""
    Y = np.asarray(Y, float)
    if Y.ndim != 2 or Y.shape[1] < 2:
        return {"status": INVALID, "reason": "2+ seri gerekir"}
    if Y.shape[0] < min_samples:
        return {"status": INSUFFICIENT}
    if not np.isfinite(Y).all():
        return {"status": INVALID}
    n_test = int(Y.shape[0] * test_frac)
    tr = Y[:-n_test] if n_test else Y
    k = Y.shape[1]
    best = None
    for p in range(1, max_lag + 1):
        X, Z = _lagmat(tr, p)
        B, *_ = np.linalg.lstsq(X, Z, rcond=None)
        E = Z - X @ B
        S = E.T @ E / E.shape[0]
        sign, ld = np.linalg.slogdet(S)
        if sign <= 0:
            continue
        npar = k * (1 + k * p)
        ic = ld + (2 * npar / E.shape[0] if criterion == "aic" else npar * math.log(E.shape[0]) / E.shape[0])
        if best is None or ic < best[0]:
            best = (ic, p, B, E)
    if best is None:
        return {"status": FIT_FAILED}
    ic, p, B, E = best
    comp = np.zeros((k * p, k * p))
    comp[:k] = B[1:].T
    if p > 1:
        comp[k:, :-k] = np.eye(k * (p - 1))
    eig = np.abs(np.linalg.eigvals(comp))
    out = {"status": OK, "lag": p, "criterion": criterion, "ic": float(ic), "coef": B.tolist(),
           "stable": bool(eig.max() < 1), "max_eigenvalue": float(eig.max()),
           "resid_lag1_autocorr": [float(np.corrcoef(E[1:, j], E[:-1, j])[0, 1]) for j in range(k)]}
    if n_test:
        Xt, Zt = _lagmat(Y[-(n_test + p):], p)
        err = Zt - Xt @ B
        out["oos_rmse"] = np.sqrt((err ** 2).mean(axis=0)).tolist()
        out["oos_rmse_zero_forecast"] = np.sqrt((Zt ** 2).mean(axis=0)).tolist()
    return out


# ------------------------------------------------------------------ SM30
def granger(y, x, max_lag=4, significance_level=0.05, fdr_enabled=True, fdr_threshold=0.05, min_samples=60) -> dict:
    """Does the past of x improve the prediction of y beyond y's own past?  F test per lag 1..max_lag; with FDR the
    lags are corrected (BH).  Predictive precedence only - NOT economic causation."""
    yv, xv = _a(y), _a(x)
    if yv.size != xv.size:
        return {"status": INVALID}
    if yv.size < min_samples:
        return {"status": INSUFFICIENT}
    res = []
    for p in range(1, max_lag + 1):
        T = yv.size
        Yl = np.column_stack([yv[p - i - 1:T - i - 1] for i in range(p)])
        Xl = np.column_stack([xv[p - i - 1:T - i - 1] for i in range(p)])
        z = yv[p:]
        Xr = np.column_stack([np.ones(T - p), Yl])
        Xu = np.column_stack([Xr, Xl])
        er = z - Xr @ np.linalg.lstsq(Xr, z, rcond=None)[0]
        eu = z - Xu @ np.linalg.lstsq(Xu, z, rcond=None)[0]
        rss_r, rss_u = float(er @ er), float(eu @ eu)
        d2 = (T - p) - Xu.shape[1]
        if d2 <= 0 or rss_u <= 0:
            res.append({"lag": p, "F": None, "p_value": None})
            continue
        F = ((rss_r - rss_u) / p) / (rss_u / d2)
        res.append({"lag": p, "F": F, "p_value": f_sf(F, p, d2), "df": [p, d2]})
    ps = [r["p_value"] for r in res]
    if fdr_enabled:
        fd = bh_fdr(ps, fdr_threshold)
        for r, rej, adj in zip(res, fd["rejected"], fd["adjusted"]):
            r["significant"], r["p_adjusted"] = rej, adj
    else:
        for r in res:
            r["significant"] = r["p_value"] is not None and r["p_value"] < significance_level
    return {"status": OK, "lags": res, "any_significant": any(r["significant"] for r in res),
            "note": "Granger öncelliği tahmin gücüdür, ekonomik neden-sonuç değildir"}


# ------------------------------------------------------------------ SM32
def pbo_cscv(M, n_partitions=8, metric="mean", min_configurations=4, min_observations=40, max_combinations=2000) -> dict:
    """Bailey, Borwein, Lopez de Prado & Zhu (2016) CSCV.  M: T x N matrix of per-period returns of N configurations
    over the SAME periods.  For every split of the S blocks into halves: choose the IS-best configuration, find its
    relative rank OOS, logit lambda = ln(w/(1-w)).  PBO = share of splits with lambda <= 0."""
    M = np.asarray(M, float)
    if M.ndim != 2 or M.shape[1] < min_configurations:
        return {"status": INSUFFICIENT, "reason": "en az %d konfigürasyon gerekir" % min_configurations}
    T, N = M.shape
    S = int(n_partitions)
    if S % 2 or T < max(min_observations, S * 2):
        return {"status": INSUFFICIENT, "reason": "gözlem sayısı veya çift bölüm sayısı"}
    if not np.isfinite(M).all():
        return {"status": INVALID}
    blocks = np.array_split(np.arange(T), S)

    def perf(rows):
        x = M[rows]
        if metric == "sharpe":
            sd = x.std(axis=0, ddof=1)
            return np.where(sd > 0, x.mean(axis=0) / np.where(sd > 0, sd, 1), 0.0)
        return x.mean(axis=0)

    combos = list(itertools.combinations(range(S), S // 2))[:max_combinations]
    lams, degr = [], []
    for c in combos:
        is_rows = np.concatenate([blocks[i] for i in c])
        oos_rows = np.concatenate([blocks[i] for i in range(S) if i not in c])
        pis, poos = perf(is_rows), perf(oos_rows)
        best = int(np.argmax(pis))
        rank = (np.sum(poos < poos[best]) + 0.5 * (np.sum(poos == poos[best]) - 1) + 1) / (N + 1)
        lams.append(math.log(rank / (1 - rank)))
        degr.append((float(pis[best]), float(poos[best])))
    lam = np.array(lams)
    d = np.array(degr)
    slope = float(np.polyfit(d[:, 0], d[:, 1], 1)[0]) if len(d) > 2 and np.ptp(d[:, 0]) > 0 else None
    return {"status": OK, "pbo": float(np.mean(lam <= 0)), "experiment_count": len(combos), "configurations": N,
            "observations": T, "partitions": S, "lambda_median": float(np.median(lam)),
            "is_selection_mean_perf": float(d[:, 0].mean()), "oos_of_selected_mean_perf": float(d[:, 1].mean()),
            "performance_degradation_slope": slope, "metric": metric}


# ---------------------------------------------------------------------------------------------- MacKinnon p-value
# MacKinnon (1994) "Approximate asymptotic distribution functions for unit-root and cointegration tests" (JBES 12),
# constant-only case ("c"), N = number of I(1) variables in the cointegrating regression (N=1: ADF, N=2: Engle-Granger
# with one regressor).  p = Phi(polynomial(tau)).  The same tables are used by statsmodels' mackinnonp.  ASYMPTOTIC:
# for short samples the finite-sample critical values (core.mackinnon_cv) remain the decision reference.
_MK_TAU_MAX_C = [2.74, 0.92, 0.55, 0.61, 0.79, 1.0]
_MK_TAU_MIN_C = [-18.83, -18.86, -23.48, -28.07, -25.96, -23.27]
_MK_TAU_STAR_C = [-1.61, -2.62, -3.13, -3.47, -3.78, -3.93]
_MK_SMALLP_C = [[2.1659, 1.4412, 0.038269], [2.92, 1.5012, 0.039796], [3.4699, 1.4856, 0.03164],
                [3.9673, 1.4777, 0.026315], [4.5509, 1.5338, 0.029545], [5.1399, 1.6036, 0.034445]]
_MK_LARGEP_C = [[1.7339, 0.93202, -0.12745, -0.0010368], [2.1945, 0.64695, -0.29198, -0.042377],
                [2.5893, 0.45168, -0.36529, -0.05074], [3.0387, 0.45452, -0.33666, -0.04547],
                [3.5049, 0.42955, -0.33555, -0.04545], [3.9399, 0.42253, -0.32842, -0.04359]]


def _norm_cdf(z):
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def mackinnon_pvalue(tau, n_vars=1) -> float | None:
    """Asymptotic p-value of an ADF (n_vars=1) or Engle-Granger (n_vars=2) tau statistic, constant term."""
    if tau is None or not math.isfinite(tau) or not 1 <= n_vars <= 6:
        return None
    i = n_vars - 1
    if tau > _MK_TAU_MAX_C[i]:
        return 1.0
    if tau < _MK_TAU_MIN_C[i]:
        return 0.0
    c = _MK_SMALLP_C[i] if tau <= _MK_TAU_STAR_C[i] else _MK_LARGEP_C[i]
    return float(_norm_cdf(sum(ci * tau ** k for k, ci in enumerate(c))))
