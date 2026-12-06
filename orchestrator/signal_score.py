"""Common signal score (0-100) - the quality of ONE signal / setup at the moment the trade is opened.

    signal_score = 0.40 * setup_quality + 0.20 * regime_fit + 0.15 * confirmation
                 + 0.15 * entry_quality + 0.10 * news_context

The weights are fixed and identical for every strategy.  Each component is 0-100 on the common scale
100 strong fit / 75 good / 50 neutral-mixed / 25 weak / 0 strong contradiction.  A strategy's own rules may be
MAPPED onto these components, never re-weighted, and the same trigger condition is never scored twice: a
check a strategy already uses as its trigger is excluded from the regime / confirmation components (listed in
the record).  No trigger -> no score.  The score is NOT a probability of profit; it never overrides a Risk or
News block and never changes order behaviour by itself (it only orders simultaneous candidates).

Pure function of recorded inputs (strategy result, market context of the decision bar, news context);
everything that went into it is returned so the decision snapshot can show it.
"""
from __future__ import annotations

VERSION = "signal-score-1.1"           # 1.1: news scale per spec, unknown news -> partial score (not 50)
WEIGHTS = {"setup_quality": 0.40, "regime_fit": 0.20, "confirmation": 0.15, "entry_quality": 0.15, "news_context": 0.10}
NEWS_SOURCE_UNAVAILABLE = "NEWS_SOURCE_UNAVAILABLE"
CONFLICTING_REPORTS = "CONFLICTING_REPORTS"
STRONG_SEVERITY = ("HIGH", "CRITICAL")
NEWS_SCALE = {100: "doğrulanmış güçlü destekleyici haber", 75: "destekleyici haber",
              50: "tarama başarılı, ilgili haber yok (ya da yalnızca yönsüz haber)", 25: "önerilen yönle çelişen haber",
              0: "önerilen yöne karşı doğrulanmış kritik olay"}

# regime family of each strategy (its own description) ------------------------------------------------------
TREND = {"S01_ALPHATREND", "S02_EMA_TREND", "S03_FVG", "S04_DONCHIAN", "S07_SQUEEZE", "S12_FIBONACCI_TREND_PULLBACK",
         "S13_ORDER_BLOCK_BOS_RETEST", "S14_SUPPLY_DEMAND_RETEST", "S15_PIVOT_SR_BREAKOUT_RETEST",
         "S16_SMC_SWEEP_MSS_RETEST"}
REVERSAL = {"S05_RANGE_MEANREV", "S08_FUNDING_OI", "S09_PREV_DAY_FAIL", "S10_CVD_DIVERGENCE"}
# checks a strategy already uses in its own trigger -> not scored again
USES = {"S02_EMA_TREND": {"ema_trend_15m"}, "S03_FVG": {"ema_trend_15m"}, "S05_RANGE_MEANREV": {"adx"},
        "S07_SQUEEZE": {"volume"}, "S10_CVD_DIVERGENCE": {"taker_delta"},
        "S12_FIBONACCI_TREND_PULLBACK": {"htf_trend"}, "S13_ORDER_BLOCK_BOS_RETEST": {"htf_trend"},
        "S14_SUPPLY_DEMAND_RETEST": {"htf_trend"}, "S16_SMC_SWEEP_MSS_RETEST": {"htf_trend"}}
# non-gating (secondary) conditions a strategy reports; none of the current strategies has one
SECONDARY: dict[str, tuple] = {}


def _snap(m):
    """mean of check values in [-1, 1] -> common scale."""
    return 100 if m >= 0.75 else 75 if m >= 0.25 else 50 if m > -0.25 else 25 if m > -0.75 else 0


def setup_quality(sid, result):
    conds = [c for c in (result or {}).get("conditions") or [] if c.get("name") in SECONDARY.get(sid, ())]
    if not conds:
        return 60, {"secondary_total": 0, "secondary_passed": 0,
                    "note": "tetik gerçekleşti; strateji ikincil (bloklamayan) teyit koşulu raporlamıyor → ek puan yok (60)"}
    p = sum(1 for c in conds if c.get("passed"))
    return round(60 + 40 * p / len(conds)), {"secondary_total": len(conds), "secondary_passed": p,
                                             "conditions": [c.get("name") for c in conds]}


def regime_fit(sid, d, mc):
    used = USES.get(sid, set())
    adx = (mc or {}).get("adx14")
    trend = (mc or {}).get("trend_15m")
    info = {"family": "TREND" if sid in TREND else "REVERSAL" if sid in REVERSAL else "NEUTRAL", "adx14": adx,
            "trend_15m": trend, "excluded": sorted(used & {"adx", "ema_trend_15m"})}
    if info["family"] == "NEUTRAL":
        return 50, {**info, "note": "stratejinin rejim ailesi tanımlı değil (nötr)"}
    if "adx" in used:
        return 50, {**info, "note": "rejim (ADX) zaten stratejinin tetiğinde: tekrar puanlanmadı (nötr)"}
    if adx is None:
        return 50, {**info, "note": "ADX(14) henüz hesaplanmadı (nötr)"}
    strength = "STRONG" if adx >= 25 else "MODERATE" if adx >= 20 else "WEAK"
    align = None
    if "ema_trend_15m" not in used and trend in ("UP", "DOWN"):
        align = (trend == "UP") == (d == "LONG")
    info.update(strength=strength, aligned=align)
    if info["family"] == "TREND":
        if align is None:
            v = {"STRONG": 100, "MODERATE": 75, "WEAK": 25}[strength]
        elif align:
            v = {"STRONG": 100, "MODERATE": 75, "WEAK": 50}[strength]
        else:
            v = 25 if strength == "WEAK" else 0
    else:                                         # reversal / mean reversion fits a range
        if strength == "WEAK":
            v = 100
        elif strength == "MODERATE":
            v = 50
        else:
            v = 25 if align else 0 if align is False else 25
    return v, info


def confirmation(sid, d, mc, others):
    used = USES.get(sid, set())
    checks = []
    sgn = 1 if d == "LONG" else -1
    vr = (mc or {}).get("volume_ratio_vs_median20")
    if "volume" not in used and vr is not None:
        checks.append(("volume", 1 if vr >= 1.5 else -1 if vr <= 0.7 else 0, round(vr, 3)))
    dr = (mc or {}).get("taker_delta_ratio")
    if "taker_delta" not in used and dr is not None:
        checks.append(("taker_delta", (1 if dr * sgn > 0 else -1) if abs(dr) >= 0.1 else 0, round(dr, 4)))
    t1 = (mc or {}).get("trend_1h")
    if "htf_trend" not in used and t1 in ("UP", "DOWN"):
        checks.append(("trend_1h", 1 if (t1 == "UP") == (d == "LONG") else -1, t1))
    same = [s for s, r in (others or {}).items() if r == d]
    opp = [s for s, r in (others or {}).items() if r in ("LONG", "SHORT") and r != d]
    if same or opp:
        checks.append(("other_strategies", 1 if same and not opp else -1 if opp and not same else 0,
                       {"same": same, "opposite": opp}))
    info = {"checks": [{"name": n, "value": v, "input": x} for n, v, x in checks],
            "excluded": sorted(used & {"volume", "taker_delta", "htf_trend"})}
    if not checks:
        return 50, {**info, "note": "bağımsız teyit verisi yok (nötr)"}
    return _snap(sum(v for _, v, _ in checks) / len(checks)), info


def entry_quality(d, entry, stop, mc):
    atr, e20 = (mc or {}).get("atr14"), (mc or {}).get("ema20")
    parts = []
    if atr and entry is not None and stop is not None:
        k = abs(entry - stop) / atr
        v = 100 if 0.75 <= k <= 2.5 else 75 if 0.5 <= k <= 3.5 else 50 if 0.3 <= k <= 5 else 25
        parts.append(("stop_distance_atr", v, round(k, 3)))
    if atr and entry is not None and e20 is not None:
        x = (entry - e20) / atr * (1 if d == "LONG" else -1)       # how far price already ran in the trade direction
        v = 100 if x <= 1 else 75 if x <= 2 else 50 if x <= 3 else 25
        parts.append(("extension_from_ema20_atr", v, round(x, 3)))
    info = {"checks": [{"name": n, "score": v, "input": x} for n, v, x in parts]}
    if not parts:
        return 50, {**info, "note": "ATR / EMA henüz yok (nötr)"}
    return round(sum(v for _, v, _ in parts) / len(parts)), info


def news_items_from_context(ctx):
    """Existing news agent context -> normalised items; None = source unavailable."""
    if ctx is None:
        return None
    cov = ctx.get("coverage") or {}
    items = []
    for v in ctx.get("events") or []:
        items.append({"id": v.get("event_id"), "direction": {"POSSIBLY_POSITIVE": "POSITIVE",
                                                              "POSSIBLY_NEGATIVE": "NEGATIVE"}.get(v.get("direction"), "UNKNOWN"),
                      "verified": v.get("verification") == "PRIMARY_SUPPORTED",
                      "conflicting": v.get("verification") == "DISPUTED",
                      "severity": v.get("impact"), "title": v.get("summary_tr")})
    return {"items": items, "available": bool(cov.get("no_news_is_known", False)) or bool(items),
            "missing_sources": cov.get("required_missing") or []}


def news_context(d, news):
    """News component on the fixed scale (direction of the PROPOSED trade):
        100 verified strong supportive · 75 supportive · 50 scan OK, nothing relevant · 25 opposing ·
        0 verified critical event against the direction.
    The most adverse item decides (conservative).  "Strong" / "critical" = severity HIGH or CRITICAL.
    Returns (None, info) - UNKNOWN, never 50 - when no source could be scanned (NEWS_SOURCE_UNAVAILABLE) or the
    reports conflict (CONFLICTING_REPORTS).  The news never vetoes by itself here: the existing news policy /
    Risk rules do that separately (and only for NEW entries)."""
    if news is None or (not news.get("available") and not news.get("items")):
        miss = (news or {}).get("missing_sources") or []
        return None, {"flag": NEWS_SOURCE_UNAVAILABLE, "status": "UNKNOWN", "missing_sources": miss,
                      "note": "haber kaynağı taranamadı: 'haber yok' SAYILMADI; haber bileşeni bilinmiyor (nötr sayılmadı)"}
    used, levels = [], []
    for it in news.get("items") or []:
        verified = bool(it.get("verified")) and not it.get("conflicting")
        strong = (it.get("severity") or "").upper() in STRONG_SEVERITY
        sup = (it.get("direction") == "POSITIVE" and d == "LONG") or (it.get("direction") == "NEGATIVE" and d == "SHORT")
        opp = (it.get("direction") == "NEGATIVE" and d == "LONG") or (it.get("direction") == "POSITIVE" and d == "SHORT")
        lvl = None if it.get("conflicting") else (100 if verified and strong else 75) if sup else \
            (0 if verified and strong else 25) if opp else 50
        if lvl is not None:
            levels.append(lvl)
        used.append({k: it.get(k) for k in ("id", "title", "url", "publisher", "published_ms", "received_ms",
                                             "verification", "independent_sources", "event_type", "severity",
                                             "assets", "valid_until_ms")}
                    | {"verified": verified, "conflicting": bool(it.get("conflicting")), "level": lvl,
                       "effect": "CONFLICTING" if it.get("conflicting") else "SUPPORTIVE" if sup else
                       "OPPOSING" if opp else "NEUTRAL_OR_UNCERTAIN"})
    info = {"items": used[:12], "items_total": len(used), "missing_sources": news.get("missing_sources") or [],
            "scale": NEWS_SCALE, "rule": "en olumsuz haber belirler (temkinli)"}
    if any(u["conflicting"] for u in used):
        return None, {**info, "flag": CONFLICTING_REPORTS, "status": "UNKNOWN",
                      "note": "kaynaklar çelişiyor: kesin yön yok; haber bileşeni bilinmiyor (nötr sayılmadı)"}
    if info["missing_sources"]:
        info["flag"] = "NEWS_PARTIAL_COVERAGE"
    if not levels:
        return 50, {**info, "status": "NO_RELEVANT_NEWS", "note": "tarama başarılı; geçerli ilgili haber yok"}
    v = min(levels)
    return v, {**info, "status": "SCORED", "note": NEWS_SCALE[v]}


# OPT-003: optional ROC+ATR / Aroon momentum confirmation.  OBSERVE only: shown in the detail, NOT in the score
# (changing the score formula would need the user's approval).  "OFF" removes it from the detail.
MOMENTUM_CONFIRM_MODE = "OBSERVE"


def momentum_observe(d, mc, roc_min_atr=0.5, aroon_min=0.0):
    if MOMENTUM_CONFIRM_MODE == "OFF":
        return None
    sg = 1 if d == "LONG" else -1
    roc, ar = (mc or {}).get("roc10_atr14"), (mc or {}).get("aroon25_up_minus_down")
    out = {"mode": MOMENTUM_CONFIRM_MODE, "used_in_score": False,
           "roc10_atr14": None if roc is None else round(roc, 4),
           "aroon25_diff": None if ar is None else round(ar, 2),
           "roc_confirms": None if roc is None else roc * sg >= roc_min_atr,
           "aroon_confirms": None if ar is None else ar * sg > aroon_min,
           "rule": f"ROC10/ATR14 yönde ≥ {roc_min_atr}; Aroon25 farkı yönde > {aroon_min}"}
    out["both_confirm"] = None if None in (out["roc_confirms"], out["aroon_confirms"]) else \
        bool(out["roc_confirms"] and out["aroon_confirms"])
    return out


def regime_observe(d, mc):
    """OPT-004 T15 / H01: the adaptive regime recorded beside the score - never used in it, never blocks.
    None when H01 is OFF (nothing recorded)."""
    from statlib import core as _sc
    if _sc.H01_MODE == "OFF":
        return None
    ar = (mc or {}).get("adaptive_regime")
    if not isinstance(ar, dict):
        return {"mode": _sc.H01_MODE, "used_in_score": False, "blocks": False, "status": "UNRATED",
                "reasons": ["NOT_RECORDED"]}
    return {"mode": ar.get("mode") or _sc.H01_MODE, "used_in_score": False, "blocks": False, "status": ar.get("status"),
            "market_regime": ar.get("market_regime"), "volatility_regime": ar.get("volatility_regime"),
            "trend_r2": ar.get("trend_r2"), "vol_percentile": ar.get("vol_percentile"),
            "reasons": list(ar.get("reasons") or [])}


# OPT-004 T14 / H04: economic eligibility - SHADOW only (recorded beside the score, never used in it, never blocks).
ECON_FILTER_MODE = "SHADOW"
ECON_MIN_MOVEMENT_COST_RATIO = 3.0


def economic_observe(d, entry, stop, target_r=None, target_price=None, cost_ratio=None):
    """ExpectedCost (round trip, fraction of notional), MovementCostRatio (target move / cost) and ExpectedNetReturn
    (R after costs).  A missing input is reported, never assumed."""
    if ECON_FILTER_MODE == "OFF":
        return None
    out = {"mode": ECON_FILTER_MODE, "used_in_score": False, "blocks": False,
           "min_movement_cost_ratio": ECON_MIN_MOVEMENT_COST_RATIO}
    try:
        e, s = float(entry), float(stop)
    except (TypeError, ValueError):
        return {**out, "status": "UNRATED", "reason": "giriş / stop yok"}
    if cost_ratio is None or e <= 0 or e == s:
        return {**out, "status": "UNRATED", "reason": "maliyet modeli yok" if cost_ratio is None else "giriş / stop geçersiz"}
    risk = abs(e - s)
    if target_price is not None:
        move = abs(float(target_price) - e)
    elif target_r is not None:
        move = float(target_r) * risk
    else:
        return {**out, "status": "UNRATED", "reason": "hedef yok (stop / ters sinyal çıkışı)",
                "expected_cost_bps": round(cost_ratio * 1e4, 2)}
    cost = e * float(cost_ratio)
    mcr = move / cost if cost > 0 else None
    enr = (move - cost) / risk
    return {**out, "status": "SCORED", "expected_cost_bps": round(cost_ratio * 1e4, 2),
            "movement_cost_ratio": None if mcr is None else round(mcr, 3),
            "expected_net_return_r": round(enr, 3),
            "would_block": bool(mcr is not None and mcr < ECON_MIN_MOVEMENT_COST_RATIO) or enr <= 0}


def compute(*, strategy_id, direction, strategy_result, market_context, entry, stop, other_results=None, news=None,
            target_r=None, target_price=None, cost_ratio=None):
    if strategy_result is None and direction in ("LONG", "SHORT"):
        return {"version": VERSION, "status": "NO_STRATEGY_RESULT", "signal_score": None,
                "note": "stratejinin ham sonucu bu kararda kayıtlı değil: puan uydurulmaz"}
    if direction not in ("LONG", "SHORT") or (strategy_result or {}).get("result") not in ("LONG", "SHORT"):
        return {"version": VERSION, "status": "NO_TRIGGER", "signal_score": None,
                "note": "stratejinin ana tetik koşulu gerçekleşmedi: sinyal puanı üretilmez"}
    comp, detail = {}, {}
    comp["setup_quality"], detail["setup_quality"] = setup_quality(strategy_id, strategy_result)
    comp["regime_fit"], detail["regime_fit"] = regime_fit(strategy_id, direction, market_context)
    comp["confirmation"], detail["confirmation"] = confirmation(strategy_id, direction, market_context, other_results)
    comp["entry_quality"], detail["entry_quality"] = entry_quality(direction, entry, stop, market_context)
    comp["news_context"], detail["news_context"] = news_context(direction, news)
    flags = sorted({x["flag"] for x in detail.values() if isinstance(x, dict) and x.get("flag")})
    mo = momentum_observe(direction, market_context)
    if mo is not None:
        detail["momentum_observe"] = mo
    ro = regime_observe(direction, market_context)
    if ro is not None:
        detail["regime_observe"] = ro
    eo = economic_observe(direction, entry, stop, target_r, target_price, cost_ratio)
    if eo is not None:
        detail["economic_observe"] = eo
    contrib = {k: {"points": None if comp[k] is None else round(WEIGHTS[k] * comp[k], 2), "max": round(WEIGHTS[k] * 100, 2)}
               for k in WEIGHTS}
    missing = [k for k in WEIGHTS if comp[k] is None]
    known = sum(WEIGHTS[k] * comp[k] for k in WEIGHTS if comp[k] is not None)
    common = {"version": VERSION, "components": comp, "weights": WEIGHTS, "contributions": contrib, "detail": detail,
              "flags": flags, "formula": "0,40×kurulum + 0,20×rejim + 0,15×bağımsız teyit + 0,15×giriş kalitesi + 0,10×haber",
              "veto_note": "Sinyal puanı veto üretmez ve Risk ret kararını aşamaz; haber kaynaklı engel mevcut haber "
                           "politikası / Risk kurallarıyla ve yalnızca yeni girişlerde uygulanır."}
    if missing:
        # PARTIAL: the missing component is not filled with a neutral value.  For ordering simultaneous candidates
        # the known part is used as it is (the missing part counts 0 there - no optimistic assumption).
        return {**common, "status": "PARTIAL", "signal_score": None, "signal_score_partial": round(known, 1),
                "partial_max": round(sum(WEIGHTS[k] for k in WEIGHTS if comp[k] is not None) * 100, 1),
                "missing_components": missing, "rank_score": round(known, 1),
                "note": "KISMİ sinyal puanı: " + ", ".join(missing) + " bilinmiyor; nötr sayılmadı. "
                        "Kâr olasılığı değildir. Risk / haber engellerini aşamaz."}
    s = known
    return {**common, "status": "SCORED", "signal_score": round(s, 1), "rank_score": round(s, 1),
            "formula": "0,40×kurulum + 0,20×rejim + 0,15×bağımsız teyit + 0,15×giriş kalitesi + 0,10×haber",
            "note": "Sinyal kalitesi puanı; kâr olasılığı değildir. Risk / haber engellerini aşamaz."}
