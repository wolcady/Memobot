"""İşlem Analizi: trades built ONLY from recorded executions (Execution Agent positions, orders
and fills).  A trade = one position (position_id); partial fills never create a new trade and the
open / close orders of a position are not counted twice.  Strategy signals without fills are never
shown as trades.

BINANCE_DEMO = positions of the Binance Demo execution (the only live execution mode).
PAPER        = archived positions of the former PAPER_REALTIME execution (read-only history; never active).
LIVE         = no live execution exists in Memobot -> always empty, stated explicitly (never invented).
"""
from __future__ import annotations

from data_agent import common as DC

IV = DC.INTERVAL_MS
TF = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
MAX_CANDLES = 2000
PAPER_MODES = ("PAPER_REALTIME",)
DEMO_MODES = ("BINANCE_DEMO",)


def _avg(fills):
    q = sum(f["qty"] for f in fills)
    return (sum(f["qty"] * f["price"] for f in fills) / q) if q else None, q


def build_trades(ex, t, uncertain=None, modes=None):
    """All trades (positions) of the given execution modes with entry/exit fills; nothing is estimated."""
    out = []
    modes = modes or PAPER_MODES
    if ex is None:
        return out
    inconsistent = bool(getattr(ex, "inconsistent", False))
    for p in ex.positions.values():
        if p.get("test_fixture") or p.get("execution_mode") not in modes:
            continue
        ef = sorted([ex.fills[f] for f in p.get("entry_fill_ids") or [] if f in ex.fills], key=lambda f: f["at_ms"])
        xf = sorted([ex.fills[f] for f in p.get("exit_fill_ids") or [] if f in ex.fills], key=lambda f: f["at_ms"])
        e_avg, e_qty = _avg(ef)
        x_avg, x_qty = _avg(xf)
        missing = []
        if len(ef) != len(p.get("entry_fill_ids") or []) or not ef:
            missing.append("ENTRY_FILLS_MISSING")
        if len(xf) != len(p.get("exit_fill_ids") or []):
            missing.append("EXIT_FILLS_MISSING")
        st = p["state"]
        if p.get("archived") and st != "CLOSED":
            status = "ARCHIVED_NOT_ACTIVE"              # old PAPER record: history only, never an active position
        elif inconsistent or uncertain:
            status = "VERIFYING"
        elif missing:
            status = "DATA_MISSING"
        elif st == "CLOSED":
            status = "CLOSED"
        elif st == "CLOSE_PENDING":
            status = "CLOSE_PENDING"
        elif x_qty > 0:
            status = "PARTIAL"
        else:
            status = "OPEN"
        try:
            pn = ex.pnl(p, t)
        except Exception:                                 # noqa: BLE001 - shown as missing, never guessed
            pn = {}
            missing.append("PNL_UNAVAILABLE")
        realized, realized_basis = None, None
        if st == "CLOSED":
            if pn.get("funding_status") == "COMPLETE":
                realized, realized_basis = pn.get("realized_after_funding_usdt"), "ücret + funding sonrası"
            else:
                realized, realized_basis = pn.get("realized_after_fees_usdt"), "ücret sonrası (funding eksik)"
        elif x_qty > 0:
            realized, realized_basis = pn.get("realized_after_fees_usdt"), "kısmi kapanış, ücret sonrası (funding hariç)"
        entry_side = ef[0]["side"] if ef else ("BUY" if p["direction"] == "LONG" else "SELL")
        exit_side = xf[0]["side"] if xf else ("SELL" if p["direction"] == "LONG" else "BUY")
        out.append({
            "trade_id": p["position_id"], "symbol": p["symbol"], "strategy_id": p.get("strategy_id"),
            "direction": p["direction"], "entry_action": entry_side, "exit_action": exit_side,
            "status": status, "position_state": st, "data_missing": missing,
            "entry_ms": ef[0]["at_ms"] if ef else p.get("opened_ms"), "entry_last_fill_ms": ef[-1]["at_ms"] if ef else None,
            "entry_price": e_avg if ef else p.get("avg_entry"), "entry_qty": e_qty if ef else p.get("entry_qty"),
            "exit_ms": (xf[-1]["at_ms"] if xf else None) if st == "CLOSED" else None,
            "exit_first_ms": xf[0]["at_ms"] if xf else None,
            "exit_price": x_avg if xf else None, "exit_qty": x_qty, "open_qty": p.get("qty"),
            "exit_reason": p.get("exit_reason"), "stop": p.get("stop"), "target": p.get("target"),
            "fees_usdt": (pn.get("entry_fees_usdt") or 0) + (pn.get("exit_fees_usdt") or 0) if pn else None,
            "entry_fees_usdt": pn.get("entry_fees_usdt"), "exit_fees_usdt": pn.get("exit_fees_usdt"),
            "funding_usdt": pn.get("funding_usdt"), "funding_status": pn.get("funding_status"),
            "gross_realized_usdt": pn.get("gross_realized_usdt") if (st == "CLOSED" or x_qty > 0) else None,
            "realized_usdt": realized, "realized_basis": realized_basis,
            "unrealized_usdt": pn.get("unrealized_usdt") if st != "CLOSED" else None,
            "candidate_id": p.get("candidate_id"), "execution_mode": p.get("execution_mode"),
            **dict(zip(("levels", "levels_source", "levels_notes"), levels(ex, p))),
            "manual_close": p.get("manual_close"), "trail": trail_view(p),
            "fills": [{"fill_id": f["fill_id"], "role": "ENTRY" if f in ef else "EXIT", "action": f["side"],
                       "order_kind": f.get("order_kind"), "order_id": f.get("order_id"), "at_ms": f["at_ms"],
                       "price": f["price"], "qty": f["qty"], "fee_usdt": f.get("fee_usdt"),
                       "fill_model": f.get("fill_model")} for f in ef + xf],
        })
    return sorted(out, key=lambda x: (x["entry_ms"] or 0, x["trade_id"]))


TRAIL_STATUS_TR = {
    "WAITING_ACTIVATION": "bekliyor: MFE +0,5R'ye ulaşmadı (başabaş koşulu da sağlanmadı)",
    "WAITING_NET_PROFIT": "bekliyor: masraflar sonrası net gerçekleşmemiş PnL henüz > 0 değil",
    "BREAKEVEN_INCOMPLETE": "başabaş hesabı EKSİK (komisyon / funding verisi yok veya USDT değil) — başabaş uygulanmadı",
    "ACTIVE_ATR_UNAVAILABLE": "MFE ≥ 0,5R; ATR hesaplanamadı (yetersiz kapanmış mum), stop değişmedi",
    "HOLD_NO_TICK_IMPROVEMENT": "aday mevcut stopu en az 1 tick iyileştirmiyor — güncelleme yok",
    "WAIT_PRICE_WOULD_TRIGGER": "aday mark fiyatına çok yakın (hemen tetiklenirdi) — mevcut stop korunuyor, sonraki "
                                "fiyatta yeniden değerlendirilecek",
    "TICK_SIZE_UNKNOWN": "fiyat adımı (tickSize) bilinmiyor — stop taşınmadı",
    "PROPOSE": "yeni seviye hesaplandı (Binance doğrulaması ayrı gösterilir)",
    "DISABLED": "kapalı (ayar)", "ERROR_NO_INITIAL_STOP": "uygulanmadı: ilk stop kaydı yok / R = 0",
    # trailing-1 states (older records)
    "ACTIVE": "etkin", "ACTIVE_WAITING_BREAKEVEN": "(eski kural) etkin; aday stop başabaşın altında, stop değişmedi",
    "ACTIVE_CANDIDATE_BEYOND_PRICE": "(eski kural) aday stop son kapanışın ötesinde",
    "ERROR_NO_COST_MODEL": "(eski kural) maliyet modeli yok"}
KIND_TR = {"BREAKEVEN": "başabaş koruması", "ATR_TRAILING": "ATR trailing"}


def trail_view(p):
    """Recorded common trailing-stop state of a position (None = never started for it).  The stages are kept
    apart: computed / sent / verified by Binance / rejected / triggered - only `verified` changed the stop."""
    s = p.get("trail")
    if not s:
        return None
    d = s.get("decision") or {}
    return {"status": s.get("status"), "status_tr": TRAIL_STATUS_TR.get(s.get("status"), s.get("status")),
            "schema": s.get("schema"), "params": s.get("params"), "price_source_tr": s.get("price_source_tr"),
            "trigger_source": s.get("trigger_source"), "initial_stop": s.get("initial_stop"),
            "entry_price": s.get("entry_price"), "entry_qty": s.get("entry_qty"), "r_value": s.get("r_value"),
            "breakeven": s.get("breakeven"), "breakeven_status": s.get("breakeven_status"), "net_upnl": s.get("net_upnl"),
            "mfe_r": s.get("mfe_r"), "best_price": s.get("best_price"), "best_at_ms": s.get("best_at_ms"),
            "last_mark": s.get("last_mark"), "last_mark_ms": s.get("last_mark_ms"),
            "activated": s.get("activated"), "activated_ms": s.get("activated_ms"),
            "activated_best_price": s.get("activated_best_price"), "atr": s.get("atr"), "atr_info": s.get("atr_info"),
            "decision": {**d, "kind_tr": KIND_TR.get(d.get("kind"))} if d else None,
            "stages": s.get("stages"), "pending": s.get("pending"),
            "started_ms": s.get("started_ms"), "started_late": s.get("started_late"), "notes": s.get("notes") or [],
            "updates": s.get("updates") or []}


def levels(ex, p):
    """Stop / target segments in force over time, from RECORDED data only.
    Returns (segments, source, notes).  segment = {from_ms, to_ms (None = until the end), stop, target, why}."""
    end = p.get("closed_ms")
    hist = p.get("level_history")
    notes = []
    if hist:
        segs = []
        for i, h in enumerate(hist):
            nxt = hist[i + 1]["at_ms"] if i + 1 < len(hist) else end
            segs.append({"from_ms": h["at_ms"], "to_ms": nxt, "stop": h["stop"], "target": h["target"], "why": h["why"]})
        return segs, "LEVEL_HISTORY", notes
    # positions recorded before the level history existed: entry order stop + STOP_UPDATED events
    o0 = ex.orders.get(p.get("entry_order_id")) or {}
    start = p.get("opened_ms")
    stop0 = o0.get("stop_price")
    ev = sorted([r for r in getattr(ex, "records", []) if r.get("record_kind") == "position_event"
                 and r.get("event") == "STOP_UPDATED" and r.get("position_id") == p["position_id"]],
                key=lambda r: r["at_ms"])
    if stop0 is None:
        return [], "MISSING", ["ENTRY_STOP_NOT_RECORDED"]
    pts = [(start, stop0, "ENTRY")] + [(r["at_ms"], r["new_stop"], "STOP_UPDATED") for r in ev]
    last_known = pts[-1][1]
    if p.get("stop") is not None and abs(float(p["stop"]) - float(last_known)) > 1e-12:
        notes.append("STOP_CHANGE_TIME_UNKNOWN")         # current stop differs, change time not in memory
        return [], "INCOMPLETE", notes
    segs = []
    for i, (at, stp, why) in enumerate(pts):
        nxt = pts[i + 1][0] if i + 1 < len(pts) else end
        segs.append({"from_ms": at, "to_ms": nxt, "stop": stp, "target": p.get("target"), "why": why})
    if any(o0.get(k) is not None for k in ("target_price",)) or p.get("target_r"):
        notes.append("TARGET_FROM_POSITION_RECORD")
    return segs, "RECONSTRUCTED_FROM_EVENTS", notes


def _overlaps(tr, lo, hi, t):
    a = tr["entry_ms"] or 0
    b = tr["exit_ms"] if tr["exit_ms"] is not None else t
    return a <= hi and b >= lo


def apply_filters(trades, f, t):
    out = []
    for x in trades:
        if f.get("from_ms") is not None and not _overlaps(x, f["from_ms"], f.get("to_ms") or t, t):
            continue
        if f.get("from_ms") is None and f.get("to_ms") is not None and (x["entry_ms"] or 0) > f["to_ms"]:
            continue
        if f.get("strategy_id") and x["strategy_id"] != f["strategy_id"]:
            continue
        if f.get("direction") and x["direction"] != f["direction"]:
            continue
        if f.get("status") == "OPEN" and x["position_state"] == "CLOSED":
            continue
        if f.get("status") == "CLOSED" and x["position_state"] != "CLOSED":
            continue
        out.append(x)
    return out


def summarize(trades):
    closed = [x for x in trades if x["position_state"] == "CLOSED"]
    real = [x["realized_usdt"] for x in closed if x["realized_usdt"] is not None]
    return {"completed": len(closed), "open": sum(1 for x in trades if x["position_state"] != "CLOSED"),
            "long": sum(1 for x in trades if x["direction"] == "LONG"),
            "short": sum(1 for x in trades if x["direction"] == "SHORT"), "total": len(trades),
            "realized_usdt": sum(real) if real else None,
            "realized_missing": len(closed) - len(real),
            "funding_incomplete": sum(1 for x in closed if x["funding_status"] != "COMPLETE")}


def view(ex, q, t, uncertain=None, archive=None):
    mode = (q.get("mode") or "BINANCE_DEMO").upper()
    f = {}
    for k in ("from_ms", "to_ms"):
        if q.get(k):
            try:
                f[k] = int(q[k])
            except ValueError:
                return 400, {"error": f"{k} sayı (ms) olmalı"}
    if q.get("direction") and q["direction"] not in ("LONG", "SHORT"):
        return 400, {"error": "direction LONG veya SHORT olmalı"}
    if q.get("status") and q["status"] not in ("OPEN", "CLOSED"):
        return 400, {"error": "status OPEN veya CLOSED olmalı"}
    f.update({k: q.get(k) or None for k in ("strategy_id", "direction", "status")})
    sym = (q.get("symbol") or "").upper() or None
    base = {"mode": mode, "now_ms": t, "filters": {**f, "symbol": sym}, "timezone_display": "Europe/Istanbul (TSİ)",
            "source": "Yürütme Ajanı kayıtları: positions (position_id), fills (entry_fill_ids / exit_fill_ids), "
                      "orders; PnL Yürütme Ajanı'nın pnl() hesabı",
            "counting": "İşlem = pozisyon kimliği (position_id). Açılış ve kapanış emirleri ile kısmi dolumlar ayrı "
                        "işlem sayılmaz. Tarih aralığı: işlemin açık olduğu süre aralıkla kesişiyorsa dahil."}
    if mode == "LIVE":
        return 200, {**base, "available": False, "trades": [], "pairs": [], "summary": summarize([]),
                     "empty_reason": "Henüz live işlem kaydı yok. Memobot'ta canlı emir yürütme bulunmuyor."}
    if mode not in ("PAPER", "BINANCE_DEMO"):
        return 400, {"error": "mode BINANCE_DEMO, PAPER (arşiv) veya LIVE olmalı"}
    modes = DEMO_MODES
    if mode == "PAPER":                              # PAPER execution is off: read-only archive of old records
        ex, modes = archive, None
        base["archive"] = True
        base["archive_note"] = ("PAPER emir yürütmesi kapatıldı. Bunlar eski PAPER kayıtlarıdır (silinmedi); geçmiş "
                                "olarak gösterilir, aktif pozisyon veya emir değildir.")
        if ex is None:
            return 200, {**base, "available": False, "trades": [], "pairs": [], "summary": summarize([]),
                         "empty_reason": "Eski PAPER işlem kaydı yok."}
    if ex is None:
        return 503, {"error": "Yürütme Ajanı bu süreçte çalışmıyor; işlem kayıtları okunamadı"}
    try:
        page = max(1, int(q.get("page") or 1))
        size = min(500, max(5, int(q.get("page_size") or 50)))
    except ValueError:
        return 400, {"error": "page / page_size sayı olmalı"}
    allt = apply_filters(build_trades(ex, t, None if mode == "PAPER" else uncertain, modes), f, t)
    pairs = []
    for s in sorted({x["symbol"] for x in allt}):
        ts = [x for x in allt if x["symbol"] == s]
        pairs.append({"symbol": s, **summarize(ts)})
    pairs.sort(key=lambda p: (-p["total"], p["symbol"]))
    sel = [x for x in allt if x["symbol"] == sym] if sym else allt
    newest = sorted(sel, key=lambda x: (x["entry_ms"], x["trade_id"]), reverse=True)
    pages = max(1, -(-len(newest) // size))
    page = min(page, pages)
    # list: one page (newest first); chart: every trade of the SELECTED symbol in the range (its own
    # overlays only - other symbols' trades and candles are never loaded for the chart)
    return 200, {**base, "available": True, "pairs": pairs, "summary": summarize(sel),
                 "trades": newest[(page - 1) * size:page * size],
                 "paging": {"page": page, "page_size": size, "pages": pages, "total": len(newest),
                            "order": "giriş zamanı, en yeni önce"},
                 "chart_trades": sorted(sel, key=lambda x: x["entry_ms"]) if sym else [],
                 "verification": {"execution_inconsistent": bool(getattr(ex, "inconsistent", False)),
                                  "execution_state_unknown": uncertain},
                 "strategies": sorted({x["strategy_id"] for x in allt if x["strategy_id"]})}


# ------------------------------------------------------------------------ candles
def aggregate(c15, tf_ms):
    """Complete UTC buckets only (every 15m sub-candle present); incomplete buckets are skipped."""
    if tf_ms == IV:
        return [_c(c) for c in c15], 0
    need = tf_ms // IV
    groups, out, skipped = {}, [], 0
    for c in c15:
        groups.setdefault(c.open_time_ms - c.open_time_ms % tf_ms, []).append(c)
    for k in sorted(groups):
        g = sorted(groups[k], key=lambda c: c.open_time_ms)
        if len(g) != need:
            skipped += 1
            continue
        out.append({"t": k, "o": float(g[0].o), "h": max(float(c.h) for c in g), "l": min(float(c.l) for c in g),
                    "c": float(g[-1].c), "v": sum(float(c.v_base) for c in g), "closed": True})
    return out, skipped


def _c(c):
    return {"t": c.open_time_ms, "o": float(c.o), "h": float(c.h), "l": float(c.l), "c": float(c.c),
            "v": float(c.v_base), "closed": True}


async def candles(storage, rest, q, t):
    sym = (q.get("symbol") or "").upper()
    iv = q.get("interval") or "15m"
    if iv not in TF:
        return 400, {"error": f"mum aralığı {list(TF)} içinden olmalı"}
    try:
        lo, hi = int(q["from_ms"]), int(q.get("to_ms") or t)
    except (KeyError, ValueError):
        return 400, {"error": "from_ms / to_ms gerekli"}
    tf = TF[iv]
    lo, hi = lo - lo % tf, min(hi, t)
    n = (hi - lo) // tf + 1
    if n > MAX_CANDLES:
        bigger = next((k for k, v in TF.items() if (hi - lo) // v + 1 <= MAX_CANDLES), None)
        return 400, {"error": f"seçilen aralık {iv} için çok uzun ({n} mum > {MAX_CANDLES}); "
                              f"{bigger or 'daha kısa tarih aralığı'} seçin", "suggested_interval": bigger}
    body = {"symbol": sym, "interval": iv, "from_ms": lo, "to_ms": hi, "timezone_display": "Europe/Istanbul (TSİ)"}
    if tf % IV == 0 and storage is not None:
        import asyncio
        import time as _t
        a = _t.perf_counter()
        # read in a worker thread through its own SQLite connection: the event loop (live streams,
        # other requests) never waits for a chart query
        c15 = await asyncio.to_thread(storage.load_candles_between, sym, lo, hi + tf)
        from data_agent.metrics import METRICS
        METRICS.timing("chart.candles_db_read", (_t.perf_counter() - a) * 1000)
        rows, skipped = aggregate(c15, tf)
        rows = [r for r in rows if lo <= r["t"] <= hi]
        if rows:
            return 200, {**body, "candles": rows, "skipped_incomplete": skipped,
                         "source": "yerel depo: doğrulanmış kapanmış Binance 15m mumları"
                                   + ("" if tf == IV else f" → {iv} (yalnızca eksiksiz UTC kovaları)")}
    if rest is None:
        return 502, {**body, "error": "mum verisi yok (yerel depo boş, REST istemcisi yok)"}
    from data_agent.rest import klines_weight
    from memobot.market import _err
    try:
        data, _, _, recv = await rest.get("/fapi/v1/klines", {"symbol": sym, "interval": iv, "startTime": lo,
                                                             "endTime": hi + tf - 1, "limit": min(1500, n + 1)},
                                          klines_weight(min(1500, n + 1)))
    except Exception as e:                                # noqa: BLE001
        return 502, {**body, "error": "mum verisi alınamadı: " + _err(e)}
    rows = []
    for r in data if isinstance(data, list) else []:
        try:
            rows.append({"t": int(r[0]), "o": float(r[1]), "h": float(r[2]), "l": float(r[3]), "c": float(r[4]),
                         "v": float(r[5]), "closed": int(r[6]) < recv})
        except (TypeError, ValueError, IndexError):
            return 502, {**body, "error": "mum verisi şeması beklenen gibi değil"}
    return 200, {**body, "candles": rows, "skipped_incomplete": 0, "source": "Binance REST /fapi/v1/klines"}
