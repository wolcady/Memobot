"""MEMOBOT-OPT-003.1 Bölüm K - candidate-stop calculators for the three new trailing methods, the partial take-profit
planner and the cost-inclusive breakeven (pure functions; nothing is sent).

STATUS: IMPLEMENTED (math + unit tests).  NOT yet wired into risk_agent/trailing.py decide()/TrailingEngine or the
Binance Demo adapter - the live validation in trailing.py keeps refusing these methods (NOT_CONNECTED) until the
user approves wiring them into the code path that moves real protective orders.  The user's existing ATR settings
(activation_r 0.1, multiplier 0.5) are not touched.

Common rule: a candidate only TIGHTENS the stop (LONG never lower, SHORT never higher) - `tighten()`.
"""
from __future__ import annotations

import math


def tighten(side: str, current_stop: float, candidate: float | None) -> float:
    if candidate is None:
        return current_stop
    return max(current_stop, candidate) if side == "LONG" else min(current_stop, candidate)


def active(side, entry, initial_stop, best_price, activation_r) -> bool:
    risk = abs(entry - initial_stop)
    if risk <= 0:
        return False
    fav = (best_price - entry) if side == "LONG" else (entry - best_price)
    return fav / risk >= activation_r


# ------------------------------------------------------------------------------------------------ K1
def chandelier(side, highs, lows, atr, lookback, multiplier) -> float | None:
    """LONG: HighestHigh_N - ATR_N*m ; SHORT: LowestLow_N + ATR_N*m.  Closed bars of the position only."""
    if atr is None or len(highs) < lookback or len(lows) < lookback:
        return None
    return max(highs[-lookback:]) - atr * multiplier if side == "LONG" else min(lows[-lookback:]) + atr * multiplier


# ------------------------------------------------------------------------------------------------ K2
def confirmed_pivots(highs, lows, left, right):
    """Pivots whose RIGHT bars are all closed: index i is confirmed only when i + right < len (no future pivot)."""
    ph, pl = [], []
    n = len(highs)
    for i in range(left, n - right):
        win_h = highs[i - left:i + right + 1]
        win_l = lows[i - left:i + right + 1]
        if highs[i] == max(win_h) and win_h.count(highs[i]) == 1:
            ph.append((i, highs[i]))
        if lows[i] == min(win_l) and win_l.count(lows[i]) == 1:
            pl.append((i, lows[i]))
    return ph, pl


def swing_structure(side, highs, lows, atr, left, right, buffer_atr) -> float | None:
    if atr is None:
        return None
    ph, pl = confirmed_pivots(highs, lows, left, right)
    if side == "LONG":
        return pl[-1][1] - buffer_atr * atr if pl else None
    return ph[-1][1] + buffer_atr * atr if ph else None


# ------------------------------------------------------------------------------------------------ K3
def statistical_volatility(side, reference_price, forecast_vol_h, multiplier, min_distance, max_distance,
                           fallback_distance=None) -> dict:
    """forecast_vol_h = forecast std of the LOG return over the horizon H, in the SAME bar units as the timeframe
    (e.g. EWMA SM14 per-bar sigma * sqrt(H bars)).  Distance in price = ref * (1 - exp(-k*sigma_H)) for LONG
    (ref * (exp(k*sigma_H) - 1) for SHORT): the exact log-to-price conversion, ~ ref*k*sigma_H for small values.
    No forecast -> fallback distance if configured, else no candidate (never an invented volatility)."""
    if forecast_vol_h is None or not math.isfinite(forecast_vol_h) or forecast_vol_h <= 0:
        if fallback_distance is None:
            return {"candidate": None, "source": "NO_FORECAST"}
        dist, src = fallback_distance, "FALLBACK"
    else:
        k = multiplier * forecast_vol_h
        dist = reference_price * ((1 - math.exp(-k)) if side == "LONG" else (math.exp(k) - 1))
        src = "MODEL"
    dist = min(max(dist, min_distance), max_distance)
    cand = reference_price - dist if side == "LONG" else reference_price + dist
    return {"candidate": cand, "distance": dist, "source": src}


# ------------------------------------------------------------------------------------------------ K5
def cost_breakeven(side, entry, qty_remaining, entry_commission, exit_fee_rate, funding_paid, prior_partial_pnl,
                   slippage_buffer_bps) -> dict:
    """Two levels, defined separately:
    remaining_position_breakeven: the remaining qty alone covers ITS share of entry commission + funding + its exit fee
        + slippage buffer (prior partial PnL NOT used);
    trade_group_breakeven: the whole trade (prior partial realised PnL included) ends at net 0.
    Neither is a guaranteed zero loss (gaps / slippage beyond the buffer).
    Funding sign: funding_paid > 0 = funding PAID by the position (a cost); funding received (< 0) is NOT credited
    (max(paid, 0) - conservative).  NOTE: risk_agent.trailing uses the opposite sign (funding received positive).
    Any None input -> {"status": "UNRATED", "reasons": [...]} (never read as zero)."""
    miss = [n for n, v in (("QTY_REMAINING", qty_remaining), ("ENTRY_COMMISSION", entry_commission),
                           ("EXIT_FEE_RATE", exit_fee_rate), ("FUNDING_PAID", funding_paid),
                           ("PRIOR_PARTIAL_PNL", prior_partial_pnl), ("SLIPPAGE_BUFFER_BPS", slippage_buffer_bps),
                           ("ENTRY", entry), ("SIDE", side)) if v is None]
    if miss:
        return {"status": "UNRATED", "reasons": [m + "_UNKNOWN" for m in miss]}
    if qty_remaining <= 0:
        return {"status": "NO_REMAINING_QTY"}
    sg = 1 if side == "LONG" else -1
    fixed = entry_commission + max(funding_paid, 0.0)
    rate = exit_fee_rate + slippage_buffer_bps / 1e4

    def level(extra):
        # sg*(P - entry)*q - P*q*rate - extra = 0  ->  P = (extra/q + sg*entry) / (sg - rate)
        return (extra / qty_remaining + sg * entry) / (sg - rate)
    return {"status": "OK", "remaining_position_breakeven": level(fixed),
            "trade_group_breakeven": level(fixed - prior_partial_pnl),
            "note": "başabaş stopu sıfır zarar garantisi değildir"}


# ------------------------------------------------------------------------------------------------ K4
PARTIAL_DEFAULTS = {"partial_tp_enabled": False, "partial_tp_trigger_r": 1.0, "partial_tp_close_pct": 50.0,
                    "move_remaining_to_breakeven": True, "trailing_after_partial_tp": True,
                    "remaining_position_target_r": None}


def plan_partial_tp(pos: dict, mark: float, p: dict, step: float, min_qty: float, min_notional: float) -> dict:
    """pos: {side, entry, initial_stop, filled_qty, partial_done(bool), partial_key}.  Returns the reduce-only close
    to send, or why not.  The remaining qty is computed from the FILLED quantity; the partial is marked done only
    when its fill is confirmed (confirm_partial), never because it was sent."""
    if not p.get("partial_tp_enabled"):
        return {"action": None, "reason": "DISABLED"}
    if pos.get("partial_done") or pos.get("partial_pending"):
        return {"action": None, "reason": "ALREADY_DONE_OR_PENDING"}        # idempotent (persisted across restart)
    risk = abs(pos["entry"] - pos["initial_stop"])
    fav = (mark - pos["entry"]) if pos["side"] == "LONG" else (pos["entry"] - mark)
    if risk <= 0 or fav / risk < p["partial_tp_trigger_r"]:
        return {"action": None, "reason": "TRIGGER_NOT_REACHED"}
    q = math.floor(pos["filled_qty"] * p["partial_tp_close_pct"] / 100 / step + 1e-9) * step
    rem = pos["filled_qty"] - q
    if q < min_qty or q * mark < min_notional:
        return {"action": None, "reason": "PARTIAL_BELOW_MIN"}
    if rem > 0 and (rem < min_qty or rem * mark < min_notional):
        return {"action": None, "reason": "REMAINDER_BELOW_MIN"}
    return {"action": "REDUCE_ONLY_CLOSE", "qty": q, "remaining_qty": rem,
            "client_id": f"{pos['partial_key']}-ptp1", "protective_stop_qty_after": rem,
            "move_stop_to_breakeven": p["move_remaining_to_breakeven"]}


def confirm_partial(pos: dict, filled_close_qty: float) -> dict:
    """Apply a CONFIRMED partial fill: remaining qty from the fill, protective qty must follow."""
    rem = pos["filled_qty"] - filled_close_qty
    return {**pos, "filled_qty": rem, "partial_done": filled_close_qty > 0, "partial_pending": False,
            "partial_filled_qty": filled_close_qty, "protective_stop_qty": rem}


# ------------------------------------------------------------------------------------------------ OPT-004 T11
# In-trade MFE / MAE.  Pure functions: no storage, no API request.  Exposure window = first ENTRY fill -> last EXIT fill;
# qty(t) is a step function of the fills.  15m bars fully inside the window with constant exposure are BAR_EXACT (exact to
# 15m resolution: the extreme happened sometime inside that bar while the position was open).  Boundary bars and bars
# where the exposure changes are NOT exact: the lower bound uses only prices that provably occurred while exposed (fill
# prices, bar closes inside the window); the upper bound uses the bar high / low (which may belong to a moment with no /
# a different exposure).  The point value is the CONSERVATIVE lower bound.  Sign / bound convention:
#   MFE >= 0-ish "favourable"  : mfe_lo <= mfe <= mfe_hi
#   MAE is <= 0 "adverse"      : lo/hi refer to MAGNITUDE: mae_lo is the PROVEN (smaller magnitude, e.g. -0.8),
#                                mae_hi the upper bound of the magnitude (e.g. -1.3).  mae (point) = mae_lo.
import bisect

EXC_SCHEMA = "excursion_in_trade-1"
EXC_PRICE_BASIS = "CONTRACT_LAST_15m"
_QE = 1e-9


def _exc_bars(candles) -> dict:
    out = {}
    for b in candles or []:
        try:
            if isinstance(b, dict):
                o, h, l, c = b.get("open_ms", b.get("open_time_ms")), b.get("h"), b.get("l"), b.get("c")
            else:
                o, h, l = b[0], b[1], b[2]
                c = b[3] if len(b) > 3 else None
            if o is None or h is None or l is None:
                continue
            out[int(o)] = (float(h), float(l), None if c is None else float(c))
        except (TypeError, ValueError, IndexError):
            continue
    return out


def _exc_prep(direction, legs):
    """-> (sg, sorted legs, t0, t1, reasons).  Never invents a time."""
    rs = []
    sg = 1 if direction == "LONG" else -1 if direction == "SHORT" else 0
    if not sg:
        rs.append("DIRECTION_UNKNOWN")
    rows = []
    for i, x in enumerate(legs or []):
        try:
            rows.append((int(x["time_ms"]), i, x))
        except (KeyError, TypeError, ValueError):
            rs.append("LEG_TIME_MISSING")
    rows.sort(key=lambda r: (r[0], r[1]))
    ls = [r[2] for r in rows]
    if not ls:
        rs.append("NO_LEGS")
        return sg, ls, None, None, rs
    ent = [x for x in ls if x.get("role") == "ENTRY"]
    ex = [x for x in ls if x.get("role") == "EXIT"]
    if not ent:
        rs.append("ENTRY_TIME_UNKNOWN")                       # pre-ledger cycle: only the closing fills are known
    q = 0.0
    for x in ls:
        try:
            q += float(x["qty"]) if x.get("role") == "ENTRY" else -float(x["qty"])
            float(x["price"])
        except (KeyError, TypeError, ValueError):
            rs.append("LEG_FIELD_MISSING")
            break
    if ent and (not ex or abs(q) > _QE * max(1.0, sum(float(x.get("qty") or 0) for x in ent))):
        rs.append("NOT_CLOSED")
    if rs:
        return sg, ls, None, None, rs
    return sg, ls, int(ent[0]["time_ms"]), int(ex[-1]["time_ms"]), rs


def _exc_states(sg, legs, funding=None, net=False):
    """[(t, qty, avg_cost, base)] after every event.  PnL(p) = base + qty * sg * (p - avg_cost).
    gross: base = realized PnL; net: base = realized - commission paid + funding (signed, received positive)."""
    ev = [(int(x["time_ms"]), 0, i, x) for i, x in enumerate(legs)]
    ev += [(int(f["time_ms"]), 1, j, f) for j, f in enumerate(funding or [])]
    ev.sort(key=lambda e: (e[0], e[1], e[2]))
    q = avg = real = cost = 0.0
    out = []
    for t, kind, _, x in ev:
        if kind == 0:
            qty, px = float(x["qty"]), float(x["price"])
            if x.get("role") == "ENTRY":
                avg = (avg * q + px * qty) / (q + qty)
                q += qty
            else:
                real += sg * (px - avg) * qty
                q -= qty
                if abs(q) < _QE:
                    q = 0.0
            if net:
                cost += float(x["commission"])
        else:
            cost -= float(x["amount"])
        out.append((t, q, avg, real - cost if net else real))
    return out


def _exc_at(states, times, t):
    i = bisect.bisect_right(times, t) - 1
    return states[i] if i >= 0 else None


def _exc_val(mode, sg, entry0, ru):
    if mode == "unit":
        return lambda s, p: sg * (p - entry0) / ru
    return lambda s, p: s[3] + s[1] * sg * (p - s[2])


def _exc_run(sg, states, fills, bars, t0, t1, iv, val):
    """-> dict(mfe_lo, mfe_hi, mae_lo, mae_hi, n_exact, n_bounded).  `fills` = [(t, price)] real executions."""
    times = [s[0] for s in states]
    proven, e_best, e_worst, b_best, b_worst = [], [], [], [], []
    n_exact = n_bounded = 0
    for t, px in fills:
        s = _exc_at(states, times, t)
        if s is not None:
            proven.append(val(s, px))
    bs = t0 - t0 % iv
    while bs <= t1:
        be1 = bs + iv - 1
        h, l, c = bars[bs]
        cut = [t for t in times if bs < t <= be1]
        starts = [bs] + cut
        best_p, worst_p = (h, l) if sg > 0 else (l, h)
        exposed = False
        for s0 in starts:
            s = _exc_at(states, times, s0)
            if s is None or s[1] <= _QE:
                continue
            exposed = True
            vb, vw = val(s, best_p), val(s, worst_p)
            if len(starts) == 1 and bs >= t0 and be1 <= t1:
                e_best.append(vb)
                e_worst.append(vw)
            else:
                b_best.append(vb)
                b_worst.append(vw)
        if exposed:
            if len(starts) == 1 and bs >= t0 and be1 <= t1:
                n_exact += 1
            else:
                n_bounded += 1
        if c is not None and t0 <= be1 <= t1:                     # a close inside the window = a real price while exposed
            s = _exc_at(states, times, be1)
            if s is not None and s[1] > _QE:
                proven.append(val(s, c))
        bs += iv
    lo_f = proven + e_best
    lo_a = proven + e_worst
    mfe_lo = max(lo_f) if lo_f else None
    mae_lo = min(lo_a) if lo_a else None
    if mfe_lo is None or mae_lo is None:
        return None
    return {"mfe_lo": mfe_lo, "mfe_hi": max([mfe_lo] + e_best + b_best), "mae_lo": mae_lo,
            "mae_hi": min([mae_lo] + e_worst + b_worst), "n_exact": n_exact, "n_bounded": n_bounded}


def _exc_round(x, n=6):
    return None if x is None else round(x, n)


def _exc_block(r, div=None):
    """bounds dict -> output block; R values only when `div` (per-unit risk or risked USDT) is known."""
    b = {"mfe_lo": _exc_round(r["mfe_lo"]), "mfe_hi": _exc_round(r["mfe_hi"]),
         "mae_lo": _exc_round(r["mae_lo"]), "mae_hi": _exc_round(r["mae_hi"]),
         "mfe": _exc_round(r["mfe_lo"]), "mae": _exc_round(r["mae_lo"])}
    return b


def excursions(direction, legs, risk_basis, candles, interval_ms=900_000, income=None, trigger_basis=None) -> dict:
    """In-trade MFE / MAE of ONE closed cycle (see the module note above).
    legs: ledger legs [{role ENTRY|EXIT, qty, price, time_ms, commission (paid > 0), commission_asset}].
    risk_basis: {entry, initial_stop, risked_amount_usdt?} (immutable initial risk).
    candles: [(open_ms, high, low[, close])] 15m contract-last candles.
    income: reconciled FUNDING_FEE rows [{time_ms, amount (received > 0), asset}] - None -> the net block is NET_INCOMPLETE
    (the caller passes rows only when the cycle's reconciliation is COMPLETE).
    trigger_basis: stop workingType; MARK -> PRICE_BASIS_MISMATCH (candles are contract-last).
    Missing data -> UNRATED + reason codes, never 0."""
    iv = int(interval_ms)
    flags = ["INTRABAR_ORDER_UNKNOWN"]
    tb = str((trigger_basis or {}).get("workingType") if isinstance(trigger_basis, dict) else (trigger_basis or "")).upper()
    if "MARK" in tb:
        flags.append("PRICE_BASIS_MISMATCH")
    elif not tb or tb == "NONE":
        flags.append("TRIGGER_BASIS_UNKNOWN")
    out = {"schema": EXC_SCHEMA, "status": "UNRATED", "precision": None, "reasons": [], "flags": flags,
           "price_basis": EXC_PRICE_BASIS, "interval_ms": iv, "method": "15m kontrat-son-fiyat mumu; mum içi sıra bilinmez"}
    sg, ls, t0, t1, rs = _exc_prep(direction, legs)
    rb = risk_basis or {}
    try:
        entry0, stop0 = float(rb["entry"]), float(rb["initial_stop"])
        ru = abs(entry0 - stop0)
    except (KeyError, TypeError, ValueError):
        entry0 = stop0 = ru = None
    if not ru:
        rs = rs + ["RISK_BASIS_MISSING"]
    bars = _exc_bars(candles)
    if t0 is not None and not rs:
        if not bars:
            rs.append("NO_CANDLES")
        else:
            need = range(t0 - t0 % iv, t1 + 1, iv)
            gap = sum(1 for k in need if k not in bars)
            if gap:
                rs.append("CANDLE_GAP")
                out["candle_gap_bars"] = gap
    if rs:
        out["reasons"] = sorted(set(rs))
        return out
    out["window"] = {"from_ms": t0, "to_ms": t1}
    fills = [(int(x["time_ms"]), float(x["price"])) for x in ls]
    gst = _exc_states(sg, ls)
    unit = _exc_run(sg, gst, fills, bars, t0, t1, iv, _exc_val("unit", sg, entry0, ru))
    usd = _exc_run(sg, gst, fills, bars, t0, t1, iv, _exc_val("usdt", sg, entry0, ru))
    ub = {k: _exc_round(unit[k]) for k in ("mfe_lo", "mfe_hi", "mae_lo", "mae_hi")}
    out.update({"mfe_r": ub["mfe_lo"], "mae_r": ub["mae_lo"], "mfe_r_lo": ub["mfe_lo"], "mfe_r_hi": ub["mfe_hi"],
                "mae_r_lo": ub["mae_lo"], "mae_r_hi": ub["mae_hi"]})
    risked = rb.get("risked_amount_usdt")
    try:
        risked = float(risked) if risked is not None and float(risked) > 0 else None
    except (TypeError, ValueError):
        risked = None
    notes = []
    if risked is None:
        notes.append("RISKED_AMOUNT_MISSING")

    def usdt_block(r):
        b = _exc_block(r)
        b = {"mfe_usdt": b["mfe"], "mae_usdt": b["mae"], "mfe_usdt_lo": b["mfe_lo"], "mfe_usdt_hi": b["mfe_hi"],
             "mae_usdt_lo": b["mae_lo"], "mae_usdt_hi": b["mae_hi"]}
        for k in ("mfe", "mae"):
            for suf in ("", "_lo", "_hi"):
                v = r[("mfe" if k == "mfe" else "mae") + (suf or "_lo")]
                b[f"{k}_r{suf}"] = None if risked is None else _exc_round(v / risked)
        return b
    gross = usdt_block(usd)
    out["gross"] = gross
    realized = gst[-1][3]
    out["realized_gross_usdt"] = _exc_round(realized)
    out["realized_r"] = None if risked is None else _exc_round(realized / risked)
    out["bars"] = {"exact": usd["n_exact"], "bounded": usd["n_bounded"]}
    tight = all(abs(unit[a] - unit[b]) < 1e-12 and abs(usd[a] - usd[b]) < 1e-12
                for a, b in (("mfe_lo", "mfe_hi"), ("mae_lo", "mae_hi")))
    out["precision"] = "FILLS_ONLY" if usd["n_exact"] == 0 else ("BAR_EXACT" if tight else "BOUNDED")
    # capture / giveback on the gross USDT-based point value (R of the risked amount)
    cap_r = out["realized_r"]
    mfe_r = gross["mfe_r"]
    if cap_r is None or mfe_r is None:
        out["capture"] = out["giveback"] = None
        out["capture_unrated"] = "R_MULTIPLE_MISSING"
    elif mfe_r <= 0:
        out["capture"] = out["giveback"] = None
        out["capture_unrated"] = "MFE_NOT_POSITIVE"
    else:
        out["capture"], out["giveback"], out["capture_unrated"] = _exc_round(cap_r / mfe_r), _exc_round((mfe_r - cap_r) / mfe_r), None
    # ---- net: gross - commissions - funding accrued up to t.  Only with COMPLETE data, else NET_INCOMPLETE
    nr = []
    if income is None:
        nr.append("INCOME_NOT_PROVIDED")
    fund = []
    for f in income or []:
        try:
            if f.get("income_type", "FUNDING_FEE") != "FUNDING_FEE" or not (t0 <= int(f["time_ms"]) <= t1):
                continue
            if (f.get("asset") or "USDT") != "USDT":
                nr.append("FUNDING_NON_USDT")
                continue
            fund.append({"time_ms": int(f["time_ms"]), "amount": float(f["amount"])})
        except (KeyError, TypeError, ValueError):
            nr.append("FUNDING_ROW_INVALID")
    for x in ls:
        if x.get("commission") is None:
            nr.append("COMMISSION_UNKNOWN")
        elif (x.get("commission_asset") or "?") != "USDT":
            nr.append("COMMISSION_NON_USDT")
    if nr:
        out["net"] = {"status": "NET_INCOMPLETE", "reasons": sorted(set(nr))}
    else:
        nst = _exc_states(sg, ls, fund, net=True)
        nrun = _exc_run(sg, nst, fills, bars, t0, t1, iv, _exc_val("usdt", sg, entry0, ru))
        nb = usdt_block(nrun)
        nb.update({"status": "OK", "net_realized_usdt": _exc_round(nst[-1][3]), "funding_events": len(fund)})
        out["net"] = nb
    out["reasons"] = notes + ([] if out["net"]["status"] == "OK" else ["NET_INCOMPLETE"])
    out["status"] = "OK" if (out["net"]["status"] == "OK" and not notes) else "PARTIAL"
    return out


def group_excursions(cycles, candles_by_sym, group_risk, interval_ms=900_000) -> dict:
    """Group (PAIR / BASKET) in-trade MFE / MAE: the cycles of one group_id are valued at the SAME bar timestamps and
    summed per timestamp; the extremum is taken over the summed series (never the sum of per-leg extrema, which would
    overstate it).  Proven value per timestamp = sum of every leg at the bar CLOSE (a common instant); upper bound = sum of
    per-leg bar extremes.  Gross only.  -> {group_id: result}.  Codes: GROUP_BAR_MISSING, GROUP_RISK_MISSING, plus the
    per-cycle UNRATED codes."""
    iv = int(interval_ms)
    groups = {}
    for c in cycles or []:
        if c.get("group_id"):
            groups.setdefault(c["group_id"], []).append(c)
    return {gid: _group_one(gid, cs, candles_by_sym or {}, (group_risk or {}).get(gid), iv) for gid, cs in groups.items()}


def _group_one(gid, cs, cbs, risk, iv):
    out = {"schema": EXC_SCHEMA, "group_id": gid, "status": "UNRATED", "precision": None, "reasons": [],
           "flags": ["INTRABAR_ORDER_UNKNOWN"], "price_basis": EXC_PRICE_BASIS, "cycle_ids": [c.get("cycle_id") for c in cs]}
    rs, prep = [], []
    for c in cs:
        sg, ls, t0, t1, r = _exc_prep(c.get("direction"), c.get("legs"))
        if r:
            rs += r
            continue
        prep.append((c, sg, ls, t0, t1, _exc_states(sg, ls)))
    if rs or not prep:
        out["reasons"] = sorted(set(rs or ["NO_LEGS"]))
        return out
    bars = {}
    for c, *_ in prep:
        bars[c["symbol"]] = _exc_bars(cbs.get(c["symbol"]))
    T0, T1 = min(p[3] for p in prep), max(p[4] for p in prep)
    miss = 0
    for c, sg, ls, t0, t1, st in prep:
        for k in range(t0 - t0 % iv, t1 + 1, iv):
            if k not in bars[c["symbol"]]:
                miss += 1
    if miss:
        out["reasons"] = ["GROUP_BAR_MISSING"]
        out["missing_bars"] = miss
        return out
    best_sum, worst_sum, close_f, close_a = [], [], [0.0], [0.0]      # 0.0: the group is flat-valued 0 at its first fill
    n_ts = 0
    ev_times = {id(p): [s[0] for s in p[5]] for p in prep}
    bs = T0 - T0 % iv
    while bs <= T1:
        be1 = bs + iv - 1
        n_ts += 1
        sb = sw = sc = 0.0
        c_ok = True
        for p in prep:
            c, sg, ls, t0, t1, st = p
            times = ev_times[id(p)]
            if be1 < t0:
                sb += 0.0
                sw += 0.0
                sc += 0.0
                continue
            if bs > t1:
                v = st[-1][3]
                sb, sw, sc = sb + v, sw + v, sc + v
                continue
            h, l, cl = bars[c["symbol"]][bs]
            best_p, worst_p = (h, l) if sg > 0 else (l, h)
            vals_b, vals_w = [], []
            for s0 in [max(bs, t0)] + [t for t in times if bs < t <= be1]:
                s = _exc_at(st, times, s0)
                if s is None:
                    continue
                vals_b.append(s[3] + s[1] * sg * (best_p - s[2]))
                vals_w.append(s[3] + s[1] * sg * (worst_p - s[2]))
            s_end = _exc_at(st, times, be1)
            if be1 > t1:
                cv = st[-1][3]
            elif cl is None or s_end is None:
                c_ok, cv = False, None
            else:
                cv = s_end[3] + s_end[1] * sg * (cl - s_end[2])
            if cv is not None:
                vals_b.append(cv)
                vals_w.append(cv)
                sc += cv
            sb += max(vals_b) if vals_b else 0.0
            sw += min(vals_w) if vals_w else 0.0
        best_sum.append(sb)
        worst_sum.append(sw)
        if c_ok:
            close_f.append(sc)
            close_a.append(sc)
        bs += iv
    mfe_lo, mae_lo = max(close_f), min(close_a)
    mfe_hi, mae_hi = max([mfe_lo] + best_sum), min([mae_lo] + worst_sum)
    risked = risk.get("risked_amount_usdt") if isinstance(risk, dict) else risk
    try:
        risked = float(risked) if risked is not None and float(risked) > 0 else None
    except (TypeError, ValueError):
        risked = None
    r = lambda v: None if risked is None else _exc_round(v / risked)      # noqa: E731
    realized = sum(p[5][-1][3] for p in prep)
    out.update({"status": "OK" if risked is not None else "PARTIAL", "reasons": [] if risked is not None else ["GROUP_RISK_MISSING"],
                "window": {"from_ms": T0, "to_ms": T1}, "timestamps": n_ts,
                "precision": "BAR_EXACT" if abs(mfe_hi - mfe_lo) < 1e-12 and abs(mae_hi - mae_lo) < 1e-12 else "BOUNDED",
                "gross": {"mfe_usdt": _exc_round(mfe_lo), "mae_usdt": _exc_round(mae_lo),
                          "mfe_usdt_lo": _exc_round(mfe_lo), "mfe_usdt_hi": _exc_round(mfe_hi),
                          "mae_usdt_lo": _exc_round(mae_lo), "mae_usdt_hi": _exc_round(mae_hi),
                          "mfe_r": r(mfe_lo), "mae_r": r(mae_lo), "mfe_r_lo": r(mfe_lo), "mfe_r_hi": r(mfe_hi),
                          "mae_r_lo": r(mae_lo), "mae_r_hi": r(mae_hi)},
                "realized_gross_usdt": _exc_round(realized), "realized_r": r(realized)})
    return out