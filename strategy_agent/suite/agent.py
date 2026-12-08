"""Strategy Agent running the ten-strategy suite (orchestrated paper simulation).

Reuses the base StrategyAgent for news policy, records, idempotency, policy transitions and
the execution-agent interface; replaces the per-bar evaluation:

  closed 15m candle -> gap check (a missing bar resets everything, no synthetic candles)
  -> per strategy: its own time frame built from verified 15m bars (UTC aligned) -> raw result
  -> gating per strategy: active, symbol enabled, working hours, warm-up
  -> news policy (allowed directions) -> merge (no pyramiding, conflict = HOLD,
     owner = first strategy in the configured order) -> candidate
  -> for a position the strategy OWNS: exit request / stop update (in favour only) / reverse

Paused strategies keep updating their indicators (re-activation needs no warm-up) and keep
managing exits of a position they already own; they produce no new entry.  Settings changes
are applied at the next closed bar; a time-frame or parameter change rebuilds that strategy's
state from the stored 15m history (no signal during that rebuild).
"""
from __future__ import annotations

import time

import copy
import json
from collections import deque

from data_agent import common as DC

from ..agent import StrategyAgent, Sym, bar_from_candle, sha
from .settings import SettingsStore, in_hours
from . import chart_spec as CS
from . import optfilters as OF
from .regime import Regime
from .strategies import CLASSES, ORDER, VERSION
from .tf import IV, TF_MS, Agg, xbar_from_candle

HIST_MAX = 6000


class _Inst:
    def __init__(self, sid, symbol, entry):
        self.sid, self.entry = sid, copy.deepcopy(entry)
        self.obj = CLASSES[sid](symbol, entry["params"], entry["timeframe"])
        self.agg = Agg(entry["timeframe"])
        self.hagg = Agg(self.obj.htf) if self.obj.htf else None
        self.seen = self.seen_htf = 0
        # decision chart: the closed bars + the values this strategy itself computed (read only, never fed back)
        self.chart = CS.Recorder(sid, self.obj.tf_ms) if CS.supported(sid) else None
        # OPT-003 D: optional entry filters - None while all are OFF (the strategy result is untouched)
        self.filt = OF.Filter(entry.get("opt_filters"), self.obj.tf_ms) if OF.key(entry.get("opt_filters")) else None

    @property
    def key(self):
        return (self.entry["timeframe"], json.dumps(self.entry["params"], sort_keys=True), OF.key(self.entry.get("opt_filters")))

    @property
    def ready(self):
        o = self.obj
        return self.seen >= o.need_bars() and (not o.htf or self.seen_htf >= o.need_htf())

    def feed(self, xb, ctx):
        """Returns the strategy result when this 15m bar closes a bar of the strategy's time frame."""
        self.obj.tick = ctx.get("tick")            # exchangeInfo tickSize (None = unknown, never assumed)
        if self.hagg is not None:
            hb = self.hagg.add(xb)
            if hb is not None:
                self.obj.on_htf(hb)
                self.seen_htf += 1
        tb = self.agg.add(xb)
        if tb is None:
            return None
        self.seen += 1
        ch = self.chart
        if ch is not None:
            ch.before(self.obj)
        r = self.obj.on_bar(tb, ctx)
        if self.filt is not None:
            self.filt.update(tb)
            self.filt.apply(r, ctx.get("pos") is not None, tb)
        if ch is not None:
            ch.after(self.obj, tb)
            if r is not None and r.plan and not ctx.get("warm"):
                try:                                     # frozen with the plan -> decision snapshot -> chart
                    r.plan["chart"] = ch.payload(self.obj, r.plan, self.obj.htf)
                except Exception:                        # noqa: BLE001 - a chart never changes the decision
                    r.plan["chart"] = {"schema": CS.SCHEMA, "error": "grafik verisi hazırlanamadı"}
        return r


class _SSym:
    def __init__(self):
        self.hist: deque = deque(maxlen=HIST_MAX)
        self.inst: dict[str, _Inst] = {}
        self.last_open = None
        self.regime = Regime()                    # market context for the common signal score (read only)


class SuiteStrategyAgent(StrategyAgent):
    coordinated = False                               # True when a Strategy Coordinator is attached

    def __init__(self, cfg, mode="LIVE", run_id=None, news=None, data=None, store=None, scenario=None,
                 settings=None, risk=None, execution=None, orchestrated=True, market=None):
        self.settings = settings or SettingsStore(None, cfg.symbols)
        super().__init__(cfg, mode, run_id or "suite-init", news, data, None, scenario,
                         fill_model="none", risk=risk, execution=execution, orchestrated=orchestrated)
        self.store = store
        self.perf, self.status_counts = {}, {}
        self.strategies = list(ORDER)
        self.market = market                      # backtest: {symbol: {"funding": {...}, "oi": {...}}}
        self.config_hash = sha("suite", self.config_hash, json.dumps(VERSION, sort_keys=True))[:16]
        self.run_id = run_id or f"{mode.lower()}-suite"
        self.known = set()
        if store is not None:                     # restart / replay: records are never duplicated
            for k in ("evaluation", "signal", "permission_check", "policy_transition", "exit_request", "stop_update"):
                self.known |= store.ids(self.run_id, k)
        # OPT-003.1 C8: multi-leg (PAIR / BASKET) execution.  The settings come from config `multileg` (default OFF);
        # the group executor is attached only in BINANCE_DEMO, by the Binance Demo adapter (attach_group_executor).
        ml = getattr(cfg, "multileg", None)
        self.multileg_settings = {k: v for k, v in (vars(ml) if ml is not None and not isinstance(ml, dict)
                                                    else (ml or {})).items()}
        self.group_executor = None
        self.group_blocks: list[dict] = []
        self.ss = {s: _SSym() for s in cfg.symbols}
        self.applied_version = {s: None for s in cfg.symbols}
        self.summary = {sid: {"last_evaluation": None, "last_signal": None, "last_candidate": None, "last_block": None}
                        for sid in ORDER}
        for s in cfg.symbols:
            self._apply_settings(s, force=True)
        if store is not None:
            self._restore_summary()

    # --------------------------------------------------------------- settings
    def variant_id(self):
        return f"SUITE10-{self.policy.scenario}"

    perf: dict = None
    status_counts: dict = None

    def perf_view(self):
        """Per strategy: symbols with an instance, live evaluations, avg / max evaluation ms, last
        evaluation time, and the statuses of the last bars (why an evaluation was skipped)."""
        out = {}
        for sid in ORDER:
            p = (self.perf or {}).get(sid) or [0, 0.0, 0.0, None]
            e = self.settings.get(sid)
            out[sid] = {"active": e["active"], "symbols_selected": len(e["symbols"]),
                        "symbols_with_instance": sum(1 for s in self.ss if sid in self.ss[s].inst),
                        "live_evaluations": p[0], "avg_eval_ms": round(p[1] / p[0], 4) if p[0] else None,
                        "max_eval_ms": round(p[2], 3), "last_eval_at_ms": p[3],
                        "status_counts": dict((self.status_counts or {}).get(sid, {}))}
        return out

    def add_symbol(self, symbol) -> bool:
        """A scanned (top-100) coin: same suite code, instances only for the strategies that
        selected it (created later when another strategy selects it; never dropped while the
        session runs, so a strategy keeps managing the exit of a position it owns)."""
        if symbol in self.ss:
            return False
        self.syms[symbol] = Sym(symbol, self.cfg, list(self.sc.strategies), self.sc.warmup_bars)
        self.syms[symbol].scan = True
        self.ss[symbol] = _SSym()
        self.applied_version[symbol] = None
        self._apply_settings(symbol, force=True)
        return True

    def _sparse(self, symbol) -> bool:
        return symbol not in self.cfg.symbols

    def _apply_settings(self, symbol, force=False):
        if not force and self.applied_version.get(symbol) == self.settings.version:
            return []
        self.applied_version[symbol] = self.settings.version
        ss = self.ss[symbol]
        changed = []
        sparse = self._sparse(symbol)
        for sid in ORDER:
            if not CLASSES[sid].available or not CLASSES[sid].bar_driven:   # S11: own 10-minute clock
                continue
            e = self.settings.get(sid)
            cur = ss.inst.get(sid)
            if sparse and cur is None and symbol not in e["symbols"]:
                continue
            new_key = (e["timeframe"], json.dumps(e["params"], sort_keys=True), OF.key(e.get("opt_filters")))
            if cur is None or cur.key != new_key:
                inst = _Inst(sid, symbol, e)
                if self.mode == "REPLAY":                # backtest / replay: no Telegram charts -> no chart payload
                    inst.chart = None
                tick = self._tick(symbol)
                for xb in ss.hist:                    # rebuild from stored history, no signals
                    inst.feed(xb, {"pos": None, "t": xb.close_ms, "market": None, "warm": True, "tick": tick})
                ss.inst[sid] = inst
                if cur is not None:
                    changed.append(sid)
            else:
                cur.entry = copy.deepcopy(e)
        return changed

    def warm_need(self) -> int:
        need = 0
        for ss in self.ss.values():
            for i in ss.inst.values():
                need = max(need, i.obj.need_15m())
                if i.filt is not None:            # OPT-005 T01: restart history must also warm the entry filters
                    need = max(need, (i.filt.need_bars() + 1) * (i.obj.tf_ms // IV))
        return min(HIST_MAX, need + 50)

    # ------------------------------------------------------------------- data
    def _market(self, symbol):
        if self.market is not None:
            return self.market.get(symbol)
        st = getattr(self.data, "syms", {}).get(symbol) if self.data is not None else None
        if st is None:
            return None
        return {"funding": getattr(st, "funding_hist", {}), "oi": getattr(st, "oi_hist", {})}

    def _tick(self, symbol):
        """tickSize from the Data Agent exchangeInfo (live) or the backtest filters; None when unknown."""
        st = getattr(self.data, "syms", {}).get(symbol) if self.data is not None else None
        info = getattr(st, "info", None) if st is not None else None
        v = (info or {}).get("tick_size")
        try:
            f = float(v)
        except (TypeError, ValueError):
            return None
        return f if f > 0 else None

    def position(self, symbol):
        """The simulated position on this symbol (any owner), read from the execution agent."""
        ex = self.execution
        if ex is None:
            return None
        p = ex._pos_for(symbol)
        if p is None:
            return None
        return {"position_id": p["position_id"], "strategy_id": p.get("strategy_id"), "direction": p["direction"],
                "avg_entry": p["avg_entry"], "stop": p["stop"], "target": p.get("target"), "state": p["state"],
                "opened_ms": p["opened_ms"]}

    # ------------------------------------------------------------------- warm
    def warm(self, symbol, candles) -> int:
        n = 0
        for c in candles:
            d = c.to_dict() if hasattr(c, "to_dict") else c
            if self._advance_suite(symbol, d, live=False, t=int(d["open_time_ms"]) + IV) is not None:
                n += 1
        return n

    def rewarm_if_cold(self, symbol, candles) -> int:
        if all(i.ready for i in self.ss[symbol].inst.values()) or self.syms[symbol].pending:
            return 0
        self.ss[symbol] = _SSym()
        self.syms[symbol].ind = type(self.syms[symbol].ind)(symbol, self.sc.warmup_bars)
        self._apply_settings(symbol, force=True)
        return self.warm(symbol, candles)

    def _reset_symbol(self, symbol):
        self.ss[symbol] = _SSym()
        self._apply_settings(symbol, force=True)

    def _advance_suite(self, symbol, candle, live, t, quality=None):
        """Feed one closed 15m candle.  Returns {sid: Res|None} or None for a duplicate."""
        ss = self.ss[symbol]
        xb = xbar_from_candle(candle)
        if ss.last_open is not None and xb.open_ms <= ss.last_open:
            return None
        gap = ss.last_open is not None and xb.open_ms != ss.last_open + IV
        if gap:
            self._reset_symbol(symbol)
            ss = self.ss[symbol]
        st = self.syms[symbol]
        st.ind.update(bar_from_candle(candle))       # 15m bars for the news-policy price references
        pos = self.position(symbol) if live else None
        mk = self._market(symbol) if live else None
        tick = self._tick(symbol)
        out = {}
        pc = time.perf_counter
        for sid, inst in ss.inst.items():
            own = pos if (pos and pos["strategy_id"] == sid and pos["state"] == "OPEN") else None
            a = pc()
            out[sid] = inst.feed(xb, {"pos": own, "t": t, "market": mk, "warm": not live, "tick": tick,
                                      "quality": quality})   # Data Agent quality of this bar (S16 reads it)
            if live:                                  # per-strategy evaluation cost (observability)
                p = self.perf.setdefault(sid, [0, 0.0, 0.0, None])
                d = (pc() - a) * 1000
                p[0] += 1
                p[1] += d
                p[2] = max(p[2], d)
                p[3] = t
        ss.regime.update(xb)
        ss.hist.append(xb)
        ss.last_open = xb.open_ms
        warm = all(i.ready for i in ss.inst.values() if i.entry["active"] and symbol in i.entry["symbols"]) \
            if any(i.entry["active"] and symbol in i.entry["symbols"] for i in ss.inst.values()) else \
            all(i.ready for i in ss.inst.values())
        st.last_snap = {"warm": warm, "gap": gap, "suite": True,
                        "ready": {sid: i.ready for sid, i in ss.inst.items()}}
        st.prev = bar_from_candle(candle)
        return out

    # -------------------------------------------------------------------- bar
    def on_bar(self, symbol, candle: dict, meta: dict) -> list[dict]:
        st = self.syms[symbol]
        live = meta.get("live", True)
        t = meta["decision_cutoff_ms"]
        out = self.on_time(t)
        changed = self._apply_settings(symbol) if live else []
        candle_ok = candle.get("closed", True) and not meta.get("ohlc_invalid")
        if not candle_ok:
            self._reset_symbol(symbol)                 # an invalid candle never enters any indicator
            self.ss[symbol].last_open = int(candle["open_time_ms"])
            res = {sid: None for sid in ORDER}
        else:
            res = self._advance_suite(symbol, candle, live, t, meta.get("quality_state"))
            if res is None:
                return out
        if not live:
            return out
        b = bar_from_candle(candle)
        pol = self._policy(st, t)
        out += self._transition(st, pol, t)
        pos = self.position(symbol)
        close_ms = int(candle["open_time_ms"]) + IV
        raw_d, eligible, actions, why = {}, {}, [], []
        if not candle_ok:
            why.append("DATA_INVALID")
        for sid in ORDER:
            r = res.get(sid)
            inst = self.ss[symbol].inst.get(sid)
            if not CLASSES[sid].available or not CLASSES[sid].bar_driven:
                raw_d[sid] = {"strategy_id": sid, "status": "UNAVAILABLE" if not CLASSES[sid].available else "NOT_DUE",
                              "timeframe": self.settings.timeframe(sid), "result": None}
                continue
            if inst is None:                           # scanned coin not selected by this strategy
                raw_d[sid] = {"strategy_id": sid, "status": "SYMBOL_DISABLED",
                              "timeframe": self.settings.timeframe(sid), "result": None}
                continue
            e = inst.entry
            if r is None:
                status = "NOT_DUE" if candle_ok else "DATA_INVALID"
                raw_d[sid] = {"strategy_id": sid, "status": status, "timeframe": e["timeframe"], "result": None}
                continue
            if symbol not in e["symbols"]:
                status = "SYMBOL_DISABLED"
            elif not e["active"]:
                status = "PAUSED"
            elif not in_hours(e["hours"], close_ms):
                status = "OUTSIDE_HOURS"
            elif not inst.ready:
                status = "WARMUP"
            else:
                status = "EVALUATED"
            r.status = status
            if self.status_counts is not None and symbol in e["symbols"]:
                sc = self.status_counts.setdefault(sid, {})
                sc[status] = sc.get(status, 0) + 1
            d = r.to_dict()
            raw_d[sid] = d
            owner = pos is not None and pos["strategy_id"] == sid and pos["state"] == "OPEN"
            if owner and inst.ready and (r.exit or r.stop_update is not None):
                actions.append((sid, r))               # exit management continues while paused
            if status == "EVALUATED" and r.result in ("LONG", "SHORT") and r.plan:
                if r.reverse and not owner:
                    continue
                eligible[sid] = r
            self._summ_eval(sid, symbol, t, r, status)
        final, perm, cand, blocked = "HOLD", "NOT_APPLICABLE", None, []
        allowed = set(pol["allowed_directions"])
        rev = [sid for sid, r in eligible.items() if r.reverse]
        if not eligible:
            why.append("NO_TECHNICAL_SIGNAL")
        else:
            for d in ("LONG", "SHORT"):
                lst = [s for s, r in eligible.items() if r.result == d]
                if lst and d not in allowed:
                    blocked.append({"direction": d, "strategies": lst, "policy_mode": pol["mode"],
                                    "reason": "NEWS_" + pol["mode"] if pol["mode"] in ("WAIT", "HALTED")
                                    else "NEWS_DIRECTION_RESTRICTION", "policy_reasons": pol["reason_codes"]})
            ok = {s: r for s, r in eligible.items() if r.result in allowed}
            if blocked:
                perm = "BLOCKED"
                why += sorted({x["reason"] for x in blocked})
                for x in blocked:
                    for s in x["strategies"]:
                        self._summ_block(s, symbol, t, x["reason"])
            dirs = {r.result for r in ok.values()}
            if self.coordinated:
                # the Strategy Coordinator decides (scores, conflicts, positions); strategies only report
                final, perm = "DEFERRED_TO_COORDINATOR", "COORDINATOR"
                why.append("DEFERRED_TO_COORDINATOR")
            elif len(dirs) > 1:
                final, perm = "HOLD", "BLOCKED"
                why.append("STRATEGY_CONFLICT")
                for s in ok:
                    self._summ_block(s, symbol, t, "STRATEGY_CONFLICT")
            elif ok:
                d = next(iter(dirs))
                lst = [s for s in ORDER if s in ok]
                owner_sid = rev[0] if rev and rev[0] in ok else None
                if owner_sid is None and self._exposed(st):
                    final, perm = "HOLD", "BLOCKED"
                    why.append("POSITION_OPEN_NO_PYRAMIDING")
                    for s in lst:
                        self._summ_block(s, symbol, t, "POSITION_OPEN_NO_PYRAMIDING")
                else:
                    owner_sid = owner_sid or lst[0]
                    plan = ok[owner_sid].plan
                    if not ((plan["stop"] < plan["entry_ref"]) if d == "LONG" else (plan["stop"] > plan["entry_ref"])):
                        final, perm = "HOLD", "BLOCKED"
                        why.append("STOP_WRONG_SIDE")
                    else:
                        final, perm = d, "ALLOWED"
                        cand = self._suite_candidate(st, b, meta, d, lst, owner_sid, plan, pol,
                                                     reverse_of=pos["position_id"] if owner_sid in rev and pos else None)
                        for s in lst:
                            if s != owner_sid:
                                self._summ_block(s, symbol, t, "PRIORITY_OTHER_STRATEGY")
        ev_id = sha("eval", self.run_id, symbol, b.open_ms)
        ev = {"record_id": ev_id, "evaluation_id": ev_id, "symbol": symbol, "market": "binance_usdm_perp",
              "interval": DC.INTERVAL, "suite": "SUITE10", "strategy_ids": ORDER,
              "strategy_versions": dict(VERSION), "settings_version": self.settings.version,
              "settings_changed_now": changed, "variant_id": self.variant_id(), "config_hash": self.config_hash,
              "data_snapshot_id": meta.get("data_snapshot_id"), "news_snapshot_id": meta.get("news_snapshot_id"),
              "news_policy_snapshot_id": pol["news_policy_snapshot_id"],
              "bar_open_ms": b.open_ms, "bar_open_utc": DC.iso(b.open_ms), "bar_close_ms": b.close_ms,
              "decision_cutoff_at_ms": t, "available_at_ms": meta.get("available_ms", t), "at_ms": t,
              "candle": {"o": b.o, "h": b.h, "l": b.l, "c": b.c}, "raw_technical_results": raw_d,
              "market_context": self.ss[symbol].regime.view() if symbol in self.ss else None,
              "news_policy": pol["news_policy"], "news_policy_mode": pol["mode"],
              "allowed_directions": pol["allowed_directions"], "policy": _slim(pol),
              "final_result": final, "entry_permission": perm, "blocked": blocked,
              "signal_id": cand["signal_id"] if cand else None, "reason_codes": sorted(set(why)),
              "data_quality_state": meta.get("quality_state"), "data_status": meta.get("data_status"),
              "news_coverage": pol["coverage"],
              "position_context": {"simulated_position": pos, "real_account_position": "UNKNOWN (no account access by design)"},
              "risk_decision": None}
        st.last_eval = ev
        st.last_ctx = {"bar_open_ms": b.open_ms, "b": b, "meta": meta, "pol": pol, "raw": raw_d}
        out += self._emit("evaluation", ev)
        if cand:
            out += self._emit("signal", cand)
            self._summ_signal(cand)
        for sid, r in actions:
            if r.exit:
                out += self._emit("exit_request", {
                    "record_id": sha("exitreq", self.run_id, symbol, b.open_ms, sid), "symbol": symbol,
                    "strategy_id": sid, "position_id": pos["position_id"], "reason": r.exit["reason"],
                    "bar_open_ms": b.open_ms, "at_ms": t, "timeframe": r.tf,
                    "note": "strategy exit request; executed by the Execution Agent as a simulated reduce-only close"})
            elif r.stop_update is not None:
                out += self._emit("stop_update", {
                    "record_id": sha("stopupd", self.run_id, symbol, b.open_ms, sid), "symbol": symbol,
                    "strategy_id": sid, "position_id": pos["position_id"], "new_stop": r.stop_update,
                    "old_stop": pos["stop"], "bar_open_ms": b.open_ms, "at_ms": t,
                    "note": "trailing stop: only in the position's favour; risk is never widened"})
        return out

    # ------------------------------------------------------- S11 (10-minute rebalance, 1m universe data)
    S11 = "S11_CROSS_CRYPTO_LEAD_LAG"

    def on_rebalance(self, symbol, T, item, dec, meta) -> list[dict]:
        """S11 evaluation of one symbol at the 10-minute boundary T (its own event, not a 15m bar).  Same
        record format as on_bar: raw result of S11 (others NOT_DUE), news policy at T, and - via the
        coordinator - the same candidate format.  Nothing is sized or sent here."""
        from types import SimpleNamespace

        from strategy_agent.leadlag import MIN
        from .structural import to_tick
        st = self.syms[symbol]
        out = self.on_time(T)
        pol = self._policy(st, T)
        out += self._transition(st, pol, T)
        e = self.settings.get(self.S11)
        c = float(item["close"])
        b = SimpleNamespace(open_ms=T - MIN, close_ms=T, o=c, h=c, l=c, c=c)
        if symbol not in e["symbols"]:
            status = "SYMBOL_DISABLED"
        elif not e["active"]:
            status = "PAUSED"
        elif not in_hours(e["hours"], T):
            status = "OUTSIDE_HOURS"
        else:
            status = "EVALUATED"
        d = item["direction"]
        tick = self._tick(symbol)
        why, plan = [], None
        sig = item.get("sigma10")
        k = float(e["params"].get("stop_sigma10", 2.0))
        if tick is None:
            why.append("TICK_SIZE_UNKNOWN")
        elif sig is None or not sig > 0:
            why.append("VOLATILITY_UNKNOWN")
        else:
            dist = max(tick, k * sig * c)
            stop = to_tick(c - dist if d == "LONG" else c + dist, tick, d)
            plan = {"direction": d, "entry_ref": c, "stop": stop, "target_r": None, "target_price": None,
                    "setup_id": f"{self.S11}:{symbol}:{T}", "stop_rule": f"giriş ∓ max(1 tick, {k} × σ10dk × fiyat), tick'e yuvarlı",
                    "timeframe": "1m", "tf_bar_open_ms": T - MIN, "data_interval": "1m",
                    "frozen": {"rebalance_ms": T, "prediction_10m_logret": item["prediction"], "rank": item["rank"],
                               "of": item["of"], "quantile_k": dec.get("quantile_k"), "cost_round_trip": dec.get("cost_round_trip"),
                               "sigma10": sig, "stop_sigma10": k, "tick_size": tick, "signal_bar": {"close_ms": T, "close": c,
                                                                                                    "source": "1m kline (kapanmış)"},
                               "model": item.get("model"), "fit_cutoff_ms": dec.get("fit_cutoff_ms"),
                               "universe_size": len(dec.get("universe") or []), "universe": dec.get("universe"),
                               "decision_id": dec.get("decision_id"), "timeframes": {"data": "1m", "rebalance": "10m"}}}
        res = {"strategy_id": self.S11, "strategy_version": VERSION.get(self.S11), "status": status, "timeframe": "1m",
               "tf_bar_open_ms": T - MIN, "result": d if plan else "NONE",
               "conditions": [{"name": f"{'top' if d == 'LONG' else 'bottom'}_quintile_sign_and_cost", "passed": True,
                               "value": item["prediction"], "rule": "beşte bir dilim, işaret ve maliyet filtresi"},
                              {"name": "structural_stop_available", "passed": plan is not None, "value": sig, "rule": "σ10dk ve tick"}],
               "reason_codes": why, "plan": plan, "exit": None, "stop_update": None, "reverse": False}
        raw_d = {sid: ({"strategy_id": sid, "status": "NOT_DUE", "timeframe": self.settings.timeframe(sid),
                        "result": None} if sid != self.S11 else res) for sid in ORDER}
        pos = self.position(symbol)
        ev_id = sha("eval", self.run_id, symbol, b.open_ms)
        ev = {"record_id": ev_id, "evaluation_id": ev_id, "symbol": symbol, "market": "binance_usdm_perp",
              "interval": "1m", "event": "S11_REBALANCE", "suite": "SUITE10", "strategy_ids": ORDER,
              "strategy_versions": dict(VERSION), "settings_version": self.settings.version, "settings_changed_now": [],
              "variant_id": self.variant_id(), "config_hash": self.config_hash,
              "data_snapshot_id": meta.get("data_snapshot_id"), "news_snapshot_id": meta.get("news_snapshot_id"),
              "news_policy_snapshot_id": pol["news_policy_snapshot_id"], "bar_open_ms": b.open_ms,
              "bar_open_utc": DC.iso(b.open_ms), "bar_close_ms": T, "decision_cutoff_at_ms": T,
              "available_at_ms": meta.get("available_ms", T), "at_ms": T, "candle": {"o": c, "h": c, "l": c, "c": c},
              "raw_technical_results": raw_d, "news_policy": pol["news_policy"], "news_policy_mode": pol["mode"],
              "allowed_directions": pol["allowed_directions"], "policy": _slim(pol),
              "final_result": "DEFERRED_TO_COORDINATOR" if self.coordinated else "HOLD",
              "entry_permission": "COORDINATOR" if self.coordinated else "NOT_APPLICABLE", "blocked": [],
              "signal_id": None, "reason_codes": sorted(set(why + (["DEFERRED_TO_COORDINATOR"] if self.coordinated else []))),
              "data_quality_state": meta.get("quality_state"), "data_status": meta.get("data_status"),
              "news_coverage": pol["coverage"],
              "position_context": {"simulated_position": pos, "real_account_position": "UNKNOWN (no account access by design)"},
              "risk_decision": None}
        if status == "EVALUATED" and plan and d not in pol["allowed_directions"]:
            ev["blocked"] = [{"direction": d, "strategies": [self.S11], "policy_mode": pol["mode"],
                              "reason": "NEWS_" + pol["mode"] if pol["mode"] in ("WAIT", "HALTED") else "NEWS_DIRECTION_RESTRICTION",
                              "policy_reasons": pol["reason_codes"]}]
        st.last_ctx = {"bar_open_ms": b.open_ms, "b": b, "meta": meta, "pol": pol, "raw": raw_d}
        cand = None
        if not self.coordinated and status == "EVALUATED" and plan:
            # no coordinator: the same rules as on_bar (news direction, no pyramiding)
            if d not in pol["allowed_directions"]:
                ev["reason_codes"] = sorted(set(ev["reason_codes"] + [ev["blocked"][0]["reason"]]))
            elif self._exposed(st):
                ev["reason_codes"] = sorted(set(ev["reason_codes"] + ["POSITION_OPEN_NO_PYRAMIDING"]))
            else:
                cand = self._suite_candidate(st, b, meta, d, [self.S11], self.S11, plan, pol)
                ev.update(final_result=d, entry_permission="ALLOWED", signal_id=cand["signal_id"])
        out += self._emit("evaluation", ev)
        if cand is not None:
            out += self._emit("signal", cand)
            self._summ_signal(cand)
        r = SimpleNamespace(result=res["result"], reason_codes=why, tf="1m", bar_open_ms=b.open_ms)
        self._summ_eval(self.S11, symbol, T, r, status)
        return out

    def build_candidate(self, symbol, bar_open_ms, owner, supporters, reverse_of=None, replace_of=None, extra=None):
        """Used by the Strategy Coordinator: the candidate keeps exactly the Strategy Agent's signal
        format (backward compatible) and is built from the owner strategy's own plan of this bar."""
        st = self.syms[symbol]
        ctx = getattr(st, "last_ctx", None)
        if not ctx or ctx["bar_open_ms"] != bar_open_ms:
            return [], None
        d = (ctx["raw"].get(owner) or {})
        plan = d.get("plan")
        if not plan or d.get("result") not in ("LONG", "SHORT"):
            return [], None
        # OPT-003: a PAIR / BASKET plan never goes down the single-symbol path.  It passes only when multi-leg
        # execution is explicitly enabled AND a group executor exists (neither is true in this build).
        from execution_agent.multileg import group_gate
        mg = group_gate(plan, getattr(self, "multileg_settings", None), getattr(self, "group_executor", None))
        if mg:
            self.last_multileg_block = {"symbol": symbol, "owner": owner, "bar_open_ms": bar_open_ms, "reasons": mg}
            return [], None
        if plan.get("signal_type") in ("PAIR", "BASKET"):
            # OPT-003.1: the group goes to the multi-leg engine (its own risk reservation, per-leg catastrophic stops
            # and recovery), NOT down the single-symbol candidate path.
            return self._submit_group(plan, symbol, owner, bar_open_ms), None
        cand = self._suite_candidate(st, ctx["b"], ctx["meta"], d["result"], supporters, owner, plan, ctx["pol"],
                                     reverse_of=reverse_of)
        cand["replace_of"] = replace_of
        cand.update(extra or {})
        out = self._emit("signal", cand)
        self._summ_signal(cand)
        return out, cand

    def attach_group_executor(self, ex) -> bool:
        """Called by the app with the Orchestrator (which owns the group executor: news -> Risk Agent -> kill-switch).
        Without it a PAIR / BASKET signal is refused (MULTI_LEG_EXECUTOR_MISSING)."""
        if ex is None or not hasattr(ex, "submit_group"):
            return False
        self.group_executor = ex
        return True

    def _submit_group(self, plan, symbol, owner, bar_open_ms) -> list[dict]:
        """OPT-003.1 C1-C8: hand one PAIR / BASKET signal to the group engine.  The engine itself reserves the group's
        risk / margin / slots atomically, places a catastrophic stop on every leg and recovers a broken group."""
        g = self.group_executor
        sig = dict(plan)
        sig.setdefault("group_id", sha("grp", self.run_id, owner, symbol, bar_open_ms)[:24])
        sig.setdefault("signal_id", sig["group_id"])
        sig.setdefault("strategy_id", owner)
        sig.setdefault("strategy_version", VERSION.get(owner) if isinstance(VERSION, dict) else None)
        if getattr(g, "blocked_new_entries", False):
            self.group_blocks.append({"group_id": sig["group_id"], "at_ms": bar_open_ms,
                                      "reasons": ["GROUP_RECOVERY_PENDING"]})
            return []
        try:
            grp = g.submit_group(sig)
        except Exception as e:                            # noqa: BLE001 - recorded, never silent
            self.group_blocks.append({"group_id": sig["group_id"], "at_ms": bar_open_ms,
                                      "reasons": [f"{type(e).__name__}: {str(e)[:160]}"]})
            return []
        out = self._emit("group_signal", {"record_id": sig["group_id"], "ref_id": sig["group_id"],
                                          "symbol": symbol, "owner_strategy": owner, "bar_open_ms": bar_open_ms,
                                          "signal_type": sig.get("signal_type"), "group": grp.view(),
                                          "note": "çok bacaklı grup; her bacağın kendi katastrofik stopu var"})
        if len(self.group_blocks) > 100:
            del self.group_blocks[:-100]
        return out

    def group_view(self) -> dict:
        g = self.group_executor
        return {"enabled": bool((self.multileg_settings or {}).get("enabled")),
                "executor_attached": g is not None,
                "blocked_new_entries": bool(getattr(g, "blocked_new_entries", False)),
                "groups": [x.view() for x in getattr(g, "groups", {}).values()] if g is not None else [],
                "refused": list(self.group_blocks[-20:]),
                "last_gate_block": getattr(self, "last_multileg_block", None)}

    def _suite_candidate(self, st, b, meta, d, supporters, owner, plan, pol, reverse_of=None):
        sid = sha("signal", self.run_id, st.symbol, b.open_ms, d)
        valid_until = b.close_ms + self.sc.signal_valid_bars * IV
        return {"record_id": sid, "signal_id": sid, "evaluation_id": sha("eval", self.run_id, st.symbol, b.open_ms),
                "symbol": st.symbol, "direction": d, "supporting_strategies": supporters, "owner_strategy": owner,
                "strategy_name": CLASSES[owner].name, "timeframe": plan["timeframe"],
                "tf_bar_open_ms": plan["tf_bar_open_ms"], "bar_open_ms": b.open_ms,
                "data_snapshot_id": meta.get("data_snapshot_id"), "entry_reference_price": plan["entry_ref"],
                "stop_price": plan["stop"], "target_r": plan["target_r"], "target_price": plan["target_price"],
                "setup_id": plan["setup_id"], "frozen": plan["frozen"], "stop_rule": plan["stop_rule"],
                "created_ms": meta["decision_cutoff_ms"], "available_ms": meta.get("available_ms", meta["decision_cutoff_ms"]),
                "valid_until_ms": valid_until, "valid_until_utc": DC.iso(valid_until), "reverse_of": reverse_of,
                "settings_version": self.settings.version,
                "permission_at_creation": {"mode": pol["mode"], "snapshot_id": pol["news_policy_snapshot_id"],
                                           "note": "not a standing permission; re-checked before any fill"},
                "status": "SENT_TO_ORCHESTRATOR" if self.orchestrated else "PENDING",
                "at_ms": meta["decision_cutoff_ms"], "ref_id": None,
                "plan_note": "entry on the next applicable price; target / R from the actual simulated fill",
                **({"data_interval": plan["data_interval"]} if plan.get("data_interval") else {})}

    def prefill_problems(self, c, fill, at, model="ORDER_BOOK", pol=None) -> list[str]:
        out = super().prefill_problems(c, fill, at, model, pol)
        tp = c.get("target_price")
        if tp is not None and ((c["direction"] == "LONG" and tp <= fill) or (c["direction"] == "SHORT" and tp >= fill)):
            out.append("TARGET_WRONG_SIDE_AT_FILL")
        return out

    # ---------------------------------------------------------------- summary
    def _summ_eval(self, sid, symbol, t, r, status):
        s = self.summary[sid]
        s["last_evaluation"] = {"at_ms": t, "symbol": symbol, "status": status, "result": r.result,
                                "reason_codes": r.reason_codes, "timeframe": r.tf, "tf_bar_open_ms": r.bar_open_ms}
        if r.result in ("LONG", "SHORT") and status == "EVALUATED":
            s["last_signal"] = {"at_ms": t, "symbol": symbol, "direction": r.result, "tf_bar_open_ms": r.bar_open_ms,
                                "timeframe": r.tf, "candidate": False}
        if status not in ("EVALUATED",) or r.reason_codes:
            s["last_block"] = {"at_ms": t, "symbol": symbol,
                               "reason": status if status != "EVALUATED" else ",".join(r.reason_codes)}

    def _summ_block(self, sid, symbol, t, reason):
        self.summary[sid]["last_block"] = {"at_ms": t, "symbol": symbol, "reason": reason}

    def _summ_signal(self, cand):
        s = self.summary[cand["owner_strategy"]]
        s["last_candidate"] = {"at_ms": cand["created_ms"], "symbol": cand["symbol"], "direction": cand["direction"],
                               "signal_id": cand["signal_id"]}
        if s["last_signal"] and s["last_signal"]["at_ms"] == cand["created_ms"]:
            s["last_signal"]["candidate"] = True

    def _restore_summary(self):
        evs = list(reversed(self.store.get(self.run_id, "evaluation", limit=600)))
        for ev in evs:
            for sid, d in (ev.get("raw_technical_results") or {}).items():
                if sid not in self.summary or not d or d.get("status") in (None, "NOT_DUE", "DATA_INVALID"):
                    continue
                s = self.summary[sid]
                s["last_evaluation"] = {"at_ms": ev["at_ms"], "symbol": ev["symbol"], "status": d["status"],
                                        "result": d.get("result"), "reason_codes": d.get("reason_codes") or [],
                                        "timeframe": d.get("timeframe"), "tf_bar_open_ms": d.get("tf_bar_open_ms")}
                if d.get("result") in ("LONG", "SHORT") and d["status"] == "EVALUATED":
                    s["last_signal"] = {"at_ms": ev["at_ms"], "symbol": ev["symbol"], "direction": d["result"],
                                        "timeframe": d.get("timeframe"), "tf_bar_open_ms": d.get("tf_bar_open_ms"),
                                        "candidate": ev.get("signal_id") is not None and ev.get("final_result") == d["result"]}

    def strategy_view(self, t=None):
        out = []
        for sid in ORDER:
            e = self.settings.get(sid)
            ready = {s: self.ss[s].inst[sid].ready for s in self.ss
                     if sid in self.ss[s].inst and (s in self.cfg.symbols or s in e["symbols"])}
            c = CLASSES[sid]
            out.append({"strategy_id": sid, "number": ORDER.index(sid) + 1, "name": c.name,
                        "description": c.desc, "active": e["active"], "settings": e,
                        "research": c.research, "available": c.available, "unavailable_reason": c.unavailable_reason,
                        "methodology_timeframes": c.methodology, "htf": c.htf,
                        "ready": ready, **copy.deepcopy(self.summary[sid])})
        return out


def _slim(p):
    return {k: p.get(k) for k in ("mode", "allowed_directions", "reason_codes", "news_policy_snapshot_id", "coverage")}
