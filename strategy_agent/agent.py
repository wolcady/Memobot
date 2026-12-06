"""Strategy Agent: indicators -> S1/S2/S4 raw results -> news policy -> merged candidate ->
records, plus a paper simulation used for validation (never sends exchange orders).

Same code for LIVE, REPLAY and backtests; only the time source and the fill model differ:
  fill_model "quotes": first real bid/ask received after the signal became available
                       (LIVE / REPLAY of recorded data).  Spread is in bid/ask, no extra slip.
  fill_model "ohlc":   no quotes recorded -> labelled assumption NEXT_BAR_CLOSE: the fill is
                       the close of the first bar that starts after availability, plus
                       configured adverse slippage.  Never the open of a bar that began
                       before the signal was available.
Records are immutable and idempotent (deterministic ids); later news or corrected candles
never change a stored evaluation - they create separate permission / transition records.
"""
from __future__ import annotations

import copy
import hashlib
import json

from data_agent import common as DC
from data_agent.storage import StorageError

from .indicators import Bar, Indicators
from .policy import NewsPolicy
from .strategies import CLASSES, VERSION

IV = DC.INTERVAL_MS
SCHEMA_VERSION = "1.0.0"
PRIO_REASON = {"HALTED": "NEWS_HALT", "WAIT": "NEWS_WAIT", "LONG_ONLY": "NEWS_DIRECTION_RESTRICTION",
               "SHORT_ONLY": "NEWS_DIRECTION_RESTRICTION"}


def sha(*a) -> str:
    return hashlib.sha256("|".join(str(x) for x in a).encode()).hexdigest()[:24]


def bar_from_candle(c: dict) -> Bar:
    return Bar(int(c["open_time_ms"]), float(c["open"]), float(c["high"]), float(c["low"]), float(c["close"]))


class Sym:
    def __init__(self, symbol, cfg, strategies, warmup):
        self.symbol = symbol
        self.ind = Indicators(symbol, warmup)
        self.strats = {sid: CLASSES[sid](symbol, getattr(cfg.strategy, {"S1_EMA_PULLBACK": "s1", "S2_EMA_CROSS": "s2",
                                                                         "S4_TD9_PULLBACK": "s4"}[sid]))
                       for sid in strategies}
        self.prev: Bar | None = None
        self.last_snap: dict | None = None
        self.pending: dict[str, dict] = {}
        self.position: dict | None = None
        self.policy_fp = None
        self.policy: dict | None = None
        self.last_policy_ms = -1
        self.unevaluated: list[dict] = []          # warm-up / data-problem periods
        self.last_eval: dict | None = None


class StrategyAgent:
    record_sink = None                            # optional callable(kind, record), see backtest/ledger.py
    records_max = 5000                            # in-memory window for the UI (performance.agent_record_window)
    def __init__(self, cfg, mode="LIVE", run_id=None, news=None, data=None, store=None, scenario=None,
                 strategies=None, fill_model="quotes", funding=None, risk=None, execution=None,
                 orchestrated=False):
        self.cfg, self.mode, self.news, self.data, self.store = cfg, mode, news, data, store
        self.sc = cfg.strategy
        self.strategies = list(strategies or self.sc.strategies)
        self.policy = NewsPolicy(cfg, scenario)
        self.fill_model = fill_model
        self.funding = funding                     # backtest: {symbol: [{"t": ms, "rate": float}]} or None
        self.risk = risk                           # optional risk_agent.manager.RiskManager (gate for entries)
        # optional execution_agent.agent.ExecutionAgent: when attached it owns simulated orders, fills,
        # positions and exits; this agent then only produces candidates and answers strategy checks
        self.execution = execution
        # orchestrated: the Orchestrator forwards candidates to Risk and Execution and reacts to policy
        # transitions; this agent then only evaluates bars and publishes candidates (read-only queries
        # to the execution agent for "position open" remain)
        self.orchestrated = orchestrated
        if execution is not None:
            execution.attach_strategy(self)
        cfgd = json.loads(DC.dumps(vars_deep(cfg.strategy)))
        cfgd["_scenario"], cfgd["_strategies"], cfgd["_fill"] = self.policy.scenario, self.strategies, fill_model
        self.config_hash = hashlib.sha256(json.dumps(cfgd, sort_keys=True).encode()).hexdigest()[:16]
        self.run_id = run_id or f"{mode.lower()}-{self.config_hash}"
        self.syms = {s: Sym(s, cfg, self.strategies, self.sc.warmup_bars) for s in cfg.symbols}
        self.records: list[dict] = []              # bounded in-memory log (newest last)
        self.storage_failed = False
        self.known: set[str] = set()
        if store is not None:
            for k in ("evaluation", "signal", "sim_trade", "permission_check", "policy_transition"):
                self.known |= store.ids(self.run_id, k)

    # ------------------------------------------------------------------ records
    def _emit(self, kind, rec) -> list[dict]:
        rec.setdefault("schema_version", SCHEMA_VERSION)
        rec["record_kind"], rec["run_id"], rec["data_mode"] = kind, self.run_id, self.mode
        rec["event_type"] = f"strategy_{kind}"
        if rec["record_id"] in self.known:
            return []                               # restart / replay: never duplicated
        self.known.add(rec["record_id"])
        self.records.append(rec)
        del self.records[:-self.records_max]
        if self.record_sink is not None:          # e.g. backtest run ledger: every record, not a window
            self.record_sink(kind, rec)
        if self.store is not None:
            try:
                self.store.put(kind, rec)
                self.storage_failed = False
            except StorageError:
                self.storage_failed = True
        return [rec]

    def restore_positions(self) -> int:
        """Restart: reopen simulated positions that were opened and never closed."""
        if self.store is None:
            return 0
        n = 0
        trades = list(reversed(self.store.get(self.run_id, "sim_trade", limit=500)))
        closed = {t["ref_id"] for t in trades if t["status"] == "CLOSED"}
        for t in trades:
            if t["status"] == "OPEN" and t["ref_id"] not in closed and t["symbol"] in self.syms:
                keep = ("signal_id", "symbol", "direction", "entry_price", "entry_ms", "stop", "r_dist", "target",
                        "fill_model", "slippage_bps", "supporting_strategies", "owner_strategy", "quantity",
                        "risk_decision_id")
                self.syms[t["symbol"]].position = {k: t.get(k) for k in keep}
                n += 1
        return n

    # -------------------------------------------------------------------- warm
    def warm(self, symbol, candles) -> int:
        """Warm indicators from stored closed candles (restart).  No signals are produced."""
        n = 0
        st = self.syms[symbol]
        for c in candles:
            b = bar_from_candle(c.to_dict() if hasattr(c, "to_dict") else c)
            if st.ind.last_open is not None and b.open_ms <= st.ind.last_open:
                continue
            self._advance(st, b, live=False)
            n += 1
        return n

    def rewarm_if_cold(self, symbol, candles) -> int:
        """After history repair: if this symbol is still warming up, rebuild its indicators from the
        (now complete) stored candles.  Never touches a warm symbol; produces no signals."""
        st = self.syms[symbol]
        if (st.last_snap or {}).get("warm") or st.pending:
            return 0
        fresh = Sym(symbol, self.cfg, self.strategies, self.sc.warmup_bars)
        fresh.policy_fp, fresh.policy, fresh.last_policy_ms = st.policy_fp, st.policy, st.last_policy_ms
        fresh.position = st.position
        self.syms[symbol] = fresh
        return self.warm(symbol, candles)

    def _advance(self, st: Sym, b: Bar, live: bool):
        snap = st.ind.update(b)
        if snap.get("duplicate"):
            return None, None
        if snap["gap"]:
            for s in st.strats.values():
                s.reset()
            st.prev = None
        raws = {sid: s.on_bar(b, st.prev, snap) for sid, s in st.strats.items()}
        st.prev, st.last_snap = b, snap
        return snap, raws

    # --------------------------------------------------------------------- bars
    def on_bar(self, symbol, candle: dict, meta: dict) -> list[dict]:
        """meta: data_snapshot_id, decision_cutoff_ms, available_ms, news_snapshot_id, live, quality_state"""
        st = self.syms[symbol]
        b = bar_from_candle(candle)
        live = meta.get("live", True)
        t = meta["decision_cutoff_ms"]
        out = self.on_time(t)                       # expire / fill pending before the new bar
        snap, raws = self._advance(st, b, live)
        if snap is None:
            return out
        if not live:
            return out                              # history warms indicators only
        reasons = []
        candle_ok = candle.get("closed", True) and not meta.get("ohlc_invalid")
        if not candle_ok:
            reasons.append("DATA_INVALID")
        elif not snap["warm"]:
            reasons.append("WARMUP")
        pol = self._policy(st, t)
        out += self._transition(st, pol, t)
        raw_d = {sid: r.to_dict() for sid, r in raws.items()}
        final, perm, cand, why = "HOLD", "NOT_APPLICABLE", None, list(reasons)
        blocked = []
        if reasons:
            st.unevaluated.append({"bar_open_ms": b.open_ms, "reason": reasons[0]})
            del st.unevaluated[:-2000]
        else:
            longs = [sid for sid, r in raws.items() if r.result == "LONG"]
            shorts = [sid for sid, r in raws.items() if r.result == "SHORT"]
            if not longs and not shorts:
                why.append("NO_TECHNICAL_SIGNAL")
            allowed = set(pol["allowed_directions"])
            for d, lst in (("LONG", longs), ("SHORT", shorts)):
                if lst and d not in allowed:
                    blocked.append({"direction": d, "strategies": lst, "policy_mode": pol["mode"],
                                    "reason": PRIO_REASON.get(pol["mode"], "NEWS_POLICY"),
                                    "policy_reasons": pol["reason_codes"]})
            longs = longs if "LONG" in allowed else []
            shorts = shorts if "SHORT" in allowed else []
            if blocked:
                perm = "BLOCKED"
                why += sorted({x["reason"] for x in blocked})
            if longs and shorts:
                final, perm = "HOLD", "BLOCKED"
                why.append("STRATEGY_CONFLICT")
            elif longs or shorts:
                d, lst = ("LONG", longs) if longs else ("SHORT", shorts)
                if self._exposed(st):
                    final, perm = "HOLD", "BLOCKED"
                    why.append("POSITION_OPEN_NO_PYRAMIDING")
                else:
                    owner = next(s for s in self.sc.owner_priority if s in lst)
                    plan = raws[owner].plan
                    ok_side = plan["stop"] < plan["entry_ref"] if d == "LONG" else plan["stop"] > plan["entry_ref"]
                    if not ok_side:
                        final, perm = "HOLD", "BLOCKED"
                        why.append("STOP_WRONG_SIDE")
                    else:
                        final, perm = d, "ALLOWED"
                        cand = self._candidate(st, b, meta, d, lst, owner, raws, pol)
        risk_out, risk_ref = [], None
        if cand and self.orchestrated:
            st.pending.pop(cand["signal_id"], None)
            cand["status"] = "SENT_TO_ORCHESTRATOR"
        elif cand and self.execution is not None:
            # execution agent: CREATED -> AWAITING_RISK_APPROVAL -> risk decision -> simulated order
            st.pending.pop(cand["signal_id"], None)
            ok, dec, risk_out = self.execution.on_candidate(
                cand, pol, t, data_ok=meta.get("quality_state") != "INVALID" and candle_ok)
            if dec is not None:
                risk_ref = {"decision": dec["decision"], "reason_codes": dec["reason_codes"],
                            "decision_id": dec["record_id"], "quantity": dec.get("quantity")}
                cand["risk_at_creation"] = risk_ref
            cand["status"] = "HANDED_TO_EXECUTION" if ok else "NOT_SUBMITTED"
        elif cand and self.risk is not None:
            # no simulated entry without a valid risk approval; the reservation is made now
            ok, dec, risk_out = self.risk.on_candidate(cand, pol, t,
                                                       data_ok=meta.get("quality_state") != "INVALID" and candle_ok)
            risk_ref = {"decision": dec["decision"], "reason_codes": dec["reason_codes"],
                        "decision_id": dec["record_id"], "quantity": dec.get("quantity")}
            cand["risk_at_creation"] = risk_ref
            if not ok:
                st.pending.pop(cand["signal_id"], None)
                cand["status"] = "NOT_RESERVED_BY_RISK"
            else:
                st.pending[cand["signal_id"]]["risk_at_creation"] = risk_ref
        ev_id = sha("eval", self.run_id, symbol, b.open_ms)
        ev = {"record_id": ev_id, "evaluation_id": ev_id, "symbol": symbol, "market": "binance_usdm_perp",
              "interval": DC.INTERVAL, "strategy_ids": self.strategies,
              "strategy_versions": {s: VERSION[s] for s in self.strategies},
              "variant_id": self.variant_id(), "config_hash": self.config_hash,
              "data_snapshot_id": meta.get("data_snapshot_id"), "news_snapshot_id": meta.get("news_snapshot_id"),
              "news_policy_snapshot_id": pol["news_policy_snapshot_id"],
              "bar_open_ms": b.open_ms, "bar_open_utc": DC.iso(b.open_ms), "bar_close_ms": b.close_ms,
              "decision_cutoff_at_ms": t, "available_at_ms": meta.get("available_ms", t),
              "at_ms": t, "candle": {"o": b.o, "h": b.h, "l": b.l, "c": b.c},
              "indicators": strip_snap(snap), "raw_technical_results": raw_d,
              "news_policy": pol["news_policy"], "news_policy_mode": pol["mode"],
              "allowed_directions": pol["allowed_directions"], "policy": slim_policy(pol),
              "final_result": final, "entry_permission": perm, "blocked": blocked,
              "signal_id": cand["signal_id"] if cand else None, "reason_codes": sorted(set(why)),
              "data_quality_state": meta.get("quality_state"),
              "news_coverage": pol["coverage"],
              "position_context": {"simulated_position": self._exposed(st),
                                   "real_account_position": "UNKNOWN (no account access by design)"},
              "risk_decision": risk_ref}
        st.last_eval = ev
        out += self._emit("evaluation", ev)
        if cand:
            out += self._emit("signal", cand)
        return out + risk_out

    def variant_id(self):
        s1, s2, s4 = self.sc.s1, self.sc.s2, self.sc.s4
        return (f"S1d{int(s1.distance_filter)}-S2a{int(s2.adx_filter)}-S4s{int(s4.structural_invalidation)}"
                f"p{int(s4.perfected_only)}-{self.policy.scenario}")

    def _candidate(self, st, b, meta, d, supporters, owner, raws, pol) -> dict:
        plan = raws[owner].plan
        sid = sha("signal", self.run_id, st.symbol, b.open_ms, d)
        valid_until = b.close_ms + self.sc.signal_valid_bars * IV
        cand = {"record_id": sid, "signal_id": sid, "evaluation_id": sha("eval", self.run_id, st.symbol, b.open_ms),
                "symbol": st.symbol, "direction": d, "supporting_strategies": supporters, "owner_strategy": owner,
                "bar_open_ms": b.open_ms, "data_snapshot_id": meta.get("data_snapshot_id"),
                "entry_reference_price": plan["entry_ref"], "stop_price": plan["stop"],
                "target_r": self.sc.target_r, "setup_id": plan["setup_id"], "frozen": plan["frozen"],
                "stop_rule": plan["stop_rule"], "created_ms": meta["decision_cutoff_ms"],
                "available_ms": meta.get("available_ms", meta["decision_cutoff_ms"]),
                "valid_until_ms": valid_until, "valid_until_utc": DC.iso(valid_until),
                "permission_at_creation": {"mode": pol["mode"], "snapshot_id": pol["news_policy_snapshot_id"],
                                           "note": "not a standing permission; re-checked before any fill"},
                "status": "PENDING", "at_ms": meta["decision_cutoff_ms"], "ref_id": None,
                "plan_note": "target and R are computed from the actual simulated fill, not from the close"}
        st.pending[sid] = copy.deepcopy(cand)
        return cand

    # ------------------------------------------------------------------ policy
    def _policy(self, st, t):
        bars = list(st.ind.bars)
        pol = self.policy.evaluate(st.symbol, t, self.news, self.data, bars)
        st.policy, st.last_policy_ms = pol, t
        return pol

    def _transition(self, st, pol, t) -> list[dict]:
        fp = self.policy.fingerprint(pol)
        if fp == st.policy_fp:
            return []
        prev = st.policy_fp
        st.policy_fp = fp
        rid = sha("ptr", self.run_id, st.symbol, t, fp)
        rec = {"record_id": rid, "symbol": st.symbol, "at_ms": t, "at_utc": DC.iso(t),
               "from_mode": prev[0] if prev else None, "to_mode": pol["mode"],
               "news_policy_snapshot_id": pol["news_policy_snapshot_id"], "constraints": slim_policy(pol)["constraints"],
               "coverage": pol["coverage"], "reason_codes": pol["reason_codes"]}
        out = self._emit("policy_transition", rec)
        if self.orchestrated:
            return out                              # the Orchestrator handles NEWS_POLICY_CHANGED
        if self.execution is not None:
            # unfilled simulated entries that the new policy forbids are cancelled by the execution
            # agent; open positions are never closed or reversed because of news
            return out + self.execution.on_policy(st.symbol, pol, t)
        # revoke pending (not yet filled) candidates that the new policy forbids
        for sid, c in list(st.pending.items()):
            if c["direction"] not in pol["allowed_directions"]:
                out += self._check(st, c, t, "POLICY_CHANGE", "REVOKED", PRIO_REASON.get(pol["mode"], "NEWS_POLICY"), pol)
                st.pending.pop(sid, None)
                if self.risk is not None:
                    out += self.risk.release(sid, t, "REVOKED_BY_NEWS_POLICY")
        if st.position is not None and pol["mode"] != "NORMAL":
            out += self._emit("position_warning", {
                "record_id": sha("pw", self.run_id, st.symbol, t, fp), "symbol": st.symbol, "at_ms": t,
                "ref_id": st.position["signal_id"], "mode": pol["mode"],
                "note": "news policy changed while a simulated position is open; protective stop and exits stay "
                        "active; no automatic close, reversal, resizing or stop widening"})
        return out

    def _check(self, st, c, t, kind, result, reason, pol) -> list[dict]:
        rid = sha("pchk", self.run_id, c["signal_id"], kind, t)
        return self._emit("permission_check", {
            "record_id": rid, "symbol": st.symbol, "signal_id": c["signal_id"], "ref_id": c["signal_id"], "at_ms": t,
            "at_utc": DC.iso(t), "check": kind, "result": result, "reason": reason,
            "policy_mode": pol["mode"] if pol else None,
            "news_policy_snapshot_id": pol["news_policy_snapshot_id"] if pol else None,
            "note": "separate record; the original evaluation is unchanged"})

    # ---------------------------------------------------------------- news
    def on_news(self, pkt: dict, t: int) -> list[dict]:
        out = []
        if pkt.get("event_type") != "news_event" or not self.policy.use_direction:
            return self.on_time(t, force=True)
        ok, why = self.policy.direction_candidate(pkt)
        if ok and pkt["event_id"] not in self.policy.refs:
            for sym in pkt["symbols"]:
                if sym not in self.syms:
                    continue
                q = None
                if self.data is not None and sym in self.data.syms:
                    q = self.data.syms[sym].bt
                ref = self.policy.record_reference(pkt, q, self.syms[sym].last_snap, t)
                if ref is not None:
                    out += self._emit("news_reference", {"record_id": sha("nref", self.run_id, pkt["event_id"]),
                                                         "symbol": None, "at_ms": t, "ref_id": pkt["event_id"], **ref})
                break
        return out + self.on_time(t, force=True)

    # ------------------------------------------------------------------ time
    def on_time(self, t: int, force=False) -> list[dict]:
        out = []
        for st in self.syms.values():
            for sid, c in list(st.pending.items()):
                if t > c["valid_until_ms"]:
                    st.pending.pop(sid)
                    out += self._emit("permission_check", {
                        "record_id": sha("exp", self.run_id, sid), "symbol": st.symbol, "signal_id": sid, "ref_id": sid,
                        "at_ms": c["valid_until_ms"], "check": "EXPIRY", "result": "EXPIRED",
                        "reason": "NOT_FILLED_BEFORE_VALID_UNTIL"})
                    if self.risk is not None:
                        out += self.risk.release(sid, c["valid_until_ms"], "EXPIRED")
            every = 1000
            if getattr(st, "scan", False):          # scanned coin: macro-only coverage, slower refresh
                every = int(getattr(getattr(self.cfg, "scanner", None), "policy_refresh_ms", 5000) or 5000)
            if force or t - st.last_policy_ms >= every:
                pol = self._policy(st, t)
                out += self._transition(st, pol, t)
            if self.fill_model == "quotes" and self.data is not None and self.execution is None:
                out += self._quotes(st, t)
        if self.risk is not None and not self.orchestrated:
            out += self.risk.update(t, force=force)
        return out

    # ------------------------------------------- interface for the execution agent
    def _exposed(self, st) -> bool:
        if self.execution is not None:
            return self.execution.exposure(st.symbol)
        return st.position is not None

    def current_policy(self, symbol, t) -> dict | None:
        """Current news policy (re-evaluated now) for a pre-fill check by the execution agent."""
        if symbol not in self.syms:
            return None
        st = self.syms[symbol]
        return self.policy.evaluate(symbol, t, self.news, self.data, list(st.ind.bars))

    def prefill_problems(self, c, fill, at, model="ORDER_BOOK", pol=None) -> list[str]:
        """Strategy-owned pre-fill checks (validity, news direction, stop side, S1 distance).
        Used by the internal validation simulation and by the execution agent; never sizes."""
        d = c["direction"]
        side = 1 if d == "LONG" else -1
        pol = pol if pol is not None else self.current_policy(c["symbol"], at)
        problems = []
        if at > c["valid_until_ms"]:
            problems.append("SIGNAL_EXPIRED")
        if at - c["available_ms"] > self.sc.sim.max_fill_delay_ms and model != "NEXT_BAR_CLOSE":
            problems.append("FILL_DELAY_EXCEEDED")
        if pol is None:
            problems.append("NEWS_POLICY_UNKNOWN")
        elif d not in pol["allowed_directions"]:
            problems.append(PRIO_REASON.get(pol["mode"], "NEWS_POLICY"))
        if (side == 1 and c["stop_price"] >= fill) or (side == -1 and c["stop_price"] <= fill):
            problems.append("STOP_WRONG_SIDE_AT_FILL")
        fr = c.get("frozen") or {}
        if c.get("owner_strategy") == "S1_EMA_PULLBACK" and fr.get("max_entry_distance_atr") is not None:
            dist = abs(fill - fr["ema20"]) / fr["atr14"]
            if dist > fr["max_entry_distance_atr"]:
                problems.append("S1_DISTANCE_AT_FILL")
        return problems

    # ------------------------------------------------------------- simulation
    def _quotes(self, st, t) -> list[dict]:
        q = self.data.syms[st.symbol].bt if st.symbol in self.data.syms else None
        if q is None:
            return []
        out = []
        for sid, c in list(st.pending.items()):
            if q["recv_ms"] < c["available_ms"] or q["recv_ms"] > t:
                continue
            px = float(q["ask"]) if c["direction"] == "LONG" else float(q["bid"])
            out += self._fill(st, c, px, q["recv_ms"], "FIRST_QUOTE_AFTER_AVAILABLE", 0.0)
        p = st.position
        if p is not None and self.risk is not None and t > p["entry_ms"]:
            # protective stop: trigger source configured explicitly in the risk config
            hit, fill, info = self.risk.stop_check(p, t)
            if info.get("alarm") and not p.get("_alarm"):
                p["_alarm"] = True
                out += self._emit("position_warning", {"record_id": sha("stopalarm", self.run_id, p["signal_id"]),
                                                       "symbol": st.symbol, "at_ms": t, "ref_id": p["signal_id"],
                                                       "mode": "STOP_TRIGGER_PRICE_UNAVAILABLE", "note": str(info)})
            if hit:
                return out + self._exit(st, fill, t, "STOP", f"trigger {info['source']} {info['trigger_price']}; "
                                                              f"fill {fill} after {info['slippage_bps']} bps stop slippage")
            if q["recv_ms"] > p["entry_ms"]:
                bid, ask = float(q["bid"]), float(q["ask"])
                if p["direction"] == "LONG" and bid >= p["target"]:
                    out += self._exit(st, bid, q["recv_ms"], "TARGET", "bid reached target")
                elif p["direction"] == "SHORT" and ask <= p["target"]:
                    out += self._exit(st, ask, q["recv_ms"], "TARGET", "ask reached target")
            return out
        if p is not None and q["recv_ms"] > p["entry_ms"]:
            bid, ask = float(q["bid"]), float(q["ask"])
            if p["direction"] == "LONG":
                if bid <= p["stop"]:
                    out += self._exit(st, bid, q["recv_ms"], "STOP", "bid at/below stop (actual bid, gaps not hidden)")
                elif bid >= p["target"]:
                    out += self._exit(st, bid, q["recv_ms"], "TARGET", "bid reached target")
            else:
                if ask >= p["stop"]:
                    out += self._exit(st, ask, q["recv_ms"], "STOP", "ask at/above stop (actual ask)")
                elif ask <= p["target"]:
                    out += self._exit(st, ask, q["recv_ms"], "TARGET", "ask reached target")
        return out

    def _fill(self, st, c, px, at, model, slip_bps) -> list[dict]:
        """Pre-fill checks, then open a simulated position.  Returns records."""
        st.pending.pop(c["signal_id"], None)
        d = c["direction"]
        side = 1 if d == "LONG" else -1
        fill = px * (1 + side * slip_bps / 10000)
        pol = self.policy.evaluate(st.symbol, at, self.news, self.data, list(st.ind.bars))
        problems = self.prefill_problems(c, fill, at, model, pol)
        if st.position is not None:
            problems.append("POSITION_OPEN_NO_PYRAMIDING")
        qty, rout, rdec = None, [], None
        if self.risk is not None:
            if problems:
                rout += self.risk.release(c["signal_id"], at, "PRE_FILL_STRATEGY_REJECT")
            else:                                    # all risk checks run again with the actual fill price
                ok, rdec, rout = self.risk.pre_fill(c, fill, at, pol)
                if not ok:
                    problems.append("RISK_" + rdec["decision"] + ":" + "|".join(rdec["reason_codes"]))
                else:
                    qty = rdec["quantity"]
        res = "REJECTED" if problems else "PASSED"
        out = rout + self._check(st, c, at, "PRE_FILL", res, ",".join(problems) or "OK", pol)
        if problems:
            return out
        r = abs(fill - c["stop_price"])
        st.position = {"signal_id": c["signal_id"], "symbol": st.symbol, "direction": d, "entry_price": fill,
                       "entry_ms": at, "stop": c["stop_price"], "r_dist": r,
                       "target": fill + side * self.sc.target_r * r, "fill_model": model, "slippage_bps": slip_bps,
                       "supporting_strategies": c["supporting_strategies"], "owner_strategy": c["owner_strategy"],
                       "quantity": qty, "risk_decision_id": rdec["record_id"] if rdec else None}
        out += self._emit("sim_trade", {"record_id": sha("open", self.run_id, c["signal_id"]),
                                        "symbol": st.symbol, "at_ms": at, "ref_id": c["signal_id"], "status": "OPEN",
                                        **st.position, "fill_assumption": fill_label(model)})
        if self.risk is not None:
            out += self.risk.on_fill(c["signal_id"], qty, fill, at)
        return out

    def _exit(self, st, px, at, why, note, slip_bps=0.0) -> list[dict]:
        p = st.position
        st.position = None
        side = 1 if p["direction"] == "LONG" else -1
        exit_px = px * (1 - side * slip_bps / 10000)
        gross_r = side * (exit_px - p["entry_price"]) / p["r_dist"]
        fee = self.sc.sim.taker_fee_bps / 10000
        fee_r = (p["entry_price"] + exit_px) * fee / p["r_dist"]
        fund_r, fstatus, flist = self._funding(st.symbol, p, at, side)
        net_r = gross_r - fee_r - (fund_r or 0.0)
        rec = {"record_id": sha("close", self.run_id, p["signal_id"]), "symbol": st.symbol, "at_ms": at,
               "ref_id": p["signal_id"], "status": "CLOSED", **p, "exit_price": exit_px, "exit_ms": at,
               "exit_reason": why, "exit_note": note, "gross_r": gross_r, "fee_r": fee_r,
               "funding_r": fund_r, "funding_status": fstatus, "funding_events": flist, "net_r": net_r,
               "duration_ms": at - p["entry_ms"],
               "cost_note": "fees taker both sides; spread inside bid/ask fills or OHLC slippage, never both",
               "fill_assumption": fill_label(p["fill_model"])}
        out = self._emit("sim_trade", rec)
        if self.risk is not None:
            out += self.risk.on_close(st.symbol, exit_px, at, why)
        return out

    def _funding(self, symbol, p, exit_ms, side):
        evs = []
        if self.funding is not None:
            evs = [e for e in self.funding.get(symbol, []) if p["entry_ms"] < e["t"] <= exit_ms]
            known = True
        elif self.data is not None and symbol in self.data.syms:
            evs = [{"t": k, "rate": float(v["rate"])} for k, v in self.data.syms[symbol].funding_hist.items()
                   if p["entry_ms"] < k <= exit_ms]
            known = self.data.syms[symbol].funding_history_ready
        else:
            known = False
        if not known:
            return None, "UNKNOWN_NOT_ZERO", []
        r = sum(side * e["rate"] * p["entry_price"] for e in evs) / p["r_dist"]
        return r, "REALIZED_FROM_RECORDS", evs

    # ------------------------------------------------------------- OHLC mode
    def ohlc_step(self, symbol, bar: Bar) -> list[dict]:
        """Backtest only: fills/exits on a closed bar, NEXT_BAR_CLOSE fill assumption,
        STOP_FIRST when stop and target are both inside one bar, gap-aware stops."""
        st = self.syms[symbol]
        out = []
        slip = self.sc.sim.slippage_bps_ohlc
        p = st.position
        if p is not None and bar.open_ms >= p["entry_ms"]:
            side = 1 if p["direction"] == "LONG" else -1
            stop, tgt = p["stop"], p["target"]
            if side == 1:
                if bar.o <= stop:
                    out += self._exit(st, bar.o, bar.close_ms, "STOP", "gap through stop: filled at the open", slip)
                elif bar.l <= stop:
                    out += self._exit(st, stop, bar.close_ms, "STOP", "stop inside bar (stop checked first)", slip)
                elif bar.h >= tgt:
                    out += self._exit(st, tgt, bar.close_ms, "TARGET", "target inside bar (no gap bonus)", 0.0)
            else:
                if bar.o >= stop:
                    out += self._exit(st, bar.o, bar.close_ms, "STOP", "gap through stop: filled at the open", slip)
                elif bar.h >= stop:
                    out += self._exit(st, stop, bar.close_ms, "STOP", "stop inside bar (stop checked first)", slip)
                elif bar.l <= tgt:
                    out += self._exit(st, tgt, bar.close_ms, "TARGET", "target inside bar (no gap bonus)", 0.0)
        for sid, c in list(st.pending.items()):
            # first price known to be after availability: the close of the bar in progress
            if c["available_ms"] < bar.close_ms <= c["valid_until_ms"]:
                out += self._fill(st, c, bar.c, bar.close_ms, "NEXT_BAR_CLOSE", slip)
        return out


def fill_label(model):
    return {"FIRST_QUOTE_AFTER_AVAILABLE": "first real bid/ask received after the signal was available",
            "NEXT_BAR_CLOSE": "OHLC-only assumption: close of the bar during which the signal became "
                              "available (first price known to be after availability) + adverse slippage; "
                              "never the earlier open; intrabar path unknown"}.get(model, model)


def strip_snap(s):
    td = s["td"]
    return {k: v for k, v in s.items() if k not in ("td", "prev")} | {
        "td": {"variant": td["variant"], "buy_count": td["buy_count"], "sell_count": td["sell_count"],
               "completed": [x.to_dict() for x in td["completed"]],
               "perfected_later": [x.to_dict() for x in td["perfected_later"]]}}


def slim_policy(p):
    cons = []
    for c in p["constraints"]:
        cons.append({k: v for k, v in c.items() if k != "reference"} |
                    ({"reference_mid": c["reference"]["reference_mid"], "reference_atr": c["reference"]["reference_atr"]}
                     if c.get("reference") else {}))
    return {"mode": p["mode"], "allowed_directions": p["allowed_directions"], "constraints": cons,
            "coverage": p["coverage"], "upcoming": p["upcoming"], "reason_codes": p["reason_codes"],
            "notes": p["notes"], "snapshot_id": p["news_policy_snapshot_id"]}


def vars_deep(o):
    if hasattr(o, "__dict__"):
        return {k: vars_deep(v) for k, v in vars(o).items()}
    if isinstance(o, list):
        return [vars_deep(x) for x in o]
    return o
