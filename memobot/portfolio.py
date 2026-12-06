"""Binance Testnet / Demo account views: open positions (main screen), trade history (closed cycles) and the
Portföy dashboard.  Sources: the persistent trade ledger (Binance fills / income / positionRisk / account) and
the bot trade records (strategy, stop, target).  PAPER data is never included.  Realized and unrealized PnL
are kept apart; deposits / withdrawals / transfers are never trading PnL.  Every aggregate carries the
cycle ids behind it so the UI can open the underlying trades.
"""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from binance_link.ledger import CLOSE_SOURCE_TR, strategy_confidence

TSI = timezone(timedelta(hours=3))                    # Istanbul: UTC+3 all year
ENV_LABEL = "BINANCE DEMO / TESTNET — gerçek para değildir"
NON_TRADING_INCOME = ("TRANSFER", "WELCOME_BONUS", "CROSS_COLLATERAL_TRANSFER", "INTERNAL_TRANSFER", "DEPOSIT",
                      "WITHDRAW", "COIN_SWAP_DEPOSIT", "COIN_SWAP_WITHDRAW", "AUTO_EXCHANGE", "DELIVERED_SETTELMENT",
                      "STRATEGY_UMFUTURES_TRANSFER", "FEE_RETURN", "BFUSD_REWARD")


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def day_key(ms):
    return datetime.fromtimestamp(ms / 1000, TSI).strftime("%Y-%m-%d")


def _period_start(now_ms, kind):
    d = datetime.fromtimestamp(now_ms / 1000, TSI)
    if kind == "day":
        s = d.replace(hour=0, minute=0, second=0, microsecond=0)
    elif kind == "week":                               # ISO week, Monday 00:00 Istanbul
        s = (d - timedelta(days=d.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    elif kind == "month":
        s = d.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    else:
        return None
    return int(s.timestamp() * 1000)


# ------------------------------------------------------------------------------------------------ positions
def positions_view(link, now_ms) -> dict:
    tn = getattr(link, "testnet", None) if link is not None else None
    lg = getattr(link, "ledger", None) if link is not None else None
    if lg is None:
        return {"available": False, "env_label": ENV_LABEL, "positions": [],
                "message": "Binance Demo bağlantısı / işlem defteri bu süreçte yok"}
    trades = dict(getattr(tn, "trades", {}) or {})
    marks = dict(getattr(tn, "marks", {}) or {})
    open_bot = [tr for tr in trades.values() if tr.get("state") in ("OPEN", "CLOSING")]
    cycles = {(c["symbol"], c["position_side"]): c for c in lg.db.cycles(lg.env, "OPEN")}
    rows = []
    for p in lg.positions:
        bot = next((tr for tr in open_bot if tr.get("symbol") == p["symbol"] and tr.get("direction") == p["direction"]), None)
        cyc = cycles.get((p["symbol"], p["position_side"]))
        mk = marks.get(p["symbol"]) or {}
        stop = (bot or {}).get("stop") or {}
        tgt = (bot or {}).get("target") or {}
        rows.append({
            "symbol": p["symbol"], "direction": p["direction"], "position_side": p["position_side"],
            "amount": abs(p["amount"]), "entry_price": p["entry_price"],
            "mark_price": p["mark_price"], "mark_at_ms": lg.positions_ms,
            "bot_mark": mk.get("mark"), "bot_mark_at_ms": mk.get("at_ms"),
            "unrealized_pnl": p["unrealized_pnl"], "margin_usdt": p["margin_usdt"], "margin_kind": p["margin_kind"],
            "liquidation_price": p["liquidation_price"], "notional": p["notional"],
            "origin": "BOT" if bot else "MANUAL_UNASSIGNED",
            "strategy_id": (bot or {}).get("strategy_id"),
            "strategy_note": None if bot else "Memobot tarafından açılmadı: strateji atanmadı (MANUAL/UNASSIGNED)",
            "stop_loss": stop.get("price") if stop.get("verified_ms") else None,
            "stop_status": stop.get("status") if stop else None, "stop_verified_ms": stop.get("verified_ms"),
            "take_profit": tgt.get("price") if tgt.get("verified_ms") else None,
            "trade_cycle_id": (cyc or {}).get("cycle_id"), "bot_trade_id": (bot or {}).get("trade_id"),
            "signal_score": ((bot or {}).get("entry_scores") or {}).get("signal_score"),
            "strategy_confidence": ((bot or {}).get("entry_scores") or {}).get("strategy_confidence"),
        })
    acc = lg.account or {}
    return {"available": True, "env": lg.env, "env_label": ENV_LABEL, "synced_at_ms": lg.positions_ms,
            "sync_error": lg.positions_error, "position_mode": lg.position_mode, "positions": rows,
            "unrealized_total": sum(r["unrealized_pnl"] or 0 for r in rows),
            "margin_total": sum(r["margin_usdt"] or 0 for r in rows),
            "account": {k: acc.get(k) for k in ("at_ms", "wallet", "unrealized", "margin_balance", "available", "error")},
            "note": "Yalnızca Binance Demo hesabında gerçekten açık pozisyonlar (positionRisk). Marj, riske edilen "
                    "para değildir."}


# ------------------------------------------------------------------------------------------------ trades
def _slim_cycle(c):
    snap = c.get("entry_snapshot") or {}
    return {k: c.get(k) for k in (
        "cycle_id", "symbol", "position_side", "direction", "status", "origin", "strategy_id", "strategy_version",
        "opened_ms", "closed_ms", "entry_avg", "entry_qty", "exit_avg", "exit_qty", "close_source", "close_reason",
        "realized_pnl_usdt", "funding_net_usdt", "signed_commission_usdt", "net_pnl_usdt", "gross_pnl_usdt",
        "risked_amount_usdt", "r_multiple", "return_on_risk_pct", "realized_trade_score", "outcome", "rating_status",
        "unrated_reason", "reconciliation", "missing", "reductions", "commission_by_asset", "risk_basis",
        "bot_trade_id", "signal_id", "pre_ledger")} | {
        "close_source_tr": CLOSE_SOURCE_TR.get(c.get("close_source"), c.get("close_source")),
        "partial_closes": max(0, len(c.get("reductions") or []) - (1 if c.get("status") == "CLOSED" else 0)),
        "entry_scores": {k: snap.get(k) for k in ("signal_score", "signal_score_components", "signal_score_flags",
                                                  "strategy_confidence", "strategy_confidence_n",
                                                  "strategy_confidence_status", "initial_stop", "initial_stop_source",
                                                  "news_summary", "snapshot_taken_ms")}}


def filter_cycles(cycles, f):
    f = f or {}
    lo, hi = f.get("from_ms"), f.get("to_ms")
    out = []
    for c in cycles:
        t = c.get("closed_ms") if c.get("status") == "CLOSED" else c.get("opened_ms")
        if lo is not None and (t is None or t < lo):
            continue
        if hi is not None and (t is None or t > hi):
            continue
        for k, fk in (("symbol", "symbol"), ("strategy_id", "strategy"), ("direction", "direction"),
                      ("close_source", "close_source"), ("close_reason", "close_reason"), ("status", "status"),
                      ("outcome", "outcome")):
            v = f.get(fk)
            if v and str(c.get(k) or ("MANUAL_UNASSIGNED" if k == "strategy_id" else "")) != v:
                break
        else:
            if f.get("ids") and c["cycle_id"] not in f["ids"]:
                continue
            out.append(c)
    return out


def trades_view(lg, f, limit=500) -> dict:
    if lg is None:
        return {"available": False, "items": [], "message": "işlem defteri yok"}
    cy = filter_cycles(lg.db.cycles(lg.env), f)
    cy.sort(key=lambda c: (c.get("closed_ms") or c.get("opened_ms") or 0), reverse=True)
    return {"available": True, "env_label": ENV_LABEL, "total": len(cy), "items": [_slim_cycle(c) for c in cy[:limit]],
            "close_sources": CLOSE_SOURCE_TR, "last_sync_ms": lg.last_sync_ms, "last_error": lg.last_error}


# ------------------------------------------------------------------------------------------------ portfolio
def _agg(rows):
    nets = [c["net_pnl_usdt"] for c in rows if c.get("net_pnl_usdt") is not None]
    rs = [c["r_multiple"] for c in rows if c.get("r_multiple") is not None]
    return {"trades": len(rows), "wins": sum(1 for x in nets if x > 0), "losses": sum(1 for x in nets if x < 0),
            "breakeven": sum(1 for x in nets if x == 0),
            "gross_pnl_usdt": sum(c.get("realized_pnl_usdt") or 0 for c in rows),
            "funding_net_usdt": sum(c.get("funding_net_usdt") or 0 for c in rows),
            "commission_usdt": sum(c.get("signed_commission_usdt") or 0 for c in rows),
            "net_pnl_usdt": sum(nets), "avg_r": (sum(rs) / len(rs)) if rs else None, "rated": len(rs),
            "incomplete": sum(1 for c in rows if c.get("reconciliation") != "COMPLETE"),
            "cycle_ids": [c["cycle_id"] for c in rows]}


def portfolio_view(lg, f, now_ms) -> dict:
    if lg is None:
        return {"available": False, "message": "işlem defteri yok (Binance Demo bağlı değil)"}
    allc = lg.db.cycles(lg.env)
    closed_all = [c for c in allc if c.get("status") == "CLOSED"]
    sel = filter_cycles(closed_all, f)
    periods = {}
    for k, lab in (("day", "Bugün (TSİ)"), ("week", "Bu hafta"), ("month", "Bu ay"), ("all", "Tüm zamanlar")):
        st = _period_start(now_ms, k)
        rows = [c for c in sel if st is None or (c.get("closed_ms") or 0) >= st]
        periods[k] = {"label": lab, "from_ms": st, **_agg(rows)}
    daily = defaultdict(list)
    for c in sel:
        daily[day_key(c["closed_ms"])].append(c)
    days = sorted(daily)
    daily_rows = [{"day": d, "net_pnl_usdt": sum(c.get("net_pnl_usdt") or 0 for c in daily[d]), "trades": len(daily[d]),
                   "cycle_ids": [c["cycle_id"] for c in daily[d]]} for d in days]
    curve, cum = [], 0.0
    for c in sorted(sel, key=lambda c: c["closed_ms"]):
        cum += c.get("net_pnl_usdt") or 0
        curve.append({"t": c["closed_ms"], "cum_net_pnl_usdt": cum, "cycle_id": c["cycle_id"]})
    eq = [{"t": a["at_ms"], "equity": a["equity"], "wallet": a["wallet"]} for a in lg.db.accounts(lg.env)
          if a.get("equity") is not None]
    # strategies: one pool per (strategy, version); never mixed across versions
    pools = defaultdict(list)
    for c in closed_all:
        if c.get("origin") == "BOT":
            pools[(c.get("strategy_id"), c.get("strategy_version"))].append(c)
    strat = []
    for (sid, ver), rows in sorted(pools.items(), key=lambda x: (str(x[0][0]), str(x[0][1]))):
        a = strategy_confidence(closed_all, sid, ver, now_ms)
        p = strategy_confidence(closed_all, sid, ver, now_ms, f.get("from_ms"), f.get("to_ms")) \
            if (f.get("from_ms") or f.get("to_ms")) else None
        strat.append({"strategy_id": sid, "strategy_version": ver, "closed_trades": len(rows),
                      "rated_trades": a["n"], "confidence": a["confidence"], "status": a["status"],
                      "classification_all_time": a["classification"],
                      "classification_period": p["classification"] if p else None,
                      "confidence_period": p["confidence"] if p else None,
                      "total_net_pnl_usdt": a["total_net_pnl_usdt"], "avg_r": a["avg_r"], "profit_factor": a["profit_factor"],
                      "computed_at_ms": a["computed_at_ms"], "cycle_ids": [c["cycle_id"] for c in rows]})
    manual = [c for c in closed_all if c.get("origin") != "BOT"]
    non_trading = lg.db.income(lg.env, types=NON_TRADING_INCOME)
    acc = lg.account or {}
    open_c = [c for c in allc if c.get("status") == "OPEN"]
    today = _period_start(now_ms, "day")
    return {
        "available": True, "env": lg.env, "env_label": ENV_LABEL, "computed_at_ms": now_ms, "filters": f,
        "account": {k: acc.get(k) for k in ("at_ms", "wallet", "unrealized", "margin_balance", "available", "error")},
        "open_positions": {"count": len(lg.positions), "unrealized_pnl_usdt": sum(p.get("unrealized_pnl") or 0
                                                                                  for p in lg.positions),
                           "synced_at_ms": lg.positions_ms, "open_cycle_ids": [c["cycle_id"] for c in open_c]},
        "realized": periods,
        "today_trades": {"closed": len([c for c in sel if (c.get("closed_ms") or 0) >= today]),
                         "opened": len([c for c in allc if (c.get("opened_ms") or 0) >= today])},
        "daily": daily_rows, "realized_curve": curve, "equity_curve": eq,
        "strategies": strat, "manual_unassigned": {"closed_trades": len(manual), **_agg(manual)},
        "non_trading_movements": {"count": len(non_trading), "total": sum(r["amount"] or 0 for r in non_trading),
                                  "by_type": _by_type(non_trading),
                                  "note": "Yatırma / çekme / transfer hareketleri işlem PnL'ine katılmaz."},
        "ledger": lg.view(),
        "notes": ["Gerçekleşmiş PnL = Binance dolumlarının realizedPnl toplamı + FUNDING_FEE geliri + işaretli komisyon "
                  "(aynı hareket iki kez toplanmaz).", "Gerçekleşmemiş PnL ayrı gösterilir; toplamlara katılmaz.",
                  "Strateji güveni kazanma olasılığı değildir; sürüm başına ayrı hesaplanır."],
    }


def _by_type(rows):
    out = defaultdict(float)
    for r in rows:
        out[r["income_type"]] += r["amount"] or 0
    return dict(out)


def parse_filters(q) -> dict:
    def one(k):
        v = q.get(k)
        return v[0] if isinstance(v, list) else v

    f = {}
    for k in ("symbol", "strategy", "direction", "close_source", "close_reason", "status", "outcome"):
        if one(k):
            f[k] = one(k)
    for k, end in (("from", False), ("to", True)):
        v = one(k)
        if v:
            try:
                d = datetime.strptime(v, "%Y-%m-%d").replace(tzinfo=TSI)
                if end:
                    d = d + timedelta(days=1) - timedelta(milliseconds=1)
                f[k + "_ms"] = int(d.timestamp() * 1000)
            except ValueError:
                raise ValueError(f"{k}: YYYY-AA-GG olmalı") from None
    ids = one("ids")
    if ids:
        f["ids"] = set(ids.split(","))
    return f
