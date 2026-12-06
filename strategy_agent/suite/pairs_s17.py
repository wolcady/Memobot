"""MEMOBOT-OPT-003.1 Bölüm D - S17 Cointegration Pairs Trading (full algorithm, pure functions; nothing is sent).

Reference: copula-based trading of cointegrated crypto pairs (Financial Innovation, doi 10.1186/s40854-024-00702-7).
THIS IS NOT A REPLICATION of that paper: the first version uses Engle-Granger + residual z-score only (no copula).

Pipeline (D2-D11):
  discover_pairs   universe (default 30 most liquid) -> N(N-1)/2 candidates -> prefilters (common history WITHOUT
                   forward fill, tradable, liquidity, spread, data quality, |corr of log returns| >= 0.70) ->
                   Engle-Granger on log prices (OLS y = a + b x, ADF on residuals, constant term, fixed lag) ->
                   MacKinnon (1994) asymptotic EG p-value (N=2; NOT the plain ADF p-value) -> Benjamini-Hochberg FDR
                   over every tested pair -> beta in [0.20, 5.00] (negative beta rejected) -> AR(1) half-life 2-72 bars.
  PairModel        frozen alpha/beta/half-life snapshot; refits never change an open position's model.
  zscore_now       z of the current spread against the PREVIOUS `z_lookback` spreads (decision-time cutoff).
  entry_decision   THRESHOLD_CROSS / REENTRY_CONFIRMATION, |z| <= max_entry_z (stop-zone guard).
  hedge_legs       notional weights 1/(1+|b|), |b|/(1+|b|), step rounding, hedge error re-check (<= 5 %).
  pair_risk        approximate spread loss + two-leg USDT scenario PnL incl. costs; notional is REDUCED (never the
                   budget increased) when the stop distance grows.
  exit_decision    exit z (crossing through zero included), hard stop z, max holding / half-life holding, cointegration
                   broken, beta instability, hedge drift, group risk, funding, leg closed, manual.
  GroupTrail       group breakeven / profit lock / PnL trailing / R trailing on GROUP PnL (never per leg).
  score            25 / 20 / 20 / 15 / 10 / 10.
  group_signal     the C1 group signal for execution_agent.group_engine.
"""
from __future__ import annotations

import hashlib
import json
import math
import time

import numpy as np

VERSION = "s17-1.0.0"

DEFAULTS = {
    "timeframe": "1h", "universe_size": 30, "training_days": 30, "alternative_training_days": 60,
    "discovery_interval_h": 24, "refit_interval_h": 24, "min_correlation": 0.70, "cointegration_pvalue": 0.05,
    "fdr_enabled": True, "fdr_threshold": 0.05, "min_beta": 0.20, "max_beta": 5.00, "adf_lags": 1,
    "deterministic_term": "c", "z_lookback": 120, "entry_mode": "THRESHOLD_CROSS", "entry_z": 2.0, "max_entry_z": 3.25,
    "exit_z": 0.5, "stop_z": 3.5, "min_half_life": 2.0, "max_half_life": 72.0, "max_holding_bars": 48,
    "holding_mode": "FIXED", "half_life_holding_mult": 3.0, "max_hedge_error_pct": 5.0, "max_active_pairs": 2,
    "min_quote_volume_usdt": 5_000_000.0, "max_spread_bps": 10.0, "min_data_quality": 0.98,
    "beta_instability_pct": 25.0, "max_funding_cost_r": 0.25,
    "commission_bps": 4.0, "slippage_bps": 2.0,
}
# alternative experiment kept from the first version (D12): stop_z = 4.0
ALT_EXPERIMENTS = {"stop_z_v0": {"stop_z": 4.0}, "training_60d": {"training_days": 60}}
SCORE_WEIGHTS = {"cointegration_quality": 25, "stationarity_half_life": 20, "zscore_opportunity": 20,
                 "hedge_stability": 15, "liquidity": 10, "cost_efficiency": 10}

TF_BARS_PER_DAY = {"15m": 96, "30m": 48, "1h": 24, "4h": 6}


def training_bars(p) -> int:
    return int(p["training_days"]) * TF_BARS_PER_DAY.get(p.get("timeframe", "1h"), 24)


# ------------------------------------------------------------------------------------------------ alignment
def align(a: dict, b: dict):
    """a, b: {open_ms: close}.  Only timestamps present in BOTH are used - no forward fill (D3), so a gap can never
    create artificial cointegration.  Returns (ts, pa, pb, coverage)."""
    common = sorted(set(a) & set(b))
    union = len(set(a) | set(b)) or 1
    pa = np.array([a[t] for t in common], float)
    pb = np.array([b[t] for t in common], float)
    return common, pa, pb, len(common) / union


# ------------------------------------------------------------------------------------------------ D2/D3/D4
def test_pair(pa, pb, p) -> dict:
    """EG + half-life on aligned prices (oldest first).  Every number and every setting is returned."""
    from statlib.core import ar1_half_life, engle_granger
    from statlib.core2 import mackinnon_pvalue
    out = {"settings": {"deterministic_term": p["deterministic_term"], "adf_lags": int(p["adf_lags"]),
                        "pvalue_method": "MacKinnon (1994) asymptotic, N=2 (Engle-Granger, constant)",
                        "train_bars": int(len(pa))}}
    if len(pa) < 60 or np.any(pa <= 0) or np.any(pb <= 0):
        return {**out, "status": "INSUFFICIENT_DATA"}
    y, x = np.log(pa), np.log(pb)
    corr = float(np.corrcoef(np.diff(y), np.diff(x))[0, 1])
    eg = engle_granger(y, x, lags=int(p["adf_lags"]))
    if eg.get("status") != "OK":
        return {**out, "status": eg.get("status"), "correlation": corr}
    spread = y - eg["alpha"] - eg["beta"] * x
    hl = ar1_half_life(spread)
    pv = mackinnon_pvalue(eg["adf_stat"], 2)
    return {**out, "status": "OK", "correlation": corr, "alpha": eg["alpha"], "beta": eg["beta"], "r2": eg["r2"],
            "eg_stat": eg["adf_stat"], "eg_pvalue": pv, "critical_values": eg["critical_values"],
            "cointegrated_5pct_cv": eg["cointegrated_5pct"], "half_life_bars": hl.get("half_life_bars"),
            "phi": hl.get("phi"), "spread_std": float(np.std(spread, ddof=1)), "spread_mean": float(np.mean(spread))}


def discover_pairs(series: dict, meta: dict, p: dict | None = None) -> dict:
    """series: {symbol: {open_ms: close}} (closed candles only); meta: {symbol: {tradable, quote_volume, spread_bps,
    liquidity_rank}}.  Returns {pairs: eligible (sorted by score), rejected: [...with reason], tested, n_candidates}."""
    from statlib.core2 import bh_fdr
    p = {**DEFAULTS, **(p or {})}
    syms = sorted(s for s in series if s in meta)
    syms = sorted(syms, key=lambda s: meta[s].get("liquidity_rank", 1e9))[: int(p["universe_size"])]
    need = training_bars(p)
    rejected, tested = [], []
    for i in range(len(syms)):
        for j in range(i + 1, len(syms)):
            a, b = syms[i], syms[j]
            why = []
            for s in (a, b):
                m = meta[s]
                if not m.get("tradable", False):
                    why.append(f"NOT_TRADABLE:{s}")
                if (m.get("quote_volume") or 0) < p["min_quote_volume_usdt"]:
                    why.append(f"LOW_LIQUIDITY:{s}")
                if m.get("spread_bps") is None or m["spread_bps"] > p["max_spread_bps"]:
                    why.append(f"SPREAD:{s}")
            if why:
                rejected.append({"a": a, "b": b, "reasons": why})
                continue
            ts, pa, pb, cov = align(series[a], series[b])
            pa, pb = pa[-need:], pb[-need:]
            if len(pa) < need:
                rejected.append({"a": a, "b": b, "reasons": [f"INSUFFICIENT_COMMON_HISTORY:{len(pa)}<{need}"]})
                continue
            if cov < p["min_data_quality"]:
                rejected.append({"a": a, "b": b, "reasons": [f"DATA_QUALITY:{cov:.3f}"]})
                continue
            corr = float(np.corrcoef(np.diff(np.log(pa)), np.diff(np.log(pb)))[0, 1])
            if not corr >= p["min_correlation"]:
                rejected.append({"a": a, "b": b, "reasons": [f"LOW_CORRELATION:{corr:.3f}"], "correlation": corr})
                continue
            r = test_pair(pa, pb, p)
            r.update({"a": a, "b": b, "data_coverage": cov, "fit_cutoff_ms": ts[-1]})
            if r["status"] != "OK":
                rejected.append({"a": a, "b": b, "reasons": [r["status"]]})
                continue
            tested.append(r)
    # FDR over EVERY pair that reached the cointegration test (D3: multiple testing)
    pv = [t["eg_pvalue"] for t in tested]
    fdr = bh_fdr(pv, p["fdr_threshold"]) if (tested and p["fdr_enabled"]) else None
    pairs = []
    for k, t in enumerate(tested):
        why = []
        if fdr is not None:
            t["fdr_adjusted_p"] = fdr["adjusted"][k]
            if not fdr["rejected"][k]:
                adj = fdr["adjusted"][k]
                why.append(f"FDR:{adj:.4f}" if adj is not None else "FDR:NO_PVALUE")
        elif t["eg_pvalue"] is None or t["eg_pvalue"] > p["cointegration_pvalue"]:
            why.append(f"PVALUE:{t['eg_pvalue']}")
        if t["beta"] <= 0:
            why.append("NEGATIVE_BETA")
        elif not p["min_beta"] <= t["beta"] <= p["max_beta"]:
            why.append(f"BETA_RANGE:{t['beta']:.3f}")
        hl = t["half_life_bars"]
        if hl is None:
            why.append("NOT_MEAN_REVERTING")
        elif not p["min_half_life"] <= hl <= p["max_half_life"]:
            why.append(f"HALF_LIFE:{hl:.1f}")
        if why:
            rejected.append({"a": t["a"], "b": t["b"], "reasons": why, "eg_pvalue": t["eg_pvalue"], "beta": t["beta"]})
        else:
            pairs.append(t)
    for t in pairs:
        t["model"] = PairModel.from_test(t, p).snapshot()
    return {"version": VERSION, "n_universe": len(syms), "n_candidates": len(syms) * (len(syms) - 1) // 2,
            "n_tested": len(tested), "fdr": bool(fdr), "pairs": pairs, "rejected": rejected,
            "settings": {k: p[k] for k in ("min_correlation", "cointegration_pvalue", "fdr_enabled", "fdr_threshold",
                                           "min_beta", "max_beta", "min_half_life", "max_half_life", "adf_lags",
                                           "deterministic_term", "training_days", "universe_size")}}


class DiscoveryCache:
    """D2: discovery is NOT run on every candle; result cached for `discovery_interval_h` and keyed by the settings."""

    def __init__(self, clock=lambda: int(time.time() * 1000)):
        self.clock, self.result, self.at_ms, self.key = clock, None, None, None

    def get(self, series_fn, meta_fn, p):
        key = hashlib.sha256(json.dumps({k: p[k] for k in sorted(p)}, sort_keys=True, default=str).encode()).hexdigest()
        now = self.clock()
        if self.result is None or self.key != key or now - self.at_ms >= p["discovery_interval_h"] * 3_600_000:
            self.result, self.at_ms, self.key = discover_pairs(series_fn(), meta_fn(), p), now, key
            self.result["computed_at_ms"] = now
        return self.result


# ------------------------------------------------------------------------------------------------ model snapshot
class PairModel:
    """Frozen alpha/beta between refits; an open pair keeps the snapshot it entered with (D5)."""

    def __init__(self, a, b, alpha, beta, half_life, eg_pvalue, fitted_at_ms, p):
        self.a, self.b, self.alpha, self.beta, self.half_life = a, b, float(alpha), float(beta), half_life
        self.eg_pvalue, self.fitted_at_ms, self.p = eg_pvalue, fitted_at_ms, p
        self.model_version = hashlib.sha256(
            f"{a}|{b}|{alpha:.12g}|{beta:.12g}|{fitted_at_ms}|{VERSION}".encode()).hexdigest()[:12]

    @classmethod
    def from_test(cls, t, p):
        return cls(t["a"], t["b"], t["alpha"], t["beta"], t["half_life_bars"], t["eg_pvalue"], t.get("fit_cutoff_ms"), p)

    def snapshot(self) -> dict:
        return {"a": self.a, "b": self.b, "alpha": self.alpha, "beta": self.beta, "half_life_bars": self.half_life,
                "eg_pvalue": self.eg_pvalue, "fitted_at_ms": self.fitted_at_ms, "model_version": self.model_version,
                "strategy_version": VERSION}

    def spread(self, pa, pb):
        return np.log(np.asarray(pa, float)) - self.alpha - self.beta * np.log(np.asarray(pb, float))

    def needs_refit(self, now_ms) -> bool:
        return self.fitted_at_ms is None or now_ms - self.fitted_at_ms >= self.p["refit_interval_h"] * 3_600_000


# ------------------------------------------------------------------------------------------------ D5
def zscore_now(spread, lookback: int) -> dict:
    """z of the LAST spread value vs the `lookback` values BEFORE it (the decision bar is not in its own reference)."""
    s = np.asarray(spread, float)
    if s.size < lookback + 1 or not np.isfinite(s[-lookback - 1:]).all():
        return {"status": "INSUFFICIENT_DATA", "z": None}
    ref = s[-lookback - 1:-1]
    sd = float(ref.std(ddof=1))
    if sd <= 0:
        return {"status": "ZERO_VARIANCE", "z": None}
    return {"status": "OK", "z": float((s[-1] - ref.mean()) / sd), "mean": float(ref.mean()), "std": sd}


# ------------------------------------------------------------------------------------------------ D6
def entry_decision(z_prev, z, p, armed: dict | None = None) -> dict:
    """LONG_SPREAD = A LONG / B SHORT; SHORT_SPREAD = A SHORT / B LONG.
    THRESHOLD_CROSS: z crosses -entry downwards (LONG) / +entry upwards (SHORT).
    REENTRY_CONFIRMATION: z first goes beyond the entry level (setup armed), then comes BACK inside it (confirmation).
    Both refuse when |z| > max_entry_z (too close to the stop)."""
    e, mx = p["entry_z"], p["max_entry_z"]
    armed = dict(armed or {})
    out = {"side": None, "reason": None, "armed": armed}
    if z is None or z_prev is None:
        out["reason"] = "Z_UNAVAILABLE"
        return out
    if p["entry_mode"] == "THRESHOLD_CROSS":
        side = "LONG_SPREAD" if (z_prev > -e >= z) else "SHORT_SPREAD" if (z_prev < e <= z) else None
    else:                                                   # REENTRY_CONFIRMATION
        side = None
        if z <= -e:
            armed["LONG_SPREAD"] = True
        if z >= e:
            armed["SHORT_SPREAD"] = True
        if armed.get("LONG_SPREAD") and z_prev <= -e < z:
            side, armed["LONG_SPREAD"] = "LONG_SPREAD", False
        elif armed.get("SHORT_SPREAD") and z_prev >= e > z:
            side, armed["SHORT_SPREAD"] = "SHORT_SPREAD", False
        if abs(z) < p["exit_z"]:
            armed = {}                                       # spread went home without us: setup void
        out["armed"] = armed
    if side and abs(z) > mx:
        out["reason"] = f"TOO_CLOSE_TO_STOP:|z|={abs(z):.2f}>{mx}"
        return out
    out["side"] = side
    out["reason"] = None if side else "NO_TRIGGER"
    return out


# ------------------------------------------------------------------------------------------------ D7
def _round_step(q, step):
    return math.floor(q / step + 1e-9) * step if step and step > 0 else q


def hedge_legs(gross_notional, beta, price_a, price_b, step_a, step_b, min_qty_a=0.0, min_qty_b=0.0,
               max_hedge_error_pct=5.0) -> dict:
    b = abs(beta)
    wa, wb = 1 / (1 + b), b / (1 + b)
    qa = _round_step(gross_notional * wa / price_a, step_a)
    qb = _round_step(gross_notional * wb / price_b, step_b)
    na, nb = qa * price_a, qb * price_b
    out = {"weight_a": wa, "weight_b": wb, "qty_a": qa, "qty_b": qb, "notional_a": na, "notional_b": nb}
    if qa <= 0 or qb <= 0 or qa < min_qty_a or qb < min_qty_b:
        return {**out, "status": "BELOW_MIN_QTY", "hedge_error_pct": None}
    he = abs(nb / na - b) / b * 100
    out["hedge_error_pct"] = he
    out["status"] = "OK" if he <= max_hedge_error_pct else "HEDGE_ERROR_TOO_HIGH"
    return out


# ------------------------------------------------------------------------------------------------ D8
def pair_risk(side, notional_a, notional_b, beta, spread_std, entry_z, stop_z, p, funding_rate_8h=None,
              hold_bars=None) -> dict:
    """Approximate spread loss = NotionalA x StdSpread x |StopZ - EntryZ| (log-spread approximation: valid for small
    moves; ignores convexity and the B leg's own variance) PLUS the exact two-leg USDT PnL in adverse scenarios:
    (1) A moves against us with B flat, (2) B moves against us with A flat, both sized so the spread reaches stop_z.
    Costs: commission + slippage on 4 fills (entry+exit x 2 legs), funding for the holding window (if known)."""
    dz = abs(stop_z - entry_z) * spread_std                 # log-spread move to the stop
    approx = notional_a * dz
    sa = 1 if side == "LONG_SPREAD" else -1                 # A direction
    # scenario 1: log A changes by -sa*dz  -> A leg PnL; B unchanged
    s1 = sa * notional_a * (math.exp(-sa * dz) - 1)
    # scenario 2: log B changes by +sa*dz/beta -> B leg (direction -sa) PnL; A unchanged
    s2 = -sa * notional_b * (math.exp(sa * dz / max(abs(beta), 1e-12)) - 1)
    fills = 2 * (notional_a + notional_b)
    cost = fills * (p["commission_bps"] + p["slippage_bps"]) / 1e4
    funding = None
    if funding_rate_8h is not None and hold_bars is not None:
        hours = hold_bars * {"15m": .25, "30m": .5, "1h": 1, "4h": 4}.get(p.get("timeframe", "1h"), 1)
        funding = (notional_a + notional_b) * abs(funding_rate_8h) * hours / 8
    worst = min(s1, s2)
    loss = max(approx, -worst) + cost + (funding or 0.0)
    return {"approx_spread_loss": approx, "scenario_a_moves": s1, "scenario_b_moves": s2, "costs": cost,
            "funding_estimate": funding, "funding_known": funding is not None, "risk_usdt": loss,
            "note": "yaklaşık formül küçük hareketler için geçerli; iki bacaklı senaryo ve maliyetler eklendi"}


def size_to_budget(budget_usdt, side, beta, spread_std, entry_z, stop_z, price_a, price_b, step_a, step_b, p,
                   max_gross=None, funding_rate_8h=None) -> dict:
    """Largest gross notional whose pair_risk <= budget.  A wider stop shrinks the notional; the budget never grows."""
    unit = pair_risk(side, 1 / (1 + abs(beta)), abs(beta) / (1 + abs(beta)), beta, spread_std, entry_z, stop_z, p,
                     funding_rate_8h, p["max_holding_bars"])["risk_usdt"]
    if unit <= 0:
        return {"status": "INVALID_RISK"}
    gross = budget_usdt / unit
    if max_gross is not None:
        gross = min(gross, max_gross)
    h = hedge_legs(gross, beta, price_a, price_b, step_a, step_b, max_hedge_error_pct=p["max_hedge_error_pct"])
    if h["status"] != "OK":
        return {**h, "gross_notional": gross}
    r = pair_risk(side, h["notional_a"], h["notional_b"], beta, spread_std, entry_z, stop_z, p, funding_rate_8h,
                  p["max_holding_bars"])
    return {**h, "gross_notional": gross, "risk": r, "within_budget": r["risk_usdt"] <= budget_usdt + 1e-9}


# ------------------------------------------------------------------------------------------------ D9
def exit_decision(side, z_prev, z, bars_held, p, model_entry: dict, refit: dict | None = None,
                  hedge_error_pct=None, group_risk_breach=False, funding_cost_r=None, leg_closed=False,
                  manual=False) -> dict:
    """Ordered checks; a z that jumps through the exit level (or through zero) in one bar still exits."""
    ex, st = p["exit_z"], p["stop_z"]
    if manual:
        return {"exit": True, "reason": "MANUAL_EXIT"}
    if leg_closed:
        return {"exit": True, "reason": "LEG_CLOSED"}
    if z is not None:
        if side == "LONG_SPREAD":
            if z <= -st:
                return {"exit": True, "reason": "STOP_Z"}
            if z >= -ex:
                return {"exit": True, "reason": "EXIT_Z" if z < 0 else "EXIT_Z_CROSSED_ZERO"}
        else:
            if z >= st:
                return {"exit": True, "reason": "STOP_Z"}
            if z <= ex:
                return {"exit": True, "reason": "EXIT_Z" if z > 0 else "EXIT_Z_CROSSED_ZERO"}
    limit = p["max_holding_bars"]
    if p.get("holding_mode") == "HALF_LIFE" and model_entry.get("half_life_bars"):
        limit = min(limit, math.ceil(p["half_life_holding_mult"] * model_entry["half_life_bars"]))
    if bars_held >= limit:
        return {"exit": True, "reason": "MAX_HOLDING", "limit_bars": limit}
    if refit:
        pv = refit.get("eg_pvalue")
        if refit.get("status") == "OK" and (pv is None or pv > p["cointegration_pvalue"]):
            return {"exit": True, "reason": "COINTEGRATION_BROKEN", "eg_pvalue": pv}
        b0, b1 = model_entry["beta"], refit.get("beta")
        if b1 is not None and abs(b1 - b0) / abs(b0) * 100 > p["beta_instability_pct"]:
            return {"exit": True, "reason": "BETA_UNSTABLE", "beta_entry": b0, "beta_now": b1}
    if hedge_error_pct is not None and hedge_error_pct > p["max_hedge_error_pct"]:
        return {"exit": True, "reason": "HEDGE_DRIFT", "hedge_error_pct": hedge_error_pct}
    if group_risk_breach:
        return {"exit": True, "reason": "GROUP_RISK_LIMIT"}
    if funding_cost_r is not None and funding_cost_r > p["max_funding_cost_r"]:
        return {"exit": True, "reason": "FUNDING_COST_LIMIT"}
    return {"exit": False, "reason": None}


# ------------------------------------------------------------------------------------------------ D10
class GroupTrail:
    """Group-level trailing on the pair's NET PnL (both legs, costs included).  Never trails a leg on its own.
    Modes (each optional): breakeven_at_r, profit_lock {at_r, lock_r}, pnl_trail_usdt, r_trail {start_r, gap_r}."""

    def __init__(self, initial_risk, cfg):
        self.R, self.cfg = float(initial_risk), dict(cfg)
        self.floor = None                       # minimum acceptable group PnL (USDT); None = only the hard z stop
        self.peak = 0.0
        self.events = []

    def update(self, group_net_pnl) -> dict:
        c, R = self.cfg, self.R
        self.peak = max(self.peak, group_net_pnl)
        r_peak = self.peak / R if R > 0 else 0.0
        cand = []
        if c.get("breakeven_at_r") is not None and r_peak >= c["breakeven_at_r"]:
            cand.append(("GROUP_BREAKEVEN", 0.0))
        pl = c.get("profit_lock")
        if pl and r_peak >= pl["at_r"]:
            cand.append(("GROUP_PROFIT_LOCK", pl["lock_r"] * R))
        if c.get("pnl_trail_usdt") and self.peak > c["pnl_trail_usdt"]:
            cand.append(("GROUP_PNL_TRAIL", self.peak - c["pnl_trail_usdt"]))
        rt = c.get("r_trail")
        if rt and r_peak >= rt["start_r"]:
            cand.append(("GROUP_R_TRAIL", (r_peak - rt["gap_r"]) * R))
        for name, lvl in cand:
            if self.floor is None or lvl > self.floor:          # only ever tightens
                self.floor = lvl
                self.events.append({"kind": name, "floor_usdt": lvl, "peak_usdt": self.peak})
        hit = self.floor is not None and group_net_pnl <= self.floor
        return {"floor_usdt": self.floor, "peak_usdt": self.peak, "exit": hit,
                "reason": self.events[-1]["kind"] if hit else None}


# ------------------------------------------------------------------------------------------------ D11
def score(t: dict, z, p, hedge_error_pct, liquidity_rank, universe_size, cost_r) -> dict:
    """Signal score 0-100.  The p-value is used as a QUALITY grade, it is not a success probability."""
    pv = t.get("fdr_adjusted_p", t.get("eg_pvalue"))
    q = 0.0 if pv is None else max(0.0, 1 - pv / p["cointegration_pvalue"])
    hl = t.get("half_life_bars")
    mid = math.sqrt(p["min_half_life"] * p["max_half_life"])           # geometric centre of the allowed band
    hs = 0.0 if not hl else max(0.0, 1 - abs(math.log(hl / mid)) / math.log(p["max_half_life"] / mid))
    if z is None:
        zo = 0.0
    else:                                       # position inside [entry_z, max_entry_z]; best a little beyond entry
        pos = max(0.0, min(1.0, (abs(z) - p["entry_z"]) / max(p["max_entry_z"] - p["entry_z"], 1e-9)))
        zo = 1 - abs(pos - 0.35) / 0.65
    hstab = 0.0 if hedge_error_pct is None else max(0.0, 1 - hedge_error_pct / p["max_hedge_error_pct"])
    liq = max(0.0, 1 - (liquidity_rank - 1) / max(universe_size, 1))
    ce = max(0.0, 1 - (cost_r or 0) / 0.3)
    parts = {"cointegration_quality": q, "stationarity_half_life": hs, "zscore_opportunity": max(0.0, zo),
             "hedge_stability": hstab, "liquidity": liq, "cost_efficiency": ce}
    pts = {k: round(SCORE_WEIGHTS[k] * v, 2) for k, v in parts.items()}
    return {"score": round(sum(pts.values()), 2), "points": pts, "weights": SCORE_WEIGHTS,
            "note": "p-değeri başarı olasılığı değildir"}


# ------------------------------------------------------------------------------------------------ C1 signal
def group_signal(model: dict, side, legs_q: dict, prices, stops, budget, cost, gid, cycle_id, z=None) -> dict:
    """Build the group_engine signal (C1).  side LONG_SPREAD: A BUY / B SELL; SHORT_SPREAD: A SELL / B BUY.
    stops: per-leg catastrophic stop prices (physical protection, C5)."""
    a_side, b_side = ("BUY", "SELL") if side == "LONG_SPREAD" else ("SELL", "BUY")
    legs = [{"symbol": model["a"], "side": a_side, "requested_quantity": legs_q["qty_a"],
             "target_notional": legs_q["notional_a"], "expected_entry_price": prices[0], "catastrophic_stop": stops[0],
             "expected_cost": cost / 2, "client_order_id": f"{gid}-A", "execution_cycle_id": cycle_id},
            {"symbol": model["b"], "side": b_side, "requested_quantity": legs_q["qty_b"],
             "target_notional": legs_q["notional_b"], "expected_entry_price": prices[1], "catastrophic_stop": stops[1],
             "expected_cost": cost / 2, "client_order_id": f"{gid}-B", "execution_cycle_id": cycle_id}]
    wa = legs_q["weight_a"]
    return {"signal_type": "PAIR", "group_id": gid, "strategy_id": "S17_COINTEGRATION_PAIRS",
            "strategy_version": VERSION, "signal_id": gid, "model_versions": {"S17_MODEL": model["model_version"],
                                                                                 "SM10": "1.0.0", "SM12": "1.0.0"},
            "legs": legs, "target_weights": [wa if a_side == "BUY" else -wa, -(1 - wa) if a_side == "BUY" else 1 - wa],
            "hedge_ratio": abs(model["beta"]), "group_risk_budget": budget, "expected_group_cost": cost,
            "required_margin": None, "required_position_slots": 2, "maximum_execution_delay": 3000,
            "execution_constraints": {"z_at_signal": z}, "recovery_policy": "CLOSE_REDUCE_ONLY",
            "model_snapshot": model}


def catastrophic_stops(side, price_a, price_b, spread_std, stop_z, beta, buffer=1.5) -> tuple:
    """Physical per-leg stops placed BEYOND the statistical stop (buffer x the move that would reach stop_z on that leg
    alone), so the group z-stop acts first and the exchange stop only catches a gap/outage."""
    dz = stop_z * spread_std * buffer
    if side == "LONG_SPREAD":           # A long, B short
        return price_a * math.exp(-dz), price_b * math.exp(dz / max(abs(beta), 1e-12))
    return price_a * math.exp(dz), price_b * math.exp(-dz / max(abs(beta), 1e-12))
