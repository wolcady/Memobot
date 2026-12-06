"""OPT-004 T32 - backtest integration helpers.  PURE functions: no I/O except the read-only universe archive, no
second backtest engine and no second strategy / filter / model / risk algorithm.

  * cost components (fee, slippage, half-spread, delay, funding) are folded ONCE: the half-spread is added to the
    adverse slippage the engine already applies (never charged a second time);
  * per-trade MFE/MAE, cost-adjusted breakeven, profit protection and cohorts reuse risk_agent.trail_methods
    (`excursions`, `cost_breakeven`), memobot.cohorts constants and reports.daily.HIGH_MFE_R;
  * H04 (economic eligibility) is re-evaluated post hoc with orchestrator.signal_score.economic_observe (SHADOW,
    never blocks); SM models are never switched on in a backtest (OBSERVE / SHADOW only -> entries unchanged);
  * missing membership / data -> UNRATED + reason code, never 0.
All additive: with `opt004_report` false and spread off the run results are byte-identical to before.
"""
from __future__ import annotations

import bisect
import hashlib
import json

SCHEMA = "T32.v1"
IV = 900_000
MARKET = "BINANCE_USDM_PERP"
STAT_BACKTEST_MODES = ("DISABLED", "OBSERVE_ONLY", "SHADOW_SCORE")     # the only modes that never change an entry
ENTRY_FILLS = ("NEXT_BAR_OPEN", "NEXT_BAR_CLOSE")
NOT_SIMULATED = {
    "PARTIAL_TP": "NOT_SIMULATED_IN_CANDLE_MODE: kısmi TP yalnız Demo yolunda (orchestrator._partial_tp + demo_partial); "
                  "aday mum motorunda yok - açıksa sonuç kısmi TP içermez",
    "FILL_AWARE_PARTIAL_TP": "NOT_SIMULATED_IN_CANDLE_MODE",
    "INTRABAR_ORDER": "STOP_FIRST (aynı mumda stop ve hedef → önce stop); mum içi sıra bilinmez, işlem başına işaretlenir",
}


# ------------------------------------------------------------------------------------------------ costs
def half_spread_bps(p) -> float:
    return float(p.get("spread_bps") or 0.0) / 2.0 if p.get("include_spread") else 0.0


def eff_slip_bps(p) -> float:
    """Adverse bps per side the engine applies: slippage + HALF the quoted spread (one crossing per fill)."""
    return (float(p["slippage_bps"]) if p.get("include_slippage") else 0.0) + half_spread_bps(p)


def cost_assumptions(p) -> dict:
    """Every cost component of the run, listed once; `effective_adverse_bps_per_side` is what the engine charges."""
    return {"fee_bps_taker": float(p["fee_bps"]) if p.get("include_fees") else 0.0,
            "slippage_bps": float(p["slippage_bps"]) if p.get("include_slippage") else 0.0,
            "half_spread_bps": half_spread_bps(p), "spread_bps_quoted": float(p.get("spread_bps") or 0.0),
            "spread_included": bool(p.get("include_spread")),
            "effective_adverse_bps_per_side": eff_slip_bps(p),
            "funding": "GERÇEK Binance funding kayıtları" if p.get("include_funding") else "HARİÇ (ayar)",
            "execution_delay": p.get("entry_fill") or "NEXT_BAR_OPEN",
            "double_counting": "YOK: yarı-spread kayma kalemine bir kez eklenir (giriş ve stop/çıkış dolumunda); komisyon "
                               "dolum notional'ından, funding açık süre boyunca ayrı hesaplanır",
            "multi_leg": "S17/S19 bacak başına komisyon+kayma (multileg_bt), bacak maliyetleri toplanır; grup maliyeti = bacak toplamı"}


# ------------------------------------------------------------------------------------------------ versions / hash
def strategy_versions(entries) -> dict:
    from coordinator.scoring import config_version
    from strategy_agent.suite.strategies import VERSION
    out = {}
    for sid, e in (entries or {}).items():
        of = sorted(k for k, v in (e.get("opt_filters") or {}).items() if isinstance(v, dict) and v.get("enabled") is True)
        out[sid] = {"code_version": VERSION.get(sid) if isinstance(VERSION, dict) else None,
                    "config_version": config_version(e), "opt_filters_enabled": of}
    return out


def model_compat() -> dict:
    """Backtest-compatible modes of SM01-SM35 from the registry; no model is ever an entry filter in a backtest."""
    from statlib import registry as R
    rows = {}
    for m in R.MODELS:
        caps = [c for c in m["capabilities"] if c in STAT_BACKTEST_MODES]
        if m["implementation_status"] == R.NI:
            rows[m["model_id"]] = {"version": None, "backtest_modes": [], "reason": "NOT_IMPLEMENTED",
                                   "economic_validation": m["economic_validation"]}
        else:
            rows[m["model_id"]] = {"version": m.get("version"), "backtest_modes": ["DISABLED"] + caps,
                                   "economic_validation": m["economic_validation"]}
    return {"registry_version": R.VERSION, "models": rows, "default_mode": "DISABLED",
            "ablation": "NO_EFFECT: modeller yalnız OBSERVE / SHADOW; giriş kararı değişmediği için model ablasyonu "
                        "işlem sonucunu değiştirmez (UNRATED: ENTRY_NOT_AFFECTED)"}


def run_config_hash(entries, p, risk_hash=None) -> str:
    """12-hex hash of what defines the run's behaviour (strategy configs, costs, fill rule, trailing, risk) - not the period."""
    from coordinator.scoring import config_version
    d = {"strategies": {sid: config_version(e) for sid, e in sorted((entries or {}).items())},
         "costs": cost_assumptions(p), "entry_fill": p.get("entry_fill") or "NEXT_BAR_OPEN",
         "trailing": p.get("trailing"), "risk": risk_hash, "risk_limits": p.get("risk_limits")}
    return hashlib.sha256(json.dumps(d, sort_keys=True, default=str).encode()).hexdigest()[:12]


def run_meta(p, entries, risk_hash=None) -> dict:
    """Stored in the run snapshot: config hash, strategy / model versions, data period, cost assumptions."""
    from strategy_agent.suite import optfilters as OF
    from orchestrator import signal_score as SS
    from statlib import core as K
    return {"schema": SCHEMA, "config_hash": run_config_hash(entries, p, risk_hash),
            "strategy_versions": strategy_versions(entries), "optfilters_version": OF.VERSION,
            "model_registry": model_compat()["registry_version"], "model_mode": "DISABLED/OBSERVE (giriş etkilemez)",
            "h01_mode": getattr(K, "H01_MODE", None), "h04_mode": SS.ECON_FILTER_MODE,
            "data_period": {"start_ms": p.get("start_ms"), "end_ms": p.get("end_ms"), "start": p.get("start"),
                            "end": p.get("end")},
            "cost_assumptions": cost_assumptions(p), "not_simulated": dict(NOT_SIMULATED),
            "partial_tp_requested": bool(((p.get("trailing") or {}).get("partial_tp_enabled"))),
            "report_enabled": bool(p.get("opt004_report"))}


# ------------------------------------------------------------------------------------------------ universe
def universe_coverage(data_dir, start_ms, end_ms, symbols, step_ms=86_400_000) -> dict:
    """Historical top-100 membership (memobot.market.universe_on) for the run period.  An uncovered day or a symbol
    that was not a member is reported - today's list is never used as a stand-in, nothing becomes 0."""
    from memobot.market import universe_on
    syms = list(symbols or [])
    if not data_dir:
        return {"status": "UNRATED", "reason": "NO_DATA_DIR", "days": 0, "covered_days": 0}
    days = list(range(start_ms, max(end_ms, start_ms + 1), step_ms))
    covered, missing_days, absent = 0, [], {}
    for t in days:
        try:
            u = universe_on(data_dir, t)
        except (OSError, ValueError):
            u = None
        if u is None:
            missing_days.append(t)
            continue
        covered += 1
        mem = set(u.get("members") or [])
        for s in syms:
            if s not in mem:
                absent[s] = absent.get(s, 0) + 1
    if covered == 0:
        st, why = "UNRATED", "UNIVERSE_ARCHIVE_DOES_NOT_REACH_PERIOD"
    elif missing_days:
        st, why = "PARTIAL", "ARCHIVE_STARTS_AFTER_PERIOD_START"
    else:
        st, why = "OK", None
    return {"status": st, "reason": why, "days": len(days), "covered_days": covered,
            "missing_days": len(missing_days), "first_missing_ms": missing_days[0] if missing_days else None,
            "symbols_not_members_days": absent,
            "note": "bugünkü liste yerine geçmiş üyelik; arşiv yetmeyen günler UNRATED (survivorship yanlılığı sürer)"}


def members_fn(data_dir):
    """t_ms -> set of members, or None when the archive does not reach t (callers refuse, never assume)."""
    from memobot.market import universe_on
    cache = {}

    def fn(t):
        day = t - t % 86_400_000
        if day not in cache:
            try:
                u = universe_on(data_dir, day)
            except (OSError, ValueError):
                u = None
            cache[day] = None if u is None else frozenset(u.get("members") or [])
        return cache[day]
    return fn


# ------------------------------------------------------------------------------------------------ per-trade metrics
def _legs(pos_fills, entry_ids, exit_ids):
    out = []
    for role, ids in (("ENTRY", entry_ids), ("EXIT", exit_ids)):
        for i in ids:
            f = pos_fills.get(i)
            if f:
                out.append({"role": role, "qty": f["qty"], "price": f["price"], "time_ms": f["at_ms"],
                            "commission": f["fee_usdt"], "commission_asset": "USDT"})
    return sorted(out, key=lambda x: (x["time_ms"], x["role"] != "ENTRY"))


def trade_extras(trades, fills, candles, p, fee_rate) -> dict:
    """Adds, per CLOSED trade, `opt004` = {excursion (mfe_r, mae_r, precision, flags), breakeven}.  Returns the summary.
    candles: {sym: [Candle]} ascending.  Only closed 15m bars inside [entry, exit]; trail_methods.excursions decides
    BOUNDED / EXACT; a gap or missing input -> UNRATED + reason."""
    from risk_agent import trail_methods as TM
    idx = {}
    for sym, cs in (candles or {}).items():
        idx[sym] = ([c.open_time_ms for c in cs], cs)
    slip = eff_slip_bps(p)
    n_ex = n_be = 0
    for t in trades:
        if t.get("status") != "CLOSED":
            continue
        legs = _legs(fills, t["entry_fill_ids"], t["exit_fill_ids"])
        times, cs = idx.get(t["symbol"], ([], []))
        a = bisect.bisect_left(times, (t["entry_ms"] or 0) - IV)
        b = bisect.bisect_right(times, t["exit_ms"] or 0)
        bars = [(c.open_time_ms, c.h, c.l, c.c) for c in cs[a:b]]
        ex = TM.excursions(t["direction"], legs, {"entry": t["entry_price"], "initial_stop": t.get("initial_stop"),
                                                  "risked_amount_usdt": t.get("risk_usdt")}, bars, IV,
                           income=None, trigger_basis="CONTRACT_OHLC")
        fund_paid = -t["funding_usdt"] if t.get("funding_status") == "COMPLETE" and t.get("funding_usdt") is not None else None
        entry_fee = sum(x["commission"] for x in legs if x["role"] == "ENTRY") if legs else None
        be = TM.cost_breakeven(t["direction"], t["entry_price"], t["qty"], entry_fee, fee_rate if fee_rate is not None else None,
                               fund_paid, 0.0, slip)
        t["opt004"] = {"excursion": {k: ex.get(k) for k in ("status", "precision", "mfe_r", "mae_r", "mfe_r_lo", "mfe_r_hi",
                                                           "mae_r_lo", "mae_r_hi", "reasons", "flags")},
                       "breakeven": be}
        n_ex += ex.get("mfe_r") is not None
        n_be += be.get("status") == "OK"
    return {"excursion_rated": n_ex, "breakeven_rated": n_be}


def _closed(trades):
    return [t for t in trades if t.get("status") == "CLOSED" and t.get("net_usdt") is not None]


def profit_protection(trades) -> dict:
    """Same definition as reports.daily.profit_protection (label only): trailing exits whose MFE reached HIGH_MFE_R and
    whose net is negative; capture = net R / MFE R.  Trades without MFE are counted as UNRATED, never zero."""
    try:
        from reports.daily import HIGH_MFE_R
    except Exception:                                                      # noqa: BLE001
        HIGH_MFE_R = 1.0
    rows = _closed(trades)
    hi, unr = [], 0
    for t in rows:
        mfe = ((t.get("opt004") or {}).get("excursion") or {}).get("mfe_r")
        if mfe is None:
            unr += 1
        elif mfe >= HIGH_MFE_R:
            hi.append(t)
    trail_neg = [t for t in hi if t.get("exit_reason") == "TRAILING_STOP" and t["net_usdt"] < 0]
    cap = sorted(t["r_multiple"] / t["opt004"]["excursion"]["mfe_r"] for t in hi
                 if t.get("r_multiple") is not None and t["opt004"]["excursion"]["mfe_r"])
    return {"high_mfe_r": HIGH_MFE_R, "closed": len(rows), "unrated_no_mfe": unr, "high_mfe_trades": len(hi),
            "trailing_exit_net_negative": len(trail_neg),
            "capture_median": cap[len(cap) // 2] if cap else None, "capture_n": len(cap),
            "note": "ölçüm; ayara bağlı değil. MFE alt sınır (15m mum, mum içi sıra bilinmez)"}


def breakeven_summary(trades) -> dict:
    rows = _closed(trades)
    ok = [t for t in rows if (t.get("opt004") or {}).get("breakeven", {}).get("status") == "OK"]
    reasons = {}
    for t in rows:
        be = (t.get("opt004") or {}).get("breakeven") or {}
        for r in be.get("reasons") or ([] if be.get("status") == "OK" else ["NOT_COMPUTED"]):
            reasons[r] = reasons.get(r, 0) + 1
    return {"rated": len(ok), "closed": len(rows), "unrated_reasons": reasons,
            "note": "maliyet ayarlı başabaş = komisyon + funding (ödenen) + kayma tamponu; sıfır zarar garantisi değil"}


def cohorts(trades, entries, versions=None) -> dict:
    """One cohort per strategy: a backtest runs ONE config per strategy (key = strategy|code|config|market, like T27)."""
    from memobot.cohorts import MIN_SAMPLE
    vers = versions or strategy_versions(entries)
    out = {}
    for sid, v in vers.items():
        rows = [t for t in _closed(trades) if t.get("strategy_id") == sid]
        rs = [t["r_multiple"] for t in rows if t.get("r_multiple") is not None]
        w = [t for t in rows if t["net_usdt"] > 0]
        out[sid] = {"key": f"{sid}|{v['code_version']}|{v['config_version']}|{MARKET}", "n": len(rows),
                    "net_usdt": sum(t["net_usdt"] for t in rows) if rows else None,
                    "win_rate_pct": len(w) / len(rows) * 100 if rows else None,
                    "expectancy_r": sum(rs) / len(rs) if rs else None,
                    "status": "INSUFFICIENT_SAMPLE" if len(rows) < MIN_SAMPLE else "OK",
                    "min_sample": MIN_SAMPLE}
    return out


def econ_whatif(trades, p, fee_rate) -> dict:
    """H04 SHADOW what-if: orchestrator.signal_score.economic_observe on each closed trade's entry/stop/target and the
    run's round-trip cost.  Reports would-block counts and their net; blocks nothing (the run is unchanged)."""
    from orchestrator.signal_score import economic_observe
    cost_ratio = (2 * ((float(fee_rate) if fee_rate is not None else 0.0) + eff_slip_bps(p) / 1e4)) \
        if (p.get("include_fees") or p.get("include_slippage") or p.get("include_spread")) else None
    scored = unr = 0
    wb, keep = [], []
    reasons = {}
    for t in _closed(trades):
        d = economic_observe(t["direction"], t["entry_price"], t.get("initial_stop"), target_price=t.get("target"),
                             cost_ratio=cost_ratio)
        if not d or d.get("status") != "SCORED":
            unr += 1
            r = (d or {}).get("reason") or "H04_OFF"
            reasons[r] = reasons.get(r, 0) + 1
            continue
        scored += 1
        (wb if d.get("would_block") else keep).append(t["net_usdt"])
    return {"mode": "SHADOW", "blocks": False, "scored": scored, "unrated": unr, "unrated_reasons": reasons,
            "would_block_n": len(wb), "would_block_net_usdt": sum(wb) if wb else None,
            "would_keep_n": len(keep), "would_keep_net_usdt": sum(keep) if keep else None,
            "note": "gözlem; girişi değiştirmez. Hedefi olmayan işlem UNRATED (sıfır sayılmaz)"}


def ambiguity(trades) -> dict:
    """Trades closed by the engine's safe policy when the intrabar stop/target order is unknown (STOP_FIRST)."""
    rows = _closed(trades)
    stop = [t for t in rows if t.get("exit_reason") in ("STOP", "STOP_LOSS", "TRAILING_STOP", "INITIAL_STOP")]
    gap = sum(1 for t in rows if t.get("gap"))
    return {"policy": "STOP_FIRST", "closed": len(rows), "stop_exits": len(stop), "gap_exits": gap,
            "note": NOT_SIMULATED["INTRABAR_ORDER"],
            "flag": "INTRABAR_ORDER_UNKNOWN"}


def s18_split(trades, entries=None) -> dict | None:
    """S18 momentum / reversal / legacy reported separately.  The engine trade has no sub_mode field: it is read from the
    frozen candidate (`sub_mode`) when the caller attached it, else UNRATED (never guessed)."""
    from strategy_agent.suite.s17_19 import s18_submode_report
    s18 = [t for t in trades if t.get("strategy_id") == "S18_INTRADAY_MOMENTUM"]
    if not s18:
        return None
    rows, unk = [], 0
    for t in s18:
        sub = t.get("sub_mode")
        if t.get("status") != "CLOSED" or t.get("net_usdt") is None:
            continue
        if sub is None:
            unk += 1
            continue
        mx = ((t.get("opt004") or {}).get("excursion") or {})
        rows.append({"sub_mode": sub, "net_pnl": t["net_usdt"], "r": t.get("r_multiple"), "mfe_r": mx.get("mfe_r"),
                     "mae_r": mx.get("mae_r"), "holding_ms": (t["exit_ms"] - t["entry_ms"]) if t.get("exit_ms") else None,
                     "direction": t["direction"], "regime": t.get("regime")})
    rep = s18_submode_report(rows)
    return {"by_sub_mode": rep, "unrated_no_sub_mode": unk,
            "reason": "SUB_MODE_NOT_ON_TRADE" if unk else None}


def extras(trades, fills, candles, p, entries, fee_rate) -> dict:
    """Everything `opt004_report` adds to ONE run result (key `opt004`)."""
    summ = trade_extras(trades, fills, candles, p, fee_rate)
    return {"schema": SCHEMA, "trade_extras": summ, "breakeven": breakeven_summary(trades),
            "excursions": {"rated": summ["excursion_rated"], "closed": len(_closed(trades)),
                           "precision": "alt sınır (15m mum); mum içi sıra bilinmez"},
            "profit_protection": profit_protection(trades), "cohorts": cohorts(trades, entries),
            "h04_whatif": econ_whatif(trades, p, fee_rate), "ambiguity": ambiguity(trades),
            "s18": s18_split(trades, entries), "cost_assumptions": cost_assumptions(p)}
