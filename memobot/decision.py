"""İşlem Karar Açıklaması (GET /api/trades/decision?trade_id=...).

Reads ONLY the immutable decision snapshot written by the Orchestrator when the entry order was
submitted (record kind `decision_snapshot`, linked by the position's candidate_id = signal_id).
Every sentence is built from values in that record; a missing value is said to be missing.
Nothing is reconstructed for trades without a snapshot, the trade's later result is never used as
a reason, and no probability is shown (Memobot has no calibrated probability model)."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from orchestrator.decision_snapshot import content_hash  # noqa: F401 - kept for callers
from orchestrator.decision_snapshot import verify as verify_snapshot

IST = ZoneInfo("Europe/Istanbul")

COND_TR = {
    "alphatrend": "AlphaTrend çizgisi",
    "cross_up_AT2": "AlphaTrend yukarı dönüşü (AT, iki mum öncesinin üstünde; yeni sinyal)",
    "cross_down_AT2": "AlphaTrend aşağı dönüşü (AT, iki mum öncesinin altında; yeni sinyal)",
    "trend_up_ema50_gt_ema200": "Ana trend yukarı (EMA50 > EMA200)",
    "trend_down_ema50_lt_ema200": "Ana trend aşağı (EMA50 < EMA200)",
    "close_cross_up_ema20": "Kapanış EMA20'yi yukarı kesti",
    "close_cross_down_ema20": "Kapanış EMA20'yi aşağı kesti",
    "long_filter_close_gt_ema200_rising": "Long filtresi: kapanış EMA200 üstünde, EMA200 yükseliyor",
    "short_filter_close_lt_ema200_falling": "Short filtresi: kapanış EMA200 altında, EMA200 düşüyor",
    "bull_fvg_first_return": "Yükseliş FVG boşluğuna ilk dönüş",
    "bear_fvg_first_return": "Düşüş FVG boşluğuna ilk dönüş",
    "close_gt_prev_high": "Kapanış önceki kanal tepesinin üstünde (Donchian kırılımı)",
    "close_lt_prev_low": "Kapanış önceki kanal dibinin altında (Donchian kırılımı)",
    "range_regime_adx1h_lt_max": "Yatay piyasa rejimi (1 saatlik ADX eşiğin altında)",
    "long_reentry_lower_band_rsi_recover": "Alt banda geri dönüş ve RSI toparlanması",
    "short_reentry_upper_band_rsi_fall": "Üst banda geri dönüş ve RSI düşüşü",
    "vwap": "Günlük VWAP",
    "long_pullback_reclaim": "Geri çekilme sonrası VWAP'ın geri alınması",
    "short_rally_reject": "Yükseliş sonrası VWAP'tan geri dönüş",
    "recent_squeeze": "Yakın zamanda sıkışma (Bollinger bantları Keltner içinde)",
    "close_above_keltner": "Kapanış Keltner üst bandının üstünde",
    "close_below_keltner": "Kapanış Keltner alt bandının altında",
    "volume_gt_median": "Hacim medyanın üstünde",
    "funding_extreme_positive": "Funding aşırı pozitif (yüzdelik)",
    "funding_extreme_negative": "Funding aşırı negatif (yüzdelik)",
    "oi_accumulation": "Açık pozisyon (OI) birikimi",
    "short_reversal_confirm": "Short dönüş onayı (kapanış önceki mumun dibinin altında)",
    "long_reversal_confirm": "Long dönüş onayı (kapanış önceki mumun tepesinin üstünde)",
    "pdh_sweep_close_back_below": "Önceki gün tepesi süpürüldü, kapanış altına döndü",
    "pdl_sweep_close_back_above": "Önceki gün dibi süpürüldü, kapanış üstüne döndü",
    "bullish_divergence_armed": "Yükseliş uyumsuzluğu (CVD) kurulmuş",
    "bearish_divergence_armed": "Düşüş uyumsuzluğu (CVD) kurulmuş",
    "close_above_prev_high": "Kapanış önceki mumun tepesinin üstünde",
    "close_below_prev_low": "Kapanış önceki mumun dibinin altında",
}
INFO_CONDS = {"alphatrend", "vwap"}                 # always "passed": they carry an indicator value, not a test

COMP_TR = {
    "expectancy_r": ("Beklenen getiri", "ortalama net R", "expectancy_r"),
    "cost_robustness": ("Maliyet dayanıklılığı", "ek maliyetle ortalama net R", "stressed_expectancy_r"),
    "drawdown": ("Düşüş", "kümülatif R'de en büyük düşüş (az olan iyi)", "max_drawdown_r"),
    "tail": ("Kuyruk riski", "en kötü tek işlem, R (az kayıp iyi)", "worst_trade_r"),
    "consistency": ("Tutarlılık", "net R > 0 olan zaman penceresi oranı", "evaluable_windows"),
    "sample": ("Örneklem", "kapanmış işlem / tam örneklem", "trades_with_r"),
}
CHECK_TR = {"active_strategy": "strateji etkin", "symbol_in_settings": "sembol stratejinin listesinde",
            "timeframe_matches_settings": "mum aralığı ayarla aynı", "candle_closed": "mum kapanmış",
            "fresh": "sinyal güncel", "data_quality_ok": "veri kalitesi yeterli",
            "strategy_rules_ok": "strateji planı tutarlı (stop doğru tarafta)",
            "news_allows_direction": "haber politikası bu yöne izin veriyor",
            "reverse_rule_applicable": "ters çevirme kuralı uygulanabilir"}
DQ_TR = {"READY": "yeterli (READY)", "DEGRADED": "kısmen eksik (DEGRADED)", "WARMING_UP": "ısınıyor (WARMING_UP)",
         "STALE": "eski (STALE)", "INVALID": "geçersiz (INVALID)"}
RISK_TR = {"APPROVE": "onayladı", "APPROVE_REDUCED": "azaltılmış miktarla onayladı", "REJECT": "reddetti",
           "HALT_NEW_ENTRIES": "yeni girişleri durdurdu"}
BINDING_TR = {"risk_per_trade": "işlem başına risk", "total_reserved_risk": "toplam ayrılmış risk",
              "gross_notional": "toplam maruziyet", "leverage_margin": "kaldıraç / teminat",
              "margin_per_trade": "işlem başı azami teminat"}
RISK_CODE_TR = {"DRAWDOWN_REDUCED_RISK": "düşüş nedeniyle azaltılmış risk modu", "TOTAL_RISK_LIMIT": "toplam risk sınırı",
                "GROSS_NOTIONAL_LIMIT": "toplam maruziyet sınırı", "LEVERAGE_LIMIT": "kaldıraç sınırı", "MARGIN_PER_TRADE_LIMIT": "işlem başı azami teminat"}
NEWS_MODE_TR = {"NORMAL": "normal (iki yöne de izin)", "WAIT": "bekle (yeni giriş yok)", "HALTED": "durduruldu",
                "LONG_ONLY": "yalnızca long", "SHORT_ONLY": "yalnızca short"}


def _n(x, d=None):
    if x is None:
        return None
    try:
        x = float(x)
    except (TypeError, ValueError):
        return str(x)
    strip = d is None
    if d is None:
        a = abs(x)
        d = 2 if a >= 100 else 4 if a >= 1 else 6
    s = f"{x:,.{d}f}"
    if strip and "." in s:
        s = s.rstrip("0").rstrip(".")
    return s.replace(",", "§").replace(".", ",").replace("§", ".")


def _t(ms):
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, IST).strftime("%d.%m.%Y %H:%M TSİ")


def find_snapshot(orchestrator, signal_id):
    if orchestrator is None or not signal_id:
        return None
    st = getattr(orchestrator, "store", None)
    if st is not None and hasattr(st, "by_ref"):
        got = st.by_ref("decision_snapshot", signal_id, 1)     # a read error is raised, never shown as "not recorded"
        if got:
            return got[0]
    for r in getattr(orchestrator, "records", None) or []:
        if r.get("record_kind") == "decision_snapshot" and r.get("ref_id") == signal_id:
            return r
    return None


def _score(co):
    if co is None:
        return {"status": "NOT_RECORDED", "text": "Sinyal puanı kaydedilmemiş (Strateji Koordinatörü bu kararda çalışmıyordu)."}
    used = co.get("score_used")
    if not used:
        return {"status": "NOT_RECORDED", "text": "Sinyal puanı kaydedilmemiş."}
    expl = co.get("scoring_explain") or {}
    base = {"source_scale": "0–100", "label": "strateji kalite puanı (kazanma olasılığı DEĞİLDİR)",
            "source": used.get("source"), "confidence_class": used.get("confidence"),
            "confidence_note": "örneklem büyüklüğü sınıfı (işlem sayısı / pencere); olasılık değildir",
            "reasons": used.get("reasons") or [], "result_id": used.get("result_id"),
            "formula": expl.get("formula"), "notes": expl.get("notes") or [],
            "not_in_score": "Veri kalitesi, haber politikası ve Risk Yöneticisi sonucu bu puanın formülünde yok; "
                            "Koordinatör bunları ayrı uygunluk kontrolü olarak uygular (aşağıda).",
            "eligibility_checks": [{"check": k, "label": CHECK_TR.get(k, k), "ok": v}
                                   for k, v in (co.get("selected_checks") or {}).items()]}
    if used.get("status") != "RATED" or used.get("score") is None:
        return {**base, "status": "UNRATED", "value": None,
                "text": "Sinyal puanı yok (UNRATED): " + (", ".join(used.get("reasons") or []) or "neden kaydedilmemiş")
                        + ". Koordinatör puan kullanmadan karar verdi."}
    out = {**base, "status": "RATED", "value": used["score"], "text": f"Sinyal puanı {_n(used['score'], 1)} / 100"}
    rec, w = co.get("score_record") or {}, expl.get("weights") or {}
    comps = rec.get("components") or {}
    if rec and rec.get("score") == used["score"] and comps and w:
        m = rec.get("metrics") or {}
        out["breakdown"] = [{"component": k, "label": COMP_TR.get(k, (k, "", None))[0],
                             "meaning": COMP_TR.get(k, (k, "", None))[1],
                             "metric": m.get(COMP_TR.get(k, (None, None, None))[2]) if COMP_TR.get(k) else None,
                             "normalised_0_1": comps.get(k), "weight": w.get(k),
                             "points": None if comps.get(k) is None or w.get(k) is None else round(100 * w[k] * comps[k], 2)}
                            for k in w]
        out["breakdown_total"] = round(sum(b["points"] or 0 for b in out["breakdown"]), 2)
        out["normalization"] = expl.get("normalization")
        out["period"] = rec.get("period")
        out["metrics"] = {k: m.get(k) for k in ("closed_trades", "trades_with_r", "period_days", "evaluable_windows",
                                                "expectancy_r", "max_drawdown_r", "worst_trade_r", "win_share")}
    else:
        out["breakdown"] = None
        out["breakdown_note"] = "Puanın bileşen dökümü karar anında kaydedilmemiş; uydurulmaz."
    return out


COMP_SS_TR = {"setup_quality": "Strateji kurulum kalitesi", "regime_fit": "Piyasa rejimi uyumu",
             "confirmation": "Bağımsız teyitler", "entry_quality": "Giriş kalitesi", "news_context": "Haber bağlamı"}


def _signal_score(snap, co):
    """The common signal score frozen at the decision (snapshot["scores"]).  Older decisions: not recorded."""
    sc = snap.get("scores") or {}
    det = sc.get("signal_score_detail") or {}
    conf = sc.get("strategy_confidence_detail") or {}
    base = {"label": "sinyal puanı (0–100; kâr olasılığı DEĞİLDİR)", "coordinator_score": _score(co),
            "strategy_confidence": {"value": sc.get("strategy_confidence"), "status": conf.get("status"), "n": conf.get("n"),
                                    "strategy_version": sc.get("strategy_version_key"),
                                    "classification": conf.get("classification"),
                                    "computed_at_ms": conf.get("computed_at_ms"),
                                    "note": "girişteki strateji güven endeksi (geçmiş gerçekleşen sonuçlar); kazanma "
                                            "olasılığı değildir"}}
    if not det:
        return {**base, "status": "NOT_RECORDED",
                "text": "Ortak sinyal puanı bu karar anında kaydedilmemiş (özellik eklenmeden önceki karar); uydurulmaz."}
    partial = det.get("status") == "PARTIAL"
    if det.get("signal_score") is None and not partial:
        return {**base, "status": det.get("status") or "NOT_SCORED", "value": None, "text": det.get("note") or det.get("error")}
    w = det.get("weights") or {}
    comps = det.get("components") or {}
    nd = (det.get("detail") or {}).get("news_context") or {}
    val = det.get("signal_score_partial") if partial else det["signal_score"]
    text = (f"KISMİ sinyal puanı {_n(val, 1)} / {_n(det.get('partial_max'), 0)} — eksik bileşen: "
            + ", ".join(COMP_SS_TR.get(k, k) for k in det.get("missing_components") or [])
            + " (bilinmiyor; nötr sayılmadı)") if partial else f"Sinyal puanı {_n(val, 1)} / 100"
    return {**base, "status": "PARTIAL" if partial else "RATED", "value": val, "formula": det.get("formula"),
            "partial_max": det.get("partial_max"), "missing_components": det.get("missing_components") or [],
            "text": text, "flags": det.get("flags") or [], "veto_note": det.get("veto_note"),
            "breakdown": [{"component": k, "label": COMP_SS_TR.get(k, k), "metric": comps.get(k),
                           "meaning": ((det.get("detail") or {}).get(k) or {}).get("note") or "0–100 alt puan",
                           "normalised_0_1": None if comps.get(k) is None
                           else comps[k] / 100, "value_0_100": comps.get(k), "weight": w.get(k),
                           "points": None if comps.get(k) is None else round(w.get(k, 0) * comps[k], 2),
                           "max_points": round(w.get(k, 0) * 100, 2),
                           "detail": (det.get("detail") or {}).get(k)} for k in w],
            "news": {"status": nd.get("status") or ("SCORED" if comps.get("news_context") is not None else None),
                     "flag": nd.get("flag"), "note": nd.get("note"), "component": comps.get("news_context"),
                     "points": None if comps.get("news_context") is None
                     else round(w.get("news_context", 0) * comps["news_context"], 2),
                     "max_points": round(w.get("news_context", 0) * 100, 2), "items": nd.get("items") or [],
                     "missing_sources": nd.get("missing_sources") or [],
                     "note_snapshot": "karar anındaki haber görüntüsü; sonradan gelen haber bu kaydı değiştirmez"},
            "breakdown_total": val, "version": det.get("version")}


def _coord_text(co, d):
    if co is None:
        return "Strateji Koordinatörü bu kararda çalışmıyordu; strateji seçimi kaydı yok."
    codes = co.get("reason_codes") or []
    used = co.get("score_used") or {}
    others = [c for c in co.get("candidates") or [] if c.get("strategy_id") != d.get("strategy_id")]
    parts = []
    if "HIGHER_SCORE_WINS_CONFLICT" in codes:
        parts.append(f"Karşıt yönlü sinyaller vardı; Koordinatör puan farkı {_n(co.get('score_margin'), 2)} "
                     f"(asgari {_n((co.get('policy') or {}).get('min_score_margin'), 2)}) olduğu için bu stratejiyi seçti.")
    elif "HIGHEST_SCORE" in codes:
        parts.append("Koordinatör uygun sinyaller arasında en yüksek puanlı stratejiyi seçti.")
    elif "UNRATED_PRIORITY_ORDER" in codes:
        parts.append("Strateji puansızdı (UNRATED) ve çakışan sinyal yoktu; Koordinatör sabit strateji sırasına göre seçti.")
    elif "OWNER_REVERSE_RULE" in codes:
        parts.append("Pozisyon sahibi stratejinin kendi ters çevirme kuralı uygulandı; önce kendi pozisyonu kapandı.")
    elif "SCORE_BASED_REPLACE" in codes:
        parts.append("Puan temelli değişim politikası uygulandı; eski stratejinin sanal pozisyonu kapandıktan sonra açıldı.")
    else:
        parts.append("Koordinatör bu stratejiyi seçti (" + (", ".join(codes) or "gerekçe kodu kaydedilmemiş") + ").")
    if others:
        parts.append("Aynı mumda başka sinyaller de vardı: " + "; ".join(
            f"{c.get('strategy_name') or c.get('strategy_id')} {c.get('direction')}" for c in others) + ".")
    elif used:
        parts.append("Aynı mumda başka strateji sinyali yoktu.")
    return " ".join(parts)


def explain(ex, orchestrator, trade_id, now=None) -> tuple[int, dict]:
    if ex is None:
        return 503, {"error": "Yürütme Ajanı bu süreçte çalışmıyor"}
    pos = (getattr(ex, "positions", None) or {}).get(trade_id)
    if pos is None:
        return 404, {"error": "işlem bulunamadı"}
    base = {"trade_id": trade_id, "symbol": pos.get("symbol"), "direction": pos.get("direction"),
            "strategy_id": pos.get("strategy_id"), "signal_id": pos.get("candidate_id"),
            "probability": {"status": "NOT_CALIBRATED",
                            "text": "Kâr olasılığı kalibre edilmemiş: Memobot'ta kalibre edilmiş bir olasılık modeli "
                                    "yok; yüzde gösterilmez."}}
    if orchestrator is None:
        return 503, {"error": "Orkestratör bu süreçte çalışmıyor; karar kaydı okunamadı (kayıt yok demek değildir)"}
    try:
        snap = find_snapshot(orchestrator, pos.get("candidate_id"))
    except Exception as e:                                       # noqa: BLE001
        return 503, {"error": f"karar kaydı okunamadı: {type(e).__name__}: {e}"}
    if snap is None:
        return 200, {**base, "available": False,
                     "message": "Bu işlem için karar açıklaması kaydedilmemiş.",
                     "detail": "Karar anlık görüntüsü bu özellik eklendikten sonra açılan işlemlere yazılır; eski "
                               "işlemler için sonradan gerekçe veya puan üretilmez."}
    d, sig = snap.get("decision") or {}, snap.get("signal") or {}
    problems = []
    if not verify_snapshot(snap)[0]:
        problems.append("Kaydın içerik özeti tutmuyor: kayıt yazıldıktan sonra değişmiş olabilir.")
    if d.get("direction") != pos.get("direction") or snap.get("symbol") != pos.get("symbol"):
        problems.append("Kayıttaki sembol/yön işlemle eşleşmiyor.")
    if problems:
        return 200, {**base, "available": False, "message": "Karar kaydı doğrulanamadı.", "problems": problems}

    sr = snap.get("strategy_result") or {}
    conds = [{"name": c.get("name"), "label": COND_TR.get(c.get("name"), c.get("name")), "passed": c.get("passed"),
              "value": c.get("value"), "rule": c.get("rule"), "informational": c.get("name") in INFO_CONDS}
             for c in sr.get("conditions") or []]
    met = [c for c in conds if c["passed"] and not c["informational"]]
    frozen = sig.get("frozen") or {}
    text = []
    name = d.get("strategy_name") or d.get("strategy_id")
    if sr:
        s = f"{name} stratejisi {d.get('timeframe')} mum aralığında {d.get('direction')} sinyali üretti"
        s += (": " + "; ".join(c["label"] for c in met) + "." if met else
              " (kayıtta ayrı bir giriş koşulu satırı yok).")
        text.append(s)
    else:
        text.append(f"{name} için strateji değerlendirme sonucu kaydedilmemiş.")
    dq = snap.get("data")
    if dq:
        q = dq.get("quality_state")
        s = f"Veri kalitesi {DQ_TR.get(q, q or 'kaydedilmemiş')}"
        if dq.get("quality_reasons"):
            s += " — " + ", ".join(dq["quality_reasons"])
        text.append(s + ".")
    else:
        text.append("Veri kalitesi kaydedilmemiş.")
    nw = snap.get("news") or {}
    pol = nw.get("policy") or {}
    if nw.get("status") == "RECORDED":
        n_ev = nw.get("events_total") or 0
        s = (f"Haber politikası {NEWS_MODE_TR.get(pol.get('mode'), pol.get('mode') or 'kaydedilmemiş')}; karar anında "
             f"bilinen {n_ev} ilgili haber olayı vardı")
        if nw.get("required_missing"):
            s += f"; erişilemeyen zorunlu kaynak: {', '.join(nw['required_missing'])}"
        text.append(s + ".")
    elif nw.get("status") == "NOT_USED_IN_BACKTEST":
        text.append("Haber filtresi bu kararda kullanılmadı (backtest).")
    else:
        text.append("Haber Ajanı değerlendirmesi bu karar için yok (" + str(nw.get("status") or "kaydedilmemiş")
                    + "); haber durumu bilinmiyor, nötr kabul edilmedi.")
    co = snap.get("coordinator")
    text.append(_coord_text(co, d))
    rk = snap.get("risk")
    if rk:
        s = f"Risk Yöneticisi {RISK_TR.get(rk.get('decision'), rk.get('decision'))}"
        if rk.get("planned_risk_usdt") is not None:
            s += (f": planlanan risk {_n(rk['planned_risk_usdt'], 2)} USDT (özsermayenin %"
                  f"{_n(rk.get('planned_risk_pct_equity'), 2)}), miktar {_n(rk.get('quantity'))}")
        b = (rk.get("sizing") or {}).get("binding")
        if b:
            s += f"; miktarı belirleyen sınır: {BINDING_TR.get(b, b)}"
        if rk.get("reason_codes"):
            s += "; " + ", ".join(RISK_CODE_TR.get(c, c) for c in rk["reason_codes"])
        text.append(s + ".")
    else:
        text.append("Risk Yöneticisi sonucu kaydedilmemiş.")

    risk_sec = None if not rk else {
        "required_check": True, "note": "Zorunlu kontrol; puana eklenen bir bonus değildir.",
        "decision": rk.get("decision"), "decision_tr": RISK_TR.get(rk.get("decision")), "reason_codes": rk.get("reason_codes"),
        "quantity": rk.get("quantity"), "notional_usdt": rk.get("notional"), "planned_risk_usdt": rk.get("planned_risk_usdt"),
        "planned_risk_pct_equity": rk.get("planned_risk_pct_equity"), "equity_usdt": rk.get("equity"),
        "stop_price": rk.get("stop_price"), "stop_distance_pct": None if (rk.get("sizing") or {}).get("stop_distance") is None
        else rk["sizing"]["stop_distance"] * 100, "binding": (rk.get("sizing") or {}).get("binding"),
        "binding_tr": BINDING_TR.get((rk.get("sizing") or {}).get("binding")), "risk_mode": rk.get("risk_mode"),
        "limits": rk.get("limits"), "reserved_before": rk.get("reserved_before"), "reserved_after": rk.get("reserved_after"),
        "liquidation": rk.get("liquidation"), "loss_note": rk.get("loss_note")}
    return 200, {
        **base, "available": True, "recorded_at_ms": snap.get("at_ms"), "recorded_at_tr": _t(snap.get("at_ms")),
        "integrity": {"content_hash": snap.get("content_hash"), "verified": True, "schema": snap.get("schema")},
        "summary": " ".join(text), "summary_parts": text,
        "decision": {**d, "decision_time_tr": _t(d.get("decision_cutoff_at_ms"))},
        "strategy": {"conditions": conds, "met_conditions": [c["name"] for c in met],
                     "indicators_frozen": frozen, "reason_codes": sr.get("reason_codes"),
                     "strategy_version": sr.get("strategy_version"), "stop_rule": sig.get("stop_rule"),
                     "note": "Değerler stratejinin karar anında kaydettiği sayılardır; koşul değeri, koşulun "
                             "karşılaştırdığı büyüklüktür (ör. EMA farkı)."},
        "entry_reference": {"entry_reference_price": sig.get("entry_reference_price"), "stop_price": sig.get("stop_price"),
                            "target_price": sig.get("target_price"), "target_r": sig.get("target_r"),
                            "note": "Karar anındaki referans; gerçek giriş dolum fiyatı ayrı kayıttır."},
        "data_quality": None if not dq else {
            "state": dq.get("quality_state"), "state_tr": DQ_TR.get(dq.get("quality_state")),
            "reasons": dq.get("quality_reasons"), "validation_reasons": dq.get("validation_reasons"),
            "delay_after_cutoff_ms": dq.get("delay_after_cutoff_ms"), "book_sync_state": dq.get("book_sync_state"),
            "snapshot_id": dq.get("snapshot_id"),
            "note": "Veri kalitesi ayrı bir göstergedir; kâr olasılığı veya sinyal güveni değildir."},
        "news": nw, "coordinator": co, "score": _signal_score(snap, co), "risk": risk_sec,
        "other_strategy_results": snap.get("other_strategy_results"),
        "raw": snap,
    }
