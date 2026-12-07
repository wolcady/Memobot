"""Statistical Intelligence Engine - pure numpy model functions (MEMOBOT-OPT-003 M / N / U3).

Rules: no scipy / statsmodels; every function returns plain floats / lists / dicts; an input that is too short or
not finite gives {"status": "INSUFFICIENT_SAMPLE"} or {"status": "INVALID_INPUT"} - never an estimate.  p-values
that need distribution tables we do not have are NOT produced (the statistic + MacKinnon critical values are).
The mathematical result is kept separate from any trading interpretation (a model never emits LONG / SHORT).
"""
from __future__ import annotations

import math

import numpy as np

OK = "OK"
INSUFFICIENT = "INSUFFICIENT_SAMPLE"
INVALID = "INVALID_INPUT"


def _arr(x) -> np.ndarray:
    return np.asarray(x, dtype=np.float64).ravel()


def _check(x, n_min) -> str | None:
    if x.size < n_min:
        return INSUFFICIENT
    if not np.isfinite(x).all():
        return INVALID
    return None


def _f(v):
    v = float(v)
    return v if math.isfinite(v) else None


# ------------------------------------------------------------------ SM01-SM04 descriptive
def rolling_mean_std(x, window: int) -> dict:
    """SM01: mean and sample std (ddof=1) of the last `window` values."""
    a = _arr(x)
    e = _check(a, max(2, window))
    if e:
        return {"status": e}
    w = a[-window:]
    return {"status": OK, "mean": _f(w.mean()), "std": _f(w.std(ddof=1)), "n": int(window)}


def zscore(x, window: int) -> dict:
    """SM02: (x_t - mean) / std over the window ENDING AT t (x_t included - the caller decides about look-ahead by
    passing only closed data)."""
    r = rolling_mean_std(x, window)
    if r["status"] != OK:
        return r
    sd = r["std"]
    if not sd or sd <= 0:
        return {"status": INVALID, "reason": "ZERO_VARIANCE"}
    return {"status": OK, "z": _f((_arr(x)[-1] - r["mean"]) / sd), "mean": r["mean"], "std": sd, "n": r["n"]}


def robust_zscore(x, window: int) -> dict:
    """SM03: (x_t - median) / (1.4826 * MAD)."""
    a = _arr(x)
    e = _check(a, max(3, window))
    if e:
        return {"status": e}
    w = a[-window:]
    med = float(np.median(w))
    mad = float(np.median(np.abs(w - med)))
    if mad <= 0:
        return {"status": INVALID, "reason": "ZERO_MAD"}
    return {"status": OK, "robust_z": _f((a[-1] - med) / (1.4826 * mad)), "median": med, "mad": mad, "n": int(window)}


def percentile_rank(x, window: int) -> dict:
    """SM04: share of the window strictly below x_t, ties counted half (0..100)."""
    a = _arr(x)
    e = _check(a, max(2, window))
    if e:
        return {"status": e}
    w, v = a[-window:-1], a[-1]
    pr = (np.sum(w < v) + 0.5 * np.sum(w == v)) / w.size * 100.0
    return {"status": OK, "percentile": _f(pr), "n": int(window)}


# ------------------------------------------------------------------ SM05-SM06 regression
def ols(y, X, add_const=True) -> dict:
    """SM05: least squares y = a + X b.  Returns coefficients, standard errors, t-stats, R², residuals' std."""
    yv = _arr(y)
    Xm = np.asarray(X, dtype=np.float64)
    if Xm.ndim == 1:
        Xm = Xm[:, None]
    if Xm.shape[0] != yv.size:
        return {"status": INVALID, "reason": "SHAPE_MISMATCH"}
    if add_const:
        Xm = np.column_stack([np.ones(yv.size), Xm])
    n, k = Xm.shape
    if n <= k + 1:
        return {"status": INSUFFICIENT}
    if not (np.isfinite(yv).all() and np.isfinite(Xm).all()):
        return {"status": INVALID}
    beta, *_ = np.linalg.lstsq(Xm, yv, rcond=None)
    res = yv - Xm @ beta
    sse = float(res @ res)
    sst = float(((yv - yv.mean()) ** 2).sum())
    s2 = sse / (n - k)
    try:
        cov = s2 * np.linalg.inv(Xm.T @ Xm)
        se = np.sqrt(np.clip(np.diag(cov), 0, None))
    except np.linalg.LinAlgError:
        return {"status": INVALID, "reason": "SINGULAR"}
    t = np.where(se > 0, beta / np.where(se > 0, se, 1), np.nan)
    return {"status": OK, "coef": [_f(b) for b in beta], "se": [_f(s) for s in se], "t": [_f(v) for v in t],
            "r2": _f(1 - sse / sst) if sst > 0 else None, "resid_std": _f(math.sqrt(s2)), "n": int(n),
            "residuals": res}


def slope_r2(x, window: int) -> dict:
    """SM06: OLS of the last `window` values on time 0..w-1: slope, slope t-stat, R², slope in % of mean per bar."""
    a = _arr(x)
    e = _check(a, max(4, window))
    if e:
        return {"status": e}
    w = a[-window:]
    r = ols(w, np.arange(window, dtype=np.float64))
    if r["status"] != OK:
        return r
    m = float(np.mean(w))
    return {"status": OK, "slope": r["coef"][1], "slope_t": r["t"][1], "r2": r["r2"],
            "slope_pct_per_bar": _f(r["coef"][1] / m * 100) if m else None, "n": int(window)}


# ------------------------------------------------------------------ SM07-SM09 correlation
def pearson(x, y) -> dict:
    """SM07."""
    a, b = _arr(x), _arr(y)
    if a.size != b.size:
        return {"status": INVALID, "reason": "SHAPE_MISMATCH"}
    e = _check(a, 3) or _check(b, 3)
    if e:
        return {"status": e}
    sa, sb = a.std(), b.std()
    if sa <= 0 or sb <= 0:
        return {"status": INVALID, "reason": "ZERO_VARIANCE"}
    r = float(((a - a.mean()) * (b - b.mean())).mean() / (sa * sb))
    r = max(-1.0, min(1.0, r))
    n = a.size
    # Fisher z 95 % interval (normal approximation, documented)
    if n > 3 and abs(r) < 1:
        z, s = math.atanh(r), 1 / math.sqrt(n - 3)
        ci = [math.tanh(z - 1.959964 * s), math.tanh(z + 1.959964 * s)]
    else:
        ci = [None, None]
    return {"status": OK, "r": r, "n": int(n), "ci95": ci}


def _rank(a):
    order = a.argsort(kind="mergesort")
    r = np.empty(a.size)
    r[order] = np.arange(a.size, dtype=np.float64)
    # average ranks for ties
    vals, inv, cnt = np.unique(a, return_inverse=True, return_counts=True)
    if (cnt > 1).any():
        sums = np.bincount(inv, weights=r)
        r = sums[inv] / cnt[inv]
    return r


def spearman(x, y) -> dict:
    """SM08: Pearson on average ranks."""
    a, b = _arr(x), _arr(y)
    if a.size != b.size:
        return {"status": INVALID, "reason": "SHAPE_MISMATCH"}
    e = _check(a, 3) or _check(b, 3)
    if e:
        return {"status": e}
    out = pearson(_rank(a), _rank(b))
    if out["status"] == OK:
        out["rho"] = out.pop("r")
    return out


def cross_correlation(lead, lag, max_lag: int) -> dict:
    """SM09: corr(lead_t, lag_{t+k}) for k = -max_lag..max_lag; best positive k = `lead` leads by k bars."""
    a, b = _arr(lead), _arr(lag)
    if a.size != b.size:
        return {"status": INVALID, "reason": "SHAPE_MISMATCH"}
    if a.size < max_lag + 10:
        return {"status": INSUFFICIENT}
    out = {}
    for k in range(-max_lag, max_lag + 1):
        if k >= 0:
            x, y = a[:a.size - k], b[k:]
        else:
            x, y = a[-k:], b[:b.size + k]
        p = pearson(x, y)
        out[k] = p.get("r") if p["status"] == OK else None
    best = max((k for k in out if out[k] is not None), key=lambda k: abs(out[k]), default=None)
    return {"status": OK, "by_lag": out, "best_lag": best, "best_r": out.get(best) if best is not None else None}


# ------------------------------------------------------------------ SM10-SM12 stationarity / cointegration
# MacKinnon (2010) response surface, constant (no trend): tau critical values c(T) = b0 + b1/T + b2/T² (+ b3/T³)
_MK = {1: {"1%": (-3.43035, -6.5393, -16.786, -79.433), "5%": (-2.86154, -2.8903, -4.234, -40.040),
           "10%": (-2.56677, -1.5384, -2.809, 0.0)},
       2: {"1%": (-3.89644, -10.9519, -33.527, 0.0), "5%": (-3.33613, -6.1101, -6.823, 0.0),
           "10%": (-3.04445, -4.2412, -2.720, 0.0)}}


def mackinnon_cv(n_vars: int, T: int) -> dict:
    c = _MK[n_vars]
    return {k: b0 + b1 / T + b2 / T ** 2 + b3 / T ** 3 for k, (b0, b1, b2, b3) in c.items()}


def adf(x, lags: int = 1, n_vars: int = 1) -> dict:
    """SM11: Augmented Dickey-Fuller with constant: dx_t = a + g x_{t-1} + sum c_i dx_{t-i} + e.  Statistic = t(g).
    Decision at 5 % from MacKinnon critical values; a p-value is NOT produced (no distribution table)."""
    a = _arr(x)
    e = _check(a, 20 + lags)
    if e:
        return {"status": e}
    d = np.diff(a)
    y = d[lags:]
    cols = [a[lags:-1]] + [d[lags - i:-i] for i in range(1, lags + 1)]
    r = ols(y, np.column_stack(cols))
    if r["status"] != OK:
        return r
    stat = r["t"][1]
    cv = mackinnon_cv(n_vars, y.size)
    return {"status": OK, "adf_stat": stat, "critical_values": cv, "lags": lags, "n": int(y.size),
            "stationary_5pct": stat is not None and stat < cv["5%"], "p_value": None,
            "p_value_note": "p-değeri üretilmez (dağılım tablosu yok); kritik değerlerle karar verilir"}


def engle_granger(y, x, lags: int = 1) -> dict:
    """SM10: step 1 OLS y = a + b x; step 2 ADF on residuals with N=2 MacKinnon critical values."""
    yv, xv = _arr(y), _arr(x)
    if yv.size != xv.size:
        return {"status": INVALID, "reason": "SHAPE_MISMATCH"}
    r = ols(yv, xv)
    if r["status"] != OK:
        return r
    t = adf(r["residuals"], lags=lags, n_vars=2)
    if t["status"] != OK:
        return t
    return {"status": OK, "alpha": r["coef"][0], "beta": r["coef"][1], "r2": r["r2"], "resid_std": r["resid_std"],
            "adf_stat": t["adf_stat"], "critical_values": t["critical_values"],
            "cointegrated_5pct": t["stationary_5pct"], "n": r["n"], "p_value": None}


def ar1_half_life(x) -> dict:
    """SM12: dx_t = a + g x_{t-1}; phi = 1 + g; half-life = -ln 2 / ln(phi) for 0 < phi < 1."""
    a = _arr(x)
    e = _check(a, 20)
    if e:
        return {"status": e}
    r = ols(np.diff(a), a[:-1])
    if r["status"] != OK:
        return r
    phi = 1 + r["coef"][1]
    hl = -math.log(2) / math.log(phi) if 0 < phi < 1 else None
    return {"status": OK, "phi": _f(phi), "half_life_bars": _f(hl) if hl is not None else None,
            "mean_reverting": hl is not None, "n": r["n"]}


# ------------------------------------------------------------------ SM13-SM17 volatility / covariance / beta
def log_returns(prices) -> np.ndarray:
    p = _arr(prices)
    return np.diff(np.log(p))


def historical_vol(prices, window: int, periods_per_year: float | None = None) -> dict:
    """SM13: std of log returns (ddof=1); annualised only when periods_per_year is given."""
    p = _arr(prices)
    e = _check(p, window + 1)
    if e:
        return {"status": e}
    if (p <= 0).any():
        return {"status": INVALID, "reason": "NON_POSITIVE_PRICE"}
    r = log_returns(p[-(window + 1):])
    s = float(r.std(ddof=1))
    return {"status": OK, "vol": s, "annualised": _f(s * math.sqrt(periods_per_year)) if periods_per_year else None,
            "n": int(window)}


def ewma_vol(returns, lam: float = 0.94, min_n: int = 20) -> dict:
    """SM14: RiskMetrics sigma²_t = lam sigma²_{t-1} + (1-lam) r²_{t-1}; seeded with the first min_n sample var."""
    r = _arr(returns)
    e = _check(r, min_n + 1)
    if e:
        return {"status": e}
    if not 0 < lam < 1:
        return {"status": INVALID, "reason": "LAMBDA_RANGE"}
    v = float(r[:min_n].var(ddof=1))
    for x in r[min_n:]:
        v = lam * v + (1 - lam) * x * x
    return {"status": OK, "vol": math.sqrt(v), "variance": v, "lambda": lam, "n": int(r.size)}


def covariance(R) -> dict:
    """SM15: sample covariance of a T x N return matrix (ddof=1)."""
    M = np.asarray(R, dtype=np.float64)
    if M.ndim != 2 or M.shape[0] < M.shape[1] + 2:
        return {"status": INSUFFICIENT}
    if not np.isfinite(M).all():
        return {"status": INVALID}
    return {"status": OK, "cov": np.cov(M, rowvar=False, ddof=1).tolist(), "n": int(M.shape[0])}


def ledoit_wolf(R) -> dict:
    """SM16: Ledoit-Wolf (2004) shrinkage towards scaled identity mu*I; returns the shrunk matrix and intensity."""
    X = np.asarray(R, dtype=np.float64)
    if X.ndim != 2 or X.shape[0] < 3:
        return {"status": INSUFFICIENT}
    if not np.isfinite(X).all():
        return {"status": INVALID}
    n, p = X.shape
    Xc = X - X.mean(axis=0)
    S = Xc.T @ Xc / n
    mu = np.trace(S) / p
    F = mu * np.eye(p)
    d2 = float(((S - F) ** 2).sum()) / p
    b2 = 0.0
    for i in range(n):
        xi = Xc[i][:, None]
        b2 += float(((xi @ xi.T - S) ** 2).sum())
    b2 = min(b2 / n ** 2 / p, d2)
    delta = b2 / d2 if d2 > 0 else 1.0
    return {"status": OK, "cov": (delta * F + (1 - delta) * S).tolist(), "shrinkage": delta, "n": int(n)}


def beta(asset_returns, market_returns) -> dict:
    """SM17: OLS beta of the asset on the market (e.g. BTC) returns, with R² and t-stat."""
    r = ols(_arr(asset_returns), _arr(market_returns))
    if r["status"] != OK:
        return r
    return {"status": OK, "alpha": r["coef"][0], "beta": r["coef"][1], "beta_t": r["t"][1], "r2": r["r2"], "n": r["n"]}


# ------------------------------------------------------------------ SM18 regime (rule based, transparent)
def market_regime(prices, window: int = 96, trend_r2: float = 0.3, vol_window: int = 96, vol_hist: int = 480) -> dict:
    """SM18: TREND_UP / TREND_DOWN when the window's slope R² >= trend_r2, else RANGE; volatility regime from the
    percentile of the current vol among past rolling vols (LOW < 33, HIGH > 67).  Rule based, no training."""
    p = _arr(prices)
    e = _check(p, max(window, vol_window + vol_hist) + 1)
    if e:
        return {"status": e}
    s = slope_r2(np.log(p), window)
    if s["status"] != OK:
        return s
    trend = "RANGE" if (s["r2"] or 0) < trend_r2 else ("TREND_UP" if s["slope"] > 0 else "TREND_DOWN")
    r = log_returns(p)
    # son vol_hist pencerenin std'si tek vektörel çağrıda (eski Python döngüsüyle bit-bit aynı sonuç; backtestte
    # çubuk başına 480 ayrı np.std çağrısı toplam sürenin ~yarısıydı)
    vols = np.lib.stride_tricks.sliding_window_view(r, vol_window)[-vol_hist:].std(axis=1, ddof=1)
    cur = vols[-1]
    pct = float((np.sum(vols[:-1] < cur) + 0.5 * np.sum(vols[:-1] == cur)) / (vols.size - 1) * 100)
    vreg = "LOW_VOL" if pct < 33 else ("HIGH_VOL" if pct > 67 else "NORMAL_VOL")
    return {"status": OK, "market_regime": trend, "volatility_regime": vreg, "trend_r2": s["r2"],
            "slope_pct_per_bar": s["slope_pct_per_bar"], "vol_percentile": pct}


# ------------------------------------------------------------------ H01 adaptive regime (OPT-004 T15)
H01_MODE = "OBSERVE"            # OFF | OBSERVE | SHADOW.  User-approved default OBSERVE: recorded only, never used in a
H01_MODES = ("OFF", "OBSERVE", "SHADOW")   # score, a gate or a strategy.  OFF computes nothing.
H01_MAXLEN = 600


class AdaptiveRegime:
    """H01: rolling closed-15m-close buffer + the existing market_regime() (SM18) - no second regime model.
    Only CLOSED bar closes are fed.  Too little history -> INSUFFICIENT_HISTORY (never a guessed regime)."""
    MIN_BARS = 577              # market_regime(): max(window 96, vol_window 96 + vol_hist 480) + 1

    def __init__(self, maxlen: int = H01_MAXLEN):
        from collections import deque
        self.closes = deque(maxlen=max(int(maxlen), self.MIN_BARS))
        self.rejected = 0
        self._cache = None

    def mode(self) -> str:
        return H01_MODE

    def update(self, close) -> bool:
        if self.mode() == "OFF":
            return False                                   # OFF: nothing is stored or computed
        try:
            c = float(close)
        except (TypeError, ValueError):
            c = float("nan")
        if not math.isfinite(c) or c <= 0:
            self.rejected += 1                             # never filled in; the bar is skipped and counted
            return False
        self.closes.append(c)
        self._cache = None
        return True

    def view(self) -> dict:
        mode = self.mode()
        if mode == "OFF":
            return {"mode": "OFF", "status": "UNRATED", "reasons": ["H01_MODE_OFF"]}
        if mode not in H01_MODES:
            return {"mode": str(mode), "status": "UNRATED", "reasons": ["H01_MODE_INVALID"]}
        if self._cache is not None and self._cache["mode"] == mode:
            return dict(self._cache)
        n = len(self.closes)
        base = {"mode": mode, "bars": n, "min_bars": self.MIN_BARS}
        if n < self.MIN_BARS:
            out = {**base, "status": "INSUFFICIENT_HISTORY", "market_regime": None, "volatility_regime": None,
                   "trend_r2": None, "vol_percentile": None, "reasons": ["INSUFFICIENT_HISTORY"]}
        else:
            r = market_regime(list(self.closes))
            if r.get("status") != OK:
                st = "INSUFFICIENT_HISTORY" if r.get("status") == INSUFFICIENT else "UNRATED"
                out = {**base, "status": st, "market_regime": None, "volatility_regime": None, "trend_r2": None,
                       "vol_percentile": None, "reasons": [str(r.get("status"))]}
            else:
                out = {**base, "status": OK, "market_regime": r["market_regime"], "volatility_regime": r["volatility_regime"],
                       "trend_r2": _f(r["trend_r2"]), "vol_percentile": _f(r["vol_percentile"]), "reasons": []}
        self._cache = out
        return dict(out)


# ------------------------------------------------------------------ SM19-SM21 probability
def conditional_probability(outcomes, condition) -> dict:
    """SM19: P(win | condition) vs P(win) with counts (no smoothing here - see SM20)."""
    o = np.asarray(outcomes, dtype=bool)
    c = np.asarray(condition, dtype=bool)
    if o.size != c.size or o.size == 0:
        return {"status": INVALID if o.size else INSUFFICIENT}
    nc = int(c.sum())
    return {"status": OK if nc else INSUFFICIENT, "p_win": float(o.mean()), "n": int(o.size),
            "p_win_given": float(o[c].mean()) if nc else None, "n_given": nc}


def beta_binomial_shrink(wins: int, n: int, prior_mean: float, prior_strength: float) -> dict:
    """SM20: posterior mean (wins + m k) / (n + k) with a Beta(m k, (1-m) k) prior; 95 % equal-tail interval by the
    normal approximation of the Beta posterior (documented)."""
    if n < 0 or wins < 0 or wins > n or not 0 <= prior_mean <= 1 or prior_strength < 0:
        return {"status": INVALID}
    a = wins + prior_mean * prior_strength
    b = (n - wins) + (1 - prior_mean) * prior_strength
    if a + b <= 0:
        return {"status": INSUFFICIENT}
    m = a / (a + b)
    v = a * b / ((a + b) ** 2 * (a + b + 1))
    s = math.sqrt(v)
    return {"status": OK, "raw": (wins / n) if n else None, "shrunk": m, "n": int(n),
            "prior_mean": prior_mean, "prior_strength": prior_strength, "weight_on_data": n / (n + prior_strength)
            if (n + prior_strength) else None, "ci95": [max(0.0, m - 1.959964 * s), min(1.0, m + 1.959964 * s)]}


def wilson_interval(wins: int, n: int, z: float = 1.959964) -> dict:
    """SM21: Wilson score interval for a proportion."""
    if n <= 0:
        return {"status": INSUFFICIENT}
    p = wins / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return {"status": OK, "p": p, "lo": max(0.0, c - h), "hi": min(1.0, c + h), "n": int(n)}


def mean_ci_bootstrap(x, n_boot: int = 2000, seed: int = 7, block: int = 1) -> dict:
    """SM21 / SM26: (block) bootstrap 95 % interval of the mean; block=1 = iid bootstrap."""
    a = _arr(x)
    e = _check(a, max(5, 2 * block))
    if e:
        return {"status": e}
    rng = np.random.default_rng(seed)
    n = a.size
    nb = int(math.ceil(n / block))
    means = np.empty(n_boot)
    for i in range(n_boot):
        st = rng.integers(0, n - block + 1, size=nb)
        idx = (st[:, None] + np.arange(block)[None, :]).ravel()[:n]
        means[i] = a[idx].mean()
    return {"status": OK, "mean": float(a.mean()), "lo": float(np.percentile(means, 2.5)),
            "hi": float(np.percentile(means, 97.5)), "n": int(n), "n_boot": n_boot, "block": block, "seed": seed}


# ------------------------------------------------------------------ SM24 ranking
def cross_sectional_rank(values: dict) -> dict:
    """SM24: robust z (median / MAD across the cross-section) and percentile rank per key; None values excluded."""
    ks = [k for k, v in values.items() if v is not None and math.isfinite(float(v))]
    if len(ks) < 3:
        return {"status": INSUFFICIENT}
    a = np.array([float(values[k]) for k in ks])
    med = float(np.median(a))
    mad = float(np.median(np.abs(a - med)))
    r = _rank(a)
    out = {k: {"value": float(a[i]), "robust_z": _f((a[i] - med) / (1.4826 * mad)) if mad > 0 else None,
               "percentile": float(r[i] / (a.size - 1) * 100)} for i, k in enumerate(ks)}
    return {"status": OK, "ranks": out, "n": len(ks), "median": med, "mad": mad}


# ------------------------------------------------------------------ SM31 / SM33 validation & change
def deflated_sharpe(returns, n_trials: int, sr_variance: float | None = None) -> dict:
    """SM31: Bailey & Lopez de Prado (2014).  Expected max Sharpe of n_trials independent trials under the null
    SR0 = sqrt(V) * ((1-g) Z^-1(1-1/N) + g Z^-1(1-1/(N e))); DSR = Phi(((SR - SR0) sqrt(T-1)) / sqrt(1 - g3 SR +
    (g4-1)/4 SR²)).  V defaults to 1/(T-1) (variance of the SR estimator) when not given."""
    r = _arr(returns)
    e = _check(r, 10)
    if e:
        return {"status": e}
    if n_trials < 1:
        return {"status": INVALID}
    T = r.size
    sd = r.std(ddof=1)
    if sd <= 0:
        return {"status": INVALID, "reason": "ZERO_VARIANCE"}
    sr = float(r.mean() / sd)
    z = (r - r.mean()) / r.std(ddof=0)
    g3, g4 = float((z ** 3).mean()), float((z ** 4).mean())
    V = sr_variance if sr_variance is not None else 1.0 / (T - 1)
    em = 0.5772156649
    if n_trials > 1:
        sr0 = math.sqrt(V) * ((1 - em) * _ndtri(1 - 1 / n_trials) + em * _ndtri(1 - 1 / (n_trials * math.e)))
    else:
        sr0 = 0.0
    den = 1 - g3 * sr + (g4 - 1) / 4 * sr * sr
    if den <= 0:
        return {"status": INVALID, "reason": "MOMENT_DENOMINATOR"}
    dsr = _ndtr((sr - sr0) * math.sqrt(T - 1) / math.sqrt(den))
    return {"status": OK, "sharpe": sr, "sr0": sr0, "dsr": dsr, "skew": g3, "kurtosis": g4, "n": int(T),
            "n_trials": int(n_trials)}


def cusum(x, k: float = 0.5, h: float = 5.0, warmup: int = 30) -> dict:
    """SM33: two-sided standardised CUSUM; mean / std from the first `warmup` points; alarm when S > h."""
    a = _arr(x)
    e = _check(a, warmup + 5)
    if e:
        return {"status": e}
    mu, sd = a[:warmup].mean(), a[:warmup].std(ddof=1)
    if sd <= 0:
        return {"status": INVALID, "reason": "ZERO_VARIANCE"}
    sp = sn = 0.0
    alarms = []
    for i, v in enumerate(a[warmup:], start=warmup):
        zz = (v - mu) / sd
        sp, sn = max(0.0, sp + zz - k), max(0.0, sn - zz - k)
        if sp > h or sn > h:
            alarms.append({"index": i, "direction": "UP" if sp > h else "DOWN"})
            sp = sn = 0.0
    return {"status": OK, "alarms": alarms, "n": int(a.size), "k": k, "h": h}


def mahalanobis(x, X) -> dict:
    """SM34: distance of vector x from the rows of X (sample mean / covariance, pseudo-inverse)."""
    M = np.asarray(X, dtype=np.float64)
    v = _arr(x)
    if M.ndim != 2 or M.shape[0] < M.shape[1] + 2 or v.size != M.shape[1]:
        return {"status": INSUFFICIENT}
    if not (np.isfinite(M).all() and np.isfinite(v).all()):
        return {"status": INVALID}
    mu = M.mean(axis=0)
    S = np.cov(M, rowvar=False, ddof=1)
    d = v - mu
    return {"status": OK, "distance": _f(math.sqrt(max(0.0, float(d @ np.linalg.pinv(S) @ d)))), "n": int(M.shape[0])}


def risk_contribution(weights, cov) -> dict:
    """SM35: Euler risk contributions w_i (S w)_i / sigma_p; they sum to the portfolio volatility."""
    w = _arr(weights)
    S = np.asarray(cov, dtype=np.float64)
    if S.shape != (w.size, w.size):
        return {"status": INVALID}
    var = float(w @ S @ w)
    if var <= 0:
        return {"status": INVALID, "reason": "ZERO_VARIANCE"}
    sp = math.sqrt(var)
    rc = w * (S @ w) / sp
    return {"status": OK, "portfolio_vol": sp, "contributions": rc.tolist(), "share": (rc / sp).tolist()}


# ------------------------------------------------------------------ normal distribution helpers (no scipy)
def _ndtr(x: float) -> float:
    return 0.5 * math.erfc(-x / math.sqrt(2))


def _ndtri(p: float) -> float:
    """Inverse standard normal CDF (Acklam's rational approximation, |rel err| < 1.2e-9), refined by one Newton
    step on erfc."""
    if not 0 < p < 1:
        raise ValueError("p must be in (0, 1)")
    a = (-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02, 1.383577518672690e+02,
         -3.066479806614716e+01, 2.506628277459239e+00)
    b = (-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02, 6.680131188771972e+01,
         -1.328068155288572e+01)
    c = (-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00, -2.549732539343734e+00,
         4.374664141464968e+00, 2.938163982698783e+00)
    d = (7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00, 3.754408661907416e+00)
    pl = 0.02425
    if p < pl:
        q = math.sqrt(-2 * math.log(p))
        x = (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
            ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
    elif p > 1 - pl:
        q = math.sqrt(-2 * math.log(1 - p))
        x = -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
            ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1)
    else:
        q = p - 0.5
        r = q * q
        x = (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / \
            (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1)
    e = _ndtr(x) - p
    u = e * math.sqrt(2 * math.pi) * math.exp(x * x / 2)
    return x - u / (1 + x * u / 2)
