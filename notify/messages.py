"""Record -> notification text.  Pure functions over records the agents already wrote; nothing is computed
anew (the coordinator's own quality score is shown as is; no probability, no new score).

A signal, a sent order and a filled order are DIFFERENT messages: a signal is never worded as a trade."""
from __future__ import annotations

import copy

from datetime import datetime, timezone

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Europe/Istanbul")
except Exception:                                   # noqa: BLE001 - tzdata missing: UTC shown, labelled
    TZ = None

CATEGORIES = {
    "signal": ("Strateji sinyali oluştu", False),
    "coordinator": ("Orkestratör / Koordinatör kararı (seçildi, elendi, çakışma)", False),
    "risk": ("Risk Ajanı onayı / reddi", True),
    "order": ("Emir: gönderildi, kısmen / tamamen gerçekleşti, iptal, hata", True),
    "position": ("Pozisyon açıldı / kapandı", True),
    "manual_close": ("Manuel kapatma", True),
    "stop": ("Başlangıç / takip eden stop güncellendi veya çalıştı", True),
    "kill_switch": ("Kill-switch açıldı / kapandı", True),
    "data": ("Veri kesildi / kalite bozuldu / geri geldi (birleştirilmiş)", True),
    "daily_summary": ("Günlük özet", False),
    "news_critical": ("Kritik doğrulanmış haber (yüksek önem; resmî kaynak veya ≥2 bağımsız kaynak)", True),
    "report": ("Günlük strateji raporu hazır / e-posta gönderildi (kısa bildirim)", False),
    "system": ("Bot güncellendi / güncelleme geri alındı / çöktü ve yeniden başladı", True),
    "tuning": ("Otomatik Backtest: yeni strateji sürümü onay bekliyor / canlıya alındı", True),
}
MODES = ("BINANCE_DEMO", "PAPER", "TESTNET", "LIVE")
MODE_LABEL = {"BINANCE_DEMO": "BINANCE DEMO"}

REASON_TR = {
    "TOTAL_RISK_LIMIT": "toplam risk limiti", "GROSS_NOTIONAL_LIMIT": "brüt nominal limiti", "LEVERAGE_LIMIT": "kaldıraç / teminat limiti", "MARGIN_PER_TRADE_LIMIT": "işlem başı azami teminat",
    "EXCHANGE_FILTER_REJECT": "borsa miktar/nominal filtresi", "DAILY_LOSS_LIMIT": "günlük zarar limiti", "DRAWDOWN_LOCK": "düşüş kilidi",
    "KILL_SWITCH": "kill-switch", "DATA_NOT_READY": "veri hazır değil", "STALE_CANDIDATE": "sinyal süresi doldu",
    "INVALID_CANDIDATE": "geçersiz aday", "MAX_OPEN_POSITIONS": "açık pozisyon sınırı", "NEWS_WAIT": "haber: bekle",
    "NEWS_HALTED": "haber: durduruldu", "LIQUIDATION_BUFFER_INSUFFICIENT": "tasfiye tamponu yetersiz",
    "POSITION_OPEN_NO_PYRAMIDING": "açık pozisyon (ekleme yok)", "DUPLICATE_ENTRY_KEY": "aynı giriş zaten işlendi",
    "HOLD_EXISTING": "mevcut pozisyon korunuyor", "UNRATED_BLOCKED": "puansız strateji (politika engelledi)",
    "UNRATED_IN_CONFLICT": "karşıt sinyallerde puansız strateji", "SIGNAL_STALE": "sinyal bayat",
    "STOP_TRIGGERED": "stop", "TARGET_TRIGGERED": "hedef", "TRAILING_STOP": "takip eden stop", "MANUAL_CLOSE": "manuel kapatma",
    "POSITION_LIMIT": "açık pozisyon sayısı limiti", "DUPLICATE_OR_EXISTING_POSITION": "sembol başına pozisyon limiti",
    "RISK_BUDGET_BELOW_MIN_QTY": "kalan risk bütçesi minimum emir miktarına yetmiyor",
    "STOP": "stop", "TARGET": "hedef", "EXCHANGE_EXIT": "Binance'te kapandı", "PROTECTION_FAILED": "koruma kurulamadı",
}
KIND_TR = {"BREAKEVEN": "Başabaş koruması (masraflar dahil)", "ATR_TRAILING": "ATR trailing"}
STAGE_TR = {"REJECTED": "Binance reddetti", "UNVERIFIED": "açık emir olarak doğrulanamadı",
            "QTY_RESYNC_FAILED": "stop miktarı pozisyonla uzlaştırılamadı", "NOT_SENT": "gönderilmedi"}


def _eff(x):
    return {"SUPPORTIVE": "destekleyici", "OPPOSING": "karşıt", "NEUTRAL": "nötr", "UNCERTAIN": "belirsiz"}.get(x, "belirsiz")


def tr(code):
    c = str(code or "")
    return REASON_TR.get(c.split(":")[0], c)


def ts(ms):
    if ms is None:
        return "—"
    d = datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
    return d.astimezone(TZ).strftime("%d.%m %H:%M TSİ") if TZ else d.strftime("%d.%m %H:%M UTC")


def px(v):
    if v is None:
        return "—"
    v = float(v)
    return f"{v:,.6g}" if abs(v) < 1 else f"{v:,.4f}".rstrip("0").rstrip(".")


def sname(sid):
    try:
        from strategy_agent.suite.strategies import CLASSES
        return CLASSES[sid].name if sid in CLASSES else (sid or "—")
    except Exception:                                # noqa: BLE001
        return sid or "—"


def N(event_id, category, mode, title, lines, symbol=None, at_ms=None, short=None, chart=None):
    n = {"event_id": event_id, "category": category, "mode": mode, "symbol": symbol, "at_ms": at_ms,
         "title": title, "lines": [x for x in lines if x], "short": short or title}
    if chart is not None:
        n["chart"] = chart                       # decision chart request (drawn later from recorded data only)
    return n


def _pos_for_chart(p):
    """The position record AS OF this event (copied now, so a later state never leaks into this chart)."""
    keep = ("position_id", "symbol", "direction", "state", "avg_entry", "initial_stop", "stop", "target", "opened_ms",
            "closed_ms", "avg_exit", "exit_reason", "candidate_id", "strategy_id", "level_history", "trail", "qty", "entry_qty")
    return copy.deepcopy({k: p.get(k) for k in keep if k in p})


def render(n, detail="FULL"):
    head = f"[{MODE_LABEL.get(n['mode'], n['mode'])}] {n['title']}"
    if detail == "SHORT":
        return f"{head} — {n['short']}" if n["short"] != n["title"] else head
    return "\n".join([head] + n["lines"])


# ------------------------------------------------------------------ PAPER flow (pipeline records)
def classify(rec, ctx) -> list[dict]:
    """ctx: per-service cache (orders / positions seen) - read and updated here."""
    et = rec.get("event_type") or ""
    k = rec.get("record_kind")
    sym = rec.get("symbol")
    at = rec.get("at_ms")
    m = "BINANCE_DEMO" if "BINANCE_DEMO" in (rec.get("execution_mode"), rec.get("mode")) else "PAPER"
    out = []
    if et == "news_hub_alert":
        e = rec.get("event") or {}
        im = e.get("impact") or {}
        return [N(f"news:{e.get('event_id')}", "news_critical", "BINANCE_DEMO",
                  f"KRİTİK HABER — {', '.join((rec.get('assets') or [])[:5])} ({e.get('severity')})",
                  [e.get("summary_tr"), f"Tür: {e.get('event_type_tr')} · Doğrulama: {e.get('verification_tr')} "
                                        f"({e.get('independent_sources')} bağımsız kaynak)",
                   f"LONG için: {_eff(im.get('LONG'))} · SHORT için: {_eff(im.get('SHORT'))}",
                   f"Kaynak: {e.get('lead_publisher')} — {e.get('url') or 'bağlantı yok'}",
                   "Bilgi amaçlıdır; tek başına işlem sinyali değildir ve emir açmaz."],
                  None, at, f"Kritik haber: {e.get('event_type_tr')}")]
    if et == "strategy_evaluation":
        for sid, r in (rec.get("raw_technical_results") or {}).items():
            if (r or {}).get("status") == "EVALUATED" and r.get("result") in ("LONG", "SHORT"):
                pl = r.get("plan") or {}
                tgt = pl.get("target_price") if pl.get("target_price") is not None else \
                    (f"{pl['target_r']}R (gerçekleşen girişe göre)" if pl.get("target_r") else "yok (ortak takip stopu)")
                out.append(N(f"sig:{rec.get('evaluation_id')}:{sid}", "signal", m,
                             f"SİNYAL OLUŞTU — {sym} {r['result']} (bu bir emir değildir)",
                             [f"Strateji: {sname(sid)} ({r.get('timeframe')})", f"Mum kapanışı: {ts(rec.get('bar_close_ms'))}",
                              f"Giriş ref.: {px(pl.get('entry_ref'))} · Stop: {px(pl.get('stop'))} · Hedef: {px(tgt) if isinstance(tgt, (int, float)) else tgt}",
                              "Sonraki adımlar: Koordinatör → Risk Ajanı → emir (ayrı bildirilir)"],
                             sym, at, f"{sym} {r['result']} · {sname(sid)}",
                             chart={"stage": "SIGNAL", "symbol": sym, "strategy_id": sid, "plan": copy.deepcopy(pl),
                                    "at_ms": rec.get("bar_close_ms") or at}))
        return out
    if et == "coordinator_decision":
        st = rec.get("decision_status")
        sel = rec.get("selected") or {}
        word = {"SELECTED": "SEÇİLDİ (Risk onayına gönderildi)", "REJECTED": "ELENDİ", "CONFLICT": "ÇAKIŞMA — seçilmedi",
                "UNRATED": "SEÇİLMEDİ (puansız)", "STALE": "ELENDİ (bayat)", "NO_TRADE": "İŞLEM YOK",
                "RISK_PENDING": "RİSK BEKLİYOR"}.get(st, st)
        sc = rec.get("strategy_quality_score")
        lines = [f"Strateji: {sname(rec.get('strategy_id'))}" if rec.get("strategy_id") else None,
                 f"Kalite puanı: {sc:.1f} (koordinatörün mevcut puanı; kazanma olasılığı değildir)" if isinstance(sc, (int, float))
                 else "Kalite puanı: UNRATED", f"Gerekçe: {rec.get('explanation') or ', '.join(map(tr, rec.get('reason_codes') or []))}",
                 f"Çakışan: {', '.join(sname(x) for x in rec.get('conflicting_strategy_ids') or [])}" if rec.get("conflicting_strategy_ids") else None,
                 f"Karar zamanı: {ts(rec.get('decision_timestamp'))}"]
        return [N(f"coord:{rec.get('decision_id')}", "coordinator", m,
                  f"KOORDİNATÖR: {word} — {sym} {sel.get('direction') or rec.get('target_direction') or ''}".rstrip(), lines, sym, at)]
    if et == "orchestrator_run" and rec.get("outcome") == "BLOCKED":
        return [N(f"orun:{rec.get('run_id')}", "coordinator", m, f"ORKESTRATÖR ELEDİ — {sym}",
                  [f"Gerekçe: {', '.join(map(tr, rec.get('outcome_reasons') or []))}", f"Zaman: {ts(rec.get('decision_cutoff_at_ms'))}"], sym, at)]
    if et == "risk_decision":
        d, ph = rec.get("decision"), rec.get("phase")
        if ph == "PRE_FILL" and d in ("APPROVE", "APPROVE_REDUCED"):
            return []
        ok = d in ("APPROVE", "APPROVE_REDUCED")
        word = {"APPROVE": "ONAYLADI", "APPROVE_REDUCED": "AZALTILMIŞ MİKTARLA ONAYLADI", "REJECT": "REDDETTİ",
                "HALT_NEW_ENTRIES": "YENİ GİRİŞLERİ DURDURDU"}.get(d, d)
        lines = [f"Aşama: {'sinyal' if ph == 'SIGNAL' else 'dolum öncesi yeniden kontrol'}",
                 f"Yön: {rec.get('direction')}" if rec.get("direction") else None,
                 f"Giriş ref.: {px(rec.get('entry_reference_price'))} · Stop: {px(rec.get('stop_price'))}",
                 f"Miktar: {rec.get('quantity')} · Planlanan risk: {px(rec.get('planned_risk_usdt'))} USDT" if ok else
                 f"Ret gerekçesi: {', '.join(map(tr, rec.get('reason_codes') or [])) or '—'}"]
        ch = None if ok else {"stage": "REJECTED", "symbol": sym, "signal_id": rec.get("signal_id"), "at_ms": at,
                               "reasons": [tr(x) for x in rec.get("reason_codes") or []]}
        return [N(f"risk:{rec.get('record_id')}", "risk", m, f"RİSK AJANI {word} — {sym}", lines, sym, at, chart=ch)]
    if et == "execution_order_event":
        oid = rec.get("order_id")
        if rec.get("to_state") == "CREATED" and rec.get("order"):
            ctx["orders"][oid] = {k2: rec["order"].get(k2) for k2 in ("direction", "side", "kind", "strategy_id", "max_qty", "stop_price")}
            return []
        o = ctx["orders"].get(oid) or {}
        kind = rec.get("order_kind") or o.get("kind")
        if rec.get("trigger_value") is not None:
            what = "STOP ÇALIŞTI" if kind == "STOP" else "HEDEF ÇALIŞTI" if kind == "TARGET" else f"{kind} TETİKLENDİ"
            return [N(f"trig:{rec.get('record_id')}", "stop", m, f"{what} — {sym}",
                      [f"Tetik: {px(rec.get('trigger_level'))} ({rec.get('trigger_source')}) · görülen {px(rec.get('trigger_value'))}",
                       "Kapanış emri gönderildi; dolum ayrıca bildirilir"], sym, at)]
        to = rec.get("to_state")
        word = {"SUBMITTED_SIMULATED": "EMİR GÖNDERİLDİ (simülasyon; borsaya gitmez)",
                "SUBMITTED_EXCHANGE": "EMİR BINANCE DEMO'YA GÖNDERİLDİ (henüz dolum değil)",
                "PARTIALLY_FILLED": "EMİR KISMEN GERÇEKLEŞTİ", "FILLED": "EMİR TAMAMEN GERÇEKLEŞTİ",
                "CANCELED": "EMİR İPTAL EDİLDİ", "REJECTED": "EMİR HATA / RED", "EXPIRED": "EMİR SÜRESİ DOLDU"}.get(to)
        if word is None or not rec.get("accepted", True):
            return []
        f = ctx["fills"].get(oid)
        lines = [f"Emir türü: {kind} · Yön: {o.get('direction') or '—'}", f"Strateji: {sname(o.get('strategy_id'))}" if o.get("strategy_id") else None,
                 f"Dolum: {f['qty']} @ {px(f['price'])} · ücret {px(f['fee'])} USDT" if f and to in ("FILLED", "PARTIALLY_FILLED") else None,
                 f"Gerekçe: {tr(rec.get('reason'))}" if rec.get("reason") and to in ("CANCELED", "REJECTED", "EXPIRED") else None,
                 f"Zaman: {ts(at)}"]
        return [N(f"oev:{rec.get('record_id')}", "order", m, f"{word} — {sym}", lines, sym, at)]
    if et == "execution_fill":
        ctx["fills"][rec.get("order_id")] = {"qty": rec.get("qty"), "price": rec.get("price"), "fee": rec.get("fee_usdt")}
        return []
    if et == "execution_position_event":
        e = rec.get("event")
        p = rec.get("position") or {}
        if e == "OPENED":
            return [N(f"pos:{rec.get('record_id')}", "position", m, f"POZİSYON AÇILDI — {sym} {p.get('direction')}",
                      [f"Strateji: {sname(p.get('strategy_id'))}", f"Giriş ort.: {px(p.get('avg_entry'))} · miktar {p.get('qty')}",
                       f"Stop: {px(p.get('stop'))} · Hedef: {px(p.get('target')) if p.get('target') is not None else 'yok'}",
                       f"Açılış: {ts(p.get('opened_ms'))}"], sym, at,
                      chart={"stage": "OPENED", "symbol": sym, "signal_id": p.get("candidate_id"),
                             "strategy_id": p.get("strategy_id"), "position": _pos_for_chart(p), "at_ms": at})]
        if e == "CLOSED":
            g, fe = p.get("gross_realized"), (p.get("entry_fees") or 0) + (p.get("exit_fees") or 0)
            return [N(f"pos:{rec.get('record_id')}", "position", m, f"POZİSYON KAPANDI — {sym} {p.get('direction')}",
                      [f"Strateji: {sname(p.get('strategy_id'))}", f"Neden: {tr(p.get('exit_reason'))}",
                       f"Giriş {px(p.get('avg_entry'))} → çıkış {px(p.get('avg_exit'))}",
                       f"Gerçekleşen (ücret sonrası, funding hariç): {px(g - fe) if g is not None else '—'} USDT",
                       f"Kapanış: {ts(p.get('closed_ms'))}"], sym, at,
                      chart={"stage": "CLOSED", "symbol": sym, "signal_id": p.get("candidate_id"),
                             "strategy_id": p.get("strategy_id"), "position": _pos_for_chart(p), "at_ms": at})]
        if e == "STOP_UPDATED" and m == "BINANCE_DEMO":
            # only records written AFTER Binance Demo confirmed the new stop open (GET algoOrder = NEW)
            kind = rec.get("change_kind")
            mfe = rec.get("mfe_r")
            net = rec.get("net_upnl_usdt")
            return [N(f"stopv:{rec.get('position_id')}:{rec.get('exchange_client_id')}", "stop", m,
                      f"Stop güncellendi — {sym} {rec.get('direction') or ''}".rstrip(),
                      [f"Strateji: {sname(rec.get('strategy_id'))}",
                       f"Değişiklik: {KIND_TR.get(kind, kind or rec.get('source') or '—')}",
                       f"Stop: {px(rec.get('old_stop'))} → {px(rec.get('new_stop'))}",
                       f"Neden / kural: {rec.get('rule') or '—'}",
                       f"Mark fiyatı: {px(rec.get('mark_at_update') or rec.get('mark_at_decision'))}",
                       f"Net gerçekleşmemiş PnL: {px(net) + ' USDT' if net is not None else 'hesaplanamadı (masraf verisi eksik)'}"
                       f" · MFE: {f'{mfe:.2f}R' if isinstance(mfe, (int, float)) else '—'}",
                       f"Binance doğrulaması: {ts(rec.get('verified_ms'))} · emir durumu {rec.get('exchange_status') or '—'}"],
                      sym, at, f"{sym} stop {px(rec.get('old_stop'))}→{px(rec.get('new_stop'))}",
                      chart={"stage": "STOP", "symbol": sym, "position_id": rec.get("position_id"),
                             "strategy_id": rec.get("strategy_id"), "at_ms": at,
                             "event": {k: rec.get(k) for k in ("old_stop", "new_stop", "change_kind", "source", "rule")}})]
        if e == "STOP_UPDATE_FAILED":
            if rec.get("stage") == "NOT_SENT":
                return []                    # computed level not placed (would trigger at once): no message, re-evaluated
            # the same failure (position, attempted level, stage, Binance code) is notified once per 30 minutes
            # (a retry loop must not flood Telegram); every attempt stays in the records / UI
            key = f"{rec.get('position_id') or sym}:{rec.get('attempted_stop')}:{rec.get('stage')}:{rec.get('binance_code')}"
            return [N(f"stopf:{key}:{int(at or 0) // 1_800_000}", "stop", m, f"Stop güncellenemedi — {sym} {rec.get('direction') or ''}"
                      .rstrip(),
                      [f"Strateji: {sname(rec.get('strategy_id'))}",
                       f"Denenen stop: {px(rec.get('attempted_stop'))} ({KIND_TR.get(rec.get('change_kind'), rec.get('change_kind') or '—')})",
                       f"Neden: {STAGE_TR.get(rec.get('stage'), rec.get('stage'))} — {str(rec.get('reason') or '')[:160]}"
                       + (f" (Binance kodu {rec.get('binance_code')})" if rec.get("binance_code") is not None else ""),
                       f"Eski stop: {px(rec.get('old_stop'))} · durum {rec.get('old_stop_status') or '—'} (yerinde bırakıldı)"],
                      sym, at)]
        if e == "STOP_UPDATED":
            src = rec.get("source")
            return [N(f"stop:{rec.get('record_id')}", "stop", m,
                      f"{'TAKİP EDEN STOP' if src == 'TRAILING_STOP' else 'STOP'} GÜNCELLENDİ — {sym}",
                      [f"{px(rec.get('old_stop'))} → {px(rec.get('new_stop'))}", f"Kaynak: {src or rec.get('strategy_id') or '—'}",
                       f"Zaman: {ts(at)}"], sym, at)]
        return []
    if et == "execution_warning" and m == "BINANCE_DEMO" and rec.get("code") in (
            "UNPROTECTED_POSITION", "PROTECTION_RESTORED", "OLD_PROTECTIVE_ORDER_STILL_OPEN", "EXIT_NOT_SENT"):
        c = rec.get("code")
        title = {"UNPROTECTED_POSITION": "KORUMASIZ POZİSYON (doğrulanmış stop yok) — yeni girişler durdu",
                 "PROTECTION_RESTORED": "Koruyucu stop yeniden doğrulandı",
                 "OLD_PROTECTIVE_ORDER_STILL_OPEN": "Kapanan pozisyonun eski koruyucu emri hâlâ açık",
                 "EXIT_NOT_SENT": "Kapatma emri gönderilemedi"}[c]
        return [N(f"warn:{rec.get('record_id')}", "stop", m, f"{title} — {sym or ''}".rstrip(" —"),
                  [f"Ayrıntı: {str(rec.get('detail'))[:250]}", f"Zaman: {ts(at)}"], sym, at)]
    if et == "execution_manual_close":
        st = rec.get("status")
        return [N(f"mclose:{rec.get('record_id')}", "manual_close", m, f"MANUEL KAPATMA: {st} — {sym} {rec.get('direction') or ''}".rstrip(),
                  [f"Strateji: {sname(rec.get('strategy_id'))}", f"İsteyen: {rec.get('by') or '—'}",
                   f"Not: {rec.get('note')}" if rec.get("note") else None, f"Zaman: {ts(at)}"], sym, at)]
    if et == "execution_control" and rec.get("control") == "KILL_SWITCH":
        on = rec.get("engaged")
        return [N(f"kill:{rec.get('record_id')}", "kill_switch", m, "KILL-SWITCH ETKİN" if on else "KILL-SWITCH KAPATILDI",
                  [f"Operatör: {rec.get('by') or '—'}", f"Not: {rec.get('note')}" if rec.get("note") else None,
                   f"Etki: {rec.get('effect')}", f"Zaman: {ts(at)}"], None, at)]
    if et == "orchestrator_event" and rec.get("event") == "TRAILING_STOP_ACTIVATED":
        mm = "BINANCE_DEMO" if rec.get("mode") == "BINANCE_DEMO" else m
        return [N(f"tsa:{rec.get('record_id')}", "stop", mm, f"ATR TAKİBİ ETKİN — {sym} (stop henüz değişmedi)",
                  [f"En iyi fiyat {px(rec.get('best_price'))} · aktivasyon {rec.get('activation_r')}R",
                   "Stop yalnızca Binance yeni stopu doğruladığında değişir (ayrı bildirilir)", f"Zaman: {ts(at)}"], sym, at)]
    return out


# ------------------------------------------------------------------ TESTNET demo account records
def classify_testnet(rec) -> list[dict]:
    m = "TESTNET"
    k = rec.get("record_kind")
    if rec.get("mode") == "BINANCE_DEMO":
        # BINANCE DEMO is the primary executor: orders / positions / stops are notified from the Execution Agent
        # records (one message per event); only adapter-level health messages come from here
        if k == "tn_order" and rec.get("step") == "AUTO_CHECK_FAILED":
            return [N(f"tn:{rec.get('record_id')}", "data", "BINANCE_DEMO", "DEMO BAĞLANTI KONTROLÜ BAŞARISIZ",
                      [str(rec.get("detail"))[:300], f"Zaman: {ts(rec.get('at_ms'))}"], None, rec.get("at_ms"))]
        if k == "tn_order" and rec.get("step") == "RECONCILE":
            return [N(f"tn:{rec.get('record_id')}", "position", "BINANCE_DEMO", "YENİDEN BAŞLATMA UZLAŞTIRMASI",
                      [str(rec.get("detail"))[:300], f"Zaman: {ts(rec.get('at_ms'))}"], None, rec.get("at_ms"))]
        return []
    sym = rec.get("symbol")
    at = rec.get("at_ms")
    if k == "tn_order":
        step = rec.get("step")
        resp = rec.get("response") or {}
        if step == "RESPONSE":
            st = resp.get("status") or resp.get("algoStatus")
            word = "EMİR GERÇEKLEŞTİ" if st == "FILLED" else "EMİR DEMO BORSAYA GÖNDERİLDİ VE KABUL EDİLDİ"
            return [N(f"tn:{rec.get('record_id')}", "order", m, f"{word} — {sym}",
                      [f"Durum: {st or '—'} · tür {resp.get('type') or resp.get('orderType') or '—'} · yön {resp.get('side') or '—'}",
                       f"Miktar: {resp.get('executedQty') or resp.get('origQty') or resp.get('quantity') or '—'}"
                       + (f" @ {resp.get('avgPrice')}" if resp.get("avgPrice") not in (None, "0", "0.00") else ""),
                       f"Client ID: {rec.get('client_id') or '—'}", f"Zaman: {ts(at)}"], sym, at)]
        if step in ("REJECTED", "ERROR", "UNKNOWN", "CANCEL_FAILED", "STOP_NOT_MOVED"):
            # identical errors (step, symbol, client id, Binance code) are notified once per 30 minutes
            rk = f"{step}:{sym}:{rec.get('client_id')}:{rec.get('binance_code')}:{int(at or 0) // 1_800_000}"
            return [N(f"tn:{rk}", "stop" if step == "STOP_NOT_MOVED" else "order", m,
                      {"REJECTED": "DEMO EMİR REDDEDİLDİ", "ERROR": "DEMO EMİR HATASI", "UNKNOWN": "DEMO EMİR SONUCU BİLİNMİYOR",
                       "CANCEL_FAILED": "DEMO İPTAL BAŞARISIZ", "STOP_NOT_MOVED": "DEMO STOP TAŞINAMADI"}[step] + (f" — {sym}" if sym else ""),
                      [f"Ayrıntı: {str(rec.get('detail'))[:300]}", f"Zaman: {ts(at)}"], sym, at)]
        if step == "SKIPPED":
            return [N(f"tn:{rec.get('record_id')}", "order", m, f"DEMO EMİR GÖNDERİLMEDİ — {sym}",
                      [f"Engeller: {str(rec.get('detail'))[:300]}", "PAPER akışı etkilenmez", f"Zaman: {ts(at)}"], sym, at)]
        if step == "CANCEL":
            return [N(f"tn:{rec.get('record_id')}", "order", m, f"DEMO EMİR İPTAL EDİLDİ — {sym}",
                      [f"Ayrıntı: {str(rec.get('detail'))[:200]}", f"Zaman: {ts(at)}"], sym, at)]
        if step == "AUTO_CHECK_FAILED":
            return [N(f"tn:{rec.get('record_id')}", "data", m, "DEMO BAĞLANTI KONTROLÜ BAŞARISIZ",
                      [str(rec.get("detail"))[:300], f"Zaman: {ts(at)}"], None, at)]
        return []
    if k == "tn_trade":
        st = rec.get("state")
        if st not in ("OPEN", "CLOSED"):
            return []
        return [N(f"tnt:{rec.get('trade_id')}:{st}", "position", m,
                  f"DEMO POZİSYON {'AÇILDI' if st == 'OPEN' else 'KAPANDI'} — {sym} {rec.get('direction') or ''}".rstrip(),
                  [f"Strateji: {sname(rec.get('strategy_id'))}", f"Giriş ort.: {px(rec.get('entry_avg'))} · stop {px(rec.get('stop'))}",
                   f"Çıkış ort.: {px(rec.get('exit_avg'))} · neden {tr(rec.get('exit_reason'))}" if st == "CLOSED" else None,
                   "TESTNET/DEMO — gerçek bakiye değildir"], sym, at)]
    return []
