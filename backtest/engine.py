"""Backtest engine - historical data only, never sends an order.

The SAME code as paper trading: Suite Strategy Agent (saved settings: time frame, symbols,
working hours, parameters) -> Orchestrator (BACKTEST mode) -> Risk Manager (same limits,
labelled CANDLE_CLOSE_APPROX price basis) -> Execution Agent (CANDLE_APPROXIMATION).

Assumptions (all reported with the result):
  * signals only from CLOSED candles; entry / strategy exit at the OPEN of the next 15m bar
    (the simulated order reaches the market ~0.25 s after that open; the open is the
    approximation) + configured adverse slippage
  * stop and target inside the same 15m bar: the stop is assumed first (conservative); a bar
    opening beyond the stop exits at the open ("gap")
  * no order book / spread / depth: the whole approved quantity fills
  * news filter NOT applied (no historical news archive) - policy TECHNICAL_ONLY, stated
  * funding: real Binance funding records when included; otherwise net PnL is marked
    "funding not included" (never assumed zero silently)
Single-strategy runs use the full starting capital each; the portfolio run applies the Risk
Manager limits to all selected strategies together.
"""
from __future__ import annotations

import copy
import math
import statistics
import time

from data_agent import common as DC
from data_agent.features import validate_candle

IV = DC.INTERVAL_MS


def bt_config(base_cfg, p):
    cfg = copy.deepcopy(base_cfg)
    cfg.symbols = list(p["symbols"])
    r, x = cfg.risk, cfg.execution
    r.bot_capital_usdt = float(p["capital"])
    fee_bps = float(p["fee_bps"]) if p["include_fees"] else 0.0
    from .opt004 import eff_slip_bps
    slip = eff_slip_bps(p)                  # slippage + HALF spread (T32; spread off -> unchanged), charged once per fill
    r.costs.taker_fee_bps = fee_bps
    r.costs.entry_slippage_bps = slip
    r.costs.stop_slippage_bps = slip
    x.taker_fee_rate = fee_bps / 10000.0
    x.fee_rate_source = "Backtest Laboratuvarı ayarı"
    x.candle.slippage_bps = slip
    x.candle.entry_fill = p.get("entry_fill") or "NEXT_BAR_OPEN"      # Kanıt Masası "bir mum geç": NEXT_BAR_CLOSE
    x.trigger_price_source = r.stop_trigger or "MARK_PRICE"
    apply_risk_limits(r, p.get("risk_limits"))
    # Giriş korumaları (entry guards) canlı/production ayarından miras alınmaz: her backtest koşusu stratejiyi
    # izole test eder, o anki canlı "art arda stop" / "günlük stop limiti" durumundan etkilenmez.
    cfg.entry_guards = {"enabled": False}
    return cfg


def apply_risk_limits(r, lim):
    """Risk Ayarları → BACKTEST profile (copied into the run at its start; validated when it was saved)."""
    for k, v in (lim or {}).items():
        if k == "risk_per_trade_pct":
            r.normal.risk_per_trade_pct = float(v)
        elif k == "total_reserved_risk_pct":
            r.normal.total_reserved_risk_pct = float(v)
        elif k == "max_positions":
            r.max_positions = int(v)
        elif k in ("daily_loss_limit_pct", "max_gross_notional_x_equity", "drawdown_lock_pct"):
            setattr(r, k, float(v))


def packet(sym, c):
    d = c.to_dict()
    flags = validate_candle(c)
    return {"event_type": "bar_closed", "symbol": sym, "snapshot_id": f"bt:{sym}:{c.open_time_ms}",
            "bar_open_time_ms": c.open_time_ms, "decision_cutoff_at_ms": c.open_time_ms + IV + 1,
            "available_at_ms": c.open_time_ms + IV + 1, "data_mode": "BACKTEST_HISTORICAL",
            "candle": {**d, "closed": True},
            "quality": {"state": "INVALID" if flags else "READY", "reason_codes": flags}}


def run_one(base_cfg, p, candles, market, filters, funding, active, settings_entries, label, progress=None):
    """One backtest run.  candles: {sym: [Candle]} (warm-up + test range, ascending)."""
    from execution_agent.agent import ExecutionAgent
    from execution_agent.candle import CandleMarket
    from orchestrator.orchestrator import Orchestrator
    from risk_agent.manager import RiskManager
    from strategy_agent.suite.agent import SuiteStrategyAgent
    from strategy_agent.suite.settings import SettingsStore
    cfg = bt_config(base_cfg, p)
    start, end = p["start_ms"], p["end_ms"]
    mk = CandleMarket(cfg.symbols, filters)
    tag = f"{p.get('run_id') or 'bt'}-{label}"           # every agent record carries this run's id
    risk = RiskManager(cfg, "REPLAY", run_id=tag + "-risk", data=mk, price_basis="CANDLE_CLOSE_APPROX")
    ex = ExecutionAgent(cfg, "CANDLE_APPROXIMATION", run_id=tag + "-exec", data=mk, risk=risk,
                        funding=funding if p["include_funding"] else None)
    from strategy_agent.suite.strategies import ORDER
    st = SettingsStore(None, cfg.symbols)
    for sid in ORDER:                      # only the selected strategies may open positions in this run
        if sid not in settings_entries:
            st.update(sid, {"active": False})
    for sid, e in settings_entries.items():
        e = copy.deepcopy(e)
        e["active"] = sid in active
        e["symbols"] = [s for s in e["symbols"] if s in cfg.symbols]
        ok, err, _ = st.update(sid, e)
        if not ok:
            raise ValueError(f"{sid}: {err}")
    ag = SuiteStrategyAgent(cfg, "REPLAY", run_id=tag + "-strategy", data=mk, scenario="TECHNICAL_ONLY", settings=st,
                            risk=risk, execution=ex, orchestrated=True, market=market)
    from orchestrator.build import build_coordinator
    co = build_coordinator(cfg, "BACKTEST", ag, ex, risk, run_id=tag + "-coord")   # same decision flow; no scores
    orch = Orchestrator(cfg, "BACKTEST", data=mk, strategy=ag, risk=risk, execution=ex, run_id=tag + "-orch",
                        clock=lambda: 0.0, coordinator=co)
    if co is not None:
        co.refresh_scores(start)
    if orch.problems:
        raise ValueError("; ".join(orch.problems))
    for sym in cfg.symbols:
        ag.warm(sym, [c for c in candles[sym] if c.open_time_ms < start])
        risk.trailing.warm(sym, [c for c in candles[sym] if c.open_time_ms < start])   # ATR history (no future bars)
    if p.get("trailing"):                    # the settings frozen in the run snapshot (or a comparison variant)
        from risk_agent.trailing import TrailingSettings
        risk.trailing.settings = TrailingSettings.from_snapshot(p["trailing"])
    by_t = {}
    for sym in cfg.symbols:
        for c in candles[sym]:
            if start <= c.open_time_ms < end:
                by_t.setdefault(c.open_time_ms, []).append((sym, c))
    s11 = _S11Backtest(cfg, market, settings_entries, ag) if "S11_CROSS_CRYPTO_LEAD_LAG" in active else None
    cap = float(p["capital"])
    from .ledger import RunLedger
    from . import opt004 as OPT
    slip = OPT.eff_slip_bps(p) / 10000.0
    led = RunLedger(cap, ex, risk, active, slip, bool(p["include_funding"]))
    led.attach(orch=orch, strat=ag, risk=risk, ex=ex, coord=co)
    last_t, n = None, len(by_t)
    for k, bo in enumerate(sorted(by_t)):
        t = bo + IV + 1
        orch.on_data([packet(sym, c) for sym, c in sorted(by_t[bo], key=lambda x: x[0])], [], t)
        orch.after(t)
        if s11 is not None:                     # 10-minute boundaries inside this 15m bar (decided at its close)
            s11.step(orch, ex, bo, bo + IV, t)
        led.c["bar_steps"] += 1
        led.c["symbol_bars"] += len(by_t[bo])
        led.step(t - 1)
        last_t = t
        if progress and k % 250 == 0:
            progress(k / max(1, n))
    end_t = last_t or end
    trades = led.trades(end_t)
    led.tag_sub_modes(trades)
    opt004 = None
    if p.get("opt004_report"):              # T32: additive report from the SAME fills / trail_methods / signal_score code
        opt004 = OPT.extras(trades, ex.fills, candles, p, settings_entries, cfg.execution.taker_fee_rate)
    totals, counters, checks = led.finish(end_t, trades)
    coord = None
    if co is not None:
        coord = {"decisions": counters["coordinator_decisions"], "by_status": dict(led.coord_status),
                 "by_reason": dict(led.coord_reasons.most_common(10)),
                 "note": "Backtestte strateji puanları kullanılmaz (UNRATED): aynı dönemin puanı bakış-ileri olurdu."}
    flow = {"bars": counters["bars_processed"], "runs": counters["orchestrator_runs"],
            "raw_candidates": counters["raw_candidates"], "news_passed": counters["candidates_after_news_and_coordination"],
            "risk_approved": counters["risk_approved"], "orders_simulated": counters["entry_order_requests"],
            "risk_rejected": counters["risk_rejected"], "scope": counters["scope"]}
    return {"label": label, "run_id": tag, "active": sorted(active), "trades": trades, "curve": led.curve,
            "metrics": metrics(trades, totals, cap), "by_symbol": by_symbol(trades, cfg.symbols, cap),
            "by_direction": by_group(trades, lambda t: t["direction"], ("LONG", "SHORT")),
            "by_period": by_period(trades, start, end),
            "flow": flow, "counters": counters, "accounting": totals, "integrity": checks,
            "risk_events": led.risk_events, "coordinator": coord, "block_reasons": counters["block_reasons"],
            "s11": None if s11 is None else s11.summary(),
            "risk_config": risk_snapshot(cfg), "final_equity": totals["final_equity_usdt"],
            **({"opt004": opt004} if opt004 is not None else {})}


class _S11Backtest:
    """Strategy 11 inside the common backtest: the same model code (strategy_agent.leadlag) on historical 1m
    universe data, the same Orchestrator.on_s11 -> Coordinator -> Risk -> Execution path.  The model is refit
    `fit_lead_minutes` before a boundary on data up to that minute (history only).  Fills: the engine steps on
    15m bars, so an S11 entry fills at the OPEN of the next 15m bar after the decision (0-10 min after T)."""
    SID = "S11_CROSS_CRYPTO_LEAD_LAG"

    def __init__(self, cfg, market, entries, ag):
        from memobot.s11_service import cost_round_trip, engine_params
        from strategy_agent import leadlag as LL
        self.LL = LL
        self.store = LL.MinuteStore(10 ** 8)
        for sym, (t0, cb, qb) in ((market or {}).get("__s11__") or {}).items():
            from array import array
            c, q = array("d"), array("d")
            c.frombytes(cb)
            q.frombytes(qb)
            self.store.s[sym] = {"t0": t0, "c": c, "q": q}
        self.entry = entries[self.SID]
        self.eng = LL.LeadLagEngine(engine_params(self.entry), cost_round_trip(cfg))
        self.cfg, self.ag = cfg, ag
        self.decisions, self.fits, self.fit_errors, self.forwarded = 0, 0, {}, 0
        self.not_forwarded, self.status = {}, {}

    def step(self, orch, ex, bar_open, bar_close, t):
        LL = self.LL
        step = LL.REBALANCE_MIN * LL.MIN
        T = bar_open - bar_open % step + step
        while T <= bar_close:
            Tf = self.eng.fit_time_for(T)
            if self.eng.refit_due(Tf):
                try:
                    self.eng.fit_now(self.store, Tf)
                    self.fits += 1
                except LL.LeadLagError as e:
                    self.fit_errors[str(e)] = self.fit_errors.get(str(e), 0) + 1
            pos = {s: True for s in self.cfg.symbols if ex.exposure(s)}
            dec = self.eng.rebalance(self.store, T, pos)
            dec["decision_id"] = f"s11:{T}"
            self.decisions += 1
            key = dec.get("status") + (":" + dec["reason"] if dec.get("reason") else "")
            self.status[key] = self.status.get(key, 0) + 1
            items, nf = [], {}
            for c in dec.get("candidates") or []:
                s = c["symbol"]
                if s not in self.entry["symbols"] or s not in self.cfg.symbols:
                    nf[s] = "NOT_IN_BACKTEST_SYMBOLS_OR_S11_COINS"
                    self.not_forwarded[nf[s]] = self.not_forwarded.get(nf[s], 0) + 1
                    continue
                items.append({**c, "close": self.store.get(s, T)[0], "available_ms": T})
            dec["not_forwarded"] = nf
            self.forwarded += len(items)
            orch.on_s11(dec, items, {}, t)
            T += step

    def summary(self):
        return {"decisions": self.decisions, "fits": self.fits, "fit_errors": self.fit_errors,
                "decision_status": self.status, "forwarded_candidates": self.forwarded,
                "not_forwarded": self.not_forwarded, "universe_symbols_with_1m_data": len(self.store.s),
                "params": dict(self.eng.p), "cost_round_trip": self.eng.cost,
                "note": "giriş, kararı izleyen ilk 15 dk mumun açılışında (motor 15 dk adımla ilerler)"}


def risk_snapshot(cfg):
    """Risk configuration actually used by this run (values, not a reference to config.yaml)."""
    import hashlib
    import json as _j
    from risk_agent.sizing import ns
    r = cfg.risk

    def plain(x):
        if hasattr(x, "__dict__"):
            return {k: plain(v) for k, v in vars(x).items()}
        if isinstance(x, list):
            return [plain(v) for v in x]
        return x
    d = plain(r)
    d.pop("liquidation", None)
    out = {"values": d, "liquidation_brackets_source": r.liquidation.brackets_source,
           "liquidation_brackets_symbols": sorted(ns(r.liquidation.brackets)),
           "sizing_capital_usdt": r.bot_capital_usdt,
           "sizing_capital_note": "Pozisyon boyutlandırması ve kilitler bu koşunun başlangıç sermayesini kullanır "
                                  "(config.yaml risk.bot_capital_usdt yerine)."}
    out["hash"] = hashlib.sha256(_j.dumps(out["values"], sort_keys=True, default=str).encode()).hexdigest()[:12]
    return out


def net_r_base(pos, ex, t):
    pn = ex.pnl(pos, t)
    if pos["state"] != "CLOSED":
        return None
    return pn["realized_after_funding_usdt"] if pn["funding_status"] == "COMPLETE" else pn["realized_after_fees_usdt"]


def metrics(trades, totals, cap):
    """Card metrics, all from the run ledger.  'trades' = completed round trips (CLOSED, complete records)."""
    closed = [t for t in trades if t["status"] == "CLOSED" and t["net_usdt"] is not None]
    wins = [t["net_usdt"] for t in closed if t["net_usdt"] > 0]
    losses = [t["net_usdt"] for t in closed if t["net_usdt"] <= 0]
    final = totals["final_equity_usdt"]
    gl = -sum(losses)
    return {"net_return_pct": (final - cap) / cap * 100, "net_pnl_usdt": final - cap,
            "final_equity_usdt": final, "start_equity_usdt": cap,
            "net_realized_usdt": totals["net_realized_usdt"], "unrealized_usdt": totals["unrealized_usdt"],
            "gross_realized_usdt": totals["gross_realized_usdt"],
            "max_drawdown_pct": totals["max_drawdown_pct"], "trades": len(closed),
            "open_at_end": sum(1 for t in trades if t["status"] == "OPEN_AT_END"),
            "incomplete_records": sum(1 for t in trades if t["status"] == "INCOMPLETE_RECORD"),
            "win_rate_pct": (len(wins) / len(closed) * 100) if closed else None,
            "profit_factor": (sum(wins) / gl) if gl > 0 else None,
            "profit_factor_note": None if gl > 0 else ("kayıp işlem yok (tanımsız)" if wins else "işlem yok"),
            "avg_trade_usdt": statistics.mean([t["net_usdt"] for t in closed]) if closed else None,
            "fees_usdt": totals["fees_usdt"], "funding_usdt": totals["funding_usdt"],
            "funding_complete": totals["funding_included"] and not totals["funding_incomplete_trades"],
            "slippage_effect_usdt": totals["slippage_effect_usdt"],
            "expectancy_r": _exp_r(closed),
            "expectancy_r_note": "net R = net PnL / planlanan risk (giriş-ilk stop × miktar); ücret ve kayma dahil"}


def _exp_r(closed):
    rs = [t["r_multiple"] for t in closed if t.get("r_multiple") is not None]
    return statistics.mean(rs) if rs else None


def _group_stats(ts):
    wins = [t["net_usdt"] for t in ts if t["net_usdt"] > 0]
    gl = -sum(t["net_usdt"] for t in ts if t["net_usdt"] <= 0)
    return {"trades": len(ts), "net_usdt": sum(t["net_usdt"] for t in ts),
            "win_rate_pct": len(wins) / len(ts) * 100 if ts else None,
            "profit_factor": sum(wins) / gl if gl > 0 else None, "expectancy_r": _exp_r(ts),
            "fees_usdt": sum(t["fees_usdt"] for t in ts),
            "funding_usdt": sum(t["funding_usdt"] for t in ts if t.get("funding_usdt") is not None),
            "slippage_effect_usdt": sum(t.get("slippage_effect_usdt") or 0.0 for t in ts)}


def by_group(trades, key, keys):
    closed = [t for t in trades if t["status"] == "CLOSED" and t["net_usdt"] is not None]
    return {k: _group_stats([t for t in closed if key(t) == k]) for k in keys}


def by_period(trades, start, end, folds=4):
    """Walk-forward style chronological slices of the test range (by entry time).  The strategies have
    no fitted parameters, so every slice is an out-of-sample test of the same fixed rules; nothing is
    chosen from these results.  consistency = share of slices with trades whose net PnL > 0."""
    closed = [t for t in trades if t["status"] == "CLOSED" and t["net_usdt"] is not None]
    w = max(1, (end - start) // folds)
    rows = []
    for k in range(folds):
        a, b = start + k * w, (end if k == folds - 1 else start + (k + 1) * w)
        ts = [t for t in closed if a <= (t["entry_ms"] or 0) < b]
        rows.append({"fold": k + 1, "start_ms": a, "end_ms": b, **_group_stats(ts)})
    active = [r for r in rows if r["trades"]]
    return {"folds": rows, "consistency": (sum(1 for r in active if r["net_usdt"] > 0) / len(active)) if active else None,
            "note": "kronolojik dilimler (giriş zamanına göre); parametre seçimi yapılmaz"}


def by_symbol(trades, symbols, cap):
    out = {}
    for s in symbols:
        ts = [t for t in trades if t["symbol"] == s and t["status"] == "CLOSED"]
        wins = [t["net_usdt"] for t in ts if t["net_usdt"] > 0]
        gl = -sum(t["net_usdt"] for t in ts if t["net_usdt"] <= 0)
        net = sum(t["net_usdt"] for t in ts)
        out[s] = {"net_usdt": net, "net_return_pct": net / cap * 100, "trades": len(ts),
                  "win_rate_pct": len(wins) / len(ts) * 100 if ts else None,
                  "profit_factor": sum(wins) / gl if gl > 0 else None,
                  "fees_usdt": sum(t["fees_usdt"] for t in ts),
                  "note": "yalnızca tamamlanmış işlemler (dönem sonunda açık pozisyonlar hariç)"}
    return out


def downsample(curve, n=1200):
    """Chart thinning that keeps each bucket's minimum and maximum (drawdown troughs and peaks stay
    visible) plus the first and the last point of the series (the last point = final equity)."""
    if len(curve) <= n:
        return list(curve)
    per = max(2, len(curve) * 2 // n)
    out = [curve[0]]
    for i in range(1, len(curve) - 1, per):
        b = curve[i:min(i + per, len(curve) - 1)]
        lo = min(b, key=lambda x: x[1])
        hi = max(b, key=lambda x: x[1])
        out += sorted({lo, hi}, key=lambda x: x[0])
    out.append(curve[-1])
    return out


def drawdown_curve(curve, cap):
    peak, out = cap, []
    for t, e in curve:
        if e is None:
            continue
        peak = max(peak, e)
        out.append((t, (e - peak) / peak * 100))
    return out


def benchmark(candles, sym, start, end, cap):
    cs = [c for c in candles.get(sym, []) if start <= c.open_time_ms < end]
    if not cs:
        return []
    c0 = float(cs[0].o)
    return [(c.open_time_ms + IV, cap * float(c.c) / c0) for c in cs]


def lab_jobs(p):
    """(label, active strategies) of one lab: every strategy alone + the portfolio (all together)."""
    sel = list(p["strategies"])
    jobs = [(sid, [sid]) for sid in sel]
    if len(sel) > 1:
        jobs.append(("PORTFOLIO", sel))
    return jobs


def run_job(base_cfg, p, candles, market, filters, funding, settings_entries, label, active):
    """One independent run (used by worker processes).  Same code as run_lab's sequential path.
    A trailing-stop comparison label runs the same backtest with only that strategy's trailing setting changed."""
    from . import proof as PF
    from . import trailing_compare as TC
    if label.startswith(TC.PREFIX):
        p = TC.variant_params(p, label)
    elif label.startswith(PF.PREFIX):
        p, settings_entries = PF.variant(p, settings_entries, label)
    return run_one(base_cfg, p, candles, market, filters, funding, active, settings_entries, label)


def run_proof(base_cfg, p, candles, market, filters, funding, settings_entries, singles, results=None,
              ledger=None, dd_limit_pct=6.0, per_strategy=None, progress=None, tz="Europe/Istanbul"):
    """Kanıt Masası: the variant runs (computed here when the parallel workers did not) + the report cards."""
    from . import proof as PF
    jobs = PF.jobs(p, settings_entries, int(p.get("proof_budget") or 40))
    if not jobs:
        return None
    res, errors = {}, {}
    for k, (label, active) in enumerate(jobs):
        r = (results or {}).get(label)
        if r is None:
            try:
                r = run_job(base_cfg, p, candles, market, filters, funding, settings_entries, label, active)
            except ValueError as e:                 # a variant that cannot exist (e.g. parameter at its limit)
                errors[label] = str(e)[:200]
                continue
            if progress:
                progress(k / len(jobs), f"Kanıt Masası {k + 1}/{len(jobs)}")
        res[label] = r
    out = PF.build(p, candles, singles, res, per_strategy or {}, dd_limit_pct, ledger or {}, settings_entries, tz)
    out["variant_errors"] = errors
    out["_variant_results"] = res                  # removed by the service after the variant log is written
    return out


def run_trailing_compare(base_cfg, p, candles, market, filters, funding, settings_entries, results=None,
                         progress=None) -> dict | None:
    from . import trailing_compare as TC
    jobs = TC.jobs(p)
    if not jobs:
        return None
    res = dict(results or {})
    for k, (label, active) in enumerate(jobs):
        if label not in res:
            res[label] = run_job(base_cfg, p, candles, market, filters, funding, settings_entries, label, active)
            if progress:
                progress(k / len(jobs), f"takip stopu karşılaştırması {k + 1}/{len(jobs)}")
    return TC.build(p, candles, {k: v for k, v in res.items() if k.startswith(TC.PREFIX)}, settings_entries)


def run_lab(base_cfg, p, candles, market, filters, funding, settings_entries, progress=None, results=None):
    """results: {label: run_one result} already computed in parallel workers (optional)."""
    sel = list(p["strategies"])
    out = {"singles": {}, "portfolio": None}
    t0 = time.time()
    jobs = lab_jobs(p)
    for k, (label, active) in enumerate(jobs):
        def prog(x, k=k, label=label):
            if progress:
                progress((k + x) / len(jobs), f"{label} çalışıyor")
        r = (results or {}).get(label)
        if r is None:
            r = run_one(base_cfg, p, candles, market, filters, funding, active, settings_entries, label, prog)
        if label == "PORTFOLIO":
            out["portfolio"] = r
        else:
            out["singles"][label] = r
    if out["portfolio"] is None:                 # one strategy: the portfolio run IS that run
        out["portfolio"] = copy.deepcopy(out["singles"][sel[0]])
        out["portfolio"]["label"] = "PORTFOLIO"
    cap = float(p["capital"])
    port = out["portfolio"]
    out["equity_curve"] = downsample(port["curve"])
    out["drawdown_curve"] = downsample(drawdown_curve(port["curve"], cap))
    out["chart"] = {"source": "portföy koşusunun ledger özsermaye serisi (her 15m kapanış, gerçekleşmiş + gerçekleşmemiş)",
                    "points_total": len(port["curve"]), "points_shown": len(out["equity_curve"]),
                    "thinning": "kova başına min/maks + ilk/son nokta; ölçekleme veya offset yok",
                    "last_point_equity_usdt": out["equity_curve"][-1][1] if out["equity_curve"] else cap,
                    "final_equity_usdt": port["final_equity"]}
    bm = benchmark(candles, "BTCUSDT", p["start_ms"], p["end_ms"], cap) if "BTCUSDT" in p["symbols"] else []
    out["benchmark_btc"] = downsample(bm)
    out["chart"]["benchmark_btc_final_usdt"] = bm[-1][1] if bm else None
    out["chart"]["benchmark_note"] = ("Kesikli çizgi: başlangıç sermayesi kadar BTCUSDT al-tut (ücretsiz, kaldıraçsız) "
                                      "karşılaştırmasıdır; stratejinin özsermayesi DEĞİLDİR.") if bm else None
    port["integrity"].append({"id": "CHART_LAST_POINT", "ok": abs(out["chart"]["last_point_equity_usdt"] - port["final_equity"]) < 1e-6,
                              "detail": f"grafik son nokta {out['chart']['last_point_equity_usdt']:.2f} · "
                                        f"özet son özsermaye {port['final_equity']:.2f}"})
    for r in [port] + list(out["singles"].values()):
        r.pop("curve", None)
    from .ledger import DEFINITIONS, __doc__ as LEDGER_DOC
    out["counter_definitions"] = DEFINITIONS
    out["accounting_standard"] = LEDGER_DOC
    out["elapsed_s"] = round(time.time() - t0, 2)
    return out
