"""CANDLE_APPROXIMATION run: closed 15m OHLC only, explicitly labelled, never mixed with
order-book results.

    python -m execution_agent.candle --db data/agent.db --filters filters.json --out reports/candle_approx

Uses the same Strategy Agent (candidates), Risk Manager (approval and sizing, with the labelled
CANDLE_CLOSE_APPROX price basis) and Execution Agent (orders, OCO exits, PnL).  Limits:
  * entry = close of the bar after the order (+ slippage); NOT a realistic fill claim
  * no spread, no depth, no partial fills, no order-book quality
  * stop first when stop and target are inside one bar; gap opens exit at the open
  * stop/target trigger uses contract OHLC as a proxy, also when MARK_PRICE is configured
  * funding only from supplied records; otherwise net PnL is INCOMPLETE
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from types import SimpleNamespace

from data_agent import common as DC
from data_agent.config import load_config

IV = DC.INTERVAL_MS


class CandleMarket:
    """Closed-candle view (data mode CANDLE).  last_close is a real candle close, labelled; it
    is never presented as a bid/ask or an order book."""
    mode = "CANDLE"

    def __init__(self, symbols, filters: dict | None):
        self.syms = {s: SimpleNamespace(symbol=s, last_close=None, info=(filters or {}).get(s), bt=None, mark=None,
                                        last_trade=None, book=None, funding_hist={}, funding_history_ready=False,
                                        quality_state="CANDLE_ONLY")
                     for s in symbols}

    def set_close(self, sym, price, available_ms):
        self.syms[sym].last_close = {"price": float(price), "recv_ms": available_ms, "basis": "CANDLE_CLOSE_APPROX"}


def run_candle_approximation(cfg, candles: dict, filters=None, funding=None, news=None, run_id="candle-approx"):
    from execution_agent.agent import ExecutionAgent
    from risk_agent.manager import RiskManager
    from strategy_agent.agent import StrategyAgent
    from strategy_agent.indicators import Bar
    mk = CandleMarket(cfg.symbols, filters)
    risk = RiskManager(cfg, "REPLAY", run_id=run_id + "-risk", data=mk, price_basis="CANDLE_CLOSE_APPROX")
    ex = ExecutionAgent(cfg, "CANDLE_APPROXIMATION", run_id=run_id + "-exec", data=mk, risk=risk, funding=funding)
    ag = StrategyAgent(cfg, "REPLAY", run_id=run_id, news=news, data=None, fill_model="none", risk=risk, execution=ex)
    timeline = sorted((c["open_time_ms"], sym, c) for sym, cs in candles.items() for c in cs)
    out = []
    for bo, sym, c in timeline:
        b = Bar(int(bo), float(c["open"]), float(c["high"]), float(c["low"]), float(c["close"]))
        avail = b.close_ms + 1
        mk.set_close(sym, b.c, avail)
        risk.update(avail, force=True)
        out += ex.on_candle(sym, b, avail)
        out += ag.on_bar(sym, {**c, "closed": True}, {"decision_cutoff_ms": avail, "available_ms": avail,
                                                     "live": True, "data_snapshot_id": f"candle:{sym}:{bo}"})
    return ex, out


def markdown(ex, end_ms) -> str:
    v = ex.view(end_ms)
    lines = ["# CANDLE_APPROXIMATION raporu (yaklaşık simülasyon)", "",
             "**Bu rapor yalnızca kapanmış 15m OHLC verisiyle üretildi. Gerçek order book simülasyonu DEĞİLDİR; "
             "dolum gerçekçiliği, spread, derinlik veya kısmi dolum iddiası yoktur. Sonuçlar beklenen/garanti kâr "
             "değildir.**", "",
             "Varsayımlar: giriş = emirden sonraki mumun kapanışı + kayma; aynı mumda stop ve hedef → önce stop; "
             "açılış stopun ötesindeyse gap (açılıştan çıkış); tetik için contract OHLC vekil olarak kullanıldı.", "",
             f"Kapanan pozisyon: {len(v['closed_positions'])}", "",
             "| sembol | yön | giriş | çıkış | miktar | neden | brüt | ücret sonrası | funding | durum |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for p in v["closed_positions"]:
        pn = p["pnl"] or {}
        lines.append(f"| {p['symbol']} | {p['direction']} | {p['avg_entry']:.4f} | {p['avg_exit']:.4f} | "
                     f"{p['entry_qty']} | {p['exit_reason']}{' (gap)' if (p.get('gap') or {}).get('label') else ''} | "
                     f"{pn.get('gross_realized_usdt', 0):.2f} | {pn.get('realized_after_fees_usdt', 0):.2f} | "
                     f"{pn.get('funding_usdt')} | {pn.get('net_pnl_status')} |")
    t = v["totals"]
    lines += ["", f"Toplam brüt: {t['gross_realized_usdt']:.2f} USDT · ücret: {t['fees_usdt']:.2f} · "
                  f"ücret sonrası: {t['realized_after_fees_usdt']:.2f} · funding: {t['funding_usdt']} · "
                  f"durum: {t['net_pnl_status']}"]
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="execution_agent.candle")
    ap.add_argument("--config", default=None)
    ap.add_argument("--db", required=True, help="data agent SQLite with closed candles")
    ap.add_argument("--filters", default=None, help="JSON {symbol: exchange filters} (exchangeInfo); "
                                                     "without it the Risk Manager rejects (EXCHANGE_FILTER_REJECT)")
    ap.add_argument("--funding", default=None, help="JSON {symbol: [{t, rate, mark_price}]} funding records")
    ap.add_argument("--out", default="reports/candle_approx")
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    from data_agent.storage import Storage
    st = Storage(a.db)
    candles = {s: [c.to_dict() for c in st.load_candles(s, 200000)] for s in cfg.symbols}
    filters = json.load(open(a.filters, encoding="utf-8")) if a.filters else None
    funding = json.load(open(a.funding, encoding="utf-8")) if a.funding else None
    ex, _ = run_candle_approximation(cfg, candles, filters, funding)
    end = max((c["open_time_ms"] for cs in candles.values() for c in cs), default=0) + IV
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "candle_approximation.md"), "w", encoding="utf-8") as fh:
        fh.write(markdown(ex, end))
    with open(os.path.join(a.out, "candle_approximation.json"), "w", encoding="utf-8") as fh:
        fh.write(DC.dumps(ex.view(end)))
    print(os.path.join(a.out, "candle_approximation.md"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
