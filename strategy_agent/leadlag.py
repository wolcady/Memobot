"""Strategy 11 - Cross-Crypto Lead-Lag Momentum: model core (pure, deterministic, no I/O).

Used by the live S11 service (memobot/s11_service.py, 1-minute universe feed data_agent/minute.py) and by the
common backtest engine (backtest/engine.py).  Nothing here fetches data or creates an order.

Definitions (all times UTC; a 1-minute bar is identified by its CLOSE time tau = open_ms + 60 s)
  log price      p_i(tau) = ln(close of the 1m bar closing at tau)
  features       for every peer j != i and lag L in (1, 5, 10) minutes: p_j(tau) - p_j(tau - L)
                 (only bars that closed at or before tau)
  target         y_i(tau) = p_i(tau + 10) - p_i(tau)          (the next 10 minutes)
  training rows  tau in [T - train, T - 10 min] (every label is complete at the fit cut-off T)
  validation     the last `val_frac` of the rows (chronological); earlier rows whose 10-minute label
                 would reach into the validation period are purged (embargo = horizon); lambda is
                 chosen on that validation only, then the model is refit on all rows
  model          Adaptive LASSO (Zou 2006): ridge first stage -> weights w_j = 1/(|b_j|^gamma + eps),
                 L1 problem on the re-weighted standardised features solved by FISTA on the Gram
                 matrix (warm-started path).  Standardisation uses the fitted rows only.
  eligibility    a symbol needs every 1m close in [T - train - 20 min, T] (no gap, the last bar closing
                 exactly at T = not stale) and the last 24 h of quote volume; otherwise it is left out.
  universe       at most `universe_size` symbols ranked by the 24 h quote volume known at T.
  signal         at each 10-minute boundary: predictions ranked cross-sectionally; top quintile LONG only
                 if prediction > 0 and > round-trip cost estimate; bottom quintile SHORT only if < 0 and
                 |prediction| > cost.  A symbol with any open position gets no signal (no add, no reverse).
                 The 10-minute horizon is NOT a forced exit.
  failures       a zero-variance feature is dropped; a non-converged fit, a missing peer / feature or a
                 non-finite value gives NO prediction for that symbol (never a zero).
"""
from __future__ import annotations

import math
from array import array

try:                                      # required for S11 only (requirements.txt)
    import numpy as np
    NUMPY_OK = True
except ImportError:                        # pragma: no cover - reported as "unavailable", never replaced
    np = None
    NUMPY_OK = False

MIN = 60_000
HORIZON_MIN = 10
REBALANCE_MIN = 10
LAGS = (1, 5, 10)
MAXLAG = max(LAGS)
VERSION = "0.2.0"
NAN = float("nan")

DEFAULTS = {"train_minutes": 2880, "refit_minutes": 60, "val_frac": 0.2, "n_lambda": 12, "lambda_min_ratio": 0.01,
            "gamma": 1.0, "ridge_alpha": 1.0, "max_iter": 2000, "tol": 1e-6, "min_symbols": 20,
            "universe_size": 100, "quantile": 0.2, "sample_every_min": 1, "volume_window_minutes": 1440,
            "fit_lead_minutes": 5, "model_max_age_minutes": 180}


class LeadLagError(RuntimeError):
    pass


def need_numpy():
    if not NUMPY_OK:
        raise LeadLagError("NUMPY_MISSING")


def history_minutes(p) -> int:
    return int(p["train_minutes"]) + HORIZON_MIN + MAXLAG


# ------------------------------------------------------------------ 1-minute store
class MinuteStore:
    """Closed 1m bars per symbol, indexed by close time (contiguous arrays, NaN = missing minute).
    A bar is stored once; a missing minute stays NaN until a verified bar for it arrives (repair)."""

    def __init__(self, keep_minutes=4400):
        self.keep = int(keep_minutes)
        self.s: dict[str, dict] = {}

    @classmethod
    def from_dict(cls, data: dict, keep_minutes=10 ** 7):
        st = cls(keep_minutes)
        for sym, ser in data.items():
            for tau in sorted(ser):
                r = ser[tau]
                st.add(sym, tau, r.get("c"), r.get("q"))
        return st

    def symbols(self):
        return list(self.s)

    def add(self, sym, close_ms, c, q) -> str:
        if close_ms % MIN:
            return "NOT_ON_MINUTE"
        try:
            c, q = float(c), float(q)
        except (TypeError, ValueError):
            return "INVALID"
        if not (c > 0 and math.isfinite(c)) or not (q >= 0 and math.isfinite(q)):
            return "INVALID"
        e = self.s.get(sym)
        if e is None:
            self.s[sym] = {"t0": close_ms, "c": array("d", [c]), "q": array("d", [q])}
            return "OK"
        k = (close_ms - e["t0"]) // MIN
        if k < 0:
            if -k > self.keep:
                return "TOO_OLD"
            pad = array("d", [NAN]) * (-k)
            e["c"], e["q"] = pad + e["c"], pad + e["q"]
            e["t0"] = close_ms
            k = 0
        n = len(e["c"])
        if k < n:
            if math.isnan(e["c"][k]):
                e["c"][k], e["q"][k] = c, q
                return "REPAIRED"
            return "DUPLICATE"
        if k > n:
            gap = array("d", [NAN]) * (k - n)
            e["c"].extend(gap)
            e["q"].extend(gap)
        e["c"].append(c)
        e["q"].append(q)
        extra = len(e["c"]) - self.keep
        if extra > 600:                                   # trim in chunks
            del e["c"][:extra]
            del e["q"][:extra]
            e["t0"] += extra * MIN
        return "OK" if k == n else f"GAP:{k - n}"

    def last(self, sym):
        e = self.s.get(sym)
        if not e:
            return None
        for k in range(len(e["c"]) - 1, -1, -1):
            if not math.isnan(e["c"][k]):
                return e["t0"] + k * MIN
        return None

    def get(self, sym, tau):
        e = self.s.get(sym)
        if e is None:
            return None
        k = (tau - e["t0"]) // MIN
        if tau % MIN or k < 0 or k >= len(e["c"]) or math.isnan(e["c"][k]):
            return None
        return e["c"][k], e["q"][k]

    def series(self, sym, t_from, t_to, field="c"):
        """np array over [t_from, t_to] (both close times, inclusive); NaN where missing / outside."""
        need_numpy()
        n = (t_to - t_from) // MIN + 1
        out = np.full(n, np.nan)
        e = self.s.get(sym)
        if e is None or n <= 0:
            return out
        a = (t_from - e["t0"]) // MIN
        lo, hi = max(0, a), min(len(e[field]), a + n)
        if hi > lo:
            out[lo - a:hi - a] = np.frombuffer(e[field], dtype=np.float64)[lo:hi]
        return out

    def missing(self, sym, t_from, t_to) -> list[int]:
        s = self.series(sym, t_from, t_to)
        return [t_from + int(k) * MIN for k in np.flatnonzero(np.isnan(s))]


def as_store(data):
    return data if isinstance(data, MinuteStore) else MinuteStore.from_dict(data)


# ------------------------------------------------------------------ universe (as of T)
def universe_at(store, T: int, p: dict, exclude=(), candidates=None) -> tuple[list, dict]:
    need_numpy()
    store = as_store(store)
    why, vols = {}, {}
    if T % MIN:
        return [], {"*": "T_NOT_ON_MINUTE"}
    h = history_minutes(p)
    vw = int(p["volume_window_minutes"])
    for s in (candidates if candidates is not None else store.symbols()):
        if s in exclude:
            why[s] = "EXCLUDED_BY_SYSTEM_FILTER"
            continue
        if store.get(s, T) is None:
            why[s] = "STALE_OR_MISSING_LAST_BAR"
            continue
        if np.isnan(store.series(s, T - h * MIN, T)).any():
            why[s] = "INCOMPLETE_1M_HISTORY"
            continue
        q = store.series(s, T - (vw - 1) * MIN, T, "q")
        if np.isnan(q).any():
            why[s] = "VOLUME_HISTORY_INCOMPLETE"
            continue
        vols[s] = float(q.sum())
    ranked = sorted(vols, key=lambda s: (-vols[s], s))[: int(p["universe_size"])]
    for s in vols:
        if s not in ranked:
            why[s] = "OUTSIDE_UNIVERSE_SIZE"
    return ranked, why


def feature_names(target, universe):
    return [f"{j}:r{L}m" for j in universe if j != target for L in LAGS]


def training_rows(T: int, p: dict) -> list[int]:
    last = T - HORIZON_MIN * MIN
    first = T - int(p["train_minutes"]) * MIN
    step = max(1, int(p["sample_every_min"])) * MIN
    return list(range(first, last + 1, step))


def split_rows(rows: list[int], p: dict) -> tuple[list[int], list[int]]:
    nv = max(1, int(len(rows) * p["val_frac"]))
    val = rows[-nv:]
    tr = [t for t in rows[:-nv] if t + HORIZON_MIN * MIN <= val[0]]
    return tr, val


# ------------------------------------------------------------------ panel
def panel(store, universe, T, p):
    """log closes [n_t, n_s] over [T - history, T]; raises when any value is missing."""
    store = as_store(store)
    t0 = T - history_minutes(p) * MIN
    L = np.column_stack([store.series(s, t0, T) for s in universe])
    if not np.isfinite(L).all() or (L <= 0).any():
        raise LeadLagError("PANEL_INCOMPLETE")
    return t0, np.log(L)


def _features(logC, ks):
    """[len(ks), n_s * 3]: column s*3 + l = return of symbol s over LAGS[l] minutes ending at row k."""
    ks = np.asarray(ks)
    F = np.stack([logC[ks] - logC[ks - L] for L in LAGS], axis=-1)
    return F.reshape(len(ks), -1)


def _labels(logC, ks):
    ks = np.asarray(ks)
    return logC[ks + HORIZON_MIN] - logC[ks]


def _cols(i, n_s, keep):
    c = np.array([s * len(LAGS) + l for s in range(n_s) if s != i for l in range(len(LAGS))])
    return c[keep[c]]


# ------------------------------------------------------------------ Adaptive LASSO on a Gram matrix
def fista(G, c, lam, b0, Lip, max_iter, tol):
    """min 1/2 b'Gb - c'b + lam*|b|_1 (== 1/(2n)||y - Xb||^2 + lam*|b|_1 up to a constant)."""
    x = b0.copy()
    y = x.copy()
    t = 1.0
    thr = lam / Lip
    for it in range(1, max_iter + 1):
        z = y - (G @ y - c) / Lip
        xn = np.sign(z) * np.maximum(np.abs(z) - thr, 0.0)
        tn = (1.0 + math.sqrt(1.0 + 4.0 * t * t)) / 2.0
        y = xn + ((t - 1.0) / tn) * (xn - x)
        ch = float(np.max(np.abs(xn - x))) if len(x) else 0.0
        x, t = xn, tn
        if ch <= tol * (1.0 + float(np.max(np.abs(x))) if len(x) else 1.0):
            return x, True, it
    return x, False, max_iter


def alasso_path(G, c, p, ratios=None):
    """Adaptive LASSO on standardised features given by (G = X'X/n, c = X'y/n).  -> [(ratio, beta_std, conv)]"""
    k = len(c)
    br = np.linalg.solve(G + p["ridge_alpha"] * np.eye(k), c)
    w = 1.0 / (np.abs(br) ** p["gamma"] + 1e-12)
    Gw = G / np.outer(w, w)
    cw = c / w
    lmax = float(np.max(np.abs(cw))) if k else 0.0
    if ratios is None:
        n = int(p["n_lambda"])
        ratios = [p["lambda_min_ratio"] ** (i / max(1, n - 1)) for i in range(n)]
    Lip = float(np.linalg.eigvalsh(Gw)[-1]) if k else 1.0
    Lip = max(Lip, 1e-12)
    out, b = [], np.zeros(k)
    for r in ratios:
        b, conv, it = fista(Gw, cw, lmax * r, b, Lip, int(p["max_iter"]), float(p["tol"]))
        out.append((r, b / w, conv, it, lmax * r))
    return out


def _standardise(X):
    mu = X.mean(axis=0)
    sd = X.std(axis=0)
    keep = sd > 1e-15
    Z = np.zeros_like(X)
    Z[:, keep] = (X[:, keep] - mu[keep]) / sd[keep]
    return Z, mu, sd, keep


def fit_models(store, universe, T, p) -> dict:
    """All targets of `universe` at fit cut-off T (history only).  -> {"models": {sym: model}, "skipped": {...}}"""
    need_numpy()
    p = {**DEFAULTS, **p}
    t0, logC = panel(store, universe, T, p)
    n_s = len(universe)
    rows = training_rows(T, p)
    tr, val = split_rows(rows, p)
    if len(tr) < 30 or len(val) < 5:
        raise LeadLagError("INSUFFICIENT_TRAINING_ROWS")
    k = lambda ts: [(t - t0) // MIN for t in ts]           # noqa: E731
    Xtr, Ytr = _features(logC, k(tr)), _labels(logC, k(tr))
    Xv, Yv = _features(logC, k(val)), _labels(logC, k(val))
    Xa, Ya = _features(logC, k(rows)), _labels(logC, k(rows))
    if not (np.isfinite(Xa).all() and np.isfinite(Ya).all()):
        raise LeadLagError("NON_FINITE_FEATURE")
    Ztr, mtr, str_, ktr = _standardise(Xtr)
    Za, ma, sa, ka = _standardise(Xa)
    keep = ktr & ka
    Gtr, Ga = Ztr.T @ Ztr / len(tr), Za.T @ Za / len(rows)
    ymtr, yma = Ytr.mean(axis=0), Ya.mean(axis=0)
    Ctr, Ca = Ztr.T @ (Ytr - ymtr) / len(tr), Za.T @ (Ya - yma) / len(rows)
    Zv = np.zeros_like(Xv)
    Zv[:, ktr] = (Xv[:, ktr] - mtr[ktr]) / str_[ktr]
    # 10-minute return scale per symbol (non-overlapping windows of the fitted period) - for the stop
    sig = {}
    for i, s in enumerate(universe):
        r10 = np.diff(logC[::HORIZON_MIN, i])
        sig[s] = float(np.std(r10)) if len(r10) > 2 else None
    models, skipped = {}, {}
    names_all = [f"{j}:r{L}m" for j in universe for L in LAGS]
    for i, s in enumerate(universe):
        cols = _cols(i, n_s, keep)
        if not len(cols):
            skipped[s] = "ZERO_VARIANCE_FEATURES"
            continue
        path = alasso_path(Gtr[np.ix_(cols, cols)], Ctr[cols, i], p)
        scored = []
        for r, beta, conv, it, lam in path:
            if not conv:
                continue
            pred = ymtr[i] + Zv[:, cols] @ beta
            scored.append((float(np.mean((Yv[:, i] - pred) ** 2)), -r, r))
        if not scored:
            skipped[s] = "MODEL_NOT_CONVERGED"
            continue
        mse, _, ratio = min(scored)
        r, beta, conv, it, lam = alasso_path(Ga[np.ix_(cols, cols)], Ca[cols, i], p, ratios=[ratio])[0]
        if not conv:
            skipped[s] = "MODEL_NOT_CONVERGED"
            continue
        names = [names_all[c] for c in cols]
        nz = {names[j]: float(beta[j] / sa[cols[j]]) for j in range(len(cols)) if beta[j] != 0}
        models[s] = {"target": s, "cols": [names_all[c] for c in cols], "mu": ma[cols].tolist(), "sd": sa[cols].tolist(),
                     "beta_std": beta.tolist(), "intercept": float(yma[i]), "lambda": lam, "lambda_ratio": ratio,
                     "validation_mse": mse, "train_rows": len(tr), "validation_rows": len(val), "refit_rows": len(rows),
                     "purged_rows": len(rows) - len(tr) - len(val), "train_first_ms": rows[0],
                     "train_cutoff_ms": T, "label_end_max_ms": rows[-1] + HORIZON_MIN * MIN,
                     "validation_first_ms": val[0], "nonzero_weights": nz, "sigma10": sig[s], "fitted_at_ms": T,
                     "universe": list(universe), "iterations": it}
    return {"models": models, "skipped": skipped, "fit_cutoff_ms": T, "universe": list(universe)}


def fit_job(arrays: dict, universe: list, T: int, p: dict) -> dict:
    """Process-pool entry point: arrays = {sym: (t0, closes list, qvols list)} (picklable)."""
    st = MinuteStore(10 ** 7)
    for s, (t0, cs, qs) in arrays.items():
        st.s[s] = {"t0": t0, "c": array("d", cs), "q": array("d", qs)}
    return fit_models(st, universe, T, p)


def export_arrays(store: MinuteStore, syms, t_from, t_to) -> dict:
    out = {}
    for s in syms:
        c, q = store.series(s, t_from, t_to), store.series(s, t_from, t_to, "q")
        out[s] = (t_from, c.tolist(), q.tolist())
    return out


def predict(model, store, T):
    """Prediction at T from bars closed at or before T only."""
    store = as_store(store)
    x = []
    for name in model["cols"]:
        sym, lag = name.split(":r")
        L = int(lag[:-1])
        a, b = store.get(sym, T), store.get(sym, T - L * MIN)
        if a is None or b is None:
            raise LeadLagError("PEER_DATA_MISSING")
        x.append(math.log(a[0]) - math.log(b[0]))
    x = np.array(x)
    z = (x - np.array(model["mu"])) / np.array(model["sd"])
    v = float(model["intercept"] + z @ np.array(model["beta_std"]))
    if not math.isfinite(v):
        raise LeadLagError("NON_FINITE_PREDICTION")
    return v


# ------------------------------------------------------------------ rebalance
class LeadLagEngine:
    """Models (fitted ahead, history only) + the 10-minute cross-sectional decision.  Idempotent per T."""

    def __init__(self, params=None, cost_round_trip=None, exclude=()):
        self.p = {**DEFAULTS, **(params or {})}
        self.cost = cost_round_trip
        self.exclude = set(exclude)
        self.fit = None                                   # last fit_models() result
        self.done = set()

    # model fitting is scheduled `fit_lead_minutes` before a boundary, on data up to that minute
    def fit_time_for(self, T) -> int:
        return T - int(self.p["fit_lead_minutes"]) * MIN

    def refit_due(self, T_fit) -> bool:
        f = self.fit
        return f is None or T_fit - f["fit_cutoff_ms"] >= int(self.p["refit_minutes"]) * MIN

    def fit_now(self, store, T_fit):
        uni, why = universe_at(store, T_fit, self.p, self.exclude)
        if len(uni) < int(self.p["min_symbols"]):
            raise LeadLagError("INSUFFICIENT_SYMBOLS_FOR_FIT")
        self.fit = fit_models(store, uni, T_fit, self.p)
        return self.fit

    def install(self, fit):
        if self.fit is None or fit["fit_cutoff_ms"] >= self.fit["fit_cutoff_ms"]:
            self.fit = fit

    def rebalance(self, store, T, positions=None) -> dict:
        positions = positions or {}
        rec = {"strategy_id": "S11_CROSS_CRYPTO_LEAD_LAG", "version": VERSION, "decision_ms": T,
               "horizon_min": HORIZON_MIN, "params": dict(self.p), "candidates": [], "skipped": {},
               "cost_round_trip": self.cost}
        if T % (REBALANCE_MIN * MIN):
            return {**rec, "status": "NOT_A_REBALANCE_TIME"}
        if T in self.done:
            return {**rec, "status": "DUPLICATE_REBALANCE"}
        self.done.add(T)
        if self.cost is None:
            return {**rec, "status": "NO_TRADE", "reason": "COST_ESTIMATE_MISSING"}
        need_numpy()
        f = self.fit
        if f is None:
            return {**rec, "status": "NO_TRADE", "reason": "MODEL_NOT_READY"}
        if f["fit_cutoff_ms"] > T:
            return {**rec, "status": "NO_TRADE", "reason": "MODEL_FROM_THE_FUTURE"}     # never used (defensive)
        if T - f["fit_cutoff_ms"] > int(self.p["model_max_age_minutes"]) * MIN:
            return {**rec, "status": "NO_TRADE", "reason": "MODEL_STALE", "fit_cutoff_ms": f["fit_cutoff_ms"]}
        uni, why = universe_at(store, T, self.p, self.exclude)
        rec.update(universe=uni, excluded=why, fit_cutoff_ms=f["fit_cutoff_ms"], fit_universe_size=len(f["universe"]))
        if len(uni) < int(self.p["min_symbols"]):
            return {**rec, "status": "NO_TRADE", "reason": "INSUFFICIENT_SYMBOLS"}
        preds = {}
        for s in uni:
            m = f["models"].get(s)
            if m is None:
                rec["skipped"][s] = "NO_MODEL_FOR_SYMBOL"
                continue
            try:
                preds[s] = predict(m, store, T)
            except LeadLagError as e:
                rec["skipped"][s] = str(e)
        if len(preds) < int(self.p["min_symbols"]):
            return {**rec, "status": "NO_TRADE", "reason": "INSUFFICIENT_PREDICTIONS", "predictions": preds}
        order = sorted(preds, key=lambda s: (preds[s], s))
        k = max(1, int(len(order) * float(self.p["quantile"])))
        for d, grp in (("LONG", list(reversed(order[-k:]))), ("SHORT", order[:k])):
            for s in grp:
                pr = preds[s]
                if d == "LONG" and not pr > 0:
                    rec["skipped"][s] = "LONG_PREDICTION_NOT_POSITIVE"
                elif d == "SHORT" and not pr < 0:
                    rec["skipped"][s] = "SHORT_PREDICTION_NOT_NEGATIVE"
                elif abs(pr) <= self.cost:
                    rec["skipped"][s] = "EXPECTED_MOVE_BELOW_COST"
                elif s in positions:
                    rec["skipped"][s] = "POSITION_EXISTS_NO_ADD_NO_REVERSE"
                else:
                    m = f["models"][s]
                    top = dict(sorted(m["nonzero_weights"].items(), key=lambda kv: -abs(kv[1]))[:12])
                    rec["candidates"].append({"symbol": s, "direction": d, "prediction": pr, "rank": order.index(s) + 1,
                                              "of": len(order), "sigma10": m["sigma10"],
                                              "model": {"train_cutoff_ms": m["train_cutoff_ms"], "lambda": m["lambda"],
                                                        "lambda_ratio": m["lambda_ratio"],
                                                        "validation_mse": m["validation_mse"],
                                                        "train_rows": m["train_rows"], "purged_rows": m["purged_rows"],
                                                        "nonzero_count": len(m["nonzero_weights"]), "top_weights": top}})
        rec.update(status="DECIDED", predictions=preds, quantile_k=k)
        return rec
