"""MEMOBOT-OPT-003.1 O - multi-symbol backtest for S17 (cointegration pairs) and S19 (cross-sectional momentum).

DATA comes from the main Backtest Lab data path only (memobot.backtest_service.BacktestService.run_multileg): the
verified 15m candles of the shared storage / REST loader (aggregated here to complete 1h bars) and the real funding
history (GET /fapi/v1/fundingRate) of that same service.  This module downloads nothing.
The SAME strategy code as live is called (strategy_agent.suite.pairs_s17 / xs_s19) - nothing re-implemented here
except the bookkeeping.

No look-ahead
  * every decision uses bars whose candle CLOSED at the decision time (bar open_ms <= t);
  * every fill is the OPEN of the NEXT bar plus slippage (never the decision bar's close);
  * S17 discovery / refit uses only the training window that ends at the decision bar (rolling origin, no parameter
    search: the defaults are run as they are);
  * missing bars are never filled: an hour with a missing 15m bar does not exist; a pair / coin without the bar is
    skipped at that time.
Costs: commission + slippage on every fill (bps, from the strategy settings) and FUNDING on every settlement
between entry and exit (signed: a long pays a positive rate).  A symbol without funding history is never charged
zero: the trade is marked funding_included = False and the run reports it.  Spread: not observable historically -
the same fixed assumption is used for the liquidity / spread filters and labelled ASSUMED.
Universe: there is no historical universe archive in this bot -> the symbols are today's list (survivorship bias:
coins delisted earlier are missing) - labelled.
"""
from __future__ import annotations

import json
import math
import os
import time

import numpy as np

H = 3_600_000
Q = 900_000
VERSION = "multileg-bt-1.2.0"        # 1.2.0 (T32): historical membership, group_id / legs / recovery, group_report
SPREAD_ASSUMED_BPS = 2.0
LIMITATIONS = ["tarihsel universe arşivi yok: bugünkü liste kullanıldı (survivorship yanlılığı)",
               "spread tarihsel olarak gözlenemez: filtreler için sabit 2 bps varsayımı (ASSUMED)",
               "dolum = sonraki 1h barın açılışı + kayma; emir defteri derinliği modellenmedi",
               "funding geçmişi olmayan sembolün işlemi funding_included=false işaretlenir (sıfır varsayılmaz)",
               "parametre araması yapılmadı: varsayılan ayarlar olduğu gibi çalıştırıldı (yanlılık testi gerekmez)"]


# ============================================================================================== data
def bars_from_candles(candles):
    """Verified 15m candles (data_agent.features.Candle, main Backtest Lab loader) -> {hour_open: (o, h, l, c, qv)}.
    Only COMPLETE hours (all four closed 15m bars present) - a missing bar is never filled."""
    by = {}
    for c in candles or []:
        by.setdefault(c.open_time_ms - c.open_time_ms % H, {})[c.open_time_ms] = c
    out = {}
    for t, q in by.items():
        if len(q) != 4 or any(t + i * Q not in q for i in range(4)):
            continue
        cs = [q[t + i * Q] for i in range(4)]
        out[t] = (cs[0].o, max(c.h for c in cs), min(c.l for c in cs), cs[3].c, sum(c.v_quote or 0.0 for c in cs))
    return out


def funding_usdt(funding, sym, side, qty, entry_ms, exit_ms):
    """(paid USDT, included) - funding settled while the leg was open (entry_ms < t <= exit_ms).  side +1 long / -1
    short; a positive rate is paid by longs.  No history for the symbol -> (None, False), never zero."""
    rows = (funding or {}).get(sym)
    if rows is None:
        return None, False
    paid = 0.0
    for r in rows:
        if entry_ms < r["t"] <= exit_ms:
            if r.get("mark_price") is None:
                return None, False
            paid += side * qty * float(r["mark_price"]) * float(r["rate"])
    return paid, True


def meta_at(bars, t, syms):
    """Liquidity at decision time t from the PAST 24 bars only (quote volume); spread = fixed assumption."""
    out = {}
    for s in syms:
        qv = [bars[s][t - k * H][4] for k in range(24) if (t - k * H) in bars[s]]
        out[s] = {"tradable": t in bars[s], "quote_volume": sum(qv) if len(qv) >= 20 else 0.0,
                  "spread_bps": SPREAD_ASSUMED_BPS}
    for i, s in enumerate(sorted(out, key=lambda x: -out[x]["quote_volume"])):
        out[s]["liquidity_rank"] = i + 1
    return out


# ============================================================================================== metrics
def metrics(trades, start_ms, end_ms):
    pn = [x["net_usdt"] for x in trades]
    rr = [x["net_r"] for x in trades if x.get("net_r") is not None]
    eq, peak, mdd = 0.0, 0.0, 0.0
    for x in sorted(trades, key=lambda r: r["exit_ms"]):
        eq += x["net_usdt"]
        peak = max(peak, eq)
        mdd = max(mdd, peak - eq)
    wins = [x for x in pn if x > 0]
    loss = [-x for x in pn if x <= 0]
    mid = start_ms + (end_ms - start_ms) // 2
    folds = []
    for lo, hi in ((start_ms, mid), (mid, end_ms)):
        f = [x for x in trades if lo <= x["entry_ms"] < hi]
        folds.append({"from_ms": lo, "to_ms": hi, "trades": len(f), "net_usdt": round(sum(x["net_usdt"] for x in f), 2),
                      "avg_r": round(sum(x["net_r"] for x in f if x.get("net_r") is not None) / len(f), 3) if f else None})
    reasons = {}
    for x in trades:
        reasons[x["exit_reason"]] = reasons.get(x["exit_reason"], 0) + 1
    return {"trades": len(trades), "net_usdt": round(sum(pn), 2), "gross_usdt": round(sum(x["gross_usdt"] for x in trades), 2),
            "costs_usdt": round(sum(x["cost_usdt"] for x in trades), 2),
            "funding_usdt": round(sum(x.get("funding_usdt") or 0.0 for x in trades), 2),
            "trades_without_funding": sum(1 for x in trades if not x.get("funding_included", True)),
            "win_rate": round(len(wins) / len(pn), 4) if pn else None,
            "avg_r": round(sum(rr) / len(rr), 3) if rr else None, "total_r": round(sum(rr), 2) if rr else None,
            "profit_factor": round(sum(wins) / sum(loss), 3) if loss and sum(loss) > 0 else None,
            "max_drawdown_usdt": round(mdd, 2), "exit_reasons": reasons, "folds": folds}


# ============================================================================================== S17
def run_s17(bars, start_ms, end_ms, p=None, budget_usdt=10.0, max_gross=2000.0, funding=None, members_fn=None):
    """budget_usdt: risk per pair (pair_risk at the z-stop, costs included) -> notional from size_to_budget.
    members_fn (T32): t -> historical top-100 membership or None (archive does not reach t -> discovery skipped,
    logged UNIVERSE_HISTORY_MISSING, never today's list); None = the old behaviour (all given symbols)."""
    from strategy_agent.suite import pairs_s17 as P
    p = {**P.DEFAULTS, **(p or {})}
    syms = sorted(bars)
    times = sorted({t for s in syms for t in bars[s] if start_ms <= t < end_ms})
    need = P.training_bars(p)
    lb = int(p["z_lookback"])
    fee = (p["commission_bps"] + p["slippage_bps"]) / 1e4
    models, open_, trades, disc_log = [], {}, [], []
    last_disc = None
    z_prev = {}

    def closes(s, t, n):
        return {k: bars[s][k][3] for k in range(t - (n - 1) * H, t + H, H) if k in bars[s]}

    for i, t in enumerate(times[:-1]):
        nxt = times[i + 1]
        if last_disc is None or t - last_disc >= p["discovery_interval_h"] * H:
            last_disc = t
            mem = members_fn(t) if members_fn else None
            ds = syms if members_fn is None else [s for s in syms if mem is not None and s in mem]
            why = None
            if members_fn is not None and (mem is None or len(ds) < 2):
                why = "UNIVERSE_HISTORY_MISSING" if mem is None else "TOO_FEW_MEMBERS"
                series, d = {}, {"pairs": [], "n_tested": 0}   # no discovery without a known membership; open pairs still managed
            else:
                series = {s: closes(s, t, need + 5) for s in ds}
                meta = meta_at(bars, t, ds)
                d = P.discover_pairs(series, meta, p)
            ranked = sorted(d["pairs"], key=lambda x: (x.get("fdr_adjusted_p") or x["eg_pvalue"] or 1))
            used, models = set(), []
            for x in ranked:
                if x["a"] in used or x["b"] in used:
                    continue
                models.append(x["model"])
                used |= {x["a"], x["b"]}
                if len(models) >= int(p["max_active_pairs"]):
                    break
            disc_log.append({"t": t, "tested": d["n_tested"], "eligible": len(d["pairs"]),
                             "selected": [f"{m['a']}/{m['b']}" for m in models], **({"status": why} if why else {})})
            for key, o in list(open_.items()):          # refit check for open pairs (D9 breaks)
                m = o["model"]
                ts, pa, pb, _ = P.align(series.get(m["a"], {}), series.get(m["b"], {}))
                o["refit"] = P.test_pair(pa[-need:], pb[-need:], p) if len(pa) >= need else None
        # ---- open pairs: exits (decided on bar t, filled at the open of bar t+1)
        for key, o in list(open_.items()):
            m = o["model"]
            a, b = m["a"], m["b"]
            ca, cb = closes(a, t, lb + 1), closes(b, t, lb + 1)
            ks = sorted(set(ca) & set(cb))
            if t not in ks or nxt not in bars[a] or nxt not in bars[b]:
                continue
            sp = np.log([ca[k] for k in ks]) - m["alpha"] - m["beta"] * np.log([cb[k] for k in ks])
            zz = P.zscore_now(sp, lb)
            z = zz["z"]
            o["bars_held"] += 1
            # catastrophic leg stops intrabar (physical protection): first touch closes the whole group
            hit = None
            for leg, s in (("A", a), ("B", b)):
                st, sd = o["stops"][leg], o["sides"][leg]
                hi, lo = bars[s][t][1], bars[s][t][2]
                if (sd == 1 and lo <= st) or (sd == -1 and hi >= st):
                    hit = leg
            ex = {"exit": True, "reason": "CATASTROPHIC_LEG_STOP"} if hit else \
                P.exit_decision(o["side"], o["z_prev"], z, o["bars_held"], p, m, refit=o.pop("refit", None))
            o["z_prev"] = z
            if ex["exit"]:
                px = {}
                for leg, s in (("A", a), ("B", b)):
                    if hit == leg:
                        px[leg] = o["stops"][leg]
                    elif hit:
                        px[leg] = bars[s][t][3]
                    else:
                        px[leg] = bars[s][nxt][0]
                trades.append(_close_pair(o, px, nxt if not hit else t + H, ex["reason"], fee, funding, hit))
                del open_[key]
        # ---- entries
        for m in models:
            key = f"{m['a']}/{m['b']}"
            a, b = m["a"], m["b"]
            ca, cb = closes(a, t, lb + 1), closes(b, t, lb + 1)
            ks = sorted(set(ca) & set(cb))
            if len(ks) < lb + 1 or t not in ks:
                z_prev.pop(key, None)
                continue
            sp = np.log([ca[k] for k in ks]) - m["alpha"] - m["beta"] * np.log([cb[k] for k in ks])
            zz = P.zscore_now(sp, lb)
            z, zp = zz["z"], z_prev.get(key)
            z_prev[key] = z
            if key in open_ or any(s in (oo["model"]["a"], oo["model"]["b"]) for oo in open_.values() for s in (a, b)):
                continue
            if len(open_) >= int(p["max_active_pairs"]) or nxt not in bars[a] or nxt not in bars[b]:
                continue
            ed = P.entry_decision(zp, z, p)
            if not ed["side"]:
                continue
            pa_, pb_ = bars[a][nxt][0], bars[b][nxt][0]
            sz = P.size_to_budget(budget_usdt, ed["side"], m["beta"], zz["std"], abs(z), p["stop_z"], pa_, pb_,
                                  1e-12, 1e-12, p, max_gross=max_gross)
            if sz.get("status") != "OK":
                continue
            sa = 1 if ed["side"] == "LONG_SPREAD" else -1
            sl = P.catastrophic_stops(ed["side"], pa_, pb_, zz["std"], p["stop_z"], m["beta"])
            open_[key] = {"model": m, "side": ed["side"], "entry_ms": nxt, "z_entry": z, "z_prev": z, "bars_held": 0,
                          "qty": {"A": sz["qty_a"], "B": sz["qty_b"]}, "entry": {"A": pa_, "B": pb_},
                          "sides": {"A": sa, "B": -sa}, "stops": {"A": sl[0], "B": sl[1]},
                          "risk_usdt": sz["risk"]["risk_usdt"]}
    for key, o in open_.items():                              # still open at the end: marked at the last close
        last = times[-1]
        px = {leg: bars[s][last][3] for leg, s in (("A", o["model"]["a"]), ("B", o["model"]["b"])) if last in bars[s]}
        if len(px) == 2:
            trades.append(_close_pair(o, px, last + H, "END_OF_DATA", fee, funding))
    return {"strategy": "S17_COINTEGRATION_PAIRS", "trades": trades, "metrics": metrics(trades, start_ms, end_ms),
            "discovery": disc_log, "params": p, "budget_usdt_per_pair": budget_usdt, "max_gross_usdt": max_gross}


def _close_pair(o, px, exit_ms, reason, fee, funding=None, hit=None):
    gross, cost, fund, f_ok = 0.0, 0.0, 0.0, True
    legs = []
    for leg, sym in (("A", o["model"]["a"]), ("B", o["model"]["b"])):
        q, e, x, sd = o["qty"][leg], o["entry"][leg], px[leg], o["sides"][leg]
        g_l, c_l = float(sd * q * (x - e)), float(fee * q * (e + x))
        gross += g_l
        cost += c_l
        f, ok = funding_usdt(funding, sym, sd, q, o["entry_ms"], exit_ms)
        f_ok = f_ok and ok
        fund += f or 0.0
        legs.append({"leg": leg, "symbol": sym, "side": "LONG" if sd == 1 else "SHORT", "qty": q, "entry": e, "exit": x,
                     "gross_usdt": round(g_l, 4), "cost_usdt": round(c_l, 4),
                     "funding_usdt": round(f, 4) if ok and f is not None else None})
    net = gross - cost - (fund if f_ok else 0.0)
    m = o["model"]
    return {"group_id": f"S17:{m['a']}/{m['b']}:{o['entry_ms']}", "legs": legs,
            "recovery": None if not hit else {"event": "LEG_STOP_UNWIND", "trigger_leg": hit,
                                              "other_leg_exit": "BAR_CLOSE_OF_STOP_BAR",
                                              "note": "bir bacak stop → grup kapatılır; diğer bacak aynı mumun kapanışında"},
            "pair": f"{m['a']}/{m['b']}", "side": o["side"], "entry_ms": o["entry_ms"], "exit_ms": exit_ms,
            "bars_held": o["bars_held"], "z_entry": round(float(o["z_entry"]), 3), "beta": round(float(m["beta"]), 4),
            "half_life_bars": round(float(m["half_life_bars"]), 2) if m.get("half_life_bars") else None, "gross_usdt": round(gross, 4), "cost_usdt": round(cost, 4),
            "funding_usdt": round(fund, 4) if f_ok else None, "funding_included": f_ok,
            "net_usdt": round(net, 4), "risk_usdt": round(float(o["risk_usdt"]), 4),
            "net_r": round(net / float(o["risk_usdt"]), 4) if o["risk_usdt"] else None, "exit_reason": reason}


# ============================================================================================== S19
def _atr(bars_s, t, n=14):
    rows = [bars_s.get(t - k * H) for k in range(n, -1, -1)]
    if any(r is None for r in rows):
        return None
    trs = [max(rows[i][1] - rows[i][2], abs(rows[i][1] - rows[i - 1][3]), abs(rows[i][2] - rows[i - 1][3]))
           for i in range(1, len(rows))]
    return sum(trs) / len(trs)


def run_s19(bars, start_ms, end_ms, p=None, gross_per_side_usdt=1000.0, funding=None, members_fn=None):
    """members_fn (T32): t -> historical membership or None (not archived -> the rebalance is refused, counted
    UNIVERSE_HISTORY_MISSING); None = the old behaviour (all given symbols)."""
    from strategy_agent.suite import xs_s19 as X
    p = {**X.DEFAULTS, **(p or {})}
    syms = sorted(bars)
    members = set(syms)
    times = sorted({t for s in syms for t in bars[s] if start_ms <= t < end_ms})
    fee = (p["commission_bps"] + p["slippage_bps"]) / 1e4
    every = max(1, int(p["rebalance_minutes"]) // 60)
    state, hold, trades, evals = X.RankState(), {}, [], {"OK": 0}
    cbars = {s: {k: (v[3],) for k, v in bars[s].items()} for s in syms}
    for i, t in enumerate(times[:-1]):
        nxt = times[i + 1]
        # intrabar stop / target of open legs (exchange-side protection; checked on every bar)
        for s, h in list(hold.items()):
            if t <= h["entry_ms"] - H or t not in bars[s]:
                continue
            hi, lo = bars[s][t][1], bars[s][t][2]
            hit = None
            if h["side"] == "LONG":
                hit = ("STOP", h["stop"]) if lo <= h["stop"] else ("TARGET", h["target"]) if hi >= h["target"] else None
            else:
                hit = ("STOP", h["stop"]) if hi >= h["stop"] else ("TARGET", h["target"]) if lo <= h["target"] else None
            if hit and t >= h["entry_ms"]:
                trades.append(_close_leg(s, h, hit[1], t + H, hit[0], fee, funding))
                del hold[s]
        if (t // H) % every:
            continue
        mem = members if members_fn is None else members_fn(t)
        if mem is None:
            evals["UNIVERSE_HISTORY_MISSING"] = evals.get("UNIVERSE_HISTORY_MISSING", 0) + 1
            continue
        ev = X.evaluate(cbars, meta_at(bars, t, syms), set(mem), t, {}, {}, state,
                        {s: {"side": h["side"], "opened_ms": h["entry_ms"]} for s, h in hold.items()}, p)
        evals[ev["status"]] = evals.get(ev["status"], 0) + 1
        if ev["status"] != "OK":
            continue
        plan = ev["plan"]
        for x in plan["exit"]:
            s = x["symbol"]
            if s in hold and nxt in bars[s]:
                trades.append(_close_leg(s, hold.pop(s), bars[s][nxt][0], nxt, x["reason"], fee, funding))
        for x in plan["enter"]:
            s = x["symbol"]
            if s in hold or nxt not in bars[s]:
                continue
            a = _atr(bars[s], t)
            if a is None:
                continue
            e = bars[s][nxt][0]
            stop, tgt = X.stop_target(x["side"], e, a, p)
            q = gross_per_side_usdt * abs(x["weight"]) * 2 / e      # weights are +-0.5 x side weight
            hold[s] = {"side": x["side"], "entry_ms": nxt, "entry": e, "qty": q, "stop": stop, "target": tgt,
                       "risk_usdt": abs(e - stop) * q, "group_id": f"S19:{t}"}      # one basket per rebalance decision
    last = times[-1]
    for s, h in hold.items():
        if last in bars[s]:
            trades.append(_close_leg(s, h, bars[s][last][3], last + H, "END_OF_DATA", fee, funding))
    return {"strategy": "S19_XS_MOMENTUM", "trades": trades, "metrics": metrics(trades, start_ms, end_ms),
            "evaluations": evals, "params": p, "gross_per_side_usdt": gross_per_side_usdt}


def _close_leg(s, h, x, exit_ms, reason, fee, funding=None):
    sd = 1 if h["side"] == "LONG" else -1
    gross = float(sd * h["qty"] * (x - h["entry"]))
    cost = float(fee * h["qty"] * (h["entry"] + x))
    fund, f_ok = funding_usdt(funding, s, sd, h["qty"], h["entry_ms"], exit_ms)
    net = gross - cost - (fund if f_ok else 0.0)
    return {"group_id": h.get("group_id"), "symbol": s, "side": h["side"], "entry_ms": h["entry_ms"], "exit_ms": exit_ms,
            "entry": h["entry"],
            "exit": x, "gross_usdt": round(gross, 4), "cost_usdt": round(cost, 4),
            "funding_usdt": round(fund, 4) if f_ok else None, "funding_included": f_ok, "net_usdt": round(net, 4),
            "risk_usdt": round(h["risk_usdt"], 4), "net_r": round(net / h["risk_usdt"], 4) if h["risk_usdt"] else None,
            "exit_reason": reason}


# ============================================================================================== run + report
def group_report(trades) -> dict:
    """T32: per group (S17 pair / S19 basket) isolation.  Costs are the SUM of the leg costs (identity checked, so a
    cost is never charged twice); a group with a leg whose funding is missing is counted, never zero-filled."""
    g = {}
    for x in trades:
        r = g.setdefault(x.get("group_id") or "NO_GROUP", {"legs": 0, "gross_usdt": 0.0, "cost_usdt": 0.0, "net_usdt": 0.0,
                                                         "leg_cost_sum": 0.0, "funding_missing": False, "unwind": False})
        legs = x.get("legs")
        r["legs"] += len(legs) if legs else 1
        r["gross_usdt"] += x["gross_usdt"]
        r["cost_usdt"] += x["cost_usdt"]
        r["net_usdt"] += x["net_usdt"]
        r["leg_cost_sum"] += sum(l["cost_usdt"] for l in legs) if legs else x["cost_usdt"]
        r["funding_missing"] = r["funding_missing"] or not x.get("funding_included", True)
        r["unwind"] = r["unwind"] or bool(x.get("recovery"))
    ident = all(abs(r["cost_usdt"] - r["leg_cost_sum"]) < 1e-3 for r in g.values())
    worst = sorted(g.items(), key=lambda kv: kv[1]["net_usdt"])[:5]
    return {"groups": len(g), "legs": sum(r["legs"] for r in g.values()),
            "unwound_groups": sum(1 for r in g.values() if r["unwind"]),
            "groups_funding_missing": sum(1 for r in g.values() if r["funding_missing"]),
            "cost_identity_ok": ident, "net_usdt": round(sum(r["net_usdt"] for r in g.values()), 2),
            "worst_groups": [{"group_id": k, "net_usdt": round(v["net_usdt"], 2), "legs": v["legs"]} for k, v in worst]}


def run(data_dir, bars, funding, from_ms, end_ms, data_info=None, s17_params=None, s19_params=None,
        strict_universe=False):
    """Run S17 and S19 on data handed over by the Backtest Lab service (no download here), write
    data/backtests/multileg/<id>.json (a new file per run, never overwritten) and return it.
    T32: the historical top-100 archive (memobot.market.universe_on) decides which coins may be traded when it reaches
    the period; where it does not, the run says so (UNRATED + reason).  Archive does not reach the period at all ->
    today's list with a loud survivorship flag, or refused when strict_universe."""
    from strategy_agent.suite import pairs_s17 as P
    from . import opt004 as OPT
    warm17 = (P.training_bars({**P.DEFAULTS, **(s17_params or {})}) + 10) * H
    cov = OPT.universe_coverage(data_dir, from_ms, end_ms, sorted(bars)) if data_dir else \
        {"status": "UNRATED", "reason": "NO_DATA_DIR", "days": 0, "covered_days": 0}
    mfn = OPT.members_fn(data_dir) if cov["status"] in ("OK", "PARTIAL") or (strict_universe and data_dir) else None
    uni_mode = ("HISTORICAL_ARCHIVE" if mfn is not None and cov["status"] != "UNRATED" else
                "REFUSED_NO_ARCHIVE" if mfn is not None else "TODAY_LIST_SURVIVORSHIP")
    t0 = time.perf_counter()
    r17 = run_s17(bars, from_ms + warm17, end_ms, s17_params, funding=funding, members_fn=mfn)
    r19 = run_s19(bars, from_ms + 250 * H, end_ms, s19_params, funding=funding, members_fn=mfn)
    lim = [x for x in LIMITATIONS if not (mfn is not None and x.startswith("tarihsel universe arşivi yok"))]
    if mfn is not None:
        lim.append("tarihsel universe arşivi kullanıldı; arşivin kapsamadığı günlerde karar verilmedi (UNRATED)")
    out = {"id": f"ml-{end_ms}-{int(time.time() * 1000)}", "version": VERSION, "created_ms": int(time.time() * 1000),
           "data": {"source": "Backtest Laboratuvarı veri yolu: doğrulanmış 15m mumlar (1h'e birleştirildi) + "
                              "GET /fapi/v1/fundingRate", "from_ms": from_ms, "to_ms": end_ms, "symbols": len(bars),
                    **(data_info or {})},
           "test_windows": {"S17": [from_ms + warm17, end_ms], "S19": [from_ms + 250 * H, end_ms]},
           "elapsed_s": round(time.perf_counter() - t0, 1), "limitations": lim,
           "universe": {"mode": uni_mode, "coverage": cov},
           "cost_model": {"fee_plus_slippage_bps_per_side": {"S17": r17["params"]["commission_bps"] + r17["params"]["slippage_bps"],
                                                             "S19": r19["params"]["commission_bps"] + r19["params"]["slippage_bps"]},
                          "spread": "yalnız filtre varsayımı (2 bps ASSUMED), ayrıca ücretlendirilmez",
                          "funding": "açık süre boyunca bacak başına; eksikse funding_included=false (sıfır değil)"},
           "S17": {k: v for k, v in r17.items() if k != "trades"}, "S17_trades": r17["trades"],
           "S19": {k: v for k, v in r19.items() if k != "trades"}, "S19_trades": r19["trades"],
           "groups": {"S17": group_report(r17["trades"]), "S19": group_report(r19["trades"])},
           "economic_validation": "NOT_VALIDATED (tek dönem, OOS kapıları uygulanmadı)"}
    if data_dir:
        d = os.path.join(data_dir, "backtests", "multileg")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, out["id"] + ".json"), "w", encoding="utf-8") as fh:
            json.dump(out, fh, ensure_ascii=False, default=str)
    return out
