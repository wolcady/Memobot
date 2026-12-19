"""Günlük Strateji Analizi (Europe/Istanbul günü).

Amaç kâr/zarar özeti değil, STRATEJİ GELİŞTİRMEDİR: hangi koşulda sinyal üretildi, orkestratör / risk neyi neden
reddetti, işlem neden açıldı / kapandı, stop ve takip eden stop nasıl çalıştı, hangi hipotez test edilmeli.

Kaynaklar (hepsi mevcut kayıtlar; yeni ajan yok, hiçbir şey değiştirilmez):
  * orkestratör `run` kayıtları  - her stratejinin ham sonucu + koşullar, koordinatör seçimi / çakışma, risk kararı, sonuç
  * `decision_snapshot`          - karar anındaki sinyal puanı, haber ve veri kalitesi (sonradan değişmez)
  * Binance Demo işlem defteri   - uzlaştırılmış fill / komisyon / funding / net PnL / risk / R / işlem puanı
  * Binance Demo işlem kayıtları - ilk stop, takip eden stop değişikliklerinin zaman çizelgesi
  * yerel 15m mumlar             - MFE / MAE (yalnızca mumlar kapsıyorsa; yoksa üretilmez)
Eksik kayıt -> alan N/A; puan, gerekçe veya metrik uydurulmaz.
"""
from __future__ import annotations

import json
import math
import statistics
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone

from . import eod_snapshot as ES
from . import signal_diag as SD

DAY_MS = 86_400_000
IV15 = 900_000
LABELS = ("KORU", "GÖZLEMLE", "BACKTEST_HİPOTEZİ", "RAFA_KALDIRMA_ADAYI", "YENİ_STRATEJİ_HİPOTEZİ")
LABEL_TR = {"KORU": "Mevcut ayarlarla izlemeye devam et", "GÖZLEMLE": "Örneklem veya veri kalitesi yetersiz",
            "BACKTEST_HİPOTEZİ": "Belirli bir değişikliği çevrimdışı test et",
            "RAFA_KALDIRMA_ADAYI": "Kullanıcı incelemesine sunulur; otomatik durdurma YAPILMAZ",
            "YENİ_STRATEJİ_HİPOTEZİ": "Araştırma ve test gerektiren fikir; kanıtlanmış veya kârlı değildir"}
CLOSE_TR = {"BOT": "strateji / bot çıkışı", "MEMOBOT_MANUAL": "arayüzden manuel kapatma",
            "BINANCE_MANUAL": "Binance'ten manuel kapatma", "STOP_LOSS": "stop (ilk veya takip eden)",
            "TAKE_PROFIT": "hedef", "LIQUIDATION": "tasfiye", "ADL": "ADL", "SETTLEMENT": "uzlaşma",
            "DELIVERY": "teslim", "BINANCE_OTHER": "borsa kaynaklı (diğer)", "UNKNOWN": "bilinmiyor", None: "bilinmiyor"}


def tz():
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo("Europe/Istanbul"), "Europe/Istanbul"
    except Exception:                                      # noqa: BLE001 - tzdata missing: Türkiye is UTC+3 all year
        return timezone(timedelta(hours=3)), "UTC+03:00 (tzdata yok; Türkiye 2016'dan beri sabit UTC+3)"


def day_bounds(d: date) -> tuple[int, int]:
    z, _ = tz()
    a = datetime(d.year, d.month, d.day, tzinfo=z)
    return int(a.timestamp() * 1000), int((a + timedelta(days=1)).timestamp() * 1000)


def local_day(t_ms: int) -> date:
    z, _ = tz()
    return datetime.fromtimestamp(t_ms / 1000, tz=z).date()


def fmt_ts(t_ms):
    if t_ms is None:
        return "N/A"
    z, _ = tz()
    return datetime.fromtimestamp(t_ms / 1000, tz=z).strftime("%Y-%m-%d %H:%M")


def _n(x, d=2):
    if x is None:
        return "N/A"
    if isinstance(x, str):
        return x
    return f"{x:,.{d}f}".replace(",", "_").replace(".", ",").replace("_", ".")


# ------------------------------------------------------------------------------------------------ collection
def orchestrator_records(store, from_ms, to_ms):
    """Runs with at least one strategy signal in the window + decision snapshots.  Run records are read through
    the (kind, at_ms) index; rows written before the index column existed (at_ms NULL, until the one-time
    background fill finishes) are read with the old JSON filter.  Same window either way: the decision time
    (bar close) inside the day."""
    if store is None or getattr(store, "db", None) is None:
        return None, None
    sig = "(json_extract(body,'$.counts.raw_candidates')>0 OR json_extract(body,'$.counts.raw_signals_ignored')>0)"
    rq = store.read_query if hasattr(store, "read_query") else None
    q1 = (f"SELECT body FROM records WHERE kind='run' AND at_ms>=? AND at_ms<? AND {sig} "
          f"UNION ALL SELECT body FROM records WHERE kind='run' AND at_ms IS NULL AND {sig} "
          "AND json_extract(body,'$.bar_open_ms')>=? AND json_extract(body,'$.bar_open_ms')<?")
    a1 = (from_ms, to_ms, from_ms - IV15, to_ms - IV15)
    q2 = "SELECT body FROM records WHERE kind='decision_snapshot' AND at_ms>=? AND at_ms<?"
    if rq is not None:
        runs = [json.loads(b) for (b,) in rq(q1, a1)]
        snaps = [json.loads(b) for (b,) in rq(q2, (from_ms, to_ms))]
    else:
        with store._lock:
            runs = [json.loads(b) for (b,) in store.db.execute(q1, a1)]
            snaps = [json.loads(b) for (b,) in store.db.execute(q2, (from_ms, to_ms))]
    return runs, snaps


def demo_trades(link):
    tn = getattr(link, "testnet", None) if link is not None else None
    for _ in range(3):
        try:
            return dict(getattr(tn, "trades", None) or {})
        except RuntimeError:
            continue
    return {}


def stop_updated_events(ctx, from_ms, to_ms):
    """STOP_UPDATED position events [from_ms, to_ms) from the execution store (all runs).  They are NOT in the
    orchestrator store (only a thin EXECUTION_EVENT without change_kind / cost fields is).  None = store not
    reachable from the report context (-> breakeven section UNRATED, never 'no events')."""
    ex = getattr(getattr(ctx, "orchestrator", None), "execution", None)
    store = getattr(ex, "store", None)
    db = getattr(store, "db", None)
    if db is None:
        return None
    try:
        with store._lock:
            rows = db.execute("SELECT body FROM records WHERE kind='position_event' AND at_ms>=? AND at_ms<? "
                              "AND json_extract(body,'$.event')='STOP_UPDATED' ORDER BY at_ms", (from_ms, to_ms)).fetchall()
        return [json.loads(b) for (b,) in rows]
    except Exception:                                     # noqa: BLE001 - unreadable store: UNRATED, not empty
        return None


BE_KINDS = ("BREAKEVEN", "PROFIT_LOCK")


def breakeven_summary(events, cycles, from_ms, to_ms) -> dict:
    """OPT-004 T12: cost-adjusted break-even / profit-lock stop moves of the day (STOP_UPDATED events) joined to ledger
    cycles (event position_id == cycle position_id, or event bot_trade_id == cycle bot_trade_id).  `events` may reach
    back before the day (a cycle closed today can have been moved earlier); moves are counted inside the day only.
    Missing data -> UNRATED + reason (NO_BE_EVENTS / BE_EVENT_NOT_LINKED / NET_INCOMPLETE / EVENT_STORE_UNAVAILABLE),
    never 0.  BE-exit = ledger cycle closed by a stop whose LAST stop move was BREAKEVEN / PROFIT_LOCK; the estimate for
    a break-even exit is net ~0 (>= 0 with a protective buffer), the gap is realised net - 0."""
    out = {"status": "UNRATED", "reasons": [], "be_moves": None, "by_kind": {}, "fee_rate_sources": {},
           "incomplete_reasons": {}, "linked_n": 0, "unlinked_n": 0, "be_exits": {"n": 0, "net_complete_n": 0,
           "net_incomplete_n": 0, "net_pnl_usdt": None, "gap_to_estimate_usdt": None, "estimate_net_usdt": 0.0, "rows": []}}
    if events is None:
        out["reasons"] = ["EVENT_STORE_UNAVAILABLE"]
        return out
    ev = sorted((e for e in events if e.get("event") == "STOP_UPDATED"), key=lambda e: e.get("at_ms") or 0)
    day = [e for e in ev if e.get("change_kind") in BE_KINDS and from_ms <= (e.get("at_ms") or 0) < to_ms]
    if not day:
        out["be_moves"] = 0
        out["reasons"] = ["NO_BE_EVENTS"]
        return out
    out["be_moves"] = len(day)
    out["by_kind"] = dict(Counter(e["change_kind"] for e in day))
    out["fee_rate_sources"] = dict(Counter(e.get("fee_rate_source") or "UNKNOWN" for e in day))
    inc = Counter()
    for e in day:
        s = e.get("breakeven_status")
        if isinstance(s, str) and s.startswith("INCOMPLETE"):
            for r in (s.partition(":")[2].split(",") or ["INCOMPLETE"]):
                inc[r or "INCOMPLETE"] += 1
    out["incomplete_reasons"] = dict(inc)
    by_pid = {c.get("position_id"): c for c in cycles if c.get("position_id")}
    by_tid = {c.get("bot_trade_id"): c for c in cycles if c.get("bot_trade_id")}

    def cyc(e):
        return by_pid.get(e.get("position_id")) or by_tid.get(e.get("bot_trade_id"))
    out["linked_n"] = sum(1 for e in day if cyc(e) is not None)
    out["unlinked_n"] = len(day) - out["linked_n"]
    if out["linked_n"] == 0:
        out["reasons"] = ["BE_EVENT_NOT_LINKED"]
        return out
    last = {}
    for e in ev:                                          # last stop move per position, any kind
        last[e.get("position_id") or e.get("bot_trade_id")] = e
    rows, seen = [], set()
    for e in last.values():
        c = cyc(e)
        if c is None or e.get("change_kind") not in BE_KINDS or c.get("status") != "CLOSED" or c.get("close_source") != "STOP_LOSS" \
                or not (from_ms <= (c.get("closed_ms") or 0) < to_ms) or c.get("cycle_id") in seen:
            continue
        seen.add(c.get("cycle_id"))
        ok = c.get("reconciliation") == "COMPLETE" and c.get("net_pnl_usdt") is not None
        rows.append({"cycle_id": c.get("cycle_id"), "symbol": c.get("symbol"), "kind": e["change_kind"],
                     "new_stop": e.get("new_stop"), "net_pnl_usdt": c["net_pnl_usdt"] if ok else None, "net_complete": ok})
    x = out["be_exits"]
    x["rows"], x["n"] = rows, len(rows)
    comp = [r for r in rows if r["net_complete"]]
    x["net_complete_n"], x["net_incomplete_n"] = len(comp), len(rows) - len(comp)
    if comp:
        x["net_pnl_usdt"] = sum(r["net_pnl_usdt"] for r in comp)
        x["gap_to_estimate_usdt"] = x["net_pnl_usdt"] - x["estimate_net_usdt"] * len(comp)
    if rows and not comp:
        out["reasons"] = ["NET_INCOMPLETE"]
        return out
    out["status"] = "OK"
    if x["net_incomplete_n"]:
        out["reasons"] = ["NET_INCOMPLETE_PARTIAL"]
    return out


def _be_lines(r) -> list:
    if not r:
        return []
    L = ["### Maliyet dahil başabaş", ""]
    if r["be_moves"] is None or r["status"] == "UNRATED" and not r["be_moves"]:
        return L + [f"UNRATED — {', '.join(r['reasons'])}. Eksik veri sıfır sayılmadı.", ""]
    L.append(f"Başabaş / kâr kilidi stop taşıma: {r['be_moves']} ({r['by_kind'] or '—'}) · komisyon oranı kaynağı: "
             f"{r['fee_rate_sources'] or '—'} · Cycle'a bağlı {r['linked_n']} / bağlanmayan {r['unlinked_n']}")
    L.append("Başabaş INCOMPLETE nedenleri: " + (", ".join(f"{k} ×{v}" for k, v in r["incomplete_reasons"].items()) or "yok"))
    if r["status"] == "UNRATED":
        L.append(f"Başabaş çıkışı net PnL: UNRATED — {', '.join(r['reasons'])}")
    else:
        x = r["be_exits"]
        L.append(f"Başabaş çıkışları: {x['n']} (net tam {x['net_complete_n']}, eksik {x['net_incomplete_n']}) · net PnL "
                 f"{_n(x['net_pnl_usdt'])} · tahmine (net≈0) fark {_n(x['gap_to_estimate_usdt'])}"
                 + (f" · {', '.join(r['reasons'])}" if r["reasons"] else ""))
    return L + [""]


HIGH_MFE_R = 1.0              # OPT-004 T13: report label only ("MFE reached 1R"); no setting or decision is bound to it
TRAIL_KINDS = ("ATR_TRAILING", "PROFIT_LOCK")
STOP_EXITS = ("STOP", "TRAILING_STOP")


def _dist(vals) -> dict:
    from binance_link.protection_metrics import _pct
    s = sorted(vals)
    r = lambda x: None if x is None else round(x, 4)           # noqa: E731
    return {"n": len(s), "median": r(_pct(s, 0.5)), "p25": r(_pct(s, 0.25)), "p75": r(_pct(s, 0.75))}


def profit_protection(rows, events) -> dict:
    """OPT-004 T13: profit-protection MEASUREMENTS on closed trade rows (trade_row dicts).  No result claim.
    Trailing exit = exit_reason TRAILING_STOP (path EXIT_REASON) OR a stop exit whose LAST STOP_UPDATED change_kind is
    ATR_TRAILING / PROFIT_LOCK (path LAST_STOP_KIND); the two paths are counted separately (+ overlap).
    (a) trailing exits with MFE >= HIGH_MFE_R (label only) whose COMPLETE net is < 0.
    (b) capture = r_multiple / mfe_r and giveback = (mfe_r - r_multiple) / mfe_r, only when mfe_r > 0.
    MFE = trade_row()["excursion"]["mfe_r"] (15m candle highs / lows, coarse); cross-checked against the STOP_UPDATED
    trail_update.best_price when both exist.  Missing data -> counted UNRATED reason, never 0."""
    by_pid, by_tid = {}, {}
    for e in sorted((e for e in (events or []) if e.get("event") == "STOP_UPDATED"), key=lambda e: e.get("at_ms") or 0):
        if e.get("position_id"):
            by_pid[e["position_id"]] = e
        if e.get("bot_trade_id"):
            by_tid[e["bot_trade_id"]] = e
    unr, caps, gives, neg, xdiff = Counter(), [], [], [], []
    n_closed = n_trail = n_p1 = n_p2 = n_both = hi_n = 0
    trail_rows = []
    for r in rows or []:
        if r.get("status") not in (None, "CLOSED") or r.get("origin") not in (None, "BOT"):
            continue
        n_closed += 1
        p1 = r.get("exit_reason_bot") == "TRAILING_STOP"
        le = max((x for x in (by_pid.get(r.get("position_id")), by_tid.get(r.get("bot_trade_id"))) if x),
                 key=lambda x: x.get("at_ms") or 0, default=None)
        stop_exit = r.get("close_source") == "STOP_LOSS" or r.get("exit_reason_bot") in STOP_EXITS
        p2 = bool(le and le.get("change_kind") in TRAIL_KINDS and stop_exit)
        if not (p1 or p2):
            continue
        n_trail += 1
        trail_rows.append(r)
        n_p1, n_p2, n_both = n_p1 + p1, n_p2 + p2, n_both + (p1 and p2)
        mfe = (r.get("excursion") or {}).get("mfe_r")
        if mfe is None:
            unr["MFE_UNAVAILABLE"] += 1
            continue
        bp = ((le or {}).get("trail_update") or {}).get("best_price")
        re_, st_ = r.get("risk_entry"), r.get("initial_stop")
        if bp is not None and re_ is not None and st_ is not None and re_ != st_:
            fav = (bp - re_) if r.get("direction") == "LONG" else (re_ - bp)
            xdiff.append(abs(fav / abs(re_ - st_) - mfe))
        # (a) net-negative after a high MFE
        if mfe >= HIGH_MFE_R:
            hi_n += 1
            net = r.get("net_pnl_usdt")
            if r.get("reconciliation") != "COMPLETE" or net is None:
                unr["NET_INCOMPLETE"] += 1
            elif net < 0:
                neg.append({"cycle_id": r.get("cycle_id"), "symbol": r.get("symbol"), "direction": r.get("direction"),
                            "mfe_r": mfe, "r_multiple": r.get("r_multiple"), "net_pnl_usdt": net,
                            "paths": [k for k, v in (("EXIT_REASON", p1), ("LAST_STOP_KIND", p2)) if v]})
        # (b) capture / giveback
        rm = r.get("r_multiple")
        if rm is None:
            unr["R_MULTIPLE_MISSING"] += 1
        elif mfe <= 0:
            unr["MFE_NOT_POSITIVE"] += 1
        else:
            caps.append(rm / mfe)
            gives.append((mfe - rm) / mfe)
    reasons = dict(unr)
    top = []
    if n_trail == 0:
        top.append("NO_TRAILING_EXITS")
    if events is None:
        top.append("EVENT_STORE_UNAVAILABLE")
    evaluated = hi_n - unr["NET_INCOMPLETE"] + len(caps)
    return {"status": "OK" if (n_trail and evaluated) else "UNRATED", "reasons": top + sorted(reasons),
            "unrated_reasons": reasons, "measurement": True, "high_mfe_r": HIGH_MFE_R,
            "high_mfe_note": "yalnızca rapor etiketi; hiçbir karar / ayar buna bağlı değil",
            "closed_n": n_closed, "trailing_exits": {"n": n_trail, "exit_reason_n": n_p1, "last_stop_kind_n": n_p2,
                                                      "both_n": n_both},
            "high_mfe_n": hi_n,
            "net_negative_after_high_mfe": {"n": len(neg), "exit_reason_n": sum("EXIT_REASON" in x["paths"] for x in neg),
                                            "last_stop_kind_n": sum("LAST_STOP_KIND" in x["paths"] for x in neg),
                                            "both_n": sum(len(x["paths"]) == 2 for x in neg), "rows": neg[:20]},
            "capture": _dist(caps), "giveback": _dist(gives),
            "in_trade": _pp_in_trade(trail_rows),
            "mfe_cross_check": {"n": len(xdiff), "max_abs_diff_r": round(max(xdiff), 4) if xdiff else None,
                                "note": "STOP_UPDATED best_price ile mum tabanlı MFE (bilgi amaçlı; mum içi sıra bilinmez)"}}


def _pp_in_trade(rows) -> dict:
    """OPT-004 T11 sub-block of profit_protection: the same trailing-exit rows measured with the IN-TRADE excursion
    (exposure window, point value = conservative lower bound).  capture / giveback use gross USDT-R; the high-MFE net
    count uses the NET path and only when it is complete.  Missing data is a counted reason, never 0."""
    unr, caps, gives, neg, hi_n = Counter(), [], [], 0, 0
    for r in rows:
        e = r.get("excursion_in_trade")
        if not e or e.get("status") == "UNRATED":
            unr[e["reasons"][0] if e and e.get("reasons") else "EXCURSION_NOT_COMPUTED"] += 1
            continue
        if e.get("capture") is None:
            unr[e.get("capture_unrated") or "CAPTURE_NOT_COMPUTED"] += 1
        else:
            caps.append(e["capture"])
            gives.append(e["giveback"])
        mfe = e.get("mfe_r_lo")                                 # proven value: a label threshold is never met by an upper bound
        if mfe is not None and mfe >= HIGH_MFE_R:
            hi_n += 1
            nt = e.get("net") or {}
            if nt.get("status") != "OK":
                unr["NET_INCOMPLETE"] += 1
            elif (nt.get("net_realized_usdt") or 0) < 0:
                neg += 1
    return {"status": "OK" if (caps or hi_n) else "UNRATED", "n": len(rows), "capture": _dist(caps), "giveback": _dist(gives),
            "high_mfe_n": hi_n, "net_negative_after_high_mfe_n": neg, "unrated_reasons": dict(unr),
            "basis": "kapanan işlemde pozisyon açıkken (ilk dolum → son çıkış dolumu) 15m kontrat-son-fiyat; alt sınır"}


def excursion_summary(rows) -> dict:
    """OPT-004 T11: OK / PARTIAL / UNRATED counts + gross / net distributions (existing _dist) of the in-trade excursion.
    Point value = conservative lower bound; UNRATED reasons counted, never 0."""
    cnt, prec, unr = Counter(), Counter(), Counter()
    g = {"mfe_r": [], "mae_r": []}
    gu = {"mfe_usdt": [], "mae_usdt": []}
    n = {"mfe_usdt": [], "mae_usdt": [], "mfe_r": [], "mae_r": []}
    for r in rows or []:
        if r.get("status") not in (None, "CLOSED"):
            continue
        e = r.get("excursion_in_trade")
        if not e:
            cnt["UNRATED"] += 1
            unr["EXCURSION_NOT_COMPUTED"] += 1
            continue
        cnt[e.get("status") or "UNRATED"] += 1
        for rs in e.get("reasons") or []:
            unr[rs] += 1
        if e.get("status") == "UNRATED":
            continue
        prec[e.get("precision")] += 1
        for k in g:
            if e.get(k) is not None:
                g[k].append(e[k])
        gg, nn = e.get("gross") or {}, e.get("net") or {}
        for k in gu:
            if gg.get(k) is not None:
                gu[k].append(gg[k])
        if nn.get("status") == "OK":
            for k in n:
                if nn.get(k) is not None:
                    n[k].append(nn[k])
    return {"counts": {"OK": cnt["OK"], "PARTIAL": cnt["PARTIAL"], "UNRATED": cnt["UNRATED"]}, "precision": dict(prec),
            "unrated_reasons": dict(unr),
            "per_unit_r": {k: _dist(v) for k, v in g.items()},
            "gross": {k: _dist(v) for k, v in gu.items()},
            "net": {k: _dist(v) for k, v in n.items()},
            "note": "Nokta değer = muhafazakâr alt sınır (kanıtlanmış fiyatlar); sınır aralığı işlem satırında. Mum içi sıra bilinmez."}


def _exc_lines(x) -> list:
    if not x:
        return []
    L = ["### İşlem içi MFE/MAE", "",
         "Pozisyon açıkken (ilk dolum → son çıkış dolumu) 15m kontrat-son-fiyat mumları; nokta değer muhafazakâr alt sınırdır "
         "(mum içi sıra bilinmez, sınır mumları kesin sayılmaz). Eski MFE/MAE tablosu ayrıca aynen durur.", ""]
    for lab, k in (("Gün", "day"), ("Son 30 gün", "last30")):
        s = x.get(k)
        if not s:
            continue
        c = s["counts"]
        L.append(f"**{lab}** — OK {c['OK']} · PARTIAL (net eksik) {c['PARTIAL']} · UNRATED {c['UNRATED']}"
                 + (" · duyarlılık: " + ", ".join(f"{a} ×{b}" for a, b in sorted(s["precision"].items(), key=str)) if s["precision"] else ""))
        pu, gr, nt = s["per_unit_r"], s["gross"], s["net"]
        L.append(f"- Birim R (MFE / MAE): n={pu['mfe_r']['n']} · MFE medyan {_n(pu['mfe_r']['median'])} (P25 {_n(pu['mfe_r']['p25'])} · "
                 f"P75 {_n(pu['mfe_r']['p75'])}) · MAE medyan {_n(pu['mae_r']['median'])}")
        L.append(f"- Brüt USDT: MFE medyan {_n(gr['mfe_usdt']['median'])} · MAE medyan {_n(gr['mae_usdt']['median'])} (n={gr['mfe_usdt']['n']})")
        L.append(f"- Net USDT (komisyon + funding sonrası, yalnız tam uzlaşmış): MFE medyan {_n(nt['mfe_usdt']['median'])} · "
                 f"MAE medyan {_n(nt['mae_usdt']['median'])} (n={nt['mfe_usdt']['n']})")
        if s["unrated_reasons"]:
            L.append("- Nedenler (işlem sayısı): " + ", ".join(f"{a} ×{b}" for a, b in sorted(s["unrated_reasons"].items())))
        L.append("")
    return L


def _pp_lines(p) -> list:
    if not p:
        return []
    L = ["### Kâr koruma", ""]
    if p.get("error"):
        return L + [f"Hesaplanamadı: {p['error']}", ""]
    sf = p.get("stop_fill") or {}

    def blk(lab, x):
        te, nn = x["trailing_exits"], x["net_negative_after_high_mfe"]
        out = [f"**{lab}** — kapanan bot işlemi {x['closed_n']} · trailing çıkışı {te['n']} "
               f"(çıkış nedeni TRAILING_STOP {te['exit_reason_n']} · son stop değişimi ATR_TRAILING/PROFIT_LOCK "
               f"{te['last_stop_kind_n']} · ikisi birden {te['both_n']})"]
        if x["status"] == "UNRATED":
            out.append(f"- UNRATED — {', '.join(x['reasons']) or '—'}. Eksik veri sıfır sayılmadı.")
        else:
            c, g = x["capture"], x["giveback"]
            out.append(f"- MFE ≥ {x['high_mfe_r']}R (yalnızca etiket) olan trailing çıkışı {x['high_mfe_n']}; bunlardan net TAM ve "
                       f"< 0: {nn['n']} (nedene göre {nn['exit_reason_n']} · son stop türüne göre {nn['last_stop_kind_n']} · "
                       f"ikisi {nn['both_n']})")
            out.append(f"- Yakalama (R / MFE): n={c['n']} medyan {_n(c['median'])} · P25 {_n(c['p25'])} · P75 {_n(c['p75'])} · "
                       f"geri verme: medyan {_n(g['median'])} · P25 {_n(g['p25'])} · P75 {_n(g['p75'])}")
            if x["unrated_reasons"]:
                out.append("- UNRATED nedenleri (işlem sayısı): " + ", ".join(f"{k} ×{v}" for k, v in sorted(x["unrated_reasons"].items())))
            if x["reasons"] and x["reasons"] != sorted(x["unrated_reasons"]):
                out.append("- Notlar: " + ", ".join(x["reasons"]))
        return out

    for lab, k in (("Gün", "day"), ("Son 30 gün", "last30")):
        if p.get(k):
            L += blk(lab, p[k])
            L.append("")
    L.append("Stop dolum kayması (bps, + = pozisyon aleyhine; kayıtlı `exit_slippage_bps`, yeniden hesaplanmadı):")
    for lab, k in (("Gün", "day"), ("Son 30 gün", "last30")):
        s = sf.get(k)
        if not s:
            continue
        if s.get("status") == "UNRATED":
            L.append(f"- {lab}: UNRATED — {', '.join(s['reasons'])} (stop çıkışı {s['stop_exits']})")
        else:
            L.append(f"- {lab}: n={s['n']} · medyan {_n(s['median_bps'])} · P90 {_n(s['p90_bps'])} · en kötü {_n(s['worst_bps'])} · "
                     f"aleyhte {s['adverse_n']}" + (f" · UNRATED {s['unrated_n']} ({', '.join(f'{a} ×{b}' for a, b in s['unrated_reasons'].items())})"
                                                  if s["unrated_n"] else "")
                     + (" · sembol: " + "; ".join(f"{t['symbol']} en kötü {_n(t['worst_bps'])} (n={t['n']})" for t in s["by_symbol_top"][:3])
                        if s["by_symbol_top"] else ""))
    L += ["", "_Bunlar geçmiş işlemlerin ölçümleridir; gelecek sonuç veya kârlılık iddiası değildir._", ""]
    return L


def _pp_build(closed_rows, rows30, events, trades, from_ms, to_ms) -> dict:
    out = {}
    try:
        out["day"] = profit_protection(closed_rows, events)
        out["last30"] = profit_protection(rows30, events)
    except Exception as e:                                       # noqa: BLE001 - a report section never breaks the report
        return {"error": f"{type(e).__name__}: {e}"[:200]}
    try:
        from binance_link import protection_metrics as PM
        out["stop_fill"] = {"day": PM.stop_fill_report(trades, from_ms, to_ms),
                            "last30": PM.stop_fill_report(trades, to_ms - 30 * DAY_MS, to_ms)}
    except Exception as e:                                       # noqa: BLE001
        out["stop_fill"] = {"error": f"{type(e).__name__}: {e}"[:200]}
    return out


def _regime_build(snaps, closed, snaps30) -> dict:
    try:
        return regime_summary(snaps, closed, snaps30)
    except Exception as e:                                       # noqa: BLE001
        return {"status": "UNRATED", "reasons": ["NOT_RECORDED"], "error": f"{type(e).__name__}: {e}"[:200],
                "decisions": {"n": 0, "by_market_regime": {}, "by_volatility_regime": {}, "unrated_reasons": {}},
                "closed_trades": {"n": 0, "by_market_regime": {}, "by_volatility_regime": {}, "unrated_reasons": {}}}


def regime_summary(snaps, cycles, lookup=None) -> dict:
    """OPT-004 T15 / H01: decisions per ADAPTIVE regime (decision snapshots of the period) and closed trades per regime
    (n only - no result per regime).  A snapshot without the field is NOT_RECORDED; mode OFF -> H01_MODE_OFF; too
    little history -> INSUFFICIENT_HISTORY; none of these is counted as a regime.  `cycles` = closed cycles of the
    period; their regime comes from the snapshot with the same signal_id (`lookup`: wider snapshot list, e.g. 30 days)."""
    def reg(sn):
        ar = sn.get("adaptive_regime") if hasattr(sn, "get") else None
        if not isinstance(ar, dict) or not ar:
            return None, "NOT_RECORDED"
        if ar.get("status") == "OK" and ar.get("market_regime"):
            return ar, None
        rs = list(ar.get("reasons") or [])
        if ar.get("status") == "NOT_RECORDED" and not rs:
            return None, "NOT_RECORDED"
        return None, (rs[0] if rs else str(ar.get("status") or "NOT_RECORDED"))
    out = {"measurement": True, "decisions": {"n": 0, "by_market_regime": {}, "by_volatility_regime": {}, "unrated_reasons": {}},
           "closed_trades": {"n": 0, "by_market_regime": {}, "by_volatility_regime": {}, "unrated_reasons": {}}}
    if snaps is None:
        return {**out, "status": "UNRATED", "reasons": ["NOT_RECORDED"]}
    seen = set()

    def add(sec, ar, why):
        sec["n"] += 1
        if ar is None:
            sec["unrated_reasons"][why] = sec["unrated_reasons"].get(why, 0) + 1
            return
        for key, fld in (("by_market_regime", "market_regime"), ("by_volatility_regime", "volatility_regime")):
            v = ar.get(fld) or "UNKNOWN"
            sec[key][v] = sec[key].get(v, 0) + 1
    for sn in snaps:
        sid = _snap_sid(sn)
        if sid is not None and sid in seen:
            continue
        seen.add(sid)
        add(out["decisions"], *reg(sn))
    by_sid = {}
    for sn in list(lookup if lookup is not None else snaps) or []:
        if hasattr(sn, "get") and _snap_sid(sn) is not None:
            by_sid.setdefault(_snap_sid(sn), sn)
    for c in cycles or []:
        if c.get("origin") not in (None, "BOT") or c.get("status") != "CLOSED":
            continue
        sn = by_sid.get(c.get("signal_id")) if c.get("signal_id") else None
        add(out["closed_trades"], *(reg(sn) if sn is not None else (None, "NOT_RECORDED")))
    d = out["decisions"]
    rated = d["n"] - sum(d["unrated_reasons"].values())
    out["status"] = "OK" if rated else "UNRATED"
    out["reasons"] = sorted(set(d["unrated_reasons"]) | set(out["closed_trades"]["unrated_reasons"]))
    if d["n"] == 0:
        out["reasons"] = sorted(set(["NOT_RECORDED"] + out["reasons"]))
    return out


def _regime_lines(r) -> list:
    if not r:
        return []
    d, t = r["decisions"], r["closed_trades"]
    L = ["### Adaptif rejim (H01, yalnızca gözlem)", "",
         f"Durum: {r['status']}" + (f" ({', '.join(r['reasons'])})" if r.get("reasons") else "") +
         f" · karar kaydı {d['n']} · kapanan işlem {t['n']}"]
    L.append("Karar sayısı — piyasa rejimi: " + (", ".join(f"{k} {v}" for k, v in sorted(d["by_market_regime"].items())) or "—") +
             " · volatilite: " + (", ".join(f"{k} {v}" for k, v in sorted(d["by_volatility_regime"].items())) or "—"))
    L.append("Kapanan işlem sayısı — piyasa rejimi: " + (", ".join(f"{k} {v}" for k, v in sorted(t["by_market_regime"].items())) or "—"))
    for lab, s in (("Karar", d), ("İşlem", t)):
        if s["unrated_reasons"]:
            L.append(f"{lab} UNRATED nedenleri: " + ", ".join(f"{k} ×{v}" for k, v in sorted(s["unrated_reasons"].items())))
    L += ["Yalnızca sayım; rejim puana, kapıya veya stratejiye bağlı değil, rejim bazında sonuç iddiası yok.", ""]
    return L


def stop_timeline(tr: dict | None) -> list[dict] | None:
    if not tr:
        return None
    rows = []
    for x in list(tr.get("stop_history") or []) + ([tr["stop"]] if tr.get("stop") else []):
        # OPT-003 A1: verified_ms of older records was overwritten by the 60 s re-check -> first confirmation if
        # recorded, else the exchange acceptance time (never the last re-check)
        at = x.get("first_verified_ms") or (x.get("verified_ms") if x.get("last_verified_ms") else None) or \
            x.get("accepted_ms") or x.get("verified_ms") or x.get("created_ms")
        rows.append({"at_ms": at, "price": x.get("price"), "version": x.get("version"),
                     "source": x.get("source") or ("INITIAL" if (x.get("version") or 1) <= 1 else None),
                     "kind": (x.get("meta") or {}).get("kind"), "status": x.get("status")})
    rows.sort(key=lambda r: (r["version"] or 0, r["at_ms"] or 0))
    return rows


def mfe_mae(c: dict, candles: list | None):
    """MFE / MAE in R from 15m candle highs / lows between entry and exit.  Coarse: the order inside a candle is
    unknown.  None when the candles do not cover the whole holding period or risk / entry is unknown."""
    rb = c.get("risk_basis") or {}
    entry, stop = rb.get("entry"), rb.get("initial_stop")
    o, x = c.get("opened_ms"), c.get("closed_ms")
    if not candles or entry is None or stop is None or o is None or x is None or entry == stop:
        return None
    r = abs(entry - stop)
    bars = [b for b in candles if b[0] + IV15 > o and b[0] <= x]
    if not bars or bars[0][0] > o or bars[-1][0] + IV15 < x:
        return None
    hi, lo = max(b[1] for b in bars), min(b[2] for b in bars)
    if c.get("direction") == "LONG":
        return {"mfe_r": round((hi - entry) / r, 2), "mae_r": round((lo - entry) / r, 2), "bars": len(bars),
                "method": "15m mum yüksek/düşük (mum içi sıra bilinmez)"}
    return {"mfe_r": round((entry - lo) / r, 2), "mae_r": round((entry - hi) / r, 2), "bars": len(bars),
            "method": "15m mum yüksek/düşük (mum içi sıra bilinmez)"}


def candles_for(ctx, sym):
    eng = getattr(ctx, "engine", None)
    st = (getattr(eng, "syms", None) or {}).get(sym)
    rows = []
    for _ in range(3):                                      # read from a worker thread: the loop may add a candle
        try:
            if st is not None and getattr(st, "candles", None):
                rows = [(bo, float(c.h), float(c.l), None if getattr(c, "c", None) is None else float(c.c))
                        for bo, c in sorted(list(st.candles.items()))]
            break
        except RuntimeError:
            rows = []
    if not rows and getattr(ctx, "storage", None) is not None:
        try:
            rows = [(c.open_ms, float(c.h), float(c.l), None if getattr(c, "c", None) is None else float(c.c))
                    for c in ctx.storage.load_candles(sym, 3000)]
        except Exception:                                   # noqa: BLE001
            rows = []
    return rows


# ------------------------------------------------------------------------------------------------ analysis
def strategy_day(runs, snaps):
    """Per strategy: raw signals (+ condition pass rates), coordinator selection / conflicts, outcomes + reasons."""
    S = defaultdict(lambda: {"raw_signals": 0, "raw_by_direction": Counter(), "raw_by_symbol": Counter(),
                             "ignored_signals": 0, "selected": 0, "conflicts_with": Counter(), "outcomes": Counter(),
                             "outcome_reasons": Counter(), "risk_reasons": Counter(), "coordinator_reasons": Counter(),
                             "conditions": defaultdict(Counter), "timeframes": Counter(), "signal_scores": [],
                             "partial_scores": 0, "news_status": Counter(), "data_status_at_decision": Counter()})
    for r in runs or []:
        raw = ((r.get("strategy") or {}).get("raw_technical_results")) or {}
        co = r.get("coordinator") or {}
        sel = co.get("strategy_id")
        for sid, d in raw.items():
            if not d or d.get("result") not in ("LONG", "SHORT"):
                continue
            s = S[sid]
            if d.get("status") not in (None, "EVALUATED"):
                s["ignored_signals"] += 1
                continue
            s["raw_signals"] += 1
            s["raw_by_direction"][d["result"]] += 1
            s["raw_by_symbol"][r.get("symbol")] += 1
            s["timeframes"][d.get("timeframe")] += 1
            for k, v in _conditions(d.get("conditions")):
                s["conditions"][k]["true" if v else "false"] += 1
            if sel and sel != sid:
                s["outcomes"]["NOT_SELECTED"] += 1
                s["conflicts_with"][sel] += 1
        if sel:
            s = S[sel]
            s["selected"] += 1
            s["outcomes"][r.get("outcome") or "?"] += 1
            for x in r.get("outcome_reasons") or []:
                s["outcome_reasons"][x] += 1
            for x in co.get("reason_codes") or []:
                s["coordinator_reasons"][x] += 1
            for x in ((r.get("risk") or {}).get("reason_codes") or []):
                s["risk_reasons"][x] += 1
    for sn in snaps or []:
        sid = (sn.get("decision") or {}).get("strategy_id")
        if not sid:
            continue
        s = S[sid]
        sc = sn.get("scores") or {}
        det = sc.get("signal_score_detail") or {}
        if sc.get("signal_score") is not None:
            s["signal_scores"].append(sc["signal_score"])
        elif det.get("status") == "PARTIAL":
            s["partial_scores"] += 1
        nd = (det.get("detail") or {}).get("news_context") or {}
        s["news_status"][nd.get("flag") or nd.get("status") or ((sn.get("news") or {}).get("status")) or "NOT_RECORDED"] += 1
        dd_ = sn.get("data") or {}                  # decision snapshot: run["data"] (flat) - data_status / quality_state
        s["data_status_at_decision"][dd_.get("data_status") or dd_.get("quality_state") or "NOT_RECORDED"] += 1
    return S


def _conditions(raw):
    """Strategy results carry conditions as a list of {"name", "passed", "value", ...} (strategy_agent.cond).
    Yields (name, passed) for entries with a boolean `passed`; anything else is skipped (never guessed)."""
    if isinstance(raw, dict):                      # tolerated older / foreign shape {name: bool}
        items = [{"name": k, "passed": v} for k, v in raw.items()]
    elif isinstance(raw, list):
        items = raw
    else:
        return
    for c in items:
        if isinstance(c, dict) and c.get("name") and isinstance(c.get("passed"), bool):
            yield c["name"], c["passed"]


def excursion_in_trade(c, tr, candles, income=None):
    """OPT-004 T11: in-trade MFE / MAE of one CLOSED cycle (risk_agent.trail_methods.excursions).  Funding rows are used
    only when the cycle's reconciliation is COMPLETE (else the net block is NET_INCOMPLETE).  Never raises."""
    if c.get("status") != "CLOSED":
        return None
    try:
        from risk_agent.trail_methods import excursions
        rb = {**(c.get("risk_basis") or {}), "risked_amount_usdt": c.get("risked_amount_usdt")}
        stop = (tr or {}).get("stop") or {}
        tb = stop.get("workingType") or stop.get("working_type") or (tr or {}).get("trigger_source")
        return excursions(c.get("direction"), c.get("legs"), rb, candles,
                          income=income if c.get("reconciliation") == "COMPLETE" else None, trigger_basis=tb)
    except Exception as e:                                       # noqa: BLE001 - a report field never breaks the report
        return {"schema": "excursion_in_trade-1", "status": "UNRATED", "reasons": ["EXCURSION_ERROR"],
                "error": f"{type(e).__name__}: {e}"[:160]}


def trade_row(c, tr, candles, income=None):
    rb = c.get("risk_basis") or {}
    return {"cycle_id": c.get("cycle_id"), "symbol": c.get("symbol"), "direction": c.get("direction"),
            "position_id": c.get("position_id"), "bot_trade_id": c.get("bot_trade_id"),      # T13: STOP_UPDATED join keys
            "risk_entry": rb.get("entry"),
            "strategy_id": c.get("strategy_id"), "strategy_version": c.get("strategy_version"), "origin": c.get("origin"),
            "status": c.get("status"), "opened_ms": c.get("opened_ms"), "closed_ms": c.get("closed_ms"),
            "entry_avg": c.get("entry_avg"), "exit_avg": c.get("exit_avg"), "entry_qty": c.get("entry_qty"),
            "close_source": c.get("close_source"), "close_reason": c.get("close_reason"),
            "exit_reason_bot": (tr or {}).get("exit_reason"),
            # ledger fields (binance_link.ledger.reconcile_cycle): commission is SIGNED (paid = negative), funding net
            "gross_pnl_usdt": c.get("realized_pnl_usdt"), "commission_usdt": c.get("signed_commission_usdt"),
            "funding_usdt": c.get("funding_net_usdt"), "net_pnl_usdt": c.get("net_pnl_usdt"),
            "reconciliation": c.get("reconciliation"), "missing": c.get("missing") or [],
            "adapter_commission_diff_usdt": (c.get("income_checks") or {}).get("adapter_commission_diff_usdt"),
            "exchange_check": (c.get("exchange_check") or {}).get("state"),
            "risked_amount_usdt": c.get("risked_amount_usdt"), "r_multiple": c.get("r_multiple"),
            "trade_score": c.get("realized_trade_score"), "outcome": c.get("outcome"),
            "rating_status": c.get("rating_status"), "unrated_reason": c.get("unrated_reason"),
            "initial_stop": rb.get("initial_stop"), "target": (tr or {}).get("target_planned") or ((tr or {}).get("target") or {}).get("price"),
            "stop_distance_pct": (abs(rb["entry"] - rb["initial_stop"]) / rb["entry"] * 100)
            if rb.get("entry") and rb.get("initial_stop") is not None else None,
            "holding_minutes": ((c["closed_ms"] - c["opened_ms"]) / 60000) if c.get("closed_ms") and c.get("opened_ms") else None,
            "stop_timeline": stop_timeline(tr), "excursion": mfe_mae(c, candles) if c.get("status") == "CLOSED" else None,
            "excursion_in_trade": excursion_in_trade(c, tr, candles, income),       # T11 (legacy `excursion` unchanged)
            "signal_score_at_entry": ((c.get("entry_snapshot") or {}).get("signal_score")),
            "news_at_entry": ((c.get("entry_snapshot") or {}).get("news_summary") or {}).get("flag") or
            ((c.get("entry_snapshot") or {}).get("news_summary") or {}).get("status")}


def perf_metrics(rows):
    """Closed, reconciled cycles -> expectancy, profit factor, net, max drawdown (on the cumulative net in close
    order), average win / loss.  Only cycles whose net is COMPLETE are used; the rest are counted, not zeroed."""
    done = [c for c in rows if c.get("status") == "CLOSED"]
    ok = [c for c in done if c.get("reconciliation") == "COMPLETE" and c.get("net_pnl_usdt") is not None]
    ok.sort(key=lambda c: c.get("closed_ms") or 0)
    nets = [c["net_pnl_usdt"] for c in ok]
    wins, losses = [x for x in nets if x > 0], [x for x in nets if x < 0]
    eq = peak = dd = 0.0
    for x in nets:
        eq += x
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    rated = [c for c in ok if c.get("rating_status") == "RATED" and c.get("r_multiple") is not None]
    rs = [c["r_multiple"] for c in rated]
    return {"closed": len(done), "net_complete_n": len(ok), "net_incomplete_n": len(done) - len(ok),
            "scoreable": len(rated), "net_pnl_usdt": sum(nets) if ok else None,
            "expectancy_usdt": (sum(nets) / len(nets)) if nets else None,
            "expectancy_r": (sum(rs) / len(rs)) if rs else None, "avg_r": (sum(rs) / len(rs)) if rs else None,
            "profit_factor": (sum(wins) / -sum(losses)) if losses else (None if not wins else "∞ (zarar yok)"),
            "max_drawdown_usdt": dd if nets else None,
            "avg_win_usdt": (sum(wins) / len(wins)) if wins else None, "avg_loss_usdt": (sum(losses) / len(losses)) if losses else None,
            "wins": len(wins), "losses": len(losses), "breakeven": sum(1 for x in nets if x == 0)}


def _t27_strategy(ctx, sid, card, cycles, rows30, from_ms, to_ms) -> dict:
    """OPT-004 T27: active config, today's config changes and config cohorts (last 30 days + all time).  Read only;
    MFE / MAE come from the existing trade_row excursion (daily only).  Never raises."""
    try:
        from memobot import cohorts as CO
        cur_ver = (card or {}).get("current_version")
        code, chash = CO.parse_version_key(cur_ver)
        st = getattr(ctx, "settings", None)
        entry = None
        try:
            entry = st.get(sid) if st is not None else None
        except Exception:                                        # noqa: BLE001
            entry = None
        grp = next((g for g in (card or {}).get("groups") or [] if g.get("is_current")), None) or {}
        active = {"strategy_version": cur_ver, "code_version": code, "config_hash": chash,
                  "timeframe": (entry or {}).get("timeframe") or (card or {}).get("current_timeframe"),
                  "params": (entry or {}).get("params") if entry else grp.get("params"),
                  "provenance": grp.get("cohort_provenance"), "hash_check": grp.get("config_hash_check"),
                  "active_label": bool(grp.get("active_config")),
                  "source": "ayar dosyası" if entry else ("kart" if card else None)}
        if not cur_ver:
            active["unrated_reason"] = "CURRENT_CONFIG_UNKNOWN"
        hist = getattr(st, "history", None)
        changes = None
        if hist is not None:
            try:
                changes = [r for r in hist(sid) if r.get("kind") != "BASELINE" and from_ms <= (r.get("at_ms") or 0) < to_ms]
            except Exception:                                    # noqa: BLE001
                changes = None
        exc = {r["cycle_id"]: r["excursion"] for r in rows30 if r.get("excursion") and r.get("cycle_id")}
        recover = None
        orch = getattr(ctx, "orchestrator", None)
        if orch is not None:
            from memobot.decision import find_snapshot
            recover = lambda c: find_snapshot(orch, c.get("signal_id"))     # noqa: E731
        cur = {"strategy_version": cur_ver} if cur_ver else None
        return {"active_config": active, "config_changes_today": changes,
                "cohorts": {"last30": CO.build_cohorts(cycles, sid, cur, recover, to_ms - 30 * DAY_MS, to_ms, excursions=exc),
                            "all_time": CO.build_cohorts(cycles, sid, cur, recover, None, to_ms, excursions=exc)}}
    except Exception as e:                                       # noqa: BLE001 - a report section never breaks the report
        return {"active_config": None, "config_changes_today": None,
                "cohorts": {"status": "UNRATED", "unrated_reason": f"ERROR:{type(e).__name__}"}}


def _cohort_lines(st) -> list:
    co = st.get("cohorts") or {}
    L = ["#### Config cohort'ları", ""]
    a = st.get("active_config") or {}
    L.append(f"- Aktif config: `{a.get('config_hash') or 'N/A'}` · kod {a.get('code_version') or 'N/A'} · mum {a.get('timeframe') or 'N/A'} · "
             f"kayıt güvenilirliği {a.get('provenance') or 'işlem yok'} / hash {a.get('hash_check') or '—'}")
    ch = st.get("config_changes_today")
    if ch is None:
        L.append("- Bugünkü config değişiklikleri: N/A (ayar geçmişi okunamadı)")
    elif not ch:
        L.append("- Bugünkü config değişiklikleri: yok")
    else:
        L.append("- Bugünkü config değişiklikleri: " + "; ".join(
            f"{r.get('kind')} " + ", ".join(f"{c['field']} {c['old']}→{c['new']}" for c in r.get('changes') or [])
            + f" ({r.get('old_config_hash')}→{r.get('new_config_hash')})" for r in ch))
    L.append("")
    if co.get("unrated_reason"):
        return L + [f"Cohort hesabı: UNRATED ({co['unrated_reason']})", ""]
    for lab, key in (("Son 30 gün", "last30"), ("Tüm zaman", "all_time")):
        b = co.get(key) or {}
        if not b.get("cohorts") and b.get("unrated_reason"):
            L += [f"**{lab}:** UNRATED ({b['unrated_reason']})", ""]
            continue
        rows = [[x["config_hash"], x["code_version"], x["badge"], x["provenance"] + "/" + x["hash_check"], x["timeframe"] or "N/A",
                 x["metrics"]["n"] if x["metrics"]["status"] == "OK" else f"{x['metrics']['n']} (INSUFFICIENT_SAMPLE)",
                 _n(x["metrics"]["net_pnl_usdt"]), _n(x["metrics"]["win_rate"]), _n(x["metrics"]["profit_factor"]),
                 _n(x["metrics"]["expectancy_usdt"]), _n(x["metrics"]["expectancy_r"]), _n(x["metrics"]["max_drawdown_usdt"]),
                 _n(x["metrics"]["commission_usdt"]), _n(x["metrics"]["funding_usdt"]),
                 (f"{_n(x['metrics']['mfe_mae']['mfe_r'])}/{_n(x['metrics']['mfe_mae']['mae_r'])}"
                  if x["metrics"]["mfe_mae"]["status"] != "UNRATED" else "UNRATED"),
                 _n(x["metrics"]["avg_duration_min"], 1), x["metrics"]["net_incomplete_n"], ", ".join(x["warnings"]) or "—"]
                for x in b.get("cohorts") or []]
        mx = (b.get("mixed_total") or {}).get("metrics") or {}
        L += [f"**{lab}** (cohort = strateji + kod sürümü + config hash + piyasa):", "",
              _tbl(["Config", "Kod", "Rozet", "Kayıt/Hash", "Mum", "n", "Net PnL", "Kazanma", "PF", "Beklenti USDT", "Beklenti R",
                    "Maks. düşüş", "Komisyon", "Funding", "MFE/MAE R", "Ort. süre dk", "Net eksik", "Uyarı"], rows)]
        if mx:
            L += [f"{CO_MIXED_TITLE}: n={mx.get('n')} · net PnL {_n(mx.get('net_pnl_usdt'))} · PF {_n(mx.get('profit_factor'))} — "
                  f"_{CO_MIXED_NOTE}_", ""]
    return L


CO_MIXED_TITLE = "Tüm config'ler (karışık)"
CO_MIXED_NOTE = "karışık config, aktif config performansı değildir"


def window_stats(cycles, sid, ver, from_ms, to_ms):
    """Per strategy over ALL its versions (ledger cycles of older trades carry no version; filtering by the
    current version showed 0 for every window on 29.11).  Day bounds are Europe/Istanbul (day_bounds)."""
    rows = [c for c in cycles if c.get("origin") == "BOT" and c.get("strategy_id") == sid and c.get("status") == "CLOSED"
            and from_ms <= (c.get("closed_ms") or 0) < to_ms]
    out = perf_metrics(rows)
    out["versions"] = sorted({str(c.get("strategy_version")) for c in rows})
    return out


def reconcile_summary(rows):
    """Gross + commission + funding = net, shown on the SAME set of cycles; cycles with missing cost data are
    listed separately (never added as zero)."""
    comp = [r for r in rows if r.get("reconciliation") == "COMPLETE"]
    inc = [r for r in rows if r.get("reconciliation") != "COMPLETE"]

    def tot(rs, k):
        v = [r[k] for r in rs if r.get(k) is not None]
        return sum(v) if v else None
    g, cm, fu, ne = (tot(comp, k) for k in ("gross_pnl_usdt", "commission_usdt", "funding_usdt", "net_pnl_usdt"))
    diff = None if None in (g, cm, fu, ne) else round(ne - (g + cm + fu), 8)
    miss = Counter(m for r in inc for m in (r.get("missing") or ["BİLİNMİYOR"]))
    chk = [r for r in rows if r.get("adapter_commission_diff_usdt") is not None]
    bad = [r for r in chk if abs(r["adapter_commission_diff_usdt"]) > 0.0001]
    return {"gross_pnl_usdt": g, "commission_usdt": cm, "funding_usdt": fu, "net_pnl_usdt": ne,
            "adapter_commission_checked_n": len(chk), "adapter_commission_mismatch_n": len(bad),
            "adapter_commission_mismatches": [{"symbol": r.get("symbol"), "cycle_id": r.get("cycle_id"),
                                               "diff_usdt": r["adapter_commission_diff_usdt"]} for r in bad][:20],
            "identity_difference_usdt": diff, "complete_n": len(comp), "incomplete_n": len(inc),
            "incomplete_gross_pnl_usdt": tot(inc, "gross_pnl_usdt"), "incomplete_missing": dict(miss),
            "net_complete": not inc}


# ------------------------------------------------------------------------------------------------ hypotheses
def _plan(change):
    return {"backtest": f"Değişikliği ({change}) mevcut ayarla AYNI dönemde karşılaştır; komisyon, funding ve kayma dahil.",
            "walk_forward": "Parametreyi yalnızca eğitim penceresinde seç (ör. 60 gün), sonraki 15 günde dokunmadan test et; "
                            "pencereyi kaydırarak tekrarla.",
            "out_of_sample": "Son 30 günü hiç kullanmadan ayır; karar yalnızca bu dönemin sonucuna göre verilir.",
            "warning": "Parametreyi seçtiğin veriyi başarı kanıtı olarak kullanma (aşırı uyum)."}


def hypotheses(sid, card, day_stats, trades30, risk_reasons30):
    out = []
    g = (card or {}).get("primary") or {}
    n = g.get("scoreable_trades") or 0
    ver, tf = g.get("strategy_version"), g.get("timeframe")
    syms = g.get("symbols") or []
    base = {"strategy_id": sid, "strategy_version": ver, "timeframe": tf, "symbols": syms, "params": g.get("params")}
    closed = [t for t in trades30 if t["status"] == "CLOSED" and t["rating_status"] == "RATED"]
    # 1 trailing exits giving back excursion
    tex = [t for t in closed if (t.get("exit_reason_bot") == "TRAILING_STOP") and t.get("excursion")]
    if len(tex) >= 5:
        giveback = [t for t in tex if t["excursion"]["mfe_r"] >= 1.0 and (t["r_multiple"] or 0) < 0.3]
        if len(giveback) / len(tex) >= 0.5:
            out.append({**base, "label": "BACKTEST_HİPOTEZİ", "title": "Takip eden stop kârı erken geri veriyor olabilir",
                        "change": "takip eden stop mesafesini (ATR ×) artır veya etkinleşme R'sini yükselt",
                        "rationale": f"Son 30 günde takip eden stopla kapanan {len(tex)} işlemin {len(giveback)} tanesi ≥1R MFE "
                                     "gördüğü hâlde <0,3R ile kapandı.",
                        "evidence_for": f"{len(giveback)}/{len(tex)} işlem", "evidence_against":
                            "MFE 15m mum yüksek/düşüğünden yaklaşık hesaplandı; daha geniş stop kaybeden işlemlerin zararını artırabilir.",
                        "expected_benefit": "ortalama R artışı", "side_effects": "kazanma oranı düşebilir, kâr daha geç kilitlenir",
                        "test_plan": _plan("ATR × 1,0 / 1,25 / 1,5 ve etkinleşme 0,75 / 1,0 R"),
                        "success_criteria": "OOS döneminde ortalama R ≥ +0,10R iyileşme, n ≥ 30, en büyük düşüş %20'den fazla kötüleşmez"})
    # 2 fast initial-stop losses
    losses = [t for t in closed if (t["r_multiple"] or 0) < 0 and t.get("holding_minutes") is not None]
    fast = [t for t in losses if t["holding_minutes"] <= 2 * 15 and t.get("close_source") == "STOP_LOSS"]
    if len(losses) >= 5 and len(fast) / len(losses) >= 0.5:
        out.append({**base, "label": "BACKTEST_HİPOTEZİ", "title": "Stoplar girişten hemen sonra çalışıyor",
                    "change": "giriş onayı ekle (ör. bir sonraki mum kapanışı) veya ilk stopu ATR bazlı genişlet",
                    "rationale": f"Zararlı {len(losses)} işlemin {len(fast)} tanesi ≤30 dk içinde stopla kapandı.",
                    "evidence_for": f"{len(fast)}/{len(losses)}", "evidence_against":
                        "Stop sonrası fiyatın dönmesi tek başına stopun yanlış olduğunu göstermez; daha geniş stop pozisyonu küçültür.",
                    "expected_benefit": "erken stop sayısında azalma", "side_effects": "daha geç giriş, kaçan hareketler",
                    "test_plan": _plan("onay mumu / stop × 1,25"),
                    "success_criteria": "OOS'ta beklenti (ortalama R) iyileşir ve işlem sayısı %40'tan fazla düşmez"})
    # 3 costs eat the edge
    gross = sum(t["gross_pnl_usdt"] or 0 for t in closed if (t["gross_pnl_usdt"] or 0) > 0)
    cost = sum(-(t["commission_usdt"]) for t in closed if t.get("commission_usdt") is not None) + \
        sum(-(t["funding_usdt"]) for t in closed if (t.get("funding_usdt") or 0) < 0)
    if len(closed) >= 5 and gross > 0 and cost / gross >= 0.3:
        out.append({**base, "label": "BACKTEST_HİPOTEZİ", "title": "Komisyon + funding kazancın önemli bölümünü yiyor",
                    "change": "asgari hedef R / asgari hareket filtresi ya da daha uzun mum aralığı",
                    "rationale": f"Son 30 gün: maliyet {_n(cost)} USDT, pozitif brüt PnL {_n(gross)} USDT (oran {_n(cost / gross * 100, 0)}%).",
                    "evidence_for": f"{len(closed)} işlem", "evidence_against": "Az işlem daha az örneklem demek; maliyet oranı dönemden döneme değişir.",
                    "expected_benefit": "net PnL / işlem artışı", "side_effects": "işlem sayısı azalır",
                    "test_plan": _plan("hedef ≥ 2R / 1h mum"),
                    "success_criteria": "OOS'ta maliyet/brüt oranı < %20 ve net ortalama R artar"})
    # 4 risk rejections
    top = risk_reasons30.most_common(1)
    if top and top[0][1] >= 5:
        out.append({**base, "label": "BACKTEST_HİPOTEZİ", "title": f"Sinyaller risk tarafından sık reddediliyor: {top[0][0]}",
                    "change": "reddedilen sinyallerin sonradan nasıl seyrettiğini çevrimdışı ölç; limit DEĞİŞTİRİLMEZ, yalnızca etki analizi",
                    "rationale": f"Son 30 günde {top[0][1]} ret ({top[0][0]}).",
                    "evidence_for": dict(risk_reasons30.most_common(5)), "evidence_against":
                        "Risk reddi korumadır; reddedilenlerin kârlı olması limitin yanlış olduğunu göstermez.",
                    "expected_benefit": "limitin fırsat maliyetini görmek", "side_effects": "yok (salt analiz)",
                    "test_plan": _plan("ret edilen adayların gölge (kâğıt üstü) sonucu"),
                    "success_criteria": "karar kullanıcıya aittir; otomatik limit değişikliği yapılmaz"})
    # 5 symbol concentration
    bysym = defaultdict(list)
    for t in closed:
        bysym[t["symbol"]].append(t["r_multiple"] or 0)
    for s_, rs in bysym.items():
        if len(rs) >= 3 and all(x < 0 for x in rs):
            out.append({**base, "symbols": [s_], "label": "BACKTEST_HİPOTEZİ", "title": f"{s_} üzerinde ardışık zararlar",
                        "change": f"{s_} için stratejiyi devre dışı bırakmayı veya oynaklık filtresini çevrimdışı test et",
                        "rationale": f"Son 30 günde {s_}'de {len(rs)} işlemin hepsi zararlı (ort. {_n(sum(rs) / len(rs))}R).",
                        "evidence_for": f"{len(rs)} işlem", "evidence_against": "3–5 işlem şans eseri olabilir.",
                        "expected_benefit": "zararlı sembolün dışlanması", "side_effects": "gelecekte o sembolde fırsat kaçabilir",
                        "test_plan": _plan(f"{s_} hariç"), "success_criteria": "OOS'ta strateji geneli ortalama R düşmez"})
    # 6 signal score calibration
    sc = [(t["signal_score_at_entry"], t["r_multiple"]) for t in closed if t.get("signal_score_at_entry") is not None and t.get("r_multiple") is not None]
    if len(sc) >= 10:
        med = statistics.median(x for x, _ in sc)
        hi = [r for x, r in sc if x >= med]
        lo = [r for x, r in sc if x < med]
        if hi and lo:
            d = sum(hi) / len(hi) - sum(lo) / len(lo)
            out.append({**base, "label": "BACKTEST_HİPOTEZİ" if abs(d) >= 0.3 else "GÖZLEMLE",
                        "title": "Sinyal puanı ile sonuç ilişkisi",
                        "change": f"yalnızca sinyal puanı ≥ {_n(med, 1)} olan girişleri al (eşik testi)",
                        "rationale": f"Puanı medyanın üstündeki işlemler ort. {_n(sum(hi) / len(hi))}R, altındakiler {_n(sum(lo) / len(lo))}R "
                                     f"(fark {_n(d)}R, n={len(sc)}).",
                        "evidence_for": f"n={len(sc)}", "evidence_against": "Küçük örneklemde fark gürültü olabilir.",
                        "expected_benefit": "seçicilik", "side_effects": "işlem sayısı yarıya iner",
                        "test_plan": _plan("puan eşiği"), "success_criteria": "OOS'ta eşik üstü grup ≥ +0,2R daha iyi, n ≥ 30"})
    return out


def label_for(card, ds_bad_share, news_unknown_share):
    g = (card or {}).get("primary") or {}
    n = g.get("scoreable_trades") or 0
    why = []
    if ds_bad_share is not None and ds_bad_share >= 0.3:
        why.append(f"kararların %{_n(ds_bad_share * 100, 0)}'ünde veri durumu READY değildi")
    if n < 20:
        why.append(f"puanlanabilir kapanmış işlem {n}/20")
        return "GÖZLEMLE", why
    if why:
        return "GÖZLEMLE", why
    conf, net = g.get("confidence_score"), g.get("total_net_pnl_usdt")
    if conf is not None and conf < 40 and (net or 0) < 0:
        return "RAFA_KALDIRMA_ADAYI", [f"güven {conf}, net {_n(net)} USDT (n={n}); karar kullanıcının"]
    return "KORU", [f"n={n}, performans {g.get('performance_score')}, güven {conf}"]


def new_strategy_ideas(S, trades30):
    """Only from MEASURED patterns; otherwise none (stated)."""
    ideas = []
    conf = Counter()
    for sid, s in S.items():
        for other, k in s["conflicts_with"].items():
            conf[tuple(sorted((sid, other)))] += k
    if conf:
        (a, b), k = conf.most_common(1)[0]
        if k >= 10:
            ideas.append({"label": "YENİ_STRATEJİ_HİPOTEZİ", "title": f"{a} ve {b} sık çakışıyor: uzlaşı / çatışma filtresi",
                          "entry": f"{a} ve {b} aynı mumda AYNI yönde sinyal verirse gir; zıt yönde sinyal verirse hiçbirine girme.",
                          "exit": "bileşen stratejilerin çıkış kurallarından ilk tetiklenen; zaman çıkışı 24 mum",
                          "stop": "iki stratejinin önerdiği stoplardan girişe daha uzak olanı (risk % sabit kalır)",
                          "regime": "trend ve yatay rejimde ayrı ölçülmeli", "symbols_timeframe": "aynı semboller / mum aralığı",
                          "difference": "tek stratejiden değil, iki bağımsız koşulun uyumundan doğar",
                          "weaknesses": "çok az sinyal üretebilir; bileşenler ilişkiliyse fayda sınırlı",
                          "evidence": f"bugün {k} çakışma kaydı", "test_plan": _plan("uzlaşı filtresi")})
    mfe = [t for t in trades30 if t.get("excursion") and t["status"] == "CLOSED" and t["excursion"]["mfe_r"] >= 1.5
           and (t.get("r_multiple") or 0) <= 0]
    if len(mfe) >= 5:
        ideas.append({"label": "YENİ_STRATEJİ_HİPOTEZİ", "title": "Kısmi kâr alma varyantı",
                      "entry": "mevcut stratejinin girişi aynen", "exit": "+1R'de pozisyonun %50'si kapanır, kalan takip eden stopla",
                      "stop": "kısmi kapanıştan sonra stop başabaşa", "regime": "yüksek oynaklık",
                      "symbols_timeframe": "MFE ≥1,5R görüp zararla kapanan işlemlerin sembolleri",
                      "difference": "çıkış yönetimi farklı; giriş aynı", "weaknesses": "büyük trendlerde kazancı yarıya indirir",
                      "evidence": f"son 30 günde {len(mfe)} işlem ≥1,5R MFE gördü ama zararla / başabaşta kapandı",
                      "test_plan": _plan("kısmi kâr alma")})
    return ideas


# ------------------------------------------------------------------------------------------------ build
def guards_whatif(ctx, cycles, trades, to_ms, days=7):
    """'Olsaydı' raporu (giriş korumaları) on the bot's own closed ledger trades of the last `days` days.
    Only cycles with a COMPLETE net are used (the rest are counted, never zeroed).  Reads the configured
    entry_guards settings; nothing is switched on."""
    from risk_agent import guards as G
    cfg = getattr(ctx, "cfg", None)
    # B1: the settings the Risk Manager enforces now > the saved file (read only) merged over config > config alone
    risk = getattr(ctx, "risk", None)
    run_s = getattr(getattr(risk, "guards", None), "s", None)
    settings = G.settings_from(getattr(cfg, "entry_guards", None))
    source = "CONFIG"
    if isinstance(run_s, dict) and run_s:
        settings, source = G.settings_from(run_s), "RUNNING"
    else:
        import os
        path = getattr(risk, "guards_path", None) or getattr(ctx, "guards_path", None)
        if not path and getattr(ctx, "data_dir", None):
            path = os.path.join(ctx.data_dir, "entry_guards.json")
        fs, _err = G.read_file(path) if path else (None, None)
        if fs is not None:
            settings, source = G.settings_from({**settings, **fs}), "FILE+CONFIG"
    rows, incomplete = [], 0
    for c in cycles:
        if c.get("origin") != "BOT" or c.get("status") != "CLOSED" or not (to_ms - days * DAY_MS <= (c.get("closed_ms") or 0) < to_ms):
            continue
        if c.get("net_pnl_usdt") is None or not c.get("opened_ms"):
            incomplete += 1
            continue
        tr = trades.get(c.get("bot_trade_id")) if c.get("bot_trade_id") else None
        why = "STOP" if (c.get("close_source") == "STOP_LOSS" or G.is_stop((tr or {}).get("exit_reason"))) else \
            ((tr or {}).get("exit_reason") or c.get("close_source"))
        com = c.get("signed_commission_usdt")
        rows.append({"position_id": c.get("cycle_id"), "symbol": c.get("symbol"), "entry_ms": c["opened_ms"],
                     "exit_ms": c["closed_ms"], "exit_reason": why, "net_usdt": c["net_pnl_usdt"],
                     "fees_usdt": None if com is None else -com})
    w = G.whatif(rows, settings, getattr(getattr(cfg, "risk", None), "day_timezone", "Europe/Istanbul") or "Europe/Istanbul")
    return {"days": days, "enabled_now": bool(settings["enabled"]), "settings_source": source,
            "excluded_incomplete": incomplete, **w}


EOD_MAX_AGE_MS = 15 * 60_000        # a positionRisk reading older than this at day end is reported as STALE


def eod_reconciliation(open_end, eod, to_ms) -> dict:
    """ADIM4: open positions at the end of the day - the trade ledger (cycles open at 24:00) against the stored Binance
    Demo end-of-day reading (positionRisk), key = (symbol, direction).  Unrealized PnL: the per-position values must
    add up to the stored total.  Missing data is UNRATED with a reason; nothing is counted as zero or reconstructed."""
    ledger = Counter((c.get("symbol"), c.get("direction")) for c in open_end)
    origin = {(c.get("symbol"), c.get("direction")): c.get("origin") for c in open_end}
    cyc = defaultdict(list)
    for c in open_end:
        cyc[(c.get("symbol"), c.get("direction"))].append(c.get("cycle_id"))
    out = {"status": "UNRATED", "reasons": [], "ledger_open": sum(ledger.values()), "exchange_open": None,
           "matched": [], "ledger_only": [], "exchange_only": [], "unrealized_total_usdt": None,
           "unrealized_sum_usdt": None, "unrealized_identity_difference_usdt": None,
           "unrealized_bot_usdt": None, "unrealized_manual_usdt": None, "reading_ms": None, "reading_age_ms": None}
    if eod is None:
        out["reasons"].append("EOD_READING_MISSING")
        return out
    pms = eod.get("positions_ms")
    if pms is None:
        out["reasons"].append("POSITIONS_NOT_READ")
        if eod.get("positions_error"):
            out["reasons"].append(f"POSITIONS_ERROR:{str(eod['positions_error'])[:80]}")
        return out
    pos = [p for p in (eod.get("positions") or []) if hasattr(p, "get")]
    out["reading_ms"], out["reading_age_ms"] = pms, to_ms - pms
    out["exchange_open"] = len(pos)
    ex = defaultdict(list)
    for p in pos:
        ex[(p.get("symbol"), p.get("direction"))].append(p)
    for k in sorted(set(ledger) | set(ex), key=lambda x: (str(x[0]), str(x[1]))):
        row = {"symbol": k[0], "direction": k[1], "cycle_ids": cyc.get(k, []), "origin": origin.get(k),
               "ledger_count": ledger.get(k, 0), "exchange_count": len(ex.get(k, [])),
               "amount": sum(float(p.get("amount") or 0) for p in ex.get(k, [])) if ex.get(k) else None,
               "unrealized_pnl_usdt": (sum(p["unrealized_pnl"] for p in ex[k])
                                       if ex.get(k) and all(p.get("unrealized_pnl") is not None for p in ex[k]) else None)}
        if k in ledger and k in ex:
            out["matched"].append(row)
        elif k in ledger:
            out["ledger_only"].append(row)
        else:
            out["exchange_only"].append(row)
    vals = [p.get("unrealized_pnl") for p in pos]
    tot = eod.get("unrealized_pnl_usdt")
    out["unrealized_total_usdt"] = tot
    if all(v is not None for v in vals):
        out["unrealized_sum_usdt"] = sum(vals)
        if tot is not None:
            out["unrealized_identity_difference_usdt"] = round(tot - out["unrealized_sum_usdt"], 8)
        bot = [r["unrealized_pnl_usdt"] for r in out["matched"] if r["origin"] == "BOT"]
        man = [r["unrealized_pnl_usdt"] for r in out["matched"] if r["origin"] != "BOT"] + \
              [r["unrealized_pnl_usdt"] for r in out["exchange_only"]]
        out["unrealized_bot_usdt"] = sum(bot) if all(v is not None for v in bot) else None
        out["unrealized_manual_usdt"] = sum(man) if all(v is not None for v in man) else None
    else:
        out["reasons"].append("UNREALIZED_VALUE_MISSING")
    if out["reading_age_ms"] is not None and out["reading_age_ms"] > EOD_MAX_AGE_MS:
        out["reasons"].append("EOD_READING_STALE")
    if out["ledger_only"]:
        out["reasons"].append("LEDGER_OPEN_NOT_ON_EXCHANGE")
    if out["exchange_only"]:
        out["reasons"].append("EXCHANGE_OPEN_NOT_IN_LEDGER")
    if out["unrealized_identity_difference_usdt"] not in (None, 0, 0.0) and abs(out["unrealized_identity_difference_usdt"]) > 1e-6:
        out["reasons"].append("UNREALIZED_SUM_MISMATCH")
    if "UNREALIZED_VALUE_MISSING" in out["reasons"] or "EOD_READING_STALE" in out["reasons"]:
        out["status"] = "UNRATED" if not (out["ledger_only"] or out["exchange_only"]) else "MISMATCH"
    else:
        out["status"] = "MISMATCH" if out["reasons"] else "OK"
    return out


SNAPSHOT_CONFLICTS_SHOWN = 5


def snapshot_integrity(snaps, store) -> dict:
    """T07: the day's decision snapshots re-verified from the record store, plus any refused over-write attempt
    seen by this process.  Read-only: no record is re-hashed, repaired or rewritten."""
    from orchestrator.decision_snapshot import integrity
    out = integrity(snaps)
    conf = [c for c in list(getattr(store, "immutable_conflicts", None) or []) if hasattr(c, "get")]
    out["store_conflicts_total"] = len(conf)
    out["store_conflicts"] = conf[-SNAPSHOT_CONFLICTS_SHOWN:]
    out["store_conflicts_note"] = ("bu süreç başladığından beri reddedilen üzerine yazma denemeleri "
                                   "(kayıtlar değişmedi; sayaç süreçle sıfırlanır)")
    if conf:
        out["reasons"].append("WRITE_OVER_EXISTING_RECORD_REFUSED")
        out["status"] = "MISMATCH"
    return out


def _snap_sid(sn):
    return ((sn.get("ids") or {}).get("signal_id") or sn.get("ref_id")) if hasattr(sn, "get") else None


def cycle_funnel(runs, snaps, snaps_lookup, trades, cycles, from_ms, to_ms, limit=200) -> dict:
    """ADIM4: signal -> risk approved -> order submitted (decision snapshot) -> Binance Demo adapter -> fill
    (ledger Cycle ID) -> closed, joined by signal_id per entry.  Counts come from the records only; an entry whose
    record is missing is listed as an orphan, never filled in."""
    from binance_link.lifecycle import classify, records
    rc = Counter()
    for r in runs or []:
        for k in ("raw_candidates", "risk_approved", "orders_simulated"):
            rc[k] += int(((r.get("counts") or {}).get(k)) or 0)
    tr_by_sid = {}
    for tr in records(trades):
        if tr.get("signal_id"):
            tr_by_sid[tr["signal_id"]] = tr
    cy_by_sid = {}
    for c in cycles or []:
        if c.get("origin") == "BOT" and c.get("signal_id") and c.get("status") != "SUPERSEDED":
            cy_by_sid.setdefault(c["signal_id"], c)
    rows, lost, st = [], Counter(), Counter()
    seen = set()
    for sn in snaps or []:
        sid = _snap_sid(sn)
        if not sid or sid in seen:
            continue
        seen.add(sid)
        st["order_submitted"] += 1
        dec = sn.get("decision") or {}
        tr = tr_by_sid.get(sid)
        cls = classify(tr) if tr is not None else None
        cy = cy_by_sid.get(sid)
        if tr is not None:
            st["adapter_recorded"] += 1
        if cls in ("FILLED", "PARTIALLY_FILLED"):
            st["exchange_filled"] += 1
        if cy is not None:
            st["cycle_opened"] += 1
            if cy.get("status") == "CLOSED":
                st["cycle_closed"] += 1
        if tr is None:
            at = "ADAPTER_RECORD_MISSING"
        elif cls not in ("FILLED", "PARTIALLY_FILLED"):
            at = f"NOT_FILLED:{cls}"
        elif cy is None:
            at = "FILLED_WITHOUT_CYCLE"
        elif cy.get("status") == "CLOSED":
            at = None
        else:
            at = "OPEN"
        if at and at != "OPEN":
            lost[at.split(":")[0] if at.startswith("NOT_FILLED") else at] += 1
        if len(rows) < limit:
            rows.append({"signal_id": sid, "symbol": dec.get("symbol") or sn.get("symbol"),
                         "strategy_id": dec.get("strategy_id"), "decided_ms": sn.get("at_ms"),
                         "adapter_state": cls, "trade_id": (tr or {}).get("trade_id"),
                         "cycle_id": (cy or {}).get("cycle_id"), "cycle_status": (cy or {}).get("status"),
                         "stopped_at": at})
    known = set(seen) | {_snap_sid(x) for x in (snaps_lookup or [])}
    orphan_cycles = [{"cycle_id": c.get("cycle_id"), "symbol": c.get("symbol"), "signal_id": c.get("signal_id"),
                      "opened_ms": c.get("opened_ms")} for c in cycles or []
                     if c.get("origin") == "BOT" and c.get("status") != "SUPERSEDED" and
                     c.get("opened_ms") is not None and from_ms <= c["opened_ms"] < to_ms and
                     (not c.get("signal_id") or c.get("signal_id") not in known)]
    return {"stages": {"signals": rc["raw_candidates"], "risk_approved": rc["risk_approved"],
                       "orders_in_runs": rc["orders_simulated"], "order_submitted": st["order_submitted"],
                       "adapter_recorded": st["adapter_recorded"], "exchange_filled": st["exchange_filled"],
                       "cycle_opened": st["cycle_opened"], "cycle_closed": st["cycle_closed"]},
            "stopped_at": dict(lost), "rows": rows, "rows_truncated": max(0, len(seen) - len(rows)),
            "orphan_cycles": orphan_cycles[:50], "orphan_cycles_n": len(orphan_cycles),
            "runs_available": runs is not None, "snapshots_available": snaps is not None,
            "note": "bağlantı anahtarı signal_id: karar anlık görüntüsü → Demo adaptör kaydı → defter Cycle ID"}


def build(ctx, d: date, now_ms: int, perf_fn=None, eod=None, eod_snap=None) -> tuple[dict, str, dict, dict]:
    from_ms, to_ms = day_bounds(d)
    z_label = tz()[1]
    link = getattr(ctx, "link", None)
    lg = getattr(link, "ledger", None) if link is not None else None
    cycles = lg.db.cycles(lg.env) if lg is not None else []
    trades = demo_trades(link)
    orch = getattr(ctx, "orchestrator", None)
    orch_store = getattr(orch, "store", None)
    runs, snaps = orchestrator_records(orch_store, from_ms, to_ms)
    runs30, snaps30 = orchestrator_records(orch_store, to_ms - 30 * DAY_MS, to_ms)
    S = strategy_day(runs, snaps)
    S30 = strategy_day(runs30, snaps30)
    ev30 = stop_updated_events(ctx, from_ms - 30 * DAY_MS, to_ms)      # read once: breakeven + profit_protection
    perf = perf_fn() if perf_fn else None
    cards = {c["strategy_id"]: c for c in (perf or {}).get("cards", [])}
    names = {c["strategy_id"]: c.get("name") for c in (perf or {}).get("cards", [])}

    def tr_of(c):
        return trades.get(c.get("bot_trade_id")) if c.get("bot_trade_id") else None
    cand_cache = {}

    def income_of(c):                                # reconciled funding rows of ONE cycle (read only; None = not readable)
        if lg is None or c.get("reconciliation") != "COMPLETE" or c.get("opened_ms") is None:
            return None
        try:
            return lg.db.income(lg.env, c["symbol"], ["FUNDING_FEE"], c["opened_ms"], c.get("closed_ms"))
        except Exception:                            # noqa: BLE001
            return None

    def candles(sym):
        if sym not in cand_cache:
            cand_cache[sym] = candles_for(ctx, sym)
        return cand_cache[sym]
    opened = [c for c in cycles if c.get("opened_ms") is not None and from_ms <= c["opened_ms"] < to_ms]
    closed = [c for c in cycles if c.get("status") == "CLOSED" and from_ms <= (c.get("closed_ms") or 0) < to_ms]
    # open at the end of the day: closed after the day, or still OPEN and confirmed by Binance positionRisk;
    # ledger-OPEN cycles that Binance does not confirm are reconciliation issues, listed separately
    open_end = [c for c in cycles if (c.get("opened_ms") or 0) < to_ms and (
        (c.get("status") == "CLOSED" and (c.get("closed_ms") or 0) >= to_ms) or
        (c.get("status") == "OPEN" and (c.get("exchange_check") or {}).get("state") in (None, "MATCH", "UNKNOWN")))]
    open_mismatch = [c for c in cycles if c.get("status") == "OPEN" and
                     (c.get("exchange_check") or {}).get("state") in ("EXCHANGE_FLAT", "QTY_OR_SIDE_MISMATCH")]
    closed_rows = [trade_row(c, tr_of(c), candles(c["symbol"]), income_of(c)) for c in closed]
    last30 = [c for c in cycles if c.get("status") == "CLOSED" and to_ms - 30 * DAY_MS <= (c.get("closed_ms") or 0) < to_ms]
    rows30 = [trade_row(c, tr_of(c), candles(c["symbol"]), income_of(c)) for c in last30]
    rated = [r for r in closed_rows if r["rating_status"] == "RATED"]
    fin = reconcile_summary(closed_rows) if closed_rows else {"net_complete": True, "complete_n": 0, "incomplete_n": 0,
                                                              "gross_pnl_usdt": None, "commission_usdt": None,
                                                              "funding_usdt": None, "net_pnl_usdt": None,
                                                              "identity_difference_usdt": None, "incomplete_missing": {},
                                                              "incomplete_gross_pnl_usdt": None}
    unreal = None
    if eod is not None:
        unreal = {"at_ms": eod.get("positions_ms") or eod.get("taken_ms"), "positions": eod.get("count"),
                  "value_usdt": eod.get("unrealized_pnl_usdt"), "end_of_day": True,
                  "note": f"{eod.get('label')} · {eod.get('source')}"}
    elif lg is not None and getattr(lg, "positions_ms", None) is not None:
        pos = list(getattr(lg, "positions", None) or [])
        vals = [p.get("unrealized_pnl") for p in pos]
        unreal = {"at_ms": lg.positions_ms, "positions": len(pos), "end_of_day": False,
                  "value_usdt": sum(vals) if all(v is not None for v in vals) else None,
                  "note": "gün sonu okuması kaydedilmemiş (bot 23:58–00:10 arasında çalışmıyordu); raporun oluşturulduğu "
                          "andaki Binance Demo değeri gösteriliyor"}
    strategies_out = []
    sids = sorted(set(cards) | set(S) | {c.get("strategy_id") for c in closed if c.get("strategy_id")},
                  key=lambda s: ((cards.get(s) or {}).get("number") or 99, s or ""))
    for sid in sids:
        if not sid:
            continue
        s = S.get(sid) or strategy_day([], [])[sid]
        card = cards.get(sid)
        my_closed = [r for r in closed_rows if r["strategy_id"] == sid]
        my30 = [r for r in rows30 if r["strategy_id"] == sid]
        ver = ((card or {}).get("primary") or {}).get("strategy_version")
        ds_total = sum(s["data_status_at_decision"].values())
        ds_bad = (sum(v for k, v in s["data_status_at_decision"].items() if k not in ("READY",)) / ds_total) if ds_total else None
        news_total = sum(s["news_status"].values())
        news_unknown = (sum(v for k, v in s["news_status"].items() if k in ("NEWS_SOURCE_UNAVAILABLE", "CONFLICTING_REPORTS", "NOT_RECORDED")) / news_total) if news_total else None
        label, why = label_for(card, ds_bad, news_unknown)
        rr30 = (S30.get(sid) or {}).get("risk_reasons") or Counter()
        hyps = hypotheses(sid, card, None, my30, rr30)
        strategies_out.append({
            "strategy_id": sid, "name": names.get(sid), "active": (card or {}).get("active"),
            "version": ver, "card_primary": (card or {}).get("primary"),
            "day": {"raw_signals": s["raw_signals"], "raw_by_direction": dict(s["raw_by_direction"]),
                    "raw_by_symbol": dict(s["raw_by_symbol"].most_common(10)), "ignored_signals": s["ignored_signals"],
                    "selected_by_orchestrator": s["selected"], "conflicts_with": dict(s["conflicts_with"]),
                    "outcomes": dict(s["outcomes"]), "outcome_reasons": dict(s["outcome_reasons"].most_common(10)),
                    "risk_reasons": dict(s["risk_reasons"].most_common(10)),
                    "coordinator_reasons": dict(s["coordinator_reasons"].most_common(10)),
                    "conditions_pass_rate": {k: round(v["true"] / max(1, v["true"] + v["false"]), 2)
                                             for k, v in list(s["conditions"].items())[:12]},
                    "timeframes": dict(s["timeframes"]),
                    "signal_score": {"n": len(s["signal_scores"]), "mean": round(sum(s["signal_scores"]) / len(s["signal_scores"]), 1)
                                     if s["signal_scores"] else None, "partial": s["partial_scores"]},
                    "news_status_at_decision": dict(s["news_status"]),
                    "data_status_at_decision": dict(s["data_status_at_decision"]),
                    "opened": sum(1 for c in opened if c.get("strategy_id") == sid),
                    "closed": len(my_closed), "open_at_day_end": sum(1 for c in open_end if c.get("strategy_id") == sid)},
            "windows": {k: window_stats(cycles, sid, ver, to_ms - k * DAY_MS, to_ms) for k in (1, 7, 30, 90)},
            **_t27_strategy(ctx, sid, card, cycles, rows30, from_ms, to_ms),
            "label": label, "label_reasons": why, "hypotheses": hyps, "closed_trades": my_closed})
    ideas = new_strategy_ideas(S, rows30)
    body = {"report_type": "DAILY_STRATEGY_ANALYSIS", "day": d.isoformat(), "timezone": z_label,
            "period": {"from_ms": from_ms, "to_ms": to_ms}, "generated_ms": now_ms,
            "source_environment": "BINANCE_DEMO (işlemler) · piyasa verisi config market_data",
            "records": {"ledger": lg is not None, "orchestrator_runs": None if runs is None else len(runs),
                        "decision_snapshots": None if snaps is None else len(snaps), "demo_trades": len(trades)},
            "summary": {"opened": len(opened), "opened_manual": sum(1 for c in opened if c.get("origin") != "BOT"),
                        "closed": len(closed), "closed_rated": len(rated),
                        "rejected_or_blocked": sum(v for s in S.values() for k, v in s["outcomes"].items()
                                                   if k in ("RISK_REJECTED", "RISK_HALT", "BLOCKED")),
                        "open_at_day_end": len(open_end),
                        "open_mismatch": [{"cycle_id": c.get("cycle_id"), "symbol": c.get("symbol"), "direction": c.get("direction"),
                                           "origin": c.get("origin"), "ledger_amount": (c.get("exchange_check") or {}).get("ledger_amount"),
                                           "binance_amount": (c.get("exchange_check") or {}).get("binance_amount"),
                                           "state": (c.get("exchange_check") or {}).get("state")} for c in open_mismatch],
                        "unrated_reasons": {f"{k[0]}|{k[1]}": v for k, v in Counter(
                            (r["rating_status"], r.get("unrated_reason") or "") for r in closed_rows
                            if r["rating_status"] != "RATED").most_common(12)},
                        "bot_metrics": perf_metrics([c for c in closed if c.get("origin") == "BOT"]),
                        "manual_metrics": perf_metrics([c for c in closed if c.get("origin") != "BOT"]),
                        "realized": fin, "unrealized_now": unreal,
                        "eod_reconciliation": eod_reconciliation(open_end, eod, to_ms),
                        "eod_snapshot": ES.report_view(eod_snap),
                        "snapshot_integrity": snapshot_integrity(snaps, orch_store),
                        "breakeven": breakeven_summary(ev30, cycles, from_ms, to_ms),
                        "profit_protection": _pp_build(closed_rows, rows30, ev30, trades, from_ms, to_ms),
                        "excursions": {"day": excursion_summary(closed_rows), "last30": excursion_summary(rows30)},
                        "regime_summary": _regime_build(snaps, closed, snaps30),
                        "close_sources": dict(Counter(r["close_source"] or "UNKNOWN" for r in closed_rows))},
            "strategies": strategies_out, "manual_trades": [r for r in closed_rows if r["origin"] != "BOT"],
            "new_strategy_ideas": ideas,
            "entry_guards_whatif": guards_whatif(ctx, cycles, trades, to_ms),
            "protection": _protection(trades, from_ms, to_ms),
            "order_lifecycle": _lifecycle(trades, from_ms, to_ms),
            "cycle_funnel": _funnel(runs, snaps, snaps30, trades, cycles, from_ms, to_ms),
            "score_monotonicity": score_monotonicity([c for c in cycles
                                                      if (c.get("closed_ms") or 0) >= to_ms - 30 * DAY_MS]),
            "software": _software(),
            "bias_note": "Yalnızca gerçekleşen işlemlere bakmak seçim yanlılığı yaratır: reddedilen / seçilmeyen sinyaller "
                         "ve hiç tetiklenmeyen koşullar da raporda ayrıca sayıldı. Tek bir günün sonucu stratejiyi başarılı "
                         "veya başarısız yapmaz; 7 / 30 / 90 günlük pencereler ve örneklem sayıları birlikte okunmalı.",
            "notes": ["Açık pozisyonlar kapanmış işlem sayılmaz; gerçekleşmemiş PnL ayrı gösterilir.",
                      "Eksik risk / Binance kaydı olan işlem puanlanmaz (UNRATED + neden).",
                      "Haber kaynağı taranamadıysa 'haber yok' DEĞİL, NEWS_SOURCE_UNAVAILABLE olarak sayıldı.",
                      "Bu rapor hiçbir strateji, risk limiti veya emir ayarını değiştirmez."]}
    body["signal_diagnostics"] = _diag(orch_store, from_ms, to_ms, body.get("cycle_funnel"))     # T26 (read path)
    se = getattr(getattr(ctx, "runner", None), "sentiment", None)
    try:
        body["news_sentiment"] = se.report_view(from_ms, to_ms) if se is not None else None
    except Exception as e:                                           # noqa: BLE001
        body["news_sentiment"] = {"error": f"{type(e).__name__}: {e}"}
    rc = getattr(getattr(ctx, "cfg", None), "research", None)
    if rc is not None and getattr(rc, "report_section", False):          # MQTP RES-008 (varsayılan kapalı)
        try:
            from research import report as RS
            body["research"] = RS.summary(ctx.cfg.storage.dir, getattr(ctx, "statlib", None))
        except Exception as e:                                       # noqa: BLE001 - rapor yine üretilir
            body["research"] = {"error": f"{type(e).__name__}: {e}"}
    tu = getattr(ctx, "tuner", None)
    try:
        body["cloud_tuning"] = tu.report_view(from_ms, to_ms) if tu is not None else None
    except Exception as e:                                           # noqa: BLE001 - rapor yine üretilir
        body["cloud_tuning"] = {"error": f"{type(e).__name__}: {e}"}
    snapshot = {"cycles": [{k: c.get(k) for k in ("cycle_id", "symbol", "direction", "status", "origin", "strategy_id",
                                                    "strategy_version", "opened_ms", "closed_ms", "net_pnl_usdt", "r_multiple",
                                                    "realized_trade_score", "rating_status", "close_source")}
                           for c in opened + closed + open_end],
                "run_count": None if runs is None else len(runs), "snapshot_count": None if snaps is None else len(snaps)}
    versions = {s["strategy_id"]: s["version"] for s in strategies_out}
    return body, render(body), snapshot, versions


# ------------------------------------------------------------------------------------------------ markdown
def _tbl(head, rows):
    if not rows:
        return "_kayıt yok_\n"
    out = "| " + " | ".join(head) + " |\n|" + "---|" * len(head) + "\n"
    for r in rows:
        out += "| " + " | ".join(str(x).replace("|", "/") for x in r) + " |\n"
    return out


def render(b: dict) -> str:
    s = b["summary"]
    f = s["realized"]
    L = [f"# Memobot Günlük Strateji Raporu | {b['day']}", "",
         f"Dönem: {b['day']} 00:00–24:00 ({b['timezone']}) · oluşturma: {fmt_ts(b['generated_ms'])}",
         f"Kaynak: {b['source_environment']}", "",
         "> Bu rapor strateji GELİŞTİRMEK içindir. Öneriler hipotezdir; hiçbir ayar otomatik değişmez. "
         "Güven skoru kazanma olasılığı değildir.", "",
         "## 1. Günün özeti", "",
         _tbl(["Açılan", "(manuel)", "Kapanan", "Puanlanabilir", "Ret/engel", "Gün sonu açık"],
              [[s["opened"], s["opened_manual"], s["closed"], s["closed_rated"], s["rejected_or_blocked"], s["open_at_day_end"]]]),
         "Gerçekleşmiş PnL mutabakatı (brüt + komisyon + funding = net; aynı işlem kümesi, işaretli: ödenen negatif):", "",
         _tbl(["Küme", "İşlem", "Brüt PnL", "Komisyon", "Funding", "Net PnL", "Fark"],
              [["maliyet verisi TAM", f["complete_n"], _n(f["gross_pnl_usdt"]), _n(f["commission_usdt"]), _n(f["funding_usdt"]),
                _n(f["net_pnl_usdt"]), _n(f["identity_difference_usdt"], 6)],
               ["maliyet verisi EKSİK", f["incomplete_n"], _n(f.get("incomplete_gross_pnl_usdt")), "eksik", "eksik", "N/A", "—"]]),
         ("Net tamam (net_complete=true)." if f["net_complete"] else
          f"net_complete=false — eksik veri: {f['incomplete_missing']}. Eksik maliyet sıfır sayılmadı."), "",
         _adapter_line(f), "",
         _tbl(["", "Kapanan", "Net PnL", "Beklenti/işlem", "Ort. R", "PF", "Maks. düşüş", "Ort. kazanç", "Ort. zarar", "K/Z/B"],
              [[lab, m["closed"], _n(m["net_pnl_usdt"]), _n(m["expectancy_usdt"]), _n(m["avg_r"]),
                _n(m["profit_factor"]), _n(m["max_drawdown_usdt"]), _n(m["avg_win_usdt"]), _n(m["avg_loss_usdt"]),
                f"{m['wins']}/{m['losses']}/{m['breakeven']}"]
               for lab, m in (("Bot (stratejiler)", s["bot_metrics"]), ("Manuel (stratejiye sayılmaz)", s["manual_metrics"]))]),
         ("Binance'in doğrulamadığı açık defter kayıtları (mutabakat sorunu, açık pozisyon sayılmadı): " +
          "; ".join(f"{x['symbol']} {x['direction']} defter {x['ledger_amount']} / Binance {x['binance_amount']} ({x['state']})"
                    for x in s["open_mismatch"]) if s.get("open_mismatch") else "Açık defter kayıtları Binance pozisyonlarıyla uyumlu."), "",
         "Puanlanamayan kapanmış işlemler: " + (", ".join(f"{(k.split('|', 1) + [''])[1] or k.split('|')[0]} ×{v}"
                                                        for k, v in s.get("unrated_reasons", {}).items()) or "yok"), "",
         "Gerçekleşmemiş PnL: " + (f"{_n(s['unrealized_now']['value_usdt'])} USDT ({s['unrealized_now']['positions']} açık pozisyon, okuma {fmt_ts(s['unrealized_now']['at_ms'])}) — {s['unrealized_now']['note']}"
                                   if s["unrealized_now"] else "N/A (kayıt yok)"), "",
         "Kapanış kaynakları: " + (", ".join(f"{CLOSE_TR.get(k, k)} {v}" for k, v in s["close_sources"].items()) or "—"), "",
         f"> {b['bias_note']}", ""] + _guards_lines(b.get("entry_guards_whatif")) + \
        _eod_lines(s.get("eod_reconciliation")) + _eod_snapshot_lines(s.get("eod_snapshot")) + \
        _integrity_lines(s.get("snapshot_integrity")) + _be_lines(s.get("breakeven")) + \
        _pp_lines(s.get("profit_protection")) + _exc_lines(s.get("excursions")) + _regime_lines(s.get("regime_summary")) + \
        _protection_lines(b.get("protection")) + _lifecycle_lines(b.get("order_lifecycle")) + \
        _funnel_lines(b.get("cycle_funnel")) + _diag_lines(b.get("signal_diagnostics")) + \
        _mono_lines(b.get("score_monotonicity")) + [
         "## 2. Strateji bazında analiz", ""]
    for st in b["strategies"]:
        dd, p = st["day"], st["card_primary"] or {}
        L += [f"### {st['name'] or st['strategy_id']} (`{st['strategy_id']}`) — **{st['label']}**",
              f"_{LABEL_TR[st['label']]}_ · " + "; ".join(st["label_reasons"]), "",
              f"Sürüm `{st['version'] or 'N/A'}` · mum {p.get('timeframe') or 'N/A'} · semboller {', '.join(p.get('symbols') or []) or '—'} · "
              f"{'etkin' if st['active'] else 'pasif' if st['active'] is not None else 'N/A'}", "",
              f"- Ham sinyal: {dd['raw_signals']} ({', '.join(f'{k} {v}' for k, v in dd['raw_by_direction'].items()) or '—'}); "
              f"etkin olmadığı için sayılmayan: {dd['ignored_signals']}",
              f"- Orkestratör seçti: {dd['selected_by_orchestrator']} · çakışma: {dd['conflicts_with'] or '—'}",
              f"- Sonuçlar: {dd['outcomes'] or '—'}",
              f"- Risk ret gerekçeleri: {dd['risk_reasons'] or '—'} · engeller: {dd['outcome_reasons'] or '—'}",
              f"- Koşul geçme oranları: {dd['conditions_pass_rate'] or 'kayıt yok'}",
              f"- Sinyal puanı: n={dd['signal_score']['n']} ort {_n(dd['signal_score']['mean'], 1)} · kısmi (haber bilinmiyor) {dd['signal_score']['partial']}",
              f"- Karar anında haber: {dd['news_status_at_decision'] or '—'} · veri durumu: {dd['data_status_at_decision'] or '—'}",
              f"- İşlem: açılan {dd['opened']} · kapanan {dd['closed']} · gün sonu açık {dd['open_at_day_end']}", "",
              _tbl(["Pencere (tüm sürümler)", "Kapanan", "Net tam", "Puanlanabilir", "Net PnL", "Beklenti", "Ort. R", "PF",
                    "Maks. düşüş", "Ort. kazanç", "Ort. zarar", "K/Z"],
                   [[f"{k} gün", w["closed"], w["net_complete_n"], w["scoreable"], _n(w["net_pnl_usdt"]), _n(w["expectancy_usdt"]),
                     _n(w["avg_r"]), _n(w["profit_factor"]), _n(w["max_drawdown_usdt"]), _n(w["avg_win_usdt"]),
                     _n(w["avg_loss_usdt"]), f"{w['wins']}/{w['losses']}"]
                    for k, w in ((int(k), v) for k, v in st["windows"].items())]),
              f"_Pencere tüm sürümleri birleştirir: {CO_MIXED_NOTE}._", "",
              "Skorlar: " + (f"performans {p.get('performance_score')} · güven {p.get('confidence_score')} (n={p.get('scoreable_trades')})"
                             if (p.get("progress") or {}).get("ready") else
                             f"henüz hazır değil — {(p.get('progress') or {}).get('scoreable', 0)}/20 puanlanabilir kapanmış işlem"), ""]
        L += _cohort_lines(st)
        if st["closed_trades"]:
            L.append(_tbl(["Sembol", "Yön", "Giriş→Çıkış", "Kapanış", "Net", "R", "Puan", "MFE/MAE R", "Stop değişimi"],
                          [[t["symbol"], t["direction"], f"{_n(t['entry_avg'], 6)}→{_n(t['exit_avg'], 6)}",
                            CLOSE_TR.get(t["close_source"], t["close_source"]) + (f" ({t['exit_reason_bot']})" if t["exit_reason_bot"] else ""),
                            _n(t["net_pnl_usdt"]), _n(t["r_multiple"]), t["trade_score"] if t["trade_score"] is not None else f"UNRATED ({t['unrated_reason'] or t['rating_status']})",
                            f"{t['excursion']['mfe_r']}/{t['excursion']['mae_r']}" if t["excursion"] else "N/A",
                            len(t["stop_timeline"]) if t["stop_timeline"] is not None else "N/A"] for t in st["closed_trades"]]))
        for h in st["hypotheses"]:
            L += [f"**{h['label']} — {h['title']}**", f"- Değişiklik: {h['change']}", f"- Gerekçe: {h['rationale']}",
                  f"- Etkilenen: {h['strategy_id']} {h.get('strategy_version') or ''} · {h.get('timeframe') or ''} · {', '.join(h.get('symbols') or [])}",
                  f"- Lehte: {h['evidence_for']} · Aleyhte: {h['evidence_against']}",
                  f"- Beklenen yarar: {h['expected_benefit']} · Yan etki: {h['side_effects']}",
                  f"- Test planı: {h['test_plan']['backtest']} {h['test_plan']['walk_forward']} {h['test_plan']['out_of_sample']}",
                  f"- Önceden belirlenen başarı ölçütü: {h['success_criteria']}", ""]
    L += ["## 3. Yeni strateji hipotezleri", ""]
    if b["new_strategy_ideas"]:
        for i in b["new_strategy_ideas"]:
            L += [f"**{i['label']} — {i['title']}** (kanıt: {i['evidence']})", f"- Giriş: {i['entry']}", f"- Çıkış: {i['exit']}",
                  f"- Stop: {i['stop']}", f"- Rejim: {i['regime']} · Sembol/mum: {i['symbols_timeframe']}",
                  f"- Farkı: {i['difference']} · Zayıf yön: {i['weaknesses']}",
                  f"- Test: {i['test_plan']['walk_forward']} {i['test_plan']['out_of_sample']}", ""]
    else:
        L += ["Bugünkü kayıtlarda yeni bir strateji hipotezini destekleyen ölçülmüş bir desen bulunamadı. "
              "Analist (ChatGPT) aşağıdaki verilerden kendi hipotezlerini üretebilir; her hipotez ölçülebilir giriş/çıkış, "
              "stop, rejim ve walk-forward + out-of-sample test planı içermelidir.", ""]
    if b["manual_trades"]:
        L += ["## 4. Manuel (botun açmadığı) işlemler", "",
              _tbl(["Sembol", "Yön", "Net", "Kapanış"], [[t["symbol"], t["direction"], _n(t["net_pnl_usdt"]),
                                                       CLOSE_TR.get(t["close_source"], t["close_source"])] for t in b["manual_trades"]]),
              "Stratejiye puanlanmaz.", ""]
    L += _tuning_lines(b.get("cloud_tuning"))
    L += _sentiment_lines(b.get("news_sentiment"))
    if b.get("research"):
        if b["research"].get("error"):
            L += ["## Araştırma laboratuvarı", "", f"Bölüm üretilemedi: {b['research']['error']}", ""]
        else:
            from research import report as RS
            L += RS.lines(b["research"])
    L += ["## Notlar", ""] + [f"- {x}" for x in b["notes"]] + [
        "", f"Kayıt kaynakları: defter {'var' if b['records']['ledger'] else 'YOK'} · orkestratör kararı "
            f"{b['records']['orchestrator_runs'] if b['records']['orchestrator_runs'] is not None else 'YOK'} · karar anlık görüntüsü "
            f"{b['records']['decision_snapshots'] if b['records']['decision_snapshots'] is not None else 'YOK'}", "",
        "Etiketler: " + " · ".join(f"`{k}` {v}" for k, v in LABEL_TR.items()), "",
        "Yazılım: " + str((b.get("software") or {}).get("app_version")) + " · uygulanan paketler: " +
        ", ".join(f"{c['id']} ({c['date']})" for c in (b.get("software") or {}).get("changes") or []), "",
        "<details><summary>Ham JSON (analist için)</summary>", "", "```json",
        json.dumps({k: b[k] for k in ("day", "summary", "strategies", "new_strategy_ideas")}, ensure_ascii=False, default=str)[:180000],
        "```", "</details>"]
    return "\n".join(L)


def _protection(trades, from_ms, to_ms) -> dict:
    """OPT-003 A1: protection latency (fill -> active stop) and PROTECTION_FAILED as operational safety events."""
    from binance_link import protection_metrics as PM
    try:
        return {"day": PM.latency_report(trades, from_ms, to_ms),
                "last30": {k: v for k, v in PM.latency_report(trades, to_ms - 30 * DAY_MS, to_ms).items()
                           if k not in ("failures", "slowest", "unrated")}}
    except Exception as e:                                       # noqa: BLE001 - a report section never breaks the report
        return {"error": f"{type(e).__name__}: {e}"[:200]}


def _funnel(runs, snaps, snaps30, trades, cycles, from_ms, to_ms) -> dict:
    try:
        return cycle_funnel(runs, snaps, snaps30, trades, cycles, from_ms, to_ms)
    except Exception as e:                                       # noqa: BLE001 - a report section never stops the report
        return {"error": f"{type(e).__name__}: {e}"[:200]}


def _diag(store, from_ms, to_ms, funnel) -> dict:
    """OPT-004 T26: per-strategy stage funnel + condition pass rates of the day (reports.signal_diag, read path)."""
    try:
        return SD.diagnostics(store, from_ms, to_ms, funnel=funnel)
    except Exception as e:                                       # noqa: BLE001 - a report section never stops the report
        return {"schema": SD.SCHEMA, "status": "UNRATED", "unrated_reason": f"ERROR:{type(e).__name__}",
                "strategies": {}, "unclassified_codes": {}}


def _diag_lines(r) -> list:
    if not r:
        return []
    L = ["## Sinyal teşhisi", ""]
    if r.get("status") != "OK" and not r.get("strategies"):
        return L + [f"UNRATED — {r.get('unrated_reason')}. Eksik veri sıfır sayılmadı.", ""]
    L += [f"Okunan koşu: {r.get('runs_read')} · {r.get('note') or ''}", ""]
    for sid, s in sorted((r.get("strategies") or {}).items()):
        if s["status"] != "OK":
            L.append(f"- `{sid}`: UNRATED — {s['unrated_reason']}")
            continue
        L += ["", f"**{sid}**", ""]
        rows = []
        for n in SD.STAGES:
            st = s["stages"][n]
            rows.append([n, st["in"], st["passed"], st["rejected"],
                         f"%{_n(st['rate'] * 100, 1)}" if st["rate"] is not None else f"UNRATED ({st['unrated_reason']})",
                         ", ".join(f"{k} ×{v}" for k, v in list(st["reasons"].items())[:4]) or "—"])
        L.append(_tbl(["Aşama", "Giren", "Geçen", "Elenen", "Geçme", "Başlıca nedenler"], rows))
        if s["conditions"]:
            L.append("Koşul geçme oranı (tüm değerlendirmeler): " + "; ".join(
                f"{k} %{_n(v['rate'] * 100, 0)}" for k, v in list(s["conditions"].items())[:12] if v["rate"] is not None))
    if r.get("unclassified_codes"):
        L += ["", "UNCLASSIFIED kodlar: " + ", ".join(f"{k} ×{v}" for k, v in r["unclassified_codes"].items())]
    return L + [""]


def _eod_lines(r) -> list:
    if not r:
        return []
    L = [f"Gün sonu açık pozisyon mutabakatı: **{r['status']}**" +
         (f" ({', '.join(r['reasons'])})" if r.get("reasons") else ""),
         f"Defter: {r['ledger_open']} açık · Binance Demo: {r['exchange_open'] if r['exchange_open'] is not None else 'N/A'}"
         f" · eşleşen {len(r['matched'])} · yalnız defterde {len(r['ledger_only'])} · yalnız Binance'te {len(r['exchange_only'])}"
         + (f" · okuma {fmt_ts(r['reading_ms'])}" if r.get("reading_ms") else ""),
         "Gerçekleşmemiş PnL: toplam " + _n(r["unrealized_total_usdt"]) + " · pozisyon toplamı " + _n(r["unrealized_sum_usdt"]) +
         " · fark " + _n(r["unrealized_identity_difference_usdt"], 6) + " · bot " + _n(r["unrealized_bot_usdt"]) +
         " · manuel/bilinmeyen " + _n(r["unrealized_manual_usdt"]) + " USDT"]
    for lab, k in (("Yalnız defterde", "ledger_only"), ("Yalnız Binance'te", "exchange_only")):
        if r.get(k):
            L.append(f"{lab}: " + "; ".join(f"{x['symbol']} {x['direction']} ({', '.join(x['cycle_ids']) or '—'})"
                                            for x in r[k][:10]))
    return L + [""]


def _eod_snapshot_lines(r) -> list:
    """T08: the frozen end-of-day record as stored (hash re-verified at read time)."""
    if not r:
        return []
    L = [f"Gün sonu değiştirilemez kayıt: **{r['status']}**" + (f" ({', '.join(r['reasons'])})" if r.get("reasons") else ""),
         f"Kayıt: {r.get('label') or 'yok'} · alındı {fmt_ts(r.get('taken_ms'))} · pozisyon okuması {fmt_ts(r.get('positions_ms'))}"
         f" · hash {(r.get('content_hash') or 'yok')[:16]} · doğrulama "
         + ("evet" if r.get("verified") else "HAYIR") + (f" ({r['verified_method']})" if r.get("verified_method") else ""),
         f"Açık pozisyon {r['positions_count'] if r.get('positions_count') is not None else 'N/A'} · "
         f"gerçekleşmemiş PnL {_n(r.get('unrealized_pnl_usdt'))} · cüzdan {_n(r.get('wallet_usdt'))} · "
         f"özsermaye {_n(r.get('equity_usdt'))} USDT",
         "Bu kayıt bir kez yazılır, sonradan güncellenmez; okunamayan değer sıfır sayılmaz."]
    return L + [""]


def _integrity_lines(r) -> list:
    """T07: were the day's decision snapshots still the records that were written?"""
    if not r:
        return []
    L = [f"Karar kaydı değişmezliği: **{r['status']}**" + (f" ({', '.join(r['reasons'])})" if r.get("reasons") else ""),
         f"Kayıt {r['total']} · doğrulanan {r['canonical']} (kanonik) + {r['legacy']} (eski anahtar biçimi) · "
         f"hash'i olmayan {r['hash_missing']} · uyuşmayan {r['mismatch']} · "
         f"reddedilen üzerine yazma {r.get('store_conflicts_total', 0)}"]
    if r.get("mismatch_ids"):
        L.append("Uyuşmayan kayıtlar: " + ", ".join(str(x) for x in r["mismatch_ids"]))
    if r.get("hash_missing_ids"):
        L.append("Hash'i olmayan kayıtlar: " + ", ".join(str(x) for x in r["hash_missing_ids"]))
    if r.get("duplicate_signals"):
        L.append("Aynı sinyal için farklı kayıt: " + "; ".join(
            f"{x['ref_id']} ({', '.join(str(i) for i in x['record_ids'])})" for x in r["duplicate_signals"]))
    if r.get("store_conflicts"):
        L.append("Reddedilen yazma denemeleri: " + "; ".join(
            f"{c.get('kind')} {c.get('record_id')} ({c.get('stored_fingerprint')} ← {c.get('rejected_fingerprint')})"
            for c in r["store_conflicts"]))
    L.append("Hiçbir kayıt yeniden yazılmadı veya düzeltilmedi; bu bölüm yalnızca denetimdir.")
    return L + [""]


def _funnel_lines(f) -> list:
    if not f:
        return []
    if f.get("error"):
        return ["## Sinyal → dolum hunisi (Cycle ID)", "", f"Hesaplanamadı: {f['error']}", ""]
    s = f["stages"]
    L = ["## Sinyal → dolum hunisi (Cycle ID)", "",
         _tbl(["Sinyal", "Risk onayı", "Emir (karar kaydı)", "Adaptör kaydı", "Binance dolum", "Cycle açıldı", "Cycle kapandı"],
              [[s["signals"], s["risk_approved"], s["order_submitted"], s["adapter_recorded"], s["exchange_filled"],
                s["cycle_opened"], s["cycle_closed"]]]),
         "Kaybolduğu adım: " + (", ".join(f"{k} ×{v}" for k, v in sorted(f["stopped_at"].items())) or "yok"),
         f"Karar kaydı bulunmayan bot Cycle'ları: {f['orphan_cycles_n']}" +
         (" — " + ", ".join(f"{x['symbol']} {x['cycle_id']}" for x in f["orphan_cycles"][:8]) if f["orphan_cycles_n"] else ""),
         f"_{f['note']}_", ""]
    return L


def _lifecycle(trades, from_ms, to_ms) -> dict:
    """OPT-003 A4: ORDER_SUBMITTED is not an opened trade - adapter states per strategy."""
    try:
        from binance_link.lifecycle import lifecycle
        return lifecycle(trades, from_ms, to_ms)
    except Exception as e:                                       # noqa: BLE001
        return {"error": f"{type(e).__name__}: {e}"[:200]}


def _lifecycle_lines(lc) -> list:
    if not lc:
        return []
    if lc.get("error"):
        return ["## Emir yaşam döngüsü", "", f"Hesaplanamadı: {lc['error']}", ""]
    cols = ["submitted_to_adapter", "UNSUPPORTED_IN_ENVIRONMENT", "CANCELLED_BEFORE_SEND", "OTHER_PRECHECK",
            "exchange_accepted", "REJECTED", "EXPIRED", "CANCELED", "PARTIALLY_FILLED", "opened"]
    rows = [[sid] + [v.get(k, 0) for k in cols] + [", ".join(f"{s} ×{n}" for s, n in v["unsupported_symbols"].items()) or "—"]
            for sid, v in lc.items()]
    return ["## Emir yaşam döngüsü (Binance Demo adaptörü)", "",
            "Adaptöre gönderilen emir AÇILMIŞ İŞLEM SAYILMAZ; açılan = Binance'te dolum görülen.", "",
            _tbl(["Strateji", "Adaptöre", "Ortamda desteklenmiyor", "Gönderilmeden iptal", "Diğer ön kontrol",
                  "Binance kabul", "Ret", "Süresi doldu", "İptal", "Kısmi dolum", "Açılan", "Desteklenmeyen semboller"], rows), "",
            "Açılmayan girişlerin hata sınıfı (OPT-004 T30):", "",
            _tbl(["Strateji", "RISK_REJECT", "API_ERROR", "DATA_MISSING", "DEMO_UNSUPPORTED", "CANCELLED", "OTHER"],
                 [[sid] + [v.get("error_" + k, 0) for k in ("RISK_REJECT", "API_ERROR", "DATA_MISSING", "DEMO_UNSUPPORTED",
                                                           "CANCELLED", "OTHER")] for sid, v in lc.items()]), ""]


SCORE_BUCKETS = ((0, 50), (50, 65), (65, 80), (80, 101))
MONO_MIN_N = 20


def score_monotonicity(cycles) -> dict:
    """OPT-004 T16/T17: does a higher entry signal score go with a better result?  Closed, RATED bot trades only
    (score and R both known).  Buckets + Spearman rank correlation; under MONO_MIN_N trades -> UNRATED (no verdict)."""
    rows = [(float(c["signal_score"]), float(c["r_multiple"])) for c in cycles
            if c.get("origin") == "BOT" and c.get("status") == "CLOSED" and c.get("signal_score") is not None
            and c.get("r_multiple") is not None]
    out = {"n": len(rows), "excluded_unscored_or_unrated": sum(1 for c in cycles if c.get("origin") == "BOT"
                                                                and c.get("status") == "CLOSED") - len(rows),
           "buckets": []}
    for lo, hi in SCORE_BUCKETS:
        b = [r for s_, r in rows if lo <= s_ < hi]
        out["buckets"].append({"range": f"{lo}–{min(hi, 100)}", "n": len(b),
                               "avg_r": round(sum(b) / len(b), 3) if b else None,
                               "win_share": round(sum(1 for r in b if r > 0) / len(b), 3) if b else None})
    if len(rows) < MONO_MIN_N:
        return {**out, "status": "UNRATED", "spearman": None,
                "note": f"en az {MONO_MIN_N} puanlı ve R'si bilinen kapanmış işlem gerekli"}

    def ranks(v):
        o = sorted(range(len(v)), key=lambda i: v[i])
        r = [0.0] * len(v)
        i = 0
        while i < len(o):
            j = i
            while j + 1 < len(o) and v[o[j + 1]] == v[o[i]]:
                j += 1
            for k in range(i, j + 1):
                r[o[k]] = (i + j) / 2 + 1
            i = j + 1
        return r
    a, b = ranks([x for x, _ in rows]), ranks([y for _, y in rows])
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    num = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    den = (sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b)) ** 0.5
    rho = num / den if den else None
    known = [x["avg_r"] for x in out["buckets"] if x["avg_r"] is not None]
    mono = all(known[i] <= known[i + 1] for i in range(len(known) - 1)) if len(known) >= 2 else None
    return {**out, "status": "MEASURED", "spearman": None if rho is None else round(rho, 3), "monotonic": mono,
            "note": "gözlem: puan formülü değiştirilmez (kalibrasyon kullanıcı kararı)"}


def _mono_lines(m) -> list:
    if not m:
        return []
    L = ["### Sinyal puanı ↔ sonuç (monotonluk)", "",
         f"Durum: {m['status']} · işlem {m['n']} · dışarıda kalan {m['excluded_unscored_or_unrated']}"
         + (f" · Spearman {m['spearman']} · monoton: {m['monotonic']}" if m["status"] == "MEASURED" else f" · {m['note']}"), "",
         _tbl(["Puan", "İşlem", "Ort. R", "Kazanan payı"],
              [[b["range"], b["n"], _n(b["avg_r"]), _n(b["win_share"])] for b in m["buckets"]]), ""]
    return L


def _software() -> dict:
    try:
        from memobot.version import software_info
        return software_info()
    except Exception:                                            # noqa: BLE001
        return {"app_version": None}


def _protection_lines(p) -> list:
    if not p or p.get("error"):
        return ["## Koruma güvenliği", "", f"Hesaplanamadı: {(p or {}).get('error')}", ""]
    d, m = p["day"], p["last30"]

    def row(lab, x):
        return [lab, x["count"], x["min_ms"], x["mean_ms"], x["median_ms"], x["p95_ms"], x["p99_ms"], x["max_ms"],
                x["over_60s"], x["unprotected_total_ms"], x["protection_failures"]]
    L = ["## Koruma güvenliği (ilk dolum → Binance'te aktif stop, ms)", "",
         _tbl(["Dönem", "İşlem", "Min", "Ort.", "Medyan", "P95", "P99", "Maks.", ">60 sn", "Korumasız toplam", "PROTECTION_FAILED"],
              [row("Gün", d), row("Son 30 gün", m)]),
         "Ölçüm yöntemi (gün): " + (", ".join(f"{k} {v}" for k, v in (d.get("methods") or {}).items()) or "—") +
         ". ACCEPTED_LEGACY = eski kayıt: Binance'in emri kabul ettiği an (eski kayıtlarda verified_ms 60 sn'lik yeniden "
         "doğrulamayla ezildiği için kullanılmadı).", ""]
    if d.get("by_method") is not None:
        def mrow(lab, src):
            return [[k, v["count"], v["min_ms"], v["median_ms"], v["p95_ms"], v["max_ms"]]
                    for k, v in (src.get("by_method") or {}).items()] if lab else []
        L += ["Yöntem bazında (saat farkı düzeltilmiş: ilk dolum Binance saati, diğerleri yerel saat; kırpma yok; "
              "üç yöntem karıştırılmaz):", "",
              _tbl(["Yöntem", "İşlem", "Min", "Medyan", "P95", "Maks."], mrow("gün", d)), ""]
        if m.get("by_method"):
            L += ["Son 30 gün:", "", _tbl(["Yöntem", "İşlem", "Min", "Medyan", "P95", "Maks."], mrow("30", m)), ""]
        sg = d.get("segments") or {}
        names = {"fill_to_request": "dolum → istek", "request_to_ack": "istek → kabul",
                 "ack_to_active": "kabul → aktif", "fill_to_active": "dolum → aktif"}
        L += ["Aşamalar (yalnızca TIMELINE kayıtları, ms; negatif değer saat/sıra farkını gösterir):", "",
              _tbl(["Aşama", "İşlem", "Min", "Medyan", "P95", "Maks."],
                   [[names[k], v["count"], v["min_ms"], v["median_ms"], v["p95_ms"], v["max_ms"]] for k, v in sg.items()]), ""]
        ur = d.get("unrated") or {}
        if ur.get("count"):
            rs = ", ".join(f"{k} {v}" for k, v in (d.get("unrated_reasons") or {}).items())
            L += [f"UNRATED: {ur['count']} işlem derecelendirilemedi ({rs}). Eksik zaman 0 sayılmadı.", ""]
        else:
            L += ["UNRATED: yok.", ""]
        if d.get("clipped_negative_count"):
            L += [f"Not: {d['clipped_negative_count']} işlemde eski anahtarlar 0'a kırpıldı (en düşük ham değer "
                  f"{d['clipped_negative_min_ms']} ms); yöntem/aşama tabloları kırpılmamıştır.", ""]
    if d.get("failures"):
        L += ["PROTECTION_FAILED olayları (operasyonel güvenlik; strateji başarısızlığı olarak sayılmaz):", "",
              _tbl(["Sembol", "Strateji", "Aşama", "Binance kodu", "Korumasız süre (ms)", "Ayrıntı"],
                   [[f["symbol"], f["strategy_id"], f["stage"], f["binance_code"], f["unprotected_ms"], (f["detail"] or "")[:90]]
                    for f in d["failures"]]), ""]
    return L


def _guards_lines(w) -> list:
    if not w:
        return []
    c = w["combined"]
    L = [f"### Giriş korumaları olsaydı (son {w['days']} gün, bot işlemleri)", "",
         f"Durum: {'AÇIK' if w['enabled_now'] else 'KAPALI'} (ayar kaynağı: {w.get('settings_source', '—')}) — bu bölüm yalnızca bilgi; hiçbir ayar değişmedi. "
         f"Açıp açmamak senin kararın. Neti eksik {w['excluded_incomplete']} işlem hesaba katılmadı.", "",
         _tbl(["Kural", "İşlem", "Açılmayacaktı", "Bunların kazançlısı", "Net (gerçek)", "Net (olsaydı)", "Fark", "Kaçınılan komisyon"],
              [[lab, r["trades"], r["skipped"], r["skipped_winners"], _n(r["net_before_usdt"]), _n(r["net_after_usdt"]),
                _n(r["difference_usdt"]), _n(r["fees_avoided_usdt"])]
               for lab, r in [("Üçü birlikte", c)] + [(w["labels"][k], v) for k, v in w["each"].items()]]),
         "Ayarlar: " + ", ".join(f"{k}={v}" for k, v in c["settings"].items()) + f". Not: {c['note']}.", ""]
    return L


def _adapter_line(f) -> str:
    """İşlem defteri (Binance dolumları) ile Binance Demo adaptörünün kendi komisyonu aynı işlem için karşılaştırılır."""
    n = f.get("adapter_commission_checked_n")
    if not n:
        return "Komisyon çapraz kontrolü (defter ↔ adaptör): karşılaştırılabilir işlem yok."
    m = f.get("adapter_commission_mismatch_n") or 0
    if not m:
        return f"Komisyon çapraz kontrolü (defter ↔ adaptör): {n} işlemde aynı."
    det = ", ".join(f"{x['symbol']} {x['diff_usdt']:+.6f}" for x in f.get("adapter_commission_mismatches") or [])
    return f"Komisyon çapraz kontrolü (defter ↔ adaptör): {n} işlemin {m} tanesinde FARK var ({det}). Raporda defter değeri kullanıldı."


# ------------------------------------------------------------------------------------------------ bulut optimizasyonu
_ST_TR = {"PASSED": "KAPIDAN GEÇTİ", "REJECTED": "kapıda kaldı", "NO_DATA": "sonuç yok"}


def _pctx(x):
    return "—" if x is None else f"{float(x):+.2f}%"


def _f2(x):
    return "—" if x is None else f"{float(x):.2f}"


def _pv(v):
    if isinstance(v, float):
        return f"{v:g}"
    return str(v)


def _params_txt(p, keys=None):
    p = p or {}
    return ", ".join(f"{k}={_pv(p[k])}" for k in (keys or sorted(p)) if k in p) or "—"


def _tuning_lines(t) -> list:
    """BULUT OPTİMİZASYONU bölümü.  Kapıdan geçen olmasa da ChatGPT yorumu için DURUM + ARAŞTIRMA ÖZETİ hep yazılır:
    bulut senkron/plan durumu, son koşu (o gün yoksa en son işlenen, tarihiyle), strateji başına kapı kontrolleri
    (değer vs eşik), en iyi 5 aday, parametre önemi, ilk 5'te parametre aralıkları vs mevcut değer, görülmemiş dönem."""
    L = ["## 5. BULUT OPTİMİZASYONU (Otomatik Backtest)", ""]
    if not t:
        return L + ["_Bu süreçte otomatik ayar döngüsü yok._", ""]
    if t.get("error"):
        return L + [f"_Bölüm üretilemedi: {t['error']}_", ""]
    g, cl = t.get("gates") or {}, t.get("cloud") or {}
    plan = cl.get("plan") or {}
    pp = cl.get("plan_pushed") or {}
    li = cl.get("last_import") or {}
    L += ["**Durum:**", ""]
    if not cl:
        L += ["- Bulut senkron bu süreçte bağlı değil."]
    L += [
          f"- Bulut senkron: {'açık' if cl.get('enabled') else 'KAPALI'} · son kontrol {fmt_ts(cl.get('last_check_ms'))}"
          f" · son içe aktarma {fmt_ts(li.get('at_ms'))} ({li.get('id') or '—'}) · toplam içe aktarılan "
          f"{cl.get('imported_count', 0)} koşu" + (f" · **son hata:** {cl['last_error']}" if cl.get("last_error") else ""),
          f"- Aktif plan ({'bot' if plan.get('source') == 'bot' else 'repo varsayılanı'}): stratejiler "
          f"{', '.join(plan.get('strategies') or []) or '—'} · coinler {', '.join(plan.get('symbols') or []) or '—'} · "
          f"{plan.get('window_days') or '—'} gün · strateji başına {plan.get('n_trials') or '—'} deneme · {plan.get('folds') or '—'} katman · "
          f"görülmemiş dönem {plan.get('holdout_days', '—')} gün · GitHub'a gönderim: "
          + (f"{'OK' if pp.get('ok') else 'BAŞARISIZ'} {fmt_ts(pp.get('at_ms'))}" + ("" if pp.get("ok") else f" ({pp.get('message')})")
             if pp else "hiç gönderilmedi"),
          f"- Zamanlama: {cl.get('schedule') or '—'} · bugüne kadar kapıdan geçirilen koşu {t.get('total_runs', 0)}",
          "- Strateji geçmişi: " + ("; ".join(f"{sid} {h['runs']} koşu / {h['passed']} geçti / canlı sürüm "
                                             f"v{(t.get('live_version') or {}).get(sid, 0)}"
                                             for sid, h in sorted((t.get("history") or {}).items())) or "henüz yok"), ""]
    if not cl:
        L = [x for x in L if not x.startswith(("- Bulut senkron:", "- Aktif plan"))]
    if not t.get("runs"):
        L += ["**Koşu özeti:** henüz kapıdan geçirilmiş bulut koşusu yok.", ""]
    for r in t.get("runs") or []:
        run = r.get("run") or {}
        L += [("**Son işlenen koşu (bugün yeni koşu yok; bu koşu " + fmt_ts(r["strategies"][0].get("at_ms")) +
               " tarihinde işlendi):** " if t.get("latest_fallback") else "**Koşu özeti:** ") +
              f"{r['run_id']} · veri {run.get('start')} – {run.get('end')} · {'/'.join(run.get('symbols') or [])} · "
              f"{len(r['strategies'])} strateji · strateji başına {run.get('n_trials')} deneme · "
              f"{'zamanlanmış' if run.get('trigger') == 'scheduled' else 'elle'} · funding hariç", ""]
        rows = []
        for d in r["strategies"]:
            c, rs = d.get("candidate") or {}, d.get("research") or {}
            m = c.get("metrics") or {}
            bm = rs.get("baseline_in_sample") or {}
            rows.append([d.get("strategy_name"),
                         f"{_pctx(bm.get('net_return_pct'))} / {_f2(bm.get('sharpe'))} / {bm.get('trades', '—')}"
                         if bm else "ölçülmedi (eski koşu)",
                         f"{_pctx(m.get('net_return_pct'))} / {_f2(c.get('sharpe'))} / {m.get('trades', '—')} / "
                         f"{_pctx(-abs(m['max_drawdown_pct'])) if m.get('max_drawdown_pct') is not None else '—'}",
                         _f2(c.get("dsr")), "—" if c.get("pbo") is None else f"{c['pbo']:.0%}",
                         "—" if c.get("consistency") is None else f"{c['consistency']:.0%}",
                         c.get("verdict") or "—", _ST_TR.get(d["status"], d["status"])])
        L += [_tbl(["Strateji", "Mevcut ayar: net / Sharpe / işlem", "En iyi aday: net / Sharpe / işlem / maks. düşüş",
                    "DSR", "PBO", "Tutarlılık", "Karar", "Kapı"], rows)]
        for d in r["strategies"]:
            c, rs = d.get("candidate") or {}, d.get("research") or {}
            L += [f"### {d.get('strategy_name')} ({d['strategy_id']}) — {_ST_TR.get(d['status'], d['status'])}", ""]
            if d["status"] == "NO_DATA":
                dg = rs.get("diagnostics") or {}
                L += [f"- Sonuç yok: {'; '.join(d.get('reasons') or [])}" +
                      (f" · örnek hata: {'; '.join(dg.get('sample_errors') or [])}" if dg.get("sample_errors") else ""), ""]
                continue
            ck = d.get("checks") or []
            L += ["- Kapı kontrolleri: " + "; ".join(
                f"{'✓' if x.get('ok') else '✗'} {x.get('label')} "
                f"{(format(x['value'], '.3g') if isinstance(x.get('value'), (int, float)) else (x.get('value') if x.get('value') is not None else '—'))}"
                + (f" (eşik {x['threshold']})" if x.get("threshold") is not None else "") for x in ck)]
            tr = rs.get("trials") or [None, None]
            L += [f"- Deneme: {tr[0]}/{tr[1]} tamamlandı · PBO (ilk adaylar arası aşırı uyum) "
                  f"{'—' if rs.get('pbo') is None else format(rs['pbo'], '.0%')}"]
            if rs.get("importances"):
                L += ["- Parametre önemi (sonucu en çok etkileyen): " +
                      ", ".join(f"{k} {v:.0%}" for k, v in rs["importances"].items())]
            if rs.get("param_ranges"):
                parts = []
                for k, x in rs["param_ranges"].items():
                    rng = (f"{_pv(x['min'])}–{_pv(x['max'])}" if x.get("min") is not None and x["min"] != x["max"]
                           else _pv(x["min"]) if x.get("min") is not None else "/".join(x.get("values") or []))
                    cur = x.get("current")
                    inside = (cur is not None and x.get("min") is not None and isinstance(cur, (int, float))
                              and x["min"] <= cur <= x["max"])
                    parts.append(f"{k}: ilk 5'te {rng}, mevcut {_pv(cur) if cur is not None else '—'}"
                                 + (" (aralıkta)" if inside else " (aralık DIŞI)" if cur is not None and
                                    x.get("min") is not None else ""))
                L += ["- Parametre eğilimi: " + "; ".join(parts)]
            if c.get("params"):
                diff = c.get("diff") or {}
                L += [f"- En iyi aday parametreleri: {_params_txt(c['params'])}" +
                      (f" · mevcuttan farkı: {', '.join(f'{k} {a}→{b}' for k, (a, b) in diff.items())}" if diff else "")]
            if rs.get("baseline_params"):
                L += [f"- Mevcut ayar: {_params_txt(rs['baseline_params'])}"]
            hw, bh = rs.get("holdout_window") or {}, rs.get("baseline_holdout") or {}
            if hw:
                L += [f"- Görülmemiş dönem {hw.get('start')} – {hw.get('end')} ({hw.get('days')} gün): mevcut ayar "
                      f"{_pctx(bh.get('net_return_pct'))} / {bh.get('trades', '—')} işlem; adaylar: " +
                      "; ".join(f"#{x['rank']} {_pctx(x.get('holdout_net_pct'))} / {x.get('holdout_trades', '—')} işlem"
                                for x in (rs.get("top") or [])[:3])]
            else:
                L += ["- Görülmemiş dönem testi bu koşuda yok (eski plan; yeni plan kaydedilince eklenir)."]
            if rs.get("top"):
                L += ["", _tbl(["#", "Net", "Sharpe", "İşlem", "Maks. düşüş", "DSR", "Tutarlılık", "Karar", "Parametreler"],
                               [[x["rank"], _pctx(x.get("net_return_pct")), _f2(x.get("sharpe")), x.get("trades", "—"),
                                 _pctx(-abs(x["max_drawdown_pct"])) if x.get("max_drawdown_pct") is not None else "—",
                                 _f2(x.get("dsr")), "—" if x.get("consistency") is None else f"{x['consistency']:.0%}",
                                 x.get("verdict") or "—", _params_txt(x.get("params"))] for x in rs["top"]])]
            if d["status"] == "PASSED":
                ap = d.get("applied") or {}
                L += [f"- " + (f"Backtest ayarına yazıldı (v{ap.get('version')}); canlı ayar onay bekliyor."
                               if ap.get("ok") else f"Backtest ayarına YAZILAMADI: {ap.get('error')}.")]
            L += [""]
    pend = t.get("pending") or []
    L += ["**Onay bekleyenler (canlıya geçiş):** " + ("yok" if not pend else ""), ""]
    for v in pend:
        diff = ", ".join(f"{k} {a}→{b}" for k, (a, b) in (v.get("diff") or {}).items())
        L += [f"- {v['strategy_id']} v{v['version']}: {diff}"]
    L += ["", f"Kapı eşikleri: DSR ≥ {g.get('min_dsr')}, PBO ≤ {g.get('max_pbo')}, tutarlılık ≥ {g.get('min_consistency')}, "
              f"işlem ≥ {g.get('min_trades')}, mevcut ayara göre Sharpe +{g.get('min_sharpe_gain')}, görülmemiş "
              f"dönemde mevcut ayardan kötü değil. Kapıdan kalan adayların parametreleri yalnız bilgi içindir (eğilim "
              f"yorumu); otomatik uygulanmaz. Bu sonuçlar geçmiş veri simülasyonudur, gerçekleşmiş işlem değildir; "
              f"canlı ayar yalnızca kullanıcı onayıyla değişir.", ""]
    return L


# ------------------------------------------------------------------------------------- haber duygu (gölge mod)
_LBL = {"BULLISH": "Yükseliş (Bullish)", "BEARISH": "Düşüş (Bearish)", "NEUTRAL": "Nötr"}


def _sentiment_lines(s) -> list:
    """HABER DUYGU ANALİZİ (gölge mod · FinBERT).  İşlem kararına girmez; isabet ölçülür.  10. günde
    DEĞERLENDİRME ZAMANI satırı çıkar (ChatGPT yorumcusu buna göre karar önerir)."""
    L = ["## 6. HABER DUYGU ANALİZİ (Gölge mod · FinBERT)", ""]
    if not s:
        return L + ["_Haber duygu analizi çalışmıyor (haber ajanı kapalı ya da başlamadı)._", ""]
    if s.get("error"):
        return L + [f"_Bölüm üretilemedi: {s['error']}_", ""]
    st, rv = s.get("status") or {}, s.get("review") or {}
    L += [f"**Model durumu:** {st.get('model')}" + (f" — {st.get('reason')}" if st.get("reason") else ""),
          f"**Gölge mod başlangıcı:** {fmt_ts(rv.get('started_ms'))} · değerlendirme tarihi {fmt_ts(rv.get('review_due_ms'))}"
          + ("" if rv.get("due") else f" ({rv.get('days_left')} gün kaldı)"), ""]
    if rv.get("due"):
        L += ["**⚠ DEĞERLENDİRME ZAMANI (10 gün doldu).** Aşağıdaki birikimli isabet tablosuna bakarak karar öner: "
              "(a) haber duygusunu sinyal puanının haber payına zayıf ağırlıkla ekle, (b) gölge modda biraz daha "
              "veri topla, (c) kaldır.  Ölçüt: yön isabeti %50'nin belirgin üstünde ve örnek sayısı yeterli mi "
              "(etiket başına en az ~30 ölçüm); ortalama hareket ücret + kaymayı (~%0,1) aşıyor mu.", ""]
    day, al = s.get("day") or {}, s.get("all") or {}
    L += [f"**Bugün:** {s.get('day_headlines', 0)} başlık, {day.get('labeled', 0)} etiketli "
          f"({', '.join(f'{_LBL[k]} {v}' for k, v in (day.get('by_label') or {}).items())}); "
          f"{day.get('coin_scoped', 0)} başlık belirli bir coin'e ait, kalanlar piyasa geneli (BTC ile ölçüldü).", ""]
    rows = []
    for h, row in (al.get("horizons") or {}).items():
        for lab in ("BULLISH", "BEARISH", "NEUTRAL"):
            x = row.get(lab) or {}
            rows.append([h, _LBL[lab], x.get("n", 0),
                         "—" if x.get("hit_rate") is None else f"{x['hit_rate']:.0%}",
                         "—" if x.get("avg_ret_pct") is None else f"{x['avg_ret_pct']:+.3f}%"])
    L += ["**Birikimli isabet (başlangıçtan bugüne):**", "",
          _tbl(["Ufuk", "Etiket", "Ölçüm", "Yön isabeti", "Ortalama fiyat hareketi"], rows)]
    if s.get("day_top"):
        L += ["**Bugünün güçlü etiketli başlıkları (güven ≥ 0,80):**", ""]
        L += [f"- {_LBL.get(x['label'], x['label'])} {x['score']:.2f} · {', '.join(x['coins'])} · {x['title'][:140]}"
              for x in s["day_top"]]
    L += ["", "Gölge mod: bu etiketler hiçbir işlem kararını etkilemez; yalnızca ileride kullanılıp kullanılmayacağına "
              "karar vermek için isabetleri ölçülür.", ""]
    return L
