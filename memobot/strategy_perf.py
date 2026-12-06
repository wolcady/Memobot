"""Strateji Performansı: one card per registered strategy, one performance GROUP per
(strategy, strategy version, market) - the version key already contains the code version and the configuration hash
(time frame, parameters, hours), so different settings are never pooled under one score.

Source: the Binance Demo trade ledger (reconciled trade cycles, binance_link/ledger.py).  Only closed, reconciled
cycles with a known risk (rating_status RATED) are scoreable; open cycles and cycles with missing risk / records are
counted separately with their reason and never enter the scores.

    trade_score        = clamp(round(50 + 25 R), 1, 100),  R = net_pnl_usdt / risked_amount_usdt   (ledger)
    performance_score  = arithmetic mean of the group's trade scores (every closed trade weighs the same)
    confidence_score   = round(50 + (G - 50) n / (n + 20)),  G = exp(mean ln trade_score)          (n = scoreable)

Below MIN_SAMPLE (20) scoreable trades the scores are NOT presented as ready: the card shows the real counter
(n / 20) and how many more are needed.  The confidence score is a sample-shrunk historical indicator - NOT a
probability of winning and no statistical certainty.
"""
from __future__ import annotations

import math
from collections import Counter

from . import cohorts as CO                                      # OPT-004 T27 (no import of this module at load time)

MIN_SAMPLE = 20
SAMPLE_K = 20
MARKET_LABEL = {"BINANCE_USDM_PERP": "Binance USDⓈ-M perpetual"}
UNRATED_TR = {"UNRATED_MISSING_RISK": "risk tutarı hesaplanamadı (ilk stop / miktar / çarpan eksik)",
              "UNRATED_INCOMPLETE_RECONCILIATION": "Binance kayıtları eksik (uzlaştırma tamamlanmadı)"}


def _market(c) -> str:
    cfg = ((c.get("entry_snapshot") or {}).get("strategy_config") or {})
    return cfg.get("market") or "BINANCE_USDM_PERP"


MANUAL_CLOSE_SOURCES = ("MEMOBOT_MANUAL", "BINANCE_MANUAL")


def recover_from_decision(c: dict, snap: dict | None) -> dict | None:
    """Trades opened before the version key / config were frozen on the trade: read them from the trade's own
    immutable decision snapshot (written when the order was sent).  Nothing is guessed: no snapshot -> None."""
    if not snap:
        return None
    sid = c.get("strategy_id")
    ver = (snap.get("scores") or {}).get("strategy_version_key")
    cv = (snap.get("signal") or {}).get("strategy_config_version")
    code = ((snap.get("evaluation") or {}).get("strategy_versions") or {}).get(sid)
    if not ver and cv and code:
        ver = f"{code}+{cv}"
    tf = (snap.get("decision") or {}).get("timeframe")
    if not ver and not tf:
        return None
    return {"strategy_version": ver, "timeframe": tf, "source": "karar kaydından (işlem açılırken yazılan değiştirilemez kayıt)"}


def _cfg(c, current: dict) -> tuple[dict | None, str]:
    """The group's settings: frozen at entry when recorded; else the CURRENT settings only if the version key's
    config hash matches them; else unknown (never guessed)."""
    snap = (c.get("entry_snapshot") or {}).get("strategy_config")
    if snap:
        return snap, "girişte kaydedildi"
    rec = c.get("_recovered")
    if rec and rec.get("timeframe"):
        cur = current.get(c.get("strategy_id")) or {}
        params = cur.get("params") if rec.get("strategy_version") and cur.get("version") == c.get("strategy_version") else None
        return {"timeframe": rec["timeframe"], "params": params, "market": "BINANCE_USDM_PERP"}, rec["source"]
    ver = c.get("strategy_version") or ""
    cur = current.get(c.get("strategy_id")) or {}
    if ver and cur.get("version") == ver:
        return {"timeframe": cur.get("timeframe"), "params": cur.get("params"), "hours": cur.get("hours"),
                "market": "BINANCE_USDM_PERP"}, "güncel ayar (sürüm anahtarı eşleşiyor)"
    return None, "kaydedilmemiş (eski işlem; sürüm anahtarı güncel ayarla eşleşmiyor)"


def group_stats(rows: list[dict]) -> dict:
    """rows: cycles of ONE group (already filtered)."""
    opened = len(rows)
    open_now = sum(1 for c in rows if c.get("status") == "OPEN")
    closed = [c for c in rows if c.get("status") == "CLOSED"]
    rated = [c for c in closed if c.get("rating_status") == "RATED" and c.get("realized_trade_score") is not None]
    excl = Counter(c.get("rating_status") or "UNKNOWN" for c in closed if c not in rated)
    n = len(rated)
    nets = [c.get("net_pnl_usdt") or 0.0 for c in rated]
    gp, gl = sum(x for x in nets if x > 0), -sum(x for x in nets if x < 0)
    rs = [c["r_multiple"] for c in rated if c.get("r_multiple") is not None]
    srcs = Counter(c.get("close_source") or "UNKNOWN" for c in closed)
    out = {"opened_trades": opened, "open_trades": open_now, "closed_trades": len(closed), "scoreable_trades": n,
           "close_sources": dict(sorted(srcs.items())),
           "manual_closes": sum(v for k, v in srcs.items() if k in MANUAL_CLOSE_SOURCES),
           "manual_closes_scoreable": sum(1 for c in rated if c.get("close_source") in MANUAL_CLOSE_SOURCES),
           "excluded": [{"code": k, "count": v, "reason": UNRATED_TR.get(k, k)} for k, v in sorted(excl.items())],
           "total_net_pnl_usdt": sum(nets) if rated else None, "avg_r": (sum(rs) / len(rs)) if rs else None,
           "profit_factor": (gp / gl) if gl > 0 else (None if gp == 0 else "INF"),
           "wins": sum(1 for c in rated if c.get("outcome") == "WIN"),
           "losses": sum(1 for c in rated if c.get("outcome") == "LOSS"),
           "breakeven": sum(1 for c in rated if c.get("outcome") == "BREAKEVEN"),
           "progress": {"scoreable": n, "required": MIN_SAMPLE, "remaining": max(0, MIN_SAMPLE - n),
                        "ready": n >= MIN_SAMPLE}}
    if n == 0:
        out.update(status="UNRATED", performance_score=None, confidence_score=None, geometric_mean=None,
                   status_reason="puanlanabilir kapanmış işlem yok")
        return out
    perf = sum(c["realized_trade_score"] for c in rated) / n
    g = math.exp(sum(math.log(c["realized_trade_score"]) for c in rated) / n)
    conf = round(50 + (g - 50) * n / (n + SAMPLE_K))
    if n < MIN_SAMPLE:
        # not presented as ready: the values exist but are withheld from the card until the sample reaches 20
        out.update(status="INSUFFICIENT_SAMPLE", performance_score=None, confidence_score=None, geometric_mean=None,
                   status_reason=f"{MIN_SAMPLE - n} puanlanabilir kapanmış işlem daha gerekli")
        return out
    out.update(status="READY", performance_score=round(perf, 1), confidence_score=conf, geometric_mean=round(g, 2),
               status_reason=None)
    return out


def _keep(c, f) -> bool:
    if f.get("symbol") and c.get("symbol") != f["symbol"]:
        return False
    if f.get("version") and c.get("strategy_version") != f["version"]:
        return False
    if f.get("market") and _market(c) != f["market"]:
        return False
    t = c.get("closed_ms") if c.get("status") == "CLOSED" else c.get("opened_ms")
    if f.get("from_ms") and (t or 0) < f["from_ms"]:
        return False
    if f.get("to_ms") and (t or 0) > f["to_ms"]:
        return False
    return True


def performance(cycles: list[dict], strategies: list[dict], f: dict, now_ms: int, ledger_note: str | None = None,
                recover=None, ledger_view: dict | None = None) -> dict:
    """strategies: [{strategy_id, name, number, active, version, timeframe, symbols, params, hours}] from the live
    strategy registry (nothing hard-coded here).  f: market / symbol / interval / from_ms / to_ms / version / sort.
    recover(cycle) -> decision snapshot of the trade (or None), used only for trades without a frozen version."""
    current = {s["strategy_id"]: s for s in strategies}
    fixed = []
    for c in cycles:
        if c.get("origin") == "BOT" and recover is not None and \
                (not c.get("strategy_version") or not (c.get("entry_snapshot") or {}).get("strategy_config")):
            try:
                rec = recover_from_decision(c, recover(c))
            except Exception:                                    # noqa: BLE001 - a read error leaves it unknown
                rec = None
            if rec:
                c = {**c, "_recovered": rec}
                if not c.get("strategy_version") and rec.get("strategy_version"):
                    c["strategy_version"] = rec["strategy_version"]
        fixed.append(c)
    cycles = fixed
    cards = []
    for s in strategies:
        sid = s["strategy_id"]
        groups: dict[tuple, list] = {}
        meta: dict[tuple, tuple] = {}
        for c in cycles:
            if c.get("origin") != "BOT" or c.get("strategy_id") != sid or not _keep(c, f):
                continue
            cfg, src = _cfg(c, current)
            if f.get("interval") and (cfg or {}).get("timeframe") != f["interval"]:
                continue
            key = (c.get("strategy_version") or "SÜRÜM_YOK", _market(c))
            groups.setdefault(key, []).append(c)
            if key not in meta or (meta[key][0] is None and cfg is not None):
                meta[key] = (cfg, src)
        cur_key = (s.get("version"), "BINANCE_USDM_PERP")
        show_cur = cur_key not in groups and not f.get("version") and not f.get("from_ms") and not f.get("to_ms") \
            and (not f.get("interval") or f["interval"] == s.get("timeframe")) \
            and (not f.get("market") or f["market"] == "BINANCE_USDM_PERP")
        if show_cur:
            groups[cur_key] = []
            meta[cur_key] = ({"timeframe": s.get("timeframe"), "params": s.get("params"), "hours": s.get("hours"),
                              "market": "BINANCE_USDM_PERP"}, "güncel ayar")
        out_groups = []
        for (ver, mkt), rows in groups.items():
            cfg, src = meta[(ver, mkt)]
            cs = CO.summarize_checks([CO.cohort_of(c) for c in rows]) if rows else {"provenance": None, "hash_check": None}
            out_groups.append({"cohort_provenance": cs["provenance"], "config_hash_check": cs["hash_check"],
                               "active_config": CO.active_label(ver == s.get("version"), cs["provenance"], cs["hash_check"]),"strategy_version": ver, "market": mkt, "market_label": MARKET_LABEL.get(mkt, mkt),
                               "is_current": ver == s.get("version"), "timeframe": (cfg or {}).get("timeframe"),
                               "params": (cfg or {}).get("params"), "config_source": src,
                               "symbols": sorted({c.get("symbol") for c in rows if c.get("symbol")}),
                               "first_opened_ms": min((c.get("opened_ms") or 0 for c in rows), default=None) or None,
                               "last_closed_ms": max((c.get("closed_ms") or 0 for c in rows), default=None) or None,
                               **group_stats(rows)})
        # the group shown first: the current settings if they have trades, else the group that has the most
        out_groups.sort(key=lambda g: (-(g["opened_trades"] > 0 and g["is_current"]), -g["opened_trades"],
                                       not g["is_current"], -(g["last_closed_ms"] or 0)))
        if not out_groups:
            continue                                                  # filtered out entirely
        tot = sum(g["opened_trades"] for g in out_groups)
        cards.append({"strategy_id": sid, "name": s.get("name"), "number": s.get("number"), "active": s.get("active"),
                      "current_version": s.get("version"), "current_timeframe": s.get("timeframe"),
                      "current_symbols": s.get("symbols"), "groups": out_groups, "primary": out_groups[0],
                      "totals": {"opened_trades": tot, "groups_with_trades": sum(1 for g in out_groups if g["opened_trades"]),
                                 "closed_trades": sum(g["closed_trades"] for g in out_groups),
                                 "manual_closes": sum(g["manual_closes"] for g in out_groups)}})
    key = {"performance": "performance_score", "confidence": "confidence_score", "net_pnl": "total_net_pnl_usdt"}.get(
        f.get("sort") or "", None)
    if key:
        cards.sort(key=lambda c: (c["primary"].get(key) is None, -(c["primary"].get(key) or 0), c.get("number") or 0))
    else:
        cards.sort(key=lambda c: c.get("number") or 0)
    manual = [c for c in cycles if c.get("origin") != "BOT" and _keep(c, f)]
    mclosed = [c for c in manual if c.get("status") == "CLOSED"]
    mnets = [c["net_pnl_usdt"] for c in mclosed if c.get("net_pnl_usdt") is not None]
    bot = [c for c in cycles if c.get("origin") == "BOT"]
    diag = {"ledger": ledger_view, "cycles_total": len(cycles), "bot_cycles": len(bot), "manual_unassigned_cycles": len(manual),
            "by_rating_status": dict(Counter(c.get("rating_status") or "?" for c in cycles)),
            "bot_without_version": sum(1 for c in bot if not c.get("strategy_version")),
            "recovered_from_decision": sum(1 for c in bot if c.get("_recovered")),
            "unrated_reasons": dict(Counter((c.get("unrated_reason") or "")[:120] for c in cycles
                                            if c.get("status") == "CLOSED" and c.get("rating_status") != "RATED"))}
    return {"now_ms": now_ms, "filters": {k: v for k, v in f.items()}, "min_sample": MIN_SAMPLE, "cards": cards,
            "strategies_total": len(strategies), "ledger_note": ledger_note, "diagnostics": diag,
            "manual_unassigned": {"opened": len(manual), "open": sum(1 for c in manual if c.get("status") == "OPEN"),
                                  "closed": len(mclosed), "total_net_pnl_usdt": sum(mnets) if mnets else None,
                                  "wins": sum(1 for c in mclosed if c.get("outcome") == "WIN"),
                                  "losses": sum(1 for c in mclosed if c.get("outcome") == "LOSS"),
                                  "breakeven": sum(1 for c in mclosed if c.get("outcome") == "BREAKEVEN"),
                                  "symbols": sorted({c.get("symbol") for c in manual if c.get("symbol")}),
                                  "note": "Botun AÇMADIĞI pozisyonlar (MANUAL/UNASSIGNED): sayılır ve sonuçları gösterilir, "
                                          "ama hiçbir stratejiye puanlanmaz (ilk stop / risk yok). Botun açıp senin manuel "
                                          "kapattığın işlemler ise kendi stratejisinde sayılır."},
            "formulas": {"trade_score": "clamp(round(50 + 25 × R), 1, 100); R = net PnL / riske edilen tutar",
                         "performance_score": "aynı grubun işlem puanlarının aritmetik ortalaması (her işlem eşit ağırlık)",
                         "confidence_score": "G = exp(ortalama(ln puan)); güven = round(50 + (G − 50) × n/(n+20))",
                         "threshold": f"{MIN_SAMPLE} puanlanabilir, uzlaştırılmış kapanmış işlem birikene kadar skorlar hazır "
                                      "sayılmaz (örneklem eşiği; istatistiksel kesinlik iddiası değildir)",
                         "confidence_note": "Güven skoru kazanma olasılığı DEĞİLDİR; geçmiş işlemlerden üretilen, "
                                            "örneklem büyüklüğüne göre 50'ye doğru daraltılmış bir göstergedir."},
            "options": {"symbols": sorted({c.get("symbol") for c in cycles if c.get("symbol")}),
                        "versions": sorted({c.get("strategy_version") for c in cycles if c.get("strategy_version")}),
                        "markets": sorted({_market(c) for c in cycles}) or ["BINANCE_USDM_PERP"],
                        "intervals": sorted({s.get("timeframe") for s in strategies if s.get("timeframe")})}}


def strategies_from_registry(settings, version_key) -> list[dict]:
    """Every registered strategy (suite registry + its saved settings) - nothing hard-coded."""
    from strategy_agent.suite.strategies import CLASSES, ORDER
    out = []
    for i, sid in enumerate(ORDER, 1):
        try:
            e = settings.get(sid) if settings is not None else {}
        except Exception:                                    # noqa: BLE001
            e = {}
        out.append({"strategy_id": sid, "name": CLASSES[sid].name, "number": i, "active": bool((e or {}).get("active")),
                    "version": version_key(sid), "timeframe": (e or {}).get("timeframe"),
                    "symbols": (e or {}).get("symbols") or [], "params": (e or {}).get("params"),
                    "hours": (e or {}).get("hours")})
    return out


def version_key_fn(orchestrator, settings):
    if orchestrator is not None and hasattr(orchestrator, "strategy_version_key"):
        return orchestrator.strategy_version_key
    from coordinator.scoring import config_version
    from strategy_agent.suite.strategies import VERSION

    def vk(sid):
        try:
            e = settings.get(sid)
        except Exception:                                    # noqa: BLE001
            e = None
        return f"{VERSION.get(sid, '?')}+{config_version(e) if e else 'cfg?'}"
    return vk


def parse_filters(q) -> dict:
    from memobot.portfolio import parse_filters as pf

    def one(k):
        v = q.get(k)
        return v[0] if isinstance(v, list) else v
    f = {k: v for k, v in pf({k: q.get(k) for k in ("from", "to") if q.get(k)}).items()}
    for k in ("market", "symbol", "interval", "version", "sort"):
        if one(k):
            f[k] = one(k)
    if f.get("sort") not in (None, "performance", "confidence", "net_pnl"):
        raise ValueError("sort: performance / confidence / net_pnl")
    return f
