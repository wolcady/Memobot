"""MEMOBOT-OPT-003.1 Bölüm F - S19 Cross-Sectional Momentum (full algorithm, pure functions; nothing is sent).

Reference: Liu, Tsyvinski & Wu, "Common Risk Factors in Cryptocurrency", Journal of Finance (doi 10.1111/jofi.13119).
The implementation is a Memobot hypothesis inspired by the cross-sectional momentum factor, not a replication.

  eligible_universe   historical membership at the decision time, trading status, minimum history, quote volume,
                      spread, completeness, and the SAME closed decision bar for every coin (no stale mixing).
  momentum_table      R_h = ln(P_t/P_(t-h)) for h = 4/12/24 bars (1h); sigma = std of the last 48 hourly log returns
                      (floor applied); M_h = R_h / (sigma*sqrt(h) + eps)  [sqrt-time scaling assumes iid returns; the
                      alternative REALIZED_HORIZON uses sqrt(sum r^2) over the h bars]; composite 0.5/0.3/0.2 (sum=1).
  robust_scores       bad data (non-finite, non-positive, |1h return| > bad_return_limit) is EXCLUDED and labelled;
                      genuine outliers are winsorised at the 2.5/97.5 cross-sectional percentiles, then median/MAD z and
                      clipping.
  rank                rank, percentile and every field; LONG candidates = top 10 %, SHORT = bottom 10 %.
  RankState           hysteresis (enter top 10 %, leave outside top 25 %) + rank persistence (N consecutive evaluations).
  weights             inverse volatility with min/max bounds; MARKET_NEUTRAL (equal gross both sides, no one-sided
                      basket), BETA_NEUTRAL (sum w*beta ~ 0 within tolerance or no entry), DIRECTIONAL (regime side).
  rebalance_plan      keep / exit / enter only what changed; max turnover; cost filter.  Never closes and reopens all.
  costs               commission + spread + slippage + expected ADVERSE funding (direction, rate, next funding time,
                      expected holding).
  score               35 / 25 / 15 / 10 / 10 / 5.
"""
from __future__ import annotations

import math

import numpy as np

VERSION = "s19-1.0.0"

DEFAULTS = {
    "timeframe": "1h", "universe_size": 100, "min_universe": 20, "mode": "MARKET_NEUTRAL_BASKET",
    "short_lookback": 4, "medium_lookback": 12, "long_lookback": 24, "short_weight": 0.50, "medium_weight": 0.30,
    "long_weight": 0.20, "vol_lookback": 48, "vol_method": "SQRT_SCALING", "vol_floor": 0.002, "epsilon": 1e-9,
    "winsor_low": 2.5, "winsor_high": 97.5, "score_clip": 3.0, "bad_return_limit": 0.5,
    "entry_percentile": 10.0, "exit_percentile": 25.0, "rebalance_minutes": 240, "max_long": 3, "max_short": 3,
    "rank_persistence": 2, "min_holding_minutes": 240, "max_holding_minutes": 4 * 24 * 60,
    "max_turnover_per_rebalance": 2, "rebalance_cost_filter_enabled": True, "stop_atr": 2.0, "target_r": 2.0,
    "inverse_volatility": True, "min_weight": 0.10, "max_weight": 0.60, "beta_tolerance": 0.05, "beta_lookback": 168,
    "min_history_bars": 200, "min_quote_volume_usdt": 10_000_000.0, "max_spread_bps": 10.0, "min_completeness": 0.98,
    "commission_bps": 4.0, "slippage_bps": 2.0, "expected_hold_hours": 24.0, "rank_exit_enabled": True,
}
REBALANCE_CHOICES = (60, 120, 240, 480)
SCORE_WEIGHTS = {"rank_strength": 35, "composite_momentum": 25, "rank_persistence": 15, "liquidity": 10,
                 "cost_efficiency": 10, "data_quality": 5}


def validate(p) -> list[str]:
    e = []
    w = p["short_weight"] + p["medium_weight"] + p["long_weight"]
    if abs(w - 1.0) > 1e-9:
        e.append(f"ağırlıkların toplamı 1 olmalı ({w:.4f})")
    if p["rebalance_minutes"] not in REBALANCE_CHOICES:
        e.append(f"rebalance {REBALANCE_CHOICES} dakikadan biri olmalı")
    if not 0 < p["entry_percentile"] < p["exit_percentile"] < 50:
        e.append("0 < giriş yüzdeliği < çıkış yüzdeliği < 50 olmalı")
    if p["mode"] not in ("MARKET_NEUTRAL_BASKET", "BETA_NEUTRAL_BASKET", "DIRECTIONAL_RANKING"):
        e.append("mod geçersiz")
    return e


# ---------------------------------------------------------------------------------------------- F3
def eligible_universe(bars: dict, meta: dict, members: set | None, decision_open_ms: int, p) -> dict:
    """bars: {symbol: {open_ms: (close, ...)}} closed 1h candles; meta: {symbol: {tradable, quote_volume, spread_bps,
    liquidity_rank}}; members: historical universe membership at the decision time (None = not archived -> refused)."""
    ok, excl = [], {}
    if members is None:
        return {"status": "UNIVERSE_HISTORY_MISSING", "symbols": [], "excluded": {}}
    tf = 3_600_000
    for s in sorted(bars, key=lambda x: (meta.get(x) or {}).get("liquidity_rank", 1e9)):
        m = meta.get(s) or {}
        why = None
        if s not in members:
            why = "NOT_MEMBER_AT_DECISION_TIME"
        elif not m.get("tradable", False):
            why = "NOT_TRADING"
        elif decision_open_ms not in bars[s]:
            why = "STALE_OR_MISSING_DECISION_BAR"           # never mix a fresh candle with an old one
        elif (m.get("quote_volume") or 0) < p["min_quote_volume_usdt"]:
            why = "LOW_QUOTE_VOLUME"
        elif m.get("spread_bps") is None or m["spread_bps"] > p["max_spread_bps"]:
            why = "SPREAD"
        else:
            need = p["min_history_bars"]
            got = sum(1 for k in range(need) if decision_open_ms - k * tf in bars[s])
            if got < need * p["min_completeness"]:
                why = f"HISTORY_OR_COMPLETENESS:{got}/{need}"
        if why:
            excl[s] = why
        else:
            ok.append(s)
    ok = ok[: int(p["universe_size"])]
    st = "OK" if len(ok) >= p["min_universe"] else "INSUFFICIENT_UNIVERSE"
    return {"status": st, "symbols": ok, "excluded": excl}


def _series(bars_s, decision_open_ms, n):
    tf = 3_600_000
    out = []
    for k in range(n - 1, -1, -1):
        v = bars_s.get(decision_open_ms - k * tf)
        out.append(None if v is None else (v[0] if isinstance(v, (tuple, list)) else v))
    return out


# ---------------------------------------------------------------------------------------------- F4/F5
def momentum_table(bars: dict, symbols: list, decision_open_ms: int, p) -> dict:
    hs = (int(p["short_lookback"]), int(p["medium_lookback"]), int(p["long_lookback"]))
    ws = (p["short_weight"], p["medium_weight"], p["long_weight"])
    need = max(max(hs), int(p["vol_lookback"])) + 1
    rows, bad = {}, {}
    for s in symbols:
        c = _series(bars[s], decision_open_ms, need)
        if any(x is None for x in c):
            bad[s] = "MISSING_BAR_IN_WINDOW"                 # no fill: the coin is left out of this ranking
            continue
        c = np.asarray(c, float)
        if not np.isfinite(c).all() or (c <= 0).any():
            bad[s] = "BAD_PRICE"
            continue
        r1 = np.diff(np.log(c))
        if np.abs(r1).max() > p["bad_return_limit"]:
            bad[s] = "SUSPECT_DATA_RETURN"                   # corrupt print, not a market move we rank on
            continue
        sig = max(float(np.std(r1[-int(p["vol_lookback"]):], ddof=1)), p["vol_floor"])
        R, M = {}, {}
        for h in hs:
            R[h] = float(math.log(c[-1] / c[-1 - h]))
            if p["vol_method"] == "REALIZED_HORIZON":
                den = max(math.sqrt(float(np.sum(r1[-h:] ** 2))), p["vol_floor"] * math.sqrt(h))
            else:
                den = sig * math.sqrt(h)
            M[h] = R[h] / (den + p["epsilon"])
        rows[s] = {"R": R, "M": M, "sigma": sig, "composite": sum(w * M[h] for w, h in zip(ws, hs))}
    return {"rows": rows, "excluded": bad, "horizons": hs, "weights": ws,
            "assumption": "σ·√h ölçeklemesi getirilerin bağımsız ve aynı dağılımlı olduğunu varsayar (yaklaşık)"}


def robust_scores(values: dict, p) -> dict:
    """Cross-sectional at the decision time: winsorise -> median/MAD z -> clip."""
    if len(values) < 3:
        return {}
    keys = list(values)
    v = np.array([values[k] for k in keys], float)
    lo, hi = np.percentile(v, [p["winsor_low"], p["winsor_high"]])
    w = np.clip(v, lo, hi)
    med = float(np.median(w))
    mad = float(np.median(np.abs(w - med))) * 1.4826
    z = (w - med) / mad if mad > 0 else np.zeros_like(w)
    z = np.clip(z, -p["score_clip"], p["score_clip"])
    return {k: {"raw": float(v[i]), "winsorized": float(w[i]), "z": float(z[i]), "winsor_clipped": bool(v[i] != w[i])}
            for i, k in enumerate(keys)}


# ---------------------------------------------------------------------------------------------- F6
def rank(tbl: dict, meta: dict, funding: dict, risk_status: dict, p) -> dict:
    sc = robust_scores({s: r["composite"] for s, r in tbl["rows"].items()}, p)
    order = sorted(sc, key=lambda s: sc[s]["z"], reverse=True)
    n = len(order)
    out = []
    for i, s in enumerate(order):
        r = tbl["rows"][s]
        pct = 100.0 * (n - 1 - i) / (n - 1) if n > 1 else 50.0           # 100 = strongest
        out.append({"symbol": s, "rank": i + 1, "percentile": pct, "score_z": sc[s]["z"], "composite": r["composite"],
                    "ret_4h": r["R"][tbl["horizons"][0]], "ret_12h": r["R"][tbl["horizons"][1]],
                    "ret_24h": r["R"][tbl["horizons"][2]], "volatility": r["sigma"],
                    "liquidity": (meta.get(s) or {}).get("quote_volume"), "spread_bps": (meta.get(s) or {}).get("spread_bps"),
                    "funding_rate": funding.get(s), "risk_status": risk_status.get(s, "OK"),
                    "winsor_clipped": sc[s]["winsor_clipped"]})
    e = p["entry_percentile"]
    return {"n": n, "table": out, "long_candidates": [x["symbol"] for x in out if x["percentile"] >= 100 - e],
            "short_candidates": [x["symbol"] for x in out if x["percentile"] <= e]}


# ---------------------------------------------------------------------------------------------- F10
class RankState:
    """Hysteresis + persistence across rebalance evaluations (persisted by the caller)."""

    def __init__(self, state: dict | None = None):
        self.streak = dict((state or {}).get("streak") or {})          # symbol -> (side, count)

    def update(self, ranked: dict, p) -> dict:
        e, xp = p["entry_percentile"], p["exit_percentile"]
        pct = {x["symbol"]: x["percentile"] for x in ranked["table"]}
        new = {}
        for s, v in pct.items():
            side = "LONG" if v >= 100 - e else "SHORT" if v <= e else None
            if side:
                prev = self.streak.get(s)
                new[s] = (side, (prev[1] + 1) if prev and prev[0] == side else 1)
        self.streak = new
        persist = int(p["rank_persistence"])
        return {"enter_long": [s for s, (sd, k) in new.items() if sd == "LONG" and k >= persist],
                "enter_short": [s for s, (sd, k) in new.items() if sd == "SHORT" and k >= persist],
                "keep_long_zone": {s for s, v in pct.items() if v >= 100 - xp},
                "keep_short_zone": {s for s, v in pct.items() if v <= xp}, "streak": dict(new)}

    def snapshot(self):
        return {"streak": self.streak}


# ---------------------------------------------------------------------------------------------- F8 / F7
def bounded_inverse_vol(vols: dict, p) -> dict:
    if not vols:
        return {}
    if not p["inverse_volatility"]:
        return {s: 1 / len(vols) for s in vols}
    raw = {s: 1 / max(v, p["vol_floor"]) for s, v in vols.items()}
    w = {s: x / sum(raw.values()) for s, x in raw.items()}
    lo, hi = p["min_weight"], p["max_weight"]
    if len(w) * lo > 1 or len(w) * hi < 1:                  # bounds infeasible -> equal weights
        return {s: 1 / len(w) for s in w}
    for _ in range(50):                                     # clip and redistribute
        fixed = {s: min(max(x, lo), hi) for s, x in w.items()}
        free = [s for s in w if lo < w[s] < hi]
        excess = 1 - sum(fixed.values())
        if abs(excess) < 1e-12 or not free:
            w = fixed
            break
        tot = sum(fixed[s] for s in free)
        w = {s: fixed[s] + (excess * fixed[s] / tot if s in free else 0) for s in fixed}
    return w


def btc_beta(r_coin, r_btc) -> float | None:
    a, b = np.asarray(r_coin, float), np.asarray(r_btc, float)
    if a.size != b.size or a.size < 20 or np.var(b, ddof=1) <= 0:
        return None
    return float(np.cov(a, b, ddof=1)[0, 1] / np.var(b, ddof=1))


def basket_weights(longs, shorts, vols, betas, p, regime_side=None, free_slots=None) -> dict:
    """Signed weights summing to +1 gross per side (scaled later by the group notional)."""
    mode = p["mode"]
    longs, shorts = list(longs)[: int(p["max_long"])], list(shorts)[: int(p["max_short"])]
    if free_slots is not None and len(longs) + len(shorts) > free_slots:
        if mode != "DIRECTIONAL_RANKING":
            k = free_slots // 2
            longs, shorts = longs[:k], shorts[:k]
    if mode == "DIRECTIONAL_RANKING":
        if regime_side == "LONG":
            shorts = []
        elif regime_side == "SHORT":
            longs = []
        else:
            return {"status": "NO_REGIME_SIDE", "weights": {}}
        side = longs or shorts
        if free_slots is not None:
            side = side[:free_slots]
        w = bounded_inverse_vol({s: vols[s] for s in side}, p)
        sg = 1 if longs else -1
        return {"status": "OK" if w else "NO_CANDIDATES", "weights": {s: sg * x for s, x in w.items()}}
    if not longs or not shorts or len(longs) != len(shorts):
        k = min(len(longs), len(shorts))
        longs, shorts = longs[:k], shorts[:k]
    if not longs:
        return {"status": "ONE_SIDED_NOT_ALLOWED", "weights": {}}       # no one-sided basket in neutral modes
    wl = bounded_inverse_vol({s: vols[s] for s in longs}, p)
    ws = bounded_inverse_vol({s: vols[s] for s in shorts}, p)
    out = {**{s: 0.5 * x for s, x in wl.items()}, **{s: -0.5 * x for s, x in ws.items()}}
    if mode == "BETA_NEUTRAL_BASKET":
        if any(betas.get(s) is None for s in out):
            return {"status": "BETA_UNKNOWN", "weights": {}}
        bl = sum(wl[s] * betas[s] for s in longs)
        bs = sum(ws[s] * betas[s] for s in shorts)
        if bl <= 0 or bs <= 0:
            return {"status": "BETA_NEUTRAL_INFEASIBLE", "weights": {}}
        gl, gs = bs / (bl + bs), bl / (bl + bs)                 # gross split so that gl*bl = gs*bs
        out = {**{s: gl * x for s, x in wl.items()}, **{s: -gs * x for s, x in ws.items()}}
        exp_ = sum(w * betas[s] for s, w in out.items())
        if abs(exp_) > p["beta_tolerance"]:
            return {"status": "BETA_NEUTRAL_INFEASIBLE", "weights": {}, "beta_exposure": exp_}
    gross = sum(abs(x) for x in out.values())
    net = sum(out.values())
    return {"status": "OK", "weights": out, "gross": gross, "net": net,
            "beta_exposure": None if any(betas.get(s) is None for s in out) else sum(w * betas[s] for s, w in out.items())}


# ---------------------------------------------------------------------------------------------- F11
def expected_cost(side, notional, spread_bps, funding_rate, next_funding_ms, now_ms, hold_hours, p) -> dict:
    """Commission + spread + slippage (entry + exit) + expected ADVERSE funding over the expected holding."""
    comm = 2 * notional * p["commission_bps"] / 1e4
    spr = notional * (spread_bps or 0) / 1e4
    slip = 2 * notional * p["slippage_bps"] / 1e4
    fund = None
    if funding_rate is not None and next_funding_ms is not None:
        first_h = max(0.0, (next_funding_ms - now_ms) / 3_600_000)
        n_events = 0 if hold_hours < first_h else 1 + int((hold_hours - first_h) // 8)
        pay = funding_rate if side == "LONG" else -funding_rate        # longs pay positive funding
        fund = max(0.0, pay) * notional * n_events
    return {"commission": comm, "spread": spr, "slippage": slip, "adverse_funding": fund,
            "funding_known": fund is not None, "total": comm + spr + slip + (fund or 0.0)}


def stop_target(side, entry, atr, p) -> tuple:
    stop = entry - p["stop_atr"] * atr if side == "LONG" else entry + p["stop_atr"] * atr
    tgt = entry + p["target_r"] * (entry - stop) if side == "LONG" else entry - p["target_r"] * (stop - entry)
    return stop, tgt


# ---------------------------------------------------------------------------------------------- F9
def rebalance_plan(holdings: dict, zones: dict, target_w: dict, now_ms: int, p, edge_bps=None) -> dict:
    """holdings: {symbol: {side, opened_ms}}; zones: RankState.update output; target_w: basket weights for the
    candidates.  Only necessary changes; holdings inside their keep zone are kept; min holding respected."""
    keep, exits, enters = [], [], []
    for s, h in holdings.items():
        held_min = (now_ms - h["opened_ms"]) / 60_000
        inside = s in (zones["keep_long_zone"] if h["side"] == "LONG" else zones["keep_short_zone"])
        if held_min >= p["max_holding_minutes"]:
            exits.append({"symbol": s, "reason": "MAX_HOLDING"})
        elif p["rank_exit_enabled"] and not inside and held_min >= p["min_holding_minutes"]:
            exits.append({"symbol": s, "reason": "RANK_EXIT"})
        else:
            keep.append(s)
    slots_l = int(p["max_long"]) - sum(1 for s in keep if holdings[s]["side"] == "LONG")
    slots_s = int(p["max_short"]) - sum(1 for s in keep if holdings[s]["side"] == "SHORT")
    for s, w in sorted(target_w.items(), key=lambda kv: -abs(kv[1])):
        if s in holdings:
            continue
        side = "LONG" if w > 0 else "SHORT"
        if side == "LONG" and slots_l > 0:
            slots_l -= 1
        elif side == "SHORT" and slots_s > 0:
            slots_s -= 1
        else:
            continue
        if p["rebalance_cost_filter_enabled"] and edge_bps is not None and edge_bps.get(s) is not None:
            cost_bps = 2 * (p["commission_bps"] + p["slippage_bps"])
            if edge_bps[s] <= cost_bps:
                continue
        enters.append({"symbol": s, "side": side, "weight": w})
    mt = int(p["max_turnover_per_rebalance"])
    deferred = []
    if len(exits) + len(enters) > mt:
        deferred = enters[max(0, mt - len(exits)):]
        enters = enters[: max(0, mt - len(exits))]
    return {"keep": keep, "exit": exits, "enter": enters, "deferred": deferred,
            "turnover": len(exits) + len(enters), "full_rebuild": False}


# ---------------------------------------------------------------------------------------------- F12
def score(row: dict, n: int, streak: int, p, cost_bps, completeness) -> dict:
    strength = abs(row["percentile"] - 50) / 50
    comp = min(1.0, abs(row["score_z"]) / p["score_clip"])
    pers = min(1.0, streak / max(int(p["rank_persistence"]) * 2, 1))
    liq = min(1.0, (row.get("liquidity") or 0) / (p["min_quote_volume_usdt"] * 10))
    ce = max(0.0, 1 - cost_bps / 30)
    dq = max(0.0, min(1.0, (completeness - p["min_completeness"]) / (1 - p["min_completeness"]))) if completeness else 0
    parts = {"rank_strength": strength, "composite_momentum": comp, "rank_persistence": pers, "liquidity": liq,
             "cost_efficiency": ce, "data_quality": dq}
    pts = {k: round(SCORE_WEIGHTS[k] * v, 2) for k, v in parts.items()}
    return {"score": round(sum(pts.values()), 2), "points": pts}


def evaluate(bars, meta, members, decision_open_ms, funding, risk_status, state: RankState, holdings, p,
             btc_returns=None, coin_returns=None, regime_side=None, free_slots=None) -> dict:
    """One rebalance evaluation, every intermediate kept for the ranking panel (F14)."""
    p = {**DEFAULTS, **p}
    err = validate(p)
    if err:
        return {"status": "INVALID_SETTINGS", "errors": err}
    u = eligible_universe(bars, meta, members, decision_open_ms, p)
    if u["status"] != "OK":
        return {"status": u["status"], "universe": u}
    tbl = momentum_table(bars, u["symbols"], decision_open_ms, p)
    if len(tbl["rows"]) < p["min_universe"]:
        return {"status": "INSUFFICIENT_UNIVERSE", "universe": u, "excluded_data": tbl["excluded"]}
    rk = rank(tbl, meta, funding, risk_status, p)
    zones = state.update(rk, p)
    vols = {s: r["sigma"] for s, r in tbl["rows"].items()}
    betas = {s: btc_beta(coin_returns[s], btc_returns) for s in coin_returns} if (coin_returns and btc_returns is not None) else {}
    bw = basket_weights(zones["enter_long"], zones["enter_short"], vols, betas, p, regime_side, free_slots)
    plan = rebalance_plan(holdings, zones, bw["weights"], decision_open_ms + 3_600_000, p)
    return {"status": "OK", "version": VERSION, "universe": u, "ranking": rk, "zones": {k: sorted(v) if isinstance(v, set)
                                                                                         else v for k, v in zones.items()},
            "basket": bw, "plan": plan, "excluded_data": tbl["excluded"], "assumption": tbl["assumption"]}
