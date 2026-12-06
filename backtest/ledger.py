"""Backtest run ledger: ONE accounting source for a backtest run.

Every record the agents emit during the run (``record_sink``) is counted here - not the bounded
in-memory window of the last 5000 records the agents keep for the UI (that window was the source
of "112 closed trades but 15 simulated orders": the flow counters only saw the tail of the run).

Accounting standard (USDT, one run, no deposits / withdrawals in a backtest):
  gross realized P&L   = sum over exit fills of side * qty * (exit fill price - avg entry fill price)
                         (fill prices already contain the configured slippage)
  fees                 = sum of fill fees (taker fee rate x fill notional, entries and exits)
  funding cash flow    = real Binance funding records while a position was open (only when included;
                         otherwise "not included", never assumed zero)
  net realized P&L     = gross realized - fees + funding (funding only when complete for that trade)
  unrealized P&L       = open positions marked at the last 15m close (CANDLE_CLOSE_APPROX)
  final equity         = start equity + net realized P&L + unrealized P&L (+ 0 deposits / withdrawals)
  slippage effect      = informational: qty x |fill price - reference price|; already inside the fill
                         prices and therefore NOT subtracted a second time
  max drawdown         = min over bars of (E_t - max(E_start..E_t)) / max(E_start..E_t), E_t = equity at
                         each 15m bar close of this run (realized + unrealized)
"""
from __future__ import annotations

from collections import Counter

LOCK_WHY = ("DRAWDOWN_LOCK", "DAILY_LOSS_LIMIT", "DAILY_LOCK_RESET", "REDUCED_RISK_ON", "REDUCED_RISK_OFF",
            "MANUAL_DRAWDOWN_RESET")
TOL = 1e-6                                     # USDT, float accumulation tolerance for identities


S18 = "S18_INTRADAY_MOMENTUM"


def sub_mode_of(d):
    """S18 sub-mode of one raw strategy result (plan.frozen.sub_mode, else the plan setup prefix); None when absent."""
    plan = (d or {}).get("plan") or {}
    s = (plan.get("frozen") or {}).get("sub_mode") or str(plan.get("setup") or "").split(":")[0]
    return s if str(s).startswith("S18_") else None


class RunLedger:
    def __init__(self, cap, ex, risk, active, slip_frac=0.0, include_funding=False):
        self.cap, self.ex, self.risk = float(cap), ex, risk
        self.active = set(active)
        self.slip = float(slip_frac)
        self.include_funding = include_funding
        self.c = Counter()                      # all-run counters
        self.signals_by_strategy = Counter()
        self.ignored_by_status = Counter()
        self.outcomes = Counter()
        self.block_reasons = Counter()
        self.risk_by_phase = Counter()
        self.risk_reasons = Counter()
        self.orders_created = Counter()
        self.fills_by_kind = Counter()
        self.risk_events: list[dict] = []
        self.coord_status = Counter()
        self.coord_reasons = Counter()
        self.curve: list[tuple] = []            # (t, ledger equity)
        self.risk_curve_diff_max = 0.0
        self.risk_curve_diff_at = None
        self.s18_sub: dict = {}                 # T32: (symbol, signal bar open) -> S18 sub-mode, read from the strategy's own plan
        self._seen_pos = 0
        self._open: set = set()
        self._closed_net = 0.0
        self.first_t = self.last_t = None

    # ------------------------------------------------------------- sinks
    def attach(self, orch=None, strat=None, risk=None, ex=None, coord=None):
        for ag, fn in ((orch, self._orch), (strat, self._strat), (risk, self._risk), (ex, self._exec),
                       (coord, self._coord)):
            if ag is not None:
                ag.record_sink = fn

    def _orch(self, kind, r):
        if kind != "run":
            return
        self.c["runs"] += 1
        k = r.get("counts") or {}
        for f in ("raw_candidates", "raw_signals_ignored", "news_passed", "risk_approved", "orders_simulated"):
            self.c[f] += int(k.get(f) or 0)
        out = r.get("outcome")
        self.outcomes[out] += 1
        if out not in ("SIMULATED_ORDER_SUBMITTED", "NO_TRADE"):
            for x in r.get("outcome_reasons") or []:
                self.block_reasons[x] += 1
        if out in ("BLOCKED", "RISK_REJECTED", "RISK_HALT") and \
                {"DRAWDOWN_LOCK", "DAILY_LOSS_LIMIT"} & set(r.get("outcome_reasons") or []):
            self.c["entries_blocked_by_risk_lock"] += 1

    def _strat(self, kind, r):
        if kind != "evaluation":
            return
        for sid, d in (r.get("raw_technical_results") or {}).items():
            if (d or {}).get("result") not in ("LONG", "SHORT"):
                continue
            st = d.get("status")
            if sid == S18 and st == "EVALUATED":
                sub = sub_mode_of(d)
                if sub:
                    self.s18_sub[(r.get("symbol"), r.get("bar_open_ms"))] = sub
            if st == "EVALUATED" and sid in self.active:
                self.signals_by_strategy[sid] += 1
                self.c["strategy_signals"] += 1
            else:
                self.ignored_by_status[st or "UNKNOWN"] += 1

    def _coord(self, kind, r):
        if kind == "decision":
            self.c["coordinator_decisions"] += 1
            self.coord_status[r.get("decision_status")] += 1
            for x in r.get("reason_codes") or []:
                self.coord_reasons[x] += 1

    def _risk(self, kind, r):
        if kind == "decision":
            ph, dec = r.get("phase"), r.get("decision")
            self.risk_by_phase[f"{ph}:{dec}"] += 1
            if dec in ("APPROVE", "APPROVE_REDUCED"):
                self.c[f"risk_approved_{str(ph).lower()}"] += 1
            else:
                self.c[f"risk_rejected_{str(ph).lower()}"] += 1
                for x in r.get("reason_codes") or []:
                    self.risk_reasons[x] += 1
        elif kind == "state":
            why = [w for w in str(r.get("why") or "").split(",") if w in LOCK_WHY]
            if why:
                v = r
                self.risk_events.append({"at_ms": r.get("at_ms"), "at_utc": r.get("at_utc"), "events": why,
                                         "equity_usdt": r.get("equity"), "drawdown_pct": v.get("drawdown_pct"),
                                         "daily_loss_pct": v.get("daily_loss_pct"),
                                         "peak_equity_usdt": v.get("peak_equity"), "risk_mode": v.get("risk_mode"),
                                         "locks": v.get("locks")})

    def _exec(self, kind, r):
        if kind == "order_event" and r.get("to_state") == "CREATED":
            self.orders_created[r.get("order_kind") or "UNKNOWN"] += 1
        elif kind == "fill":
            self.fills_by_kind[r.get("order_kind") or "UNKNOWN"] += 1
            self.c["fills"] += 1

    # ------------------------------------------------------------ equity
    def _pos_net(self, p, t):
        pn = self.ex.pnl(p, t)
        net = pn["realized_after_funding_usdt"] if pn["funding_status"] == "COMPLETE" else pn["realized_after_fees_usdt"]
        return net, pn

    def step(self, t):
        """Equity at the close of the bar ending at t (after fills of this bar)."""
        ex = self.ex
        ids = list(ex.positions)
        for pid in ids[self._seen_pos:]:
            self._open.add(pid)
        self._seen_pos = len(ids)
        unreal, part = 0.0, 0.0
        for pid in list(self._open):
            p = ex.positions[pid]
            net, pn = self._pos_net(p, t)
            if p["state"] == "CLOSED":
                self._closed_net += net
                self._open.discard(pid)
                continue
            part += net
            unreal += pn["unrealized_usdt"] or 0.0
        eq = self.cap + self._closed_net + part + unreal
        self.curve.append((t, eq))
        if self.risk is not None:
            req = self.risk.equity(t)[0]
            if req is not None and abs(req - eq) > self.risk_curve_diff_max:
                self.risk_curve_diff_max, self.risk_curve_diff_at = abs(req - eq), t
        self.first_t = t if self.first_t is None else self.first_t
        self.last_t = t
        return eq

    # ------------------------------------------------------------ finish
    def trades(self, end_t):
        out = []
        ex = self.ex
        for pos in sorted(ex.positions.values(), key=lambda x: x["opened_ms"]):
            net, pn = self._pos_net(pos, end_t)
            closed = pos["state"] == "CLOSED"
            ef = [ex.fills.get(i) for i in pos["entry_fill_ids"]]
            xf = [ex.fills.get(i) for i in pos["exit_fill_ids"]]
            missing = [i for i, f in zip(pos["entry_fill_ids"] + pos["exit_fill_ids"], ef + xf) if f is None]
            eq = sum(f["qty"] for f in ef if f)
            xq = sum(f["qty"] for f in xf if f)
            problems = []
            if missing:
                problems.append("FILL_RECORDS_MISSING")
            if not pos["entry_fill_ids"]:
                problems.append("NO_ENTRY_FILL")
            if closed and not pos["exit_fill_ids"]:
                problems.append("NO_EXIT_FILL")
            if closed and abs(eq - xq) > 1e-9:
                problems.append("EXIT_QTY_NE_ENTRY_QTY")
            if not closed and abs((eq - xq) - pos["qty"]) > 1e-9:
                problems.append("OPEN_QTY_MISMATCH")
            slip = 0.0
            for f in [f for f in ef + xf if f]:
                sg = 1 if f["side"] == "BUY" else -1
                slip += f["qty"] * abs(f["price"] - f["price"] / (1 + sg * self.slip))
            o0 = ex.orders.get(pos.get("entry_order_id")) or {}
            stop0 = o0.get("stop_price")
            risk_usdt = abs(pos["avg_entry"] - stop0) * pos["entry_qty"] if stop0 is not None and pos["avg_entry"] else None
            status = ("CLOSED" if closed else "OPEN_AT_END") if not problems else "INCOMPLETE_RECORD"
            unreal = pn["unrealized_usdt"] if not closed else None
            out.append({
                "position_id": pos["position_id"], "strategy_id": pos.get("strategy_id"), "symbol": pos["symbol"],
                "direction": pos["direction"], "candidate_id": pos.get("candidate_id"),
                "risk_approval_id": pos.get("risk_approval_id"), "entry_order_id": pos.get("entry_order_id"),
                "entry_fill_ids": list(pos["entry_fill_ids"]), "exit_fill_ids": list(pos["exit_fill_ids"]),
                "entry_ms": pos["opened_ms"], "exit_ms": pos["closed_ms"], "entry_price": pos["avg_entry"],
                "exit_price": pos["avg_exit"], "qty": pos["entry_qty"], "exit_qty": xq, "stop": pos["stop"],
                "initial_stop": stop0, "target": pos.get("target"), "risk_usdt": risk_usdt,
                "notional_usdt": (pos["avg_entry"] or 0) * pos["entry_qty"],
                "gross_usdt": pn["gross_realized_usdt"], "fees_usdt": pn["entry_fees_usdt"] + pn["exit_fees_usdt"],
                "funding_usdt": pn["funding_usdt"], "funding_status": pn["funding_status"],
                "slippage_effect_usdt": slip,
                "net_realized_usdt": net, "unrealized_usdt": unreal,
                "net_usdt": (net if closed else (net or 0.0) + (unreal or 0.0)),
                "r_multiple": (net / risk_usdt) if closed and risk_usdt else None,
                "exit_reason": pos.get("exit_reason"), "gap": bool((pos.get("gap") or {}).get("label")),
                "status": status, "record_problems": problems})
        return out

    def tag_sub_modes(self, trades, iv=900_000):
        """T32: S18 momentum / reversal / legacy tag on each S18 trade (the signal bar is 1-3 bars before the entry fill).
        No match -> the key stays absent (the report counts it UNRATED, never guessed)."""
        for t in trades:
            if t.get("strategy_id") != S18 or t.get("entry_ms") is None:
                continue
            base = t["entry_ms"] - t["entry_ms"] % iv
            for k in (1, 2, 3):
                sub = self.s18_sub.get((t["symbol"], base - k * iv))
                if sub:
                    t["sub_mode"] = sub
                    break

    def finish(self, end_t, trades):
        """Totals, identities and counter definitions for this run."""
        closed = [t for t in trades if t["status"] == "CLOSED"]
        open_ = [t for t in trades if t["status"] == "OPEN_AT_END"]
        bad = [t for t in trades if t["status"] == "INCOMPLETE_RECORD"]
        gross = sum(t["gross_usdt"] for t in trades)
        fees = sum(t["fees_usdt"] for t in trades)
        f_known = [t["funding_usdt"] for t in trades if t["funding_status"] == "COMPLETE"]
        funding_used = sum(f_known)
        net_real = sum((t["net_realized_usdt"] or 0.0) for t in trades)
        unreal = sum((t["unrealized_usdt"] or 0.0) for t in open_)
        final_curve = self.curve[-1][1] if self.curve else self.cap
        final_calc = self.cap + net_real + unreal
        risk_final = self.risk.equity(end_t)[0] if self.risk is not None else None
        peak, mdd, mdd_at, peak_at = self.cap, 0.0, None, None
        for t, e in self.curve:
            if e > peak:
                peak, peak_at = e, t
            d = (e - peak) / peak
            if d < mdd:
                mdd, mdd_at = d, t
        checks = [
            {"id": "EQUITY_IDENTITY", "ok": abs(final_calc - final_curve) <= TOL * max(1.0, self.cap),
             "detail": f"başlangıç {self.cap:.2f} + net gerçekleşmiş {net_real:.2f} + gerçekleşmemiş {unreal:.2f} = "
                       f"{final_calc:.2f}; grafik son noktası {final_curve:.2f}"},
            {"id": "NET_COMPONENTS", "ok": abs((gross - fees + funding_used) - net_real) <= TOL * max(1.0, self.cap),
             "detail": f"brüt {gross:.2f} - komisyon {fees:.2f} + fonlama {funding_used:.2f} = {gross - fees + funding_used:.2f}; "
                       f"net gerçekleşmiş {net_real:.2f}"},
            {"id": "RISK_AGENT_EQUITY", "ok": risk_final is None or abs(risk_final - final_curve) <= 0.01,
             "detail": (f"Risk Ajanı özsermayesi {risk_final:.2f}; en büyük çubuk farkı {self.risk_curve_diff_max:.6f}"
                        if risk_final is not None else "Risk Ajanı özsermayesi bilinmiyor")},
            {"id": "TRADE_RECORDS_COMPLETE", "ok": not bad,
             "detail": f"{len(bad)} pozisyonun giriş/çıkış kaydı eksik veya tutarsız" if bad else "tüm pozisyonların fill kayıtları tam"},
            {"id": "ENTRY_FILLS_MATCH_POSITIONS", "ok": self.fills_by_kind.get("ENTRY", 0) >= len(trades) - len(bad),
             "detail": f"giriş fill {self.fills_by_kind.get('ENTRY', 0)} · pozisyon {len(trades)}"},
        ]
        totals = {
            "start_equity_usdt": self.cap, "deposits_withdrawals_usdt": 0.0,
            "gross_realized_usdt": gross, "fees_usdt": fees,
            "funding_included": self.include_funding,
            "funding_usdt": funding_used if self.include_funding else None,
            "funding_incomplete_trades": sum(1 for t in trades if self.include_funding and t["funding_status"] != "COMPLETE"),
            "slippage_effect_usdt": sum(t["slippage_effect_usdt"] for t in trades),
            "slippage_in_fill_prices": True,
            "net_realized_usdt": net_real, "unrealized_usdt": unreal,
            "net_pnl_usdt": net_real + unreal, "final_equity_usdt": final_curve,
            "risk_agent_final_equity_usdt": risk_final,
            "max_drawdown_pct": mdd * 100, "max_drawdown_at_ms": mdd_at, "peak_before_max_dd_at_ms": peak_at,
            "equity_points": len(self.curve),
        }
        counters = {
            "bars_processed": self.c["bar_steps"], "symbol_bars": self.c["symbol_bars"],
            "strategy_signals": self.c["strategy_signals"],
            "strategy_signals_by_strategy": dict(self.signals_by_strategy),
            "ignored_signals_inactive": sum(self.ignored_by_status.values()),
            "ignored_signals_by_status": dict(self.ignored_by_status),
            "orchestrator_runs": self.c["runs"], "raw_candidates": self.c["raw_candidates"],
            "candidates_after_news_and_coordination": self.c["news_passed"],
            "risk_approved": self.c["risk_approved_signal"], "risk_rejected": self.c["risk_rejected_signal"],
            "risk_prefill_approved": self.c["risk_approved_pre_fill"],
            "risk_prefill_rejected": self.c["risk_rejected_pre_fill"],
            "risk_decisions_by_phase": dict(self.risk_by_phase), "risk_reject_reasons": dict(self.risk_reasons),
            "entry_order_requests": self.outcomes.get("SIMULATED_ORDER_SUBMITTED", 0),
            "orders_created_by_kind": dict(self.orders_created),
            "fills": self.c["fills"], "fills_by_kind": dict(self.fills_by_kind),
            "positions_opened": len(trades), "round_trips_closed": len(closed), "open_at_end": len(open_),
            "incomplete_records": len(bad),
            "run_outcomes": dict(self.outcomes), "block_reasons": dict(self.block_reasons.most_common(15)),
            "entries_blocked_by_risk_lock": self.c["entries_blocked_by_risk_lock"],
            "coordinator_decisions": self.c["coordinator_decisions"],
            "scope": "tüm koşu (record_sink: her kayıt sayıldı; ajanların 5000 kayıtlık bellek penceresi kullanılmadı)",
        }
        return totals, counters, checks


DEFINITIONS = {
    "strategy_signals": "Aktif ve değerlendirmeye izinli (sembol seçili, çalışma saati içinde, ısınmış) stratejinin "
                        "kapanmış mumda ürettiği LONG/SHORT sonucu",
    "ignored_signals_inactive": "Durdurulmuş / sembolü seçili olmayan / saat dışı / ısınan stratejilerin sonuçları; aday sayılmaz",
    "raw_candidates": "Orkestratör koşularında değerlendirilmiş (EVALUATED) LONG/SHORT sonuç sayısı (aynı mumda birden çok strateji olabilir)",
    "candidates_after_news_and_coordination": "Haber politikası ve koordinatörden geçip Risk'e gönderilmeye aday tek sinyal",
    "risk_approved": "Risk Ajanının SIGNAL aşamasında onayladığı aday",
    "risk_rejected": "Risk Ajanının SIGNAL aşamasında reddettiği / yeni girişi durdurduğu aday (nedenleri risk_reject_reasons)",
    "risk_prefill_approved": "Dolum öncesi (bir sonraki mum açılışı) Risk yeniden kontrolünde onay",
    "entry_order_requests": "Yürütme Ajanına iletilen simüle giriş emri isteği (orkestratör sonucu SIMULATED_ORDER_SUBMITTED)",
    "orders_created_by_kind": "Oluşturulan simüle emirler: ENTRY giriş; STOP / TARGET koruyucu; EXIT strateji çıkışı",
    "fills": "Simüle dolum kaydı (bir emir birden çok fill olabilir; işlem sayısı değildir)",
    "positions_opened": "Açılan pozisyon (bir giriş emri = bir pozisyon; sembol başına tek pozisyon)",
    "round_trips_closed": "Tamamlanmış işlem: giriş ve çıkış fill'leri tam, miktarı kapanmış pozisyon (metriklerdeki 'işlem')",
    "open_at_end": "Dönem sonunda açık pozisyon (son 15m kapanışıyla değerlenir, işlem sayısına girmez)",
    "incomplete_records": "Giriş/çıkış fill kaydı eksik veya miktarı tutmayan pozisyon; tamamlanmış işlem sayılmaz",
}
