"""Orchestrator - PAPER TRADING ONLY.

Coordinates the five agents; it never produces a signal, a strategy result, a news reading, a
risk number or a fill, and never rewrites an agent's answer.  It only:
  * calls the agents in the fixed order for every closed 15m bar of BTCUSDT / ETHUSDT
      Data packet -> validation -> news snapshot (same decision_cutoff_at) -> Strategy ->
      [news-passed candidate] -> policy re-check -> Risk -> [APPROVE / APPROVE_REDUCED only]
      -> Execution (which re-validates risk and news again before any simulated fill)
  * reacts to events: NEWS_POLICY_CHANGED, DATA_QUALITY_CHANGED, RISK_STATE_CHANGED,
    EXECUTION_EVENT, KILL_SWITCH_CHANGED
  * records every run (ids, versions, snapshots, agent answers, timings, errors) and every event
  * fails closed: an error, a timeout or an invalid answer is never read as "allowed".

Agent calls are synchronous and in-process.  A timeout is therefore detected when the call
returns (it cannot be interrupted); a late answer is discarded and treated as a failure.
Durations are measured with a monotonic clock for diagnostics only; decisions use data time.
No LLM is used here.
"""
from __future__ import annotations

import copy
import hashlib
import json
import time

from data_agent import common as DC
from data_agent.storage import StorageError

from data_agent.metrics import METRICS

# agent calls made for (almost) every stream message: their duration is still measured on every call (timeouts fail
# closed as before); only the metric registry records them sampled
_PER_MESSAGE_CALLS = frozenset({("data", "engine.process"), ("execution", "before"), ("execution", "after")})

from .constants import AGENTS, ALLOWED_INTERVAL, ALLOWED_SYMBOLS, DATA_OK, MODES, SYMBOL_RE

ORCH_VERSION = "1.0.0"
IV = DC.INTERVAL_MS
EXEC_FOR = {"BINANCE_DEMO": "BINANCE_DEMO", "PAPER_REALTIME": "PAPER_REALTIME", "HISTORICAL_REPLAY": "HISTORICAL_REPLAY", "TEST_FIXTURE": "TEST_FIXTURE",
            "BACKTEST": "CANDLE_APPROXIMATION"}
DATA_FOR = {"BINANCE_DEMO": "LIVE", "PAPER_REALTIME": "LIVE", "HISTORICAL_REPLAY": "REPLAY", "TEST_FIXTURE": "TEST_FIXTURE", "BACKTEST": "CANDLE"}
QSTATUS = {"READY": "READY", "DEGRADED": "DEGRADED", "WARMING_UP": "WAITING", "STALE": "BLOCKED", "INVALID": "ERROR"}


def sha(*a) -> str:
    return hashlib.sha256("|".join(str(x) for x in a).encode()).hexdigest()[:24]


class Orchestrator:
    record_sink = None                            # optional callable(kind, record), see backtest/ledger.py
    records_max = 5000                            # in-memory window for the UI (performance.agent_record_window)
    def __init__(self, cfg, mode, data=None, news=None, strategy=None, risk=None, execution=None, store=None,
                 run_id=None, restore_ms=None, clock=None, coordinator=None):
        self.cfg, self.o, self.mode = cfg, cfg.orchestrator, mode
        self.data, self.news, self.strategy, self.risk, self.execution = data, news, strategy, risk, execution
        self.coordinator = coordinator
        self.agent_names = AGENTS + (("coordinator",) if coordinator is not None else ())
        if coordinator is not None:
            coordinator.orchestrator = self
            strategy.coordinated = True
        self.store = store
        self.clock = clock or time.perf_counter
        self.run_id = run_id or f"{str(mode).lower()}-orchestrator"
        self.problems = self._validate()
        self.strategy_version = None
        if strategy is not None:
            from strategy_agent.strategies import VERSION
            self.strategy_version = sha(strategy.config_hash, json.dumps(VERSION, sort_keys=True), strategy.variant_id())
        self.versions = {"orchestrator": ORCH_VERSION, "data_schema": DC.SCHEMA_VERSION,
                         "data_features": DC.FEATURE_VERSION, "strategy_version": self.strategy_version,
                         "strategy_config_hash": getattr(strategy, "config_hash", None),
                         "risk_config_hash": getattr(risk, "config_hash", None),
                         "execution_config_hash": getattr(execution, "config_hash", None)}
        try:
            from news_agent import constants as NK
            self.versions["news_analysis"] = NK.ANALYSIS_VERSION
        except Exception:
            self.versions["news_analysis"] = None
        self.syms = {s: self._sym_entry() for s in getattr(cfg, "symbols", [])}
        self.core = tuple(getattr(cfg, "symbols", []) or [])
        self.agents = {a: {"calls": 0, "ok": 0, "errors": 0, "timeouts": 0, "invalid": 0, "last_call_ms": None,
                           "last_ok_ms": None, "last_error": None, "error_until_ms": None} for a in self.agent_names}
        self.sym_error_until: dict[tuple, int] = {}   # (agent, symbol) -> hold end (per-symbol failures)
        self.done: set[str] = set()
        self.entry_keys: set[str] = set()
        self.records: list[dict] = []
        self.known: set[str] = set()
        self.reconciliation: list[str] = []
        self.reconciliation_since = None
        self.exec_uncertain = None
        # TESTNET/DEMO execution adapter (binance_link/testnet_exec.py): receives the SAME approved entries /
        # exits / stop changes; does nothing unless TESTNET + its own auto-trading switch + all gates pass.
        self.exchange_mirror = None
        self.storage_failed = False
        self.risk_fp = None
        self.now = 0
        self.deferred: list = []
        self.reverse_pending: dict = {}
        self.last_state_fp = None
        self.last_ack_poll = -10**12
        self._last_full_after = -10**12
        # simultaneous candidates are ranked by the existing coordinator score before Risk (rank window)
        self.rank_window_ms = int(getattr(self.o, "rank_window_ms", 1500) or 0)
        self.rank_queue: list[dict] = []
        self.ranking: set[str] = set()
        # eligible signals refused for capacity / budget (shown in the Risk panel; the user may prioritise one -
        # it then runs through Risk again with every rule; expired ones are never run)
        self.waiting: dict[str, dict] = {}
        if store is not None:
            self._restore(restore_ms)

    @staticmethod
    def _sym_entry(scan=False):
        return {"data_quality": None, "data_reasons": [], "data_since_ms": None, "last_run": None,
                "busy": False, "scan": scan, "counters": {"runs": 0, "raw_candidates": 0, "news_passed": 0,
                                                          "risk_approved": 0, "orders_simulated": 0}}

    def add_symbol(self, sym) -> bool:
        """A scanned top-100 coin (PAPER only).  Same agent order, same Risk / News checks."""
        if sym in self.syms or not SYMBOL_RE.match(str(sym)):
            return False
        self.syms[sym] = self._sym_entry(scan=True)
        if self.strategy is not None and hasattr(self.strategy, "add_symbol"):
            self.strategy.add_symbol(sym)
        return True

    # ============================================================ config
    def _validate(self) -> list[str]:
        p, o = [], self.o
        if self.mode not in MODES:
            p.append(f"unknown orchestrator mode {self.mode!r}; allowed: PAPER_REALTIME, HISTORICAL_REPLAY")
        if self.mode == "TEST_FIXTURE" and not getattr(o, "allow_test_fixture", False):
            p.append("TEST_FIXTURE mode is only allowed in test configuration")
        if self.mode in ("PAPER_REALTIME", "BINANCE_DEMO") and getattr(o, "mode", None) != self.mode:
            p.append(f"orchestrator.mode must be set explicitly to {self.mode} for the live runner")
        syms = list(getattr(self.cfg, "symbols", []) or [])
        if self.mode == "BACKTEST":
            # historical runs may use any verified USDⓈ-M symbol (checked by the backtest service)
            if not syms or len(set(syms)) != len(syms) or any(not SYMBOL_RE.match(str(s)) for s in syms):
                p.append(f"symbols must be a non-empty list of USDT symbols, got {syms}")
        elif not syms or len(set(syms)) != len(syms) or any(s not in ALLOWED_SYMBOLS for s in syms):
            # the configured CORE stays BTCUSDT / ETHUSDT; other coins only via the scanner (add_symbol)
            p.append(f"symbols must be a non-empty subset of {list(ALLOWED_SYMBOLS)}, got {syms}")
        if DC.INTERVAL != ALLOWED_INTERVAL:
            p.append(f"interval must be {ALLOWED_INTERVAL}, got {DC.INTERVAL}")
        for a in self.agent_names:
            v = getattr(o.timeouts_ms, a, None)
            if not isinstance(v, (int, float)) or isinstance(v, bool) or v <= 0:
                p.append(f"timeouts_ms.{a} must be a positive number")
        if self.mode in DATA_FOR:
            dm = getattr(self.data, "mode", None)
            if self.data is not None and dm != DATA_FOR[self.mode]:
                p.append(f"data agent mode {dm} does not match orchestrator mode {self.mode}")
            em = getattr(self.execution, "mode", None)
            if self.execution is not None and em != EXEC_FOR[self.mode]:
                p.append(f"execution mode {em} does not match orchestrator mode {self.mode}")
        if self.strategy is not None and not getattr(self.strategy, "orchestrated", False):
            p.append("strategy agent must run with orchestrated=True under the orchestrator")
        return p

    # =========================================================== records
    def _emit(self, kind, rec) -> list[dict]:
        rec["record_kind"], rec["event_type"], rec["orchestrator_run_id"] = kind, f"orchestrator_{kind}", self.run_id
        rec["mode"], rec["simulated_only"] = self.mode, self.mode != "BINANCE_DEMO"
        rec.setdefault("run_id", self.run_id)
        if rec["record_id"] in self.known:
            return []
        self.known.add(rec["record_id"])
        self.records.append(rec)
        del self.records[:-self.records_max]
        if self.record_sink is not None:          # e.g. backtest run ledger: every record, not a window
            self.record_sink(kind, rec)
        if self.store is not None:
            try:
                self.store.put(kind, rec, run_id=self.run_id)     # a run record keeps its own run_id field
                self.storage_failed = False
            except StorageError:
                self.storage_failed = True
        return [rec]

    def _event(self, etype, t, sym=None, **detail) -> list[dict]:
        rid = sha("oev", self.run_id, etype, sym, t, json.dumps(detail, sort_keys=True, default=str))
        return self._emit("event", {"record_id": rid, "event": etype, "symbol": sym, "at_ms": t,
                                    "at_utc": DC.iso(t), **detail})

    # ========================================================= agent calls
    def _call(self, agent, name, fn, *a, t=None, validate=None, sym=None):
        """(ok, result, info).  Error / timeout / invalid answer -> ok False (fail closed)."""
        st = self.agents[agent]
        st["calls"] += 1
        st["last_call_ms"] = t
        c0 = self.clock()
        info = {"agent": agent, "call": name, "at_ms": t}
        try:
            res = fn(*a)
        except Exception as e:                       # noqa: BLE001 - every failure is recorded
            info.update(outcome="ERROR", error=f"{type(e).__name__}: {e}",
                        duration_ms_wall=round((self.clock() - c0) * 1000, 3))
            self._agent_error(agent, info, t, sym=sym)
            return False, None, info
        dur = (self.clock() - c0) * 1000
        info["duration_ms_wall"] = round(dur, 3)
        if self.mode != "BACKTEST":
            if (agent, name) in _PER_MESSAGE_CALLS:      # 1-3 calls per stream message: sampled (max stays exact)
                METRICS.timing_sampled(f"agent.{agent}.{name}", dur)
            else:
                METRICS.timing(f"agent.{agent}.{name}", dur)
        limit = getattr(self.o.timeouts_ms, agent)
        if dur > limit:
            METRICS.inc(f"agent.timeouts.{agent}.{name}")
            info.update(outcome="TIMEOUT", timeout_ms=limit, note="late answer discarded (fail closed)")
            st["timeouts"] += 1
            self._agent_error(agent, info, t, count=False, sym=sym)
            return False, res, info
        bad = validate(res) if validate else None
        if bad:
            info.update(outcome="INVALID_RESPONSE", error=bad)
            st["invalid"] += 1
            self._agent_error(agent, info, t, count=False, sym=sym)
            return False, res, info
        info["outcome"] = "OK"
        st["ok"] += 1
        st["last_ok_ms"] = t
        return True, res, info

    def _call_quick(self, agent, name, fn, arg, t, sym=None):
        """_call for the per-message hooks (engine.process, execution before / after): the same counters, the same
        timeout and list validation (fail closed), the same error records - only the info dict is built when the
        call fails instead of on every call.  Returns (ok, result)."""
        st = self.agents[agent]
        st["calls"] += 1
        st["last_call_ms"] = t
        c0 = self.clock()
        try:
            res = fn(arg)
        except Exception as e:                       # noqa: BLE001 - every failure is recorded
            info = {"agent": agent, "call": name, "at_ms": t, "outcome": "ERROR", "error": f"{type(e).__name__}: {e}",
                    "duration_ms_wall": round((self.clock() - c0) * 1000, 3)}
            self._agent_error(agent, info, t, sym=sym)
            return False, None
        dur = (self.clock() - c0) * 1000
        if self.mode != "BACKTEST":
            METRICS.timing_sampled(f"agent.{agent}.{name}", dur)
        limit = getattr(self.o.timeouts_ms, agent)
        if dur > limit:
            METRICS.inc(f"agent.timeouts.{agent}.{name}")
            info = {"agent": agent, "call": name, "at_ms": t, "duration_ms_wall": round(dur, 3), "outcome": "TIMEOUT",
                    "timeout_ms": limit, "note": "late answer discarded (fail closed)"}
            st["timeouts"] += 1
            self._agent_error(agent, info, t, count=False, sym=sym)
            return False, res
        if not isinstance(res, list):
            info = {"agent": agent, "call": name, "at_ms": t, "duration_ms_wall": round(dur, 3),
                    "outcome": "INVALID_RESPONSE", "error": _is_list(res)}
            st["invalid"] += 1
            self._agent_error(agent, info, t, count=False, sym=sym)
            return False, res
        st["ok"] += 1
        st["last_ok_ms"] = t
        return True, res

    def _agent_error(self, agent, info, t, count=True, sym=None):
        st = self.agents[agent]
        if count:
            st["errors"] += 1
        st["last_error"] = info | ({"symbol": sym} if sym else {})
        if agent in ("data", "news") and t is not None:
            until = t + int(self.o.agent_error_hold_ms)
            if sym in self.syms:                     # a failure on one symbol's record holds only that symbol
                self.sym_error_until[(agent, sym)] = until
            else:
                st["error_until_ms"] = until
        self.deferred.append(("AGENT_ERROR", t, sym if sym in self.syms else None, {"agent": agent, "call": info["call"],
                                                     "outcome": info["outcome"], "error": info.get("error")}))

    # -------------------------------------------------- Data / News wrappers
    def data_process(self, fn, rec) -> list[dict]:
        ok, res = self._call_quick("data", "engine.process", fn, rec, rec.recv_ms, sym=getattr(rec, "symbol", None))
        return res if ok else (res if isinstance(res, list) else [])

    def data_tick(self, fn, t) -> list[dict]:
        ok, res, _ = self._call("data", "engine.tick", fn, t, t=t, validate=_is_list)
        return res if ok else (res if isinstance(res, list) else [])

    def news_process(self, fn, rec) -> list[dict]:
        ok, res, _ = self._call("news", "news.process", fn, rec, t=rec.recv_ms, validate=_is_list)
        return res if ok else (res if isinstance(res, list) else [])

    # ======================================================= hooks
    def before(self, t) -> list[dict]:
        self.now = max(self.now, int(t))
        if self.execution is None:
            return []
        ok, res = self._call_quick("execution", "before", self.execution.before, t, t)
        if not ok:
            self._exec_unknown(t, "execution.before failed")
        out = res if isinstance(res, list) else []
        return out + self._exec_events(out, t)

    def after(self, t, light=False) -> list[dict]:
        """light=True (a scanned coin's stream message without packets): the execution agent still
        steps (stops / due fills on real prices), the rest runs at most every 200 ms."""
        self.now = max(self.now, int(t))
        out = []
        if self.execution is not None:
            ok, res = self._call_quick("execution", "after", self.execution.after, t, t)
            if not ok:
                self._exec_unknown(t, "execution.after failed")
            recs = res if isinstance(res, list) else []
            out += recs + self._exec_events(recs, t)
            if ok and self.exec_uncertain is not None and not self.execution.check_consistency():
                out += self._event("EXECUTION_EVENT", t, None, detail="execution state confirmed consistent again",
                                   cleared=self.exec_uncertain)
                self.exec_uncertain = None
        if light and t - self._last_full_after < 200:
            return out
        self._last_full_after = t
        out += self._risk_update(t)
        out += self._flush_rank(t)
        out += self._trail_marks(t)
        out += self._reverse_check(t)
        out += self._coord_observe(t)
        out += self._poll_ack(t)
        out += self._drain(t)
        out += self._state_snapshot(t)
        return out

    def _manual_same_signal(self, cand) -> list[str]:
        """After a manual close the SAME signal / setup must not reopen the position at once; a new
        and valid signal event of the strategy may.  Read from the execution ledger (restart-safe)."""
        ex = self.execution
        if ex is None or not cand:
            return []
        for p in ex.positions.values():
            if p["symbol"] != cand.get("symbol") or p.get("exit_reason") != "MANUAL_CLOSE":
                continue
            c0 = (ex.orders.get(p.get("entry_order_id")) or {}).get("candidate") or {}
            same_sig = c0.get("signal_id") is not None and c0.get("signal_id") == cand.get("signal_id")
            same_setup = c0.get("setup_id") is not None and c0.get("setup_id") == cand.get("setup_id") \
                and c0.get("direction") == cand.get("direction")
            same_bar = c0.get("owner_strategy") == cand.get("owner_strategy") and c0.get("direction") == \
                cand.get("direction") and c0.get("tf_bar_open_ms") is not None and \
                c0.get("tf_bar_open_ms") == cand.get("tf_bar_open_ms")
            if same_sig or same_setup or same_bar:
                return ["MANUAL_CLOSE_SAME_SIGNAL"]
        return []

    def manual_close(self, position_id, t, by, note="") -> tuple[bool, str, list[dict]]:
        """Operator close of one simulated position (PAPER).  A pending reverse / replace entry on
        that symbol is dropped: the operator asked for flat, not for a new position."""
        self.now = max(self.now, int(t))
        if self.execution is None:
            return False, "EXECUTION_AGENT_NOT_RUNNING", []
        pos = self.execution.positions.get(position_id)
        ok, res, _ = self._call("execution", "manual_close", self.execution.manual_close, position_id, t, by, note, t=t)
        if not ok or not isinstance(res, tuple):
            return False, "EXECUTION_CALL_FAILED", []
        accepted, code, recs = res
        out = list(recs) + self._exec_events(recs, t)
        sym = pos["symbol"] if pos else None
        out += self._event("MANUAL_CLOSE_REQUESTED", t, sym, position_id=position_id, accepted=accepted, code=code,
                           by=by, note=note, strategy_id=(pos or {}).get("strategy_id"))
        if accepted and sym in self.reverse_pending:
            cand = self.reverse_pending.pop(sym)["cand"]
            out += self._event("REVERSE_DROPPED", t, sym, signal_id=cand["signal_id"], reason="manual close by operator",
                               kind="REPLACE" if cand.get("replace_of") else "REVERSE")
        return accepted, code, out + self._drain(t)

    def _reverse_check(self, t) -> list[dict]:
        out = []
        for sym in list(self.reverse_pending):
            p = self.reverse_pending[sym]
            cand = p["cand"]
            rid = p["run_id"] + "-reverse"
            if t > cand["valid_until_ms"]:
                del self.reverse_pending[sym]
                out += self._event("REVERSE_DROPPED", t, sym, signal_id=cand["signal_id"],
                                   reason="previous position not flat before the candidate expired",
                                   kind="REPLACE" if cand.get("replace_of") else "REVERSE")
                out += self._coord_outcome(cand, {"run_id": p["run_id"] + "-dropped", "outcome": "REVERSE_DROPPED",
                                                  "outcome_reasons": ["CLOSE_NOT_VERIFIED_BEFORE_EXPIRY"]}, t)
                continue
            if self.execution is None or self.execution.exposure(sym):
                continue
            del self.reverse_pending[sym]
            run = {"record_id": rid, "run_id": rid, "symbol": sym, "candle_id": f"{sym}:{cand['bar_open_ms']}",
                   "bar_open_ms": cand["bar_open_ms"], "decision_cutoff_at_ms": cand["created_ms"],
                   "started_at_ms": t, "versions": self.versions, "steps": [], "calls": [], "risk": None,
                   "execution": None, "reverse_of": cand["reverse_of"], "strategy": {"signal_id": cand["signal_id"],
                                                                                    "owner": cand["owner_strategy"]},
                   "counts": {"raw_candidates": 0, "news_passed": 1, "risk_approved": 0, "orders_simulated": 0}}
            S = self.syms[sym]

            def step(name, **kw):
                run["steps"].append({"step": name, "at_ms": t, **kw})

            buf = []

            def finish(outcome, reasons):
                run["outcome"], run["outcome_reasons"] = outcome, sorted(set(reasons))
                run["finished_at_ms"] = t
                self.done.add(rid)
                for k in ("risk_approved", "orders_simulated"):
                    S["counters"][k] += run["counts"][k]
                return buf + self._emit("run", run)
            step("REVERSE_ENTRY_AFTER_FLAT")
            out += self._forward(run, buf, step, finish, sym, cand, p["ev"], p["vreasons"], p["nreasons"], t,
                                 snap=p.get("snap"))
            if not run.get("_deferred"):
                out += self._coord_outcome(cand, run, t)
        return out

    def on_news(self, pkts, t) -> list[dict]:
        out = []
        if self.strategy is None:
            return out
        for p in pkts:
            ok, res, _ = self._call("strategy", "on_news", self.strategy.on_news, p, t, t=t, validate=_is_list)
            out += res if isinstance(res, list) else []
        ok, res, _ = self._call("strategy", "on_time", self.strategy.on_time, t, t=t, validate=_is_list)
        out += res if isinstance(res, list) else []
        return out + self._strategy_events(out, t) + self._drain(t)

    def on_data(self, pkts, ctxs, now) -> list[dict]:
        self.now = max(self.now, int(now))
        out = []
        by_snap = {c.get("data_snapshot_id"): c for c in ctxs}
        if self.mode == "BACKTEST":
            out += self._backtest_step([p for p in pkts if p.get("event_type") == "bar_closed"], now)
        for p in pkts:
            et = p.get("event_type")
            sym = p.get("symbol")
            if sym not in self.syms:
                continue
            if et == "health_update":
                self._observe_quality(sym, p.get("quality") or {}, now)
            elif et == "historical_backfill" and p.get("candle") and self.strategy is not None:
                meta = self._meta(p, by_snap.get(p["snapshot_id"]), live=False)
                ok, res, _ = self._call("strategy", "on_bar(history)", self.strategy.on_bar, sym, p["candle"], meta,
                                        t=now, validate=_is_list)
                out += res if isinstance(res, list) else []
            elif et == "bar_closed":
                self._observe_quality(sym, p.get("quality") or {}, now)
                if self.syms[sym]["busy"]:
                    self.deferred.append(("BAR", now, sym, (p, by_snap.get(p["snapshot_id"]))))
                    continue
                out += self._run_bar(p, by_snap.get(p["snapshot_id"]), now)
        if self.strategy is not None:
            ok, res, _ = self._call("strategy", "on_time", self.strategy.on_time, now, t=now, validate=_is_list)
            recs = res if isinstance(res, list) else []
            out += recs + self._strategy_events(recs, now)
        out += self._risk_update(now)
        out += self._drain(now)
        out += self._flush_rank(now)
        # common trailing stop: after the bar is fully processed (strategy exits / own stop updates first);
        # a level computed from this closed bar is applied from `now` on - never inside this bar
        return out + self._trail_bars([p for p in pkts if p.get("event_type") == "bar_closed"], now)

    # ======================================================== trailing stop
    def _trail_bars(self, pkts, now) -> list[dict]:
        tr = getattr(self.risk, "trailing", None)
        if tr is None or self.execution is None or not pkts:
            return []
        from execution_agent.stop_adapters import adapter_for
        out = []
        for p in pkts:
            c, sym = p.get("candle"), p.get("symbol")
            if not c or not c.get("closed", True) or (p.get("quality") or {}).get("state") == "INVALID":
                continue
            tr.feed(sym, c)
            if getattr(self.execution, "mode", None) == "BINANCE_DEMO":
                continue                               # Binance Demo: managed on each demo mark update (_trail_marks)
            pos = self.execution._pos_for(sym) if hasattr(self.execution, "_pos_for") else None
            if pos is None or pos.get("state") != "OPEN" or pos.get("avg_entry") is None:
                continue
            try:
                out += self._trail_one(tr, pos, sym, c, now, adapter_for(self.execution.mode, self.execution))
            except Exception as e:                     # noqa: BLE001 - the existing stop stays; visible
                out += self._event("TRAILING_STOP_ERROR", now, sym, position_id=pos.get("position_id"),
                                   error=f"{type(e).__name__}: {e}")
        return out

    def _tick(self, sym):
        st = getattr(self.data, "syms", {}).get(sym) if self.data is not None else None
        try:
            v = float(((getattr(st, "info", None) or {}) if st is not None else {}).get("tick_size"))
            return v if v > 0 else None
        except (TypeError, ValueError):
            return None

    def _sim_costs(self, pos, t):
        """Backtest break-even inputs from the existing backtest settings: simulated entry fee, configured taker fee,
        configured candle slippage, simulated funding (missing funding data -> break-even INCOMPLETE, never zero)."""
        from risk_agent.trailing import cost_inputs
        ex = self.execution
        x = ex.x
        slip = getattr(getattr(x, "candle", None), "slippage_bps", None) if ex.mode == "CANDLE_APPROXIMATION" else \
            ((getattr(self.risk, "costs", None) or {}).get("stop_slippage_bps"))
        famt, fstat, _r, _e = ex.funding(pos, t)
        fee = getattr(x, "taker_fee_rate", None)
        ef = pos.get("entry_fees")
        return cost_inputs(ef, "OK" if ef is not None else "UNKNOWN", famt, "OK" if fstat == "COMPLETE" else fstat,
                           None if fee is None else float(fee), None if slip is None else float(slip) / 10000,
                           fee_rate_source="CONFIG_BACKTEST")

    def _trail_start(self, tr, pos, now, late) -> tuple[dict, list[dict]]:
        o0 = self.execution.orders.get(pos.get("entry_order_id")) or {}
        init = pos.get("initial_stop", o0.get("stop_price"))
        sid = pos.get("strategy_id")
        tf = None
        stt = getattr(self.strategy, "settings", None)
        if stt is not None and sid:
            try:
                tf = stt.get(sid)["timeframe"]
            except Exception:                          # noqa: BLE001 - unknown strategy: default 15m, recorded
                tf = None
        st = tr.start(pos, init, now, late, sid, tf)
        out = self._event("TRAILING_STOP_STARTED", now, pos["symbol"], position_id=pos["position_id"], strategy_id=sid,
                          status=st["status"], params=st["params"], initial_stop=init, started_late=late, notes=st["notes"],
                          r_value=st.get("r_value"), entry=pos.get("avg_entry"), qty=pos.get("qty"))
        if st["status"].startswith("ERROR"):
            out += self._event("TRAILING_STOP_UNAVAILABLE", now, pos["symbol"], position_id=pos["position_id"],
                               status=st["status"], notes=st["notes"])
        return st, out

    def _trail_marks(self, t) -> list[dict]:
        """BINANCE DEMO: the common rule on every new demo mark price of an open position.  A proposed level is SENT
        to Binance Demo; the position's stop changes only after Binance confirms it (Execution Agent sync)."""
        ex, tr = self.execution, getattr(self.risk, "trailing", None)
        if ex is None or tr is None or getattr(ex, "mode", None) != "BINANCE_DEMO" or ex.exchange is None:
            return []
        out = []
        for pos in list(ex.positions.values()):
            if pos["state"] != "OPEN" or pos.get("avg_entry") is None:
                continue
            try:
                out += self._trail_mark_one(ex, tr, pos, t)
            except Exception as e:                     # noqa: BLE001 - the existing stop stays; visible
                out += self._event("TRAILING_STOP_ERROR", t, pos["symbol"], position_id=pos.get("position_id"),
                                   error=f"{type(e).__name__}: {e}")
        return out

    def _trail_mark_one(self, ex, tr, pos, t) -> list[dict]:
        out = []
        st = pos.get("trail")
        if st is None:
            # no persisted state although the position has been open for a while (e.g. crash before the first update):
            # the best mark since the open is unknown -> tracking starts now and this is shown (nothing invented)
            late = bool(pos.get("restored_without_trail")) or t - int(pos.get("opened_ms") or t) > 60_000
            st, out = self._trail_start(tr, pos, t, late)
            ex.set_trail_state(pos["position_id"], st, t)
        m = ex.demo_mark(pos["symbol"], t)
        if m is None or (st.get("last_mark_ms") is not None and m["at_ms"] <= st["last_mark_ms"]):
            return out
        pend = st.get("pending")
        if pend and t - pend["sent_ms"] > 180_000:     # no answer from the adapter: shown, may be computed again
            st = copy.deepcopy(st)
            st["stages"]["rejected"] = {"at_ms": t, "level": pend["level"], "stage": "NO_CONFIRMATION",
                                        "reason": "Binance Demo yanıtı 3 dk içinde gelmedi"}
            st["pending"] = None
        was_active = st.get("activated")
        st2, upd = tr.on_mark(st, pos, pos["symbol"], m["mark"], m["at_ms"], ex.demo_costs(pos), ex.demo_tick(pos["symbol"]))
        if st2.get("activated") and not was_active:
            out += self._event("TRAILING_STOP_ACTIVATED", t, pos["symbol"], position_id=pos["position_id"],
                               activated_ms=st2["activated_ms"], best_price=st2["activated_best_price"],
                               r_value=st2["r_value"], activation_r=st2["params"]["activation_r"], mfe_r=st2.get("mfe_r"),
                               mode="BINANCE_DEMO", note="ATR takibi etkin; stop yalnızca Binance doğrulayınca değişir")
        if upd is not None and not st2.get("pending"):
            from execution_agent.stop_adapters import adapter_for
            res = adapter_for(ex.mode, ex).replace_stop(pos, upd["new_stop"], t, "TRAILING_STOP", st2, meta=upd)
            st2["pending"] = {"level": upd["new_stop"], "sent_ms": t, "kind": upd["kind"], "status": res["status"]}
            st2["stages"]["sent"] = {"at_ms": t, "level": upd["new_stop"], "kind": upd["kind"], "status": res["status"],
                                     "blockers": res.get("blockers")}
            if res["status"] != "SENT":
                st2["pending"] = None
            out += self._event("TRAILING_STOP_SENT" if res["status"] == "SENT" else "TRAILING_STOP_NOT_SENT", t,
                               pos["symbol"], position_id=pos["position_id"], kind=upd["kind"], level=upd["new_stop"],
                               current_stop=pos["stop"], mark=upd["mark"], net_upnl=upd["net_upnl"], mfe_r=upd["mfe_r"],
                               rule=upd["rule"], status=res["status"], blockers=res.get("blockers"),
                               note="gönderildi; Binance doğrulaması bekleniyor (başarı DEĞİL)")
        out += self._partial_tp(ex, pos, st2, m, t)
        ex.set_trail_state(pos["position_id"], st2, t)
        return out

    def _partial_tp(self, ex, pos, st, m, t) -> list[dict]:
        """OPT-003.1 K4 (BINANCE DEMO): partial take profit, default OFF (trailing setting partial_tp_enabled).
        Planned from the FILLED quantity with trail_methods.plan_partial_tp; sent once (reduce-only); marked done
        only when the adapter reports the fill.  The protective stop follows the remaining quantity (adapter poll)."""
        p = st.get("params") or {}
        if not p.get("partial_tp_enabled") or not hasattr(ex, "demo_partial"):
            return []
        ps = st.setdefault("partial", {})
        if ps.get("status") in ("FILLED", "NOT_FILLED", "NOT_SENT", "FAILED"):
            return []
        rec = ex.demo_partial_state(pos["symbol"])
        if ps.get("status") == "SENT":
            if rec and rec.get("status") in ("FILLED", "NOT_FILLED", "NOT_SENT"):
                ps.update(status=rec["status"], filled_qty=rec.get("filled_qty"), avg_price=rec.get("avg_price"),
                          done_ms=t)
                return self._event("PARTIAL_TP_FILLED" if rec["status"] == "FILLED" else "PARTIAL_TP_NOT_FILLED", t,
                                   pos["symbol"], position_id=pos["position_id"], record=rec)
            if t - ps.get("sent_ms", t) > 180_000:
                ps.update(status="FAILED", reason="Binance Demo yanıtı 3 dk içinde gelmedi")
            return []
        if rec:                                          # already sent earlier (restart): adopt, never send again
            ps.update(status="SENT", sent_ms=rec.get("requested_ms") or t)
            return []
        from risk_agent import trail_methods as TM
        f = ex.demo_filters(pos["symbol"]) or {}
        if f.get("missing") or not f.get("market_step"):
            return []
        side = "LONG" if pos["side"] == 1 else "SHORT"
        plan = TM.plan_partial_tp({"side": side, "entry": float(pos["avg_entry"]), "initial_stop": float(st["initial_stop"]),
                                   "filled_qty": float(pos["qty"]), "partial_done": False, "partial_pending": False,
                                   "partial_key": pos["position_id"]},
                                  float(m["mark"]), {"partial_tp_enabled": True,
                                                     "partial_tp_trigger_r": float(p.get("partial_tp_trigger_r", 1.0)),
                                                     "partial_tp_close_pct": float(p.get("partial_tp_close_pct", 50.0)),
                                                     "move_remaining_to_breakeven": False},
                                  float(f["market_step"]), float(f["market_min_qty"]), float(f["min_notional"]))
        if plan["action"] is None:
            if plan["reason"] in ("PARTIAL_BELOW_MIN", "REMAINDER_BELOW_MIN"):
                ps.update(status="NOT_SENT", reason=plan["reason"], at_ms=t)
                return self._event("PARTIAL_TP_SKIPPED", t, pos["symbol"], position_id=pos["position_id"],
                                   reason=plan["reason"])
            return []
        res = ex.demo_partial(pos, plan["qty"], plan["client_id"], meta={"mark": m["mark"], "mfe_r": st.get("mfe_r")})
        ps.update(status="SENT" if res["status"] == "SENT" else "NOT_SENT", sent_ms=t, qty=plan["qty"],
                  remaining_qty=plan["remaining_qty"], blockers=res.get("blockers"))
        return self._event("PARTIAL_TP_SENT" if res["status"] == "SENT" else "PARTIAL_TP_NOT_SENT", t, pos["symbol"],
                           position_id=pos["position_id"], qty=plan["qty"], mark=m["mark"],
                           trigger_r=p.get("partial_tp_trigger_r"), blockers=res.get("blockers"),
                           note="reduce-only kısmi kapanış gönderildi; dolum Binance'ten doğrulanınca tamamlanır")

    def _trail_one(self, tr, pos, sym, c, now, adapter) -> list[dict]:
        out = []
        st = pos.get("trail")
        if st is None:
            o0 = self.execution.orders.get(pos.get("entry_order_id")) or {}
            late = "initial_stop" not in pos               # opened before this feature: history unknown
            init = pos.get("initial_stop", o0.get("stop_price"))
            sid = pos.get("strategy_id")
            tf = None
            stt = getattr(self.strategy, "settings", None)
            if stt is not None and sid:
                try:
                    tf = stt.get(sid)["timeframe"]
                except Exception:                          # noqa: BLE001 - unknown strategy: default 15m, recorded
                    tf = None
            st = tr.start(pos, init, now, late, sid, tf)
            out += self._event("TRAILING_STOP_STARTED", now, sym, position_id=pos["position_id"], strategy_id=sid,
                               status=st["status"], params=st["params"], initial_stop=init, started_late=late,
                               notes=st["notes"])
            if st["status"].startswith("ERROR"):
                out += self._event("TRAILING_STOP_UNAVAILABLE", now, sym, position_id=pos["position_id"],
                                   status=st["status"], notes=st["notes"])
        bar = (int(c["open_time_ms"]), float(c["high"]), float(c["low"]), float(c["close"]))
        was_active = st.get("activated")
        st2, upd = tr.on_bar(st, pos, sym, bar, self._sim_costs(pos, int(c["open_time_ms"]) + IV), self._tick(sym))
        if st2.get("activated") and not was_active:
            out += self._event("TRAILING_STOP_ACTIVATED", now, sym, position_id=pos["position_id"],
                               activated_ms=st2["activated_ms"], best_price=st2["activated_best_price"],
                               r_value=st2["r_value"], activation_r=st2["params"]["activation_r"])
        if upd is None:
            out += adapter.save_state(pos, st2, now)
            return out
        upd["applied_ms"] = now
        upd["adapter"] = adapter.name
        st2["updates"] = st2["updates"] + [upd]
        res = adapter.replace_stop(pos, upd["new_stop"], now, "TRAILING_STOP", st2)
        st2 = copy.deepcopy(st2)
        st2["updates"][-1] = dict(upd, adapter_status=res["status"])
        if res["status"] == "NOT_CONNECTED" and not st2.get("adapter_warned"):
            st2["adapter_warned"] = True
            out += self._event("TRAILING_STOP_ADAPTER_NOT_CONNECTED", now, sym, position_id=pos["position_id"],
                               adapter=res["adapter"], detail=res.get("detail"))
        out += adapter.save_state(pos, st2, now)              # persisted with the adapter's result
        out += res.get("records") or []
        out += self._exec_events(res.get("records") or [], now)
        return out

    def _backtest_step(self, pkts, now) -> list[dict]:
        """BACKTEST, all symbols of one 15m timestamp together:
          1) the execution simulator steps through each closed candle (fills at the next-bar
             open / stop-first / gaps) while every market price is still the PREVIOUS close;
          2) only then do the closes of this bar become known (valuation, risk);
          3) afterwards the strategy evaluates the bar (normal run below)."""
        from strategy_agent.indicators import Bar
        at_open = getattr(self.execution.x.candle, "entry_fill", "NEXT_BAR_CLOSE") == "NEXT_BAR_OPEN"
        bars = []
        for p in pkts:
            c = p["candle"]
            bars.append((p["symbol"], Bar(int(c["open_time_ms"]), float(c["open"]), float(c["high"]), float(c["low"]),
                                          float(c["close"]))))
        out = []
        if not at_open:
            for sym, bar in bars:
                self.data.set_close(sym, bar.c, bar.close_ms)
        for sym, bar in bars:
            ok, res, _ = self._call("execution", "on_candle", self.execution.on_candle, sym, bar, bar.close_ms,
                                    t=now, validate=_is_list)
            recs = res if isinstance(res, list) else []
            out += recs + self._exec_events(recs, now)
        if at_open:
            for sym, bar in bars:
                self.data.set_close(sym, bar.c, bar.close_ms)
        out += self._risk_update(now)
        out += self._reverse_check(now)
        out += self._coord_observe(now)
        return out

    # ========================================================== bar run
    def _meta(self, p, ctx, live):
        q = p.get("quality") or {}
        return {"data_snapshot_id": p["snapshot_id"], "decision_cutoff_ms": p.get("decision_cutoff_at_ms") or
                p.get("available_at_ms"), "available_ms": p.get("available_at_ms"),
                "news_snapshot_id": (ctx or {}).get("news_snapshot_id"), "live": live,
                "quality_state": q.get("state"), "ohlc_invalid": "OHLC_INVALID" in (q.get("reason_codes") or []),
                "data_status": (q.get("data_status") or {}).get("code")}

    clock_offset_fn = None              # set by main: Binance server time - local clock (ms), or None when unknown
    MAX_CLOCK_SKEW_MS = 1000            # ADIM4: same bound as data_agent clock.max_skew_ms (config default)

    def _clock_offset(self):
        """(offset_ms, source) - exchange minus local clock.  The Data Agent's own measured offset first (the same
        engine that froze the cutoff), then the demo adapter's last sync_time; (None, None) when neither was measured.
        Never estimated."""
        eng = getattr(self, "engine_ref", None)
        if eng is not None and getattr(eng, "clock_synced", False):
            off = getattr(eng, "clock_offset_ms", None)
            if isinstance(off, (int, float)) and not isinstance(off, bool):
                return int(off), "data_agent"
        fn = getattr(self, "clock_offset_fn", None)
        try:
            off = fn() if fn is not None else None
        except Exception:                                        # noqa: BLE001 - diagnostic only
            off = None
        if isinstance(off, (int, float)) and not isinstance(off, bool):
            return int(off), "binance_demo"
        return None, None

    def _decision_clock(self, now) -> int:
        """ADIM4: the orchestrator's own monotonic clock - a run taken from the deferred queue (symbol busy) or a
        packet handed over with an older receive time is judged on the latest time the orchestrator has seen, never
        on an earlier one (cache / scheduler sync).  Never later than a time actually seen."""
        return max(int(now), int(getattr(self, "now", 0) or 0))

    def _cutoff_diag(self, sym, timeframe, cut, candle_ms, now, source) -> dict:
        """OPT-003 A2: every CUTOFF_IN_FUTURE carries the clocks it was judged on (no field is estimated)."""
        import time as _t
        local = int(_t.time() * 1000)
        off, osrc = self._clock_offset()
        return {"clock_offset_source": osrc, "symbol": sym, "strategy_id": None, "strategy_note": "veri adımı: stratejiler henüz çalışmadı",
                "timeframe": timeframe, "expected_cutoff": cut, "expected_cutoff_utc": DC.iso(cut) if cut else None,
                "actual_candle_timestamp": candle_ms, "decision_clock_ms": now, "ahead_ms": (cut - now) if cut else None,
                "local_system_time": local, "clock_offset_ms": off,
                "exchange_server_time": (local + off) if off is not None else None,
                "processing_backlog_ms": getattr(getattr(self, "engine_ref", None), "processing_backlog_ms", None),
                "data_source": source, "error_reason": "CUTOFF_IN_FUTURE"}

    def validate_packet(self, p, now) -> list[str]:
        """Step 2: closed candle, usable data, consistent timestamps (Data Agent's own fields)."""
        r = []
        c = p.get("candle")
        q = p.get("quality") or {}
        bo, cut, av = p.get("bar_open_time_ms"), p.get("decision_cutoff_at_ms"), p.get("available_at_ms")
        if not c or c.get("closed") is not True:            # ADIM4: a missing 'closed' flag is NOT a closed candle
            r.append("CANDLE_NOT_CLOSED")
        if q.get("state") not in DATA_OK:
            r.append(f"DATA_{q.get('state') or 'UNKNOWN'}")
        if None in (bo, cut, av) or bo % IV:
            r.append("TIMESTAMP_INCONSISTENT")
        else:
            if c and c.get("open_time_ms") != bo:
                r.append("TIMESTAMP_INCONSISTENT")
            if cut < bo + IV or av < bo + IV:
                r.append("TIMESTAMP_INCONSISTENT")
            if cut > self._decision_clock(now):
                r.append("CUTOFF_IN_FUTURE")
        return sorted(set(r))

    def _blockers(self, sym, t) -> list[str]:
        """Orchestrator-level reasons that stop forwarding new candidates (fail closed)."""
        b = []
        if self.problems:
            b.append("CONFIG_INVALID")
        if self.reconciliation:
            b.append("STATE_RECONCILIATION_REQUIRED")
        if self.storage_failed:
            b.append("ORCHESTRATOR_STORAGE_FAILURE")
        if self.exec_uncertain is not None:
            b.append("EXECUTION_STATE_UNKNOWN")
        for a in ("data", "news"):
            until = self.agents[a]["error_until_ms"]
            su = self.sym_error_until.get((a, sym))
            if (until is not None and t <= until) or (su is not None and t <= su):
                b.append(f"AGENT_ERROR_{a.upper()}")
        if self.risk is None:
            b.append("RISK_UNAVAILABLE")
        if self.execution is None:
            b.append("EXECUTION_UNAVAILABLE")
        return b

    def _run_bar(self, p, ctx, now) -> list[dict]:
        sym, bo = p["symbol"], p["bar_open_time_ms"]
        rid = sha("orun", self.run_id, sym, bo, self.strategy_version)
        if rid in self.done or rid in self.ranking:
            return self._event("DUPLICATE_RUN_IGNORED", now, sym, run_id=rid, candle_id=f"{sym}:{bo}")
        S = self.syms[sym]
        S["busy"] = True
        try:
            return self._run_bar_inner(p, ctx, now, sym, bo, rid)
        finally:
            S["busy"] = False

    def _run_bar_inner(self, p, ctx, now, sym, bo, rid) -> list[dict]:
        S = self.syms[sym]
        cut = p.get("decision_cutoff_at_ms")
        run = {"record_id": rid, "run_id": rid, "symbol": sym, "candle_id": f"{sym}:{bo}", "bar_open_ms": bo,
               "bar_open_utc": DC.iso(bo), "bar_close_ms": bo + IV, "decision_cutoff_at_ms": cut,
               "decision_cutoff_at_utc": DC.iso(cut) if cut is not None else None, "started_at_ms": now,
               "versions": self.versions, "steps": [], "calls": [], "risk": None, "execution": None,
               "counts": {"raw_candidates": 0, "raw_signals_ignored": 0, "news_passed": 0, "risk_approved": 0,
                          "orders_simulated": 0}}
        out = self._emit("run_start", {"record_id": rid + "-start", "run_id": rid, "symbol": sym, "at_ms": now,
                                       "candle_id": run["candle_id"]})

        def step(name, **kw):
            run["steps"].append({"step": name, "at_ms": now, **kw})
            S["step"] = name

        def finish(outcome, reasons):
            run["outcome"], run["outcome_reasons"] = outcome, sorted(set(reasons))
            run["finished_at_ms"] = self.now if self.now >= now else now
            if self.mode in ("PAPER_REALTIME", "BINANCE_DEMO"):
                # DATA-001 (T8): uçtan uca mum kapanışı -> karar (duvar saati); yalnız gözlem, karar etkilemez
                e2e = int(time.time() * 1000) - (bo + IV)
                run["e2e_close_to_decision_ms"] = e2e
                METRICS.timing("e2e.bar_close_to_decision", max(0, e2e))
                if e2e > 1000:
                    METRICS.inc("e2e.bar_close_to_decision_over_1s")
                if p.get("available_at_ms") is not None:
                    METRICS.timing("e2e.bar_close_to_packet", max(0, p["available_at_ms"] - (bo + IV)))
                    # DATA-001: paket hazır -> karar (iç işlem; close_grace_ms bekleme penceresi hariç)
                    METRICS.timing("e2e.packet_to_decision", max(0, e2e + (bo + IV) - p["available_at_ms"]))
                    # DATA-001 kabul (kullanıcı kararı A, 20.12.2026): Binance kapanış mesajı ALINDI -> karar.
                    # Kesim = kapanış mesajının alınışı + close_grace_ms; Binance'in kendi gecikmesi ayrı ölçülür.
                    kl = p["available_at_ms"] - int(getattr(self.cfg, "close_grace_ms", 2000) or 0)
                    METRICS.timing("e2e.kline_to_decision", max(0, e2e + (bo + IV) - kl))
                    METRICS.timing("e2e.bar_close_to_kline", max(0, kl - (bo + IV)))
            self.done.add(rid)
            S["last_run"] = {k: run[k] for k in ("run_id", "candle_id", "bar_open_ms", "outcome", "outcome_reasons",
                                                 "counts", "decision_cutoff_at_ms")} | \
                {"steps": [s["step"] for s in run["steps"]], "risk": run["risk"], "execution": run["execution"]}
            S["step"] = "DONE"
            S["counters"]["runs"] += 1
            for k in ("raw_candidates", "news_passed", "risk_approved", "orders_simulated"):
                S["counters"][k] += run["counts"][k]
            return out + self._emit("run", run)

        # 1-2 data snapshot + validation
        q = p.get("quality") or {}
        vreasons = self.validate_packet(p, now)
        run["data"] = {"snapshot_id": p.get("snapshot_id"), "data_mode": p.get("data_mode"),
                       "quality_state": q.get("state"), "quality_reasons": q.get("reason_codes"),
                       "data_status": (q.get("data_status") or {}).get("code"),
                       "data_status_why": (q.get("data_status") or {}).get("why"),
                       "data_env": (q.get("data_status") or {}).get("data_env"),
                       "schema_version": p.get("schema_version"), "feature_version": p.get("feature_version"),
                       "available_at_ms": p.get("available_at_ms"), "validation_reasons": vreasons,
                       "book_sync_state": (p.get("book_sync") or {}).get("state"),
                       "source": p.get("source") or (q.get("data_status") or {}).get("data_env"),
                       "last_closed_candle_open_ms": bo, "decision_cutoff_ms": cut,
                       "data_age_at_decision_ms": (now - p["available_at_ms"]) if p.get("available_at_ms") is not None else None}
        if "CUTOFF_IN_FUTURE" in vreasons:
            run["data"]["cutoff_diagnostic"] = self._cutoff_diag(sym, "15m", cut, bo, now, run["data"]["source"])
        step("WAITING_FOR_DATA", result="OK" if not vreasons else "NOT_USABLE", reasons=vreasons)
        # 3-5 news snapshot at the same cutoff
        if self.mode == "BACKTEST":
            run["news"] = {"status": "NOT_USED_IN_BACKTEST",
                           "note": "no historical news archive: the news filter is not applied in backtests"}
            nreasons = []
        elif self.news is None:
            run["news"] = {"status": "NEWS_AGENT_NOT_RUNNING"}
            nreasons = ["NEWS_UNAVAILABLE"]
        elif ctx is None:
            run["news"] = {"status": "NEWS_CONTEXT_MISSING"}
            nreasons = ["NEWS_UNAVAILABLE"]
        else:
            nreasons = [] if ctx.get("decision_cutoff_at_ms") == cut else ["NEWS_CUTOFF_MISMATCH"]
            run["news"] = {"news_snapshot_id": ctx.get("news_snapshot_id"), "decision_cutoff_at_ms":
                           ctx.get("decision_cutoff_at_ms"), "available_at_ms": ctx.get("available_at_ms"),
                           "analysis_version": ctx.get("analysis_version"),
                           "quality_state": (ctx.get("quality") or {}).get("state"),
                           "quality_reasons": (ctx.get("quality") or {}).get("reason_codes"),
                           "required_missing": (ctx.get("coverage") or {}).get("required_missing"),
                           "counts": ctx.get("counts")}
        step("WAITING_FOR_NEWS", result="OK" if not nreasons else "NOT_AVAILABLE", reasons=nreasons)
        # 6-7 strategy (raw results and news filter recorded unchanged)
        step("EVALUATING_STRATEGY")
        if self.strategy is None:
            return finish("ERROR", ["STRATEGY_UNAVAILABLE"])
        meta = self._meta(p, ctx, live=True)
        ok, res, info = self._call("strategy", "on_bar", self.strategy.on_bar, sym, p["candle"], meta,
                                   t=now, validate=_is_list)
        run["calls"].append(info)
        recs = res if isinstance(res, list) else []
        out += recs
        self.deferred.append(("STRATEGY_RECORDS", now, sym, recs))
        if not ok:
            return finish("ERROR", ["STRATEGY_" + info["outcome"]])
        ev = next((r for r in recs if r.get("record_kind") == "evaluation"), None)
        cand = next((r for r in recs if r.get("record_kind") == "signal"), None)
        if ev is None:
            return finish("ERROR", ["STRATEGY_NO_EVALUATION"])
        raw = ev.get("raw_technical_results") or {}
        action = None
        coord_full = None
        if self.coordinator is not None:
            # Strategy Coordinator: scores, conflicts and virtual positions -> one decision (or none)
            step("COORDINATING")
            pend = None
            if sym in self.reverse_pending:
                pend = {"kind": "REVERSE_OR_REPLACE", "signal_id": self.reverse_pending[sym]["cand"]["signal_id"]}
            ok, res, info = self._call("coordinator", "decide", self.coordinator.decide, sym, ev, now, pend,
                                       t=now, validate=_coord_answer, sym=sym)
            run["calls"].append(info)
            if not ok:                               # fail closed for entries; exits flow via STRATEGY_RECORDS
                return finish("ERROR", ["COORDINATOR_" + info["outcome"]])
            crecs, cand, action = res
            out += crecs
            dec = next((r for r in crecs if r.get("record_kind") == "decision"), None)
            coord_full = dec
            run["coordinator"] = None if dec is None else {
                "decision_id": dec["decision_id"], "decision_status": dec["decision_status"], "intent": dec["intent"],
                "strategy_id": dec["strategy_id"], "reason_codes": dec["reason_codes"],
                "score": dec["strategy_quality_score"], "score_confidence": dec["score_confidence"],
                "conflicting_strategy_ids": dec["conflicting_strategy_ids"]}
        run["strategy"] = {"strategy_version": self.strategy_version, "strategy_versions": ev.get("strategy_versions"),
                           "config_hash": ev.get("config_hash"), "variant_id": ev.get("variant_id"),
                           "evaluation_id": ev.get("evaluation_id"), "raw_technical_results": raw,
                           "final_result": ev.get("final_result"), "entry_permission": ev.get("entry_permission"),
                           "blocked_by_news": ev.get("blocked"), "reason_codes": ev.get("reason_codes"),
                           "signal_id": ev.get("signal_id")}
        run["policy"] = {"news_policy_snapshot_id": ev.get("news_policy_snapshot_id"),
                         "mode": ev.get("news_policy_mode"), "allowed_directions": ev.get("allowed_directions"),
                         "reason_codes": (ev.get("policy") or {}).get("reason_codes"), "valid_at_ms": cut,
                         "coverage": ev.get("news_coverage")}
        # raw candidate = a LONG/SHORT result of a strategy that was actually allowed to evaluate this bar
        # (active, symbol selected, inside hours, warm).  Results of paused / disabled / warming strategies
        # are counted separately and never as candidates.
        sig = [r for r in raw.values() if r.get("result") in ("LONG", "SHORT")]
        run["counts"]["raw_candidates"] = sum(1 for r in sig if r.get("status") in (None, "EVALUATED"))
        run["counts"]["raw_signals_ignored"] = len(sig) - run["counts"]["raw_candidates"]
        run["counts"]["news_passed"] = 1 if cand else 0
        if cand is None:
            codes = (run.get("coordinator") or {}).get("reason_codes") or ev.get("reason_codes") or ["NO_CANDIDATE"]
            return finish("NO_TRADE", codes)
        # coordinator REPLACE: close ONLY the owner strategy's position; the new entry waits until the
        # close is verified (flat) and then needs a fresh Risk approval
        if action and action.get("kind") == "REPLACE" and self.execution is not None:
            ok2, res2, _ = self._call("execution", "close_position", self.execution.close_position, sym, now,
                                      "COORDINATOR_SCORE_BASED_REPLACE", action["close_strategy_id"], t=now,
                                      validate=_is_list)
            rr = res2 if isinstance(res2, list) else []
            out += rr + self._exec_events(rr, now)
            out += self._event("COORDINATOR_REPLACE_CLOSE_REQUESTED", now, sym, strategy_id=action["close_strategy_id"],
                               position_id=action["close_position_id"], new_owner=cand["owner_strategy"],
                               decision_id=cand.get("coordinator_decision_id"))
        # reverse (own strategy rule) / replace: the old position is closed first; the entry waits until flat
        if (cand.get("reverse_of") or cand.get("replace_of")) and self.execution is not None and self.execution.exposure(sym):
            self.reverse_pending[sym] = {"cand": cand, "ev": ev, "pol": self.strategy.syms[sym].policy, "since": now,
                                         "run_id": rid, "vreasons": vreasons, "nreasons": nreasons,
                                         "snap": {"data": run.get("data"), "news": run.get("news"), "ctx": ctx,
                                                  "coord": coord_full, "cut": cut}}
            kind = "REPLACE_PENDING" if cand.get("replace_of") else "REVERSE_PENDING"
            step(kind, reasons=["WAITING_FOR_FLAT"])
            r = finish(kind, ["WAITING_FOR_POSITION_CLOSE"])
            return r + self._coord_outcome(cand, run, now)
        r = self._forward(run, out, step, finish, sym, cand, ev, vreasons, nreasons, now,
                          snap={"data": run.get("data"), "news": run.get("news"), "ctx": ctx, "coord": coord_full,
                                "cut": cut})
        return r + ([] if run.get("_deferred") else self._coord_outcome(cand, run, now))

    # ================================================ S11 (10-minute rebalance)
    def on_s11(self, dec, items, ctxs, now) -> list[dict]:
        """Strategy 11 decision at a 10-minute boundary.  Each forwarded symbol runs through the SAME steps as a
        bar: data check -> news context at T -> Strategy Agent record -> Coordinator -> Risk -> Execution.
        Idempotent: one run per (symbol, T); a repeated decision for T is ignored."""
        self.now = max(self.now, int(now))
        T = dec["decision_ms"]
        out = self._emit("s11_rebalance", {
            "record_id": sha("s11reb", self.run_id, T), "symbol": None, "at_ms": now, "decision_ms": T,
            "status": dec.get("status"), "reason": dec.get("reason"), "universe_size": len(dec.get("universe") or []),
            "fit_cutoff_ms": dec.get("fit_cutoff_ms"), "candidates": dec.get("candidates") or [],
            "forwarded": [x["symbol"] for x in items], "not_forwarded": dec.get("not_forwarded") or {},
            "skipped": dec.get("skipped") or {}, "cost_round_trip": dec.get("cost_round_trip"),
            "version": dec.get("version")})
        for it in items:
            sym = it["symbol"]
            if sym not in self.syms:
                out += self._event("S11_SYMBOL_NOT_LIVE", now, sym, decision_ms=T)
                continue
            S = self.syms[sym]
            if S["busy"]:
                out += self._event("S11_SYMBOL_BUSY_SKIPPED", now, sym, decision_ms=T)
                continue
            S["busy"] = True
            try:
                out += self._run_s11(sym, it, dec, ctxs.get(sym), now)
            finally:
                S["busy"] = False
        out += self._risk_update(now)
        return out + self._drain(now)

    def _s11_clock(self, now):
        """(clock_ms, basis) for the S11 minute check: exchange time = local + measured offset when |offset| is within
        MAX_CLOCK_SKEW_MS; otherwise the local decision clock alone (never ahead of it by a guess)."""
        loc = self._decision_clock(now)
        if self.mode == "BACKTEST":
            return loc, "backtest_clock"
        off, src = self._clock_offset()
        if off is None:
            return loc, "local_clock (offset ölçülmedi)"
        if abs(off) > self.MAX_CLOCK_SKEW_MS:
            return loc, f"local_clock (offset {off} ms > {self.MAX_CLOCK_SKEW_MS} ms sınırı)"
        return loc + max(0, off), f"exchange_clock ({src} offset {off} ms)"

    def _run_s11(self, sym, it, dec, ctx, now) -> list[dict]:
        from strategy_agent.leadlag import MIN
        T = dec["decision_ms"]
        bo = T - MIN                                            # the 1m bar closing at T identifies this event
        rid = sha("orun", self.run_id, sym, bo, self.strategy_version)
        if rid in self.done:
            return self._event("DUPLICATE_RUN_IGNORED", now, sym, run_id=rid, candle_id=f"{sym}:s11:{T}")
        S = self.syms[sym]
        run = {"record_id": rid, "run_id": rid, "symbol": sym, "candle_id": f"{sym}:s11:{T}", "bar_open_ms": bo,
               "bar_open_utc": DC.iso(bo), "bar_close_ms": T, "decision_cutoff_at_ms": T, "event": "S11_REBALANCE",
               "decision_cutoff_at_utc": DC.iso(T), "started_at_ms": now, "versions": self.versions, "steps": [],
               "calls": [], "risk": None, "execution": None,
               "counts": {"raw_candidates": 0, "raw_signals_ignored": 0, "news_passed": 0, "risk_approved": 0,
                          "orders_simulated": 0}}
        out = self._emit("run_start", {"record_id": rid + "-start", "run_id": rid, "symbol": sym, "at_ms": now,
                                       "candle_id": run["candle_id"]})

        def step(name, **kw):
            run["steps"].append({"step": name, "at_ms": now, **kw})
            S["step"] = name

        def finish(outcome, reasons):
            run["outcome"], run["outcome_reasons"] = outcome, sorted(set(reasons))
            run["finished_at_ms"] = self.now if self.now >= now else now
            self.done.add(rid)
            S["step"] = "DONE"
            S["counters"]["runs"] += 1
            for k in ("raw_candidates", "news_passed", "risk_approved", "orders_simulated"):
                S["counters"][k] += run["counts"][k]
            return out + self._emit("run", run)

        # 1-2 data: the 1m bar at T exists (universe check) + the symbol's live data quality for execution
        qstate = "READY" if self.mode == "BACKTEST" else S.get("data_quality")
        vreasons = [] if qstate in DATA_OK else [f"DATA_{qstate or 'UNKNOWN'}"]
        # ADIM4: T is an EXCHANGE minute boundary (the 1m bar closing at T); `now` is the local clock.  With the local
        # clock a little behind Binance, T looked 'in the future' for a few ms.  Judged on the exchange clock when the
        # offset was measured and is within the skew bound; a minute bar that has not closed on the exchange clock,
        # an unmeasured or too large offset keep the old check (fail closed).
        clk, clock_basis = self._s11_clock(now)
        if T % 60_000:
            vreasons.append("TIMESTAMP_INCONSISTENT")
        if T > clk:
            vreasons.append("CUTOFF_IN_FUTURE")
        run["data"] = {"snapshot_id": f"s11:{sym}:{T}", "data_mode": "S11_MINUTE_FEED" if self.mode != "BACKTEST"
                       else "BACKTEST_HISTORICAL_1M", "quality_state": qstate, "quality_reasons": S.get("data_reasons"),
                       "data_status": S.get("data_status"), "data_status_why": S.get("data_status_why"),
                       "source": "S11 1m akışı + sembolün canlı veri durumu",
                       "quality_observed_ms": S.get("data_quality_seen_ms"),
                       "quality_age_at_decision_ms": (now - S["data_quality_seen_ms"]) if S.get("data_quality_seen_ms") else None,
                       "minute_bar_close_ms": T, "last_closed_candle_open_ms": T - 60_000,
                       "available_at_ms": it.get("available_ms", T), "validation_reasons": vreasons,
                       "decision_clock_basis": clock_basis}
        if "CUTOFF_IN_FUTURE" in vreasons:
            run["data"]["cutoff_diagnostic"] = {**self._cutoff_diag(sym, "1m", T, T - 60_000, now, "S11 1m akışı"),
                                                "strategy_id": "S11", "strategy_note": None}
        step("WAITING_FOR_DATA", result="OK" if not vreasons else "NOT_USABLE", reasons=vreasons)
        if self.mode == "BACKTEST":
            run["news"] = {"status": "NOT_USED_IN_BACKTEST",
                           "note": "no historical news archive: the news filter is not applied in backtests"}
            nreasons = []
        elif self.news is None:
            run["news"] = {"status": "NEWS_AGENT_NOT_RUNNING"}
            nreasons = ["NEWS_UNAVAILABLE"]
        elif ctx is None:
            run["news"] = {"status": "NEWS_CONTEXT_MISSING"}
            nreasons = ["NEWS_UNAVAILABLE"]
        else:
            nreasons = [] if ctx.get("decision_cutoff_at_ms") == T else ["NEWS_CUTOFF_MISMATCH"]
            run["news"] = {"news_snapshot_id": ctx.get("news_snapshot_id"), "decision_cutoff_at_ms": ctx.get("decision_cutoff_at_ms"),
                           "available_at_ms": ctx.get("available_at_ms"), "analysis_version": ctx.get("analysis_version"),
                           "quality_state": (ctx.get("quality") or {}).get("state"),
                           "required_missing": (ctx.get("coverage") or {}).get("required_missing"), "counts": ctx.get("counts")}
        step("WAITING_FOR_NEWS", result="OK" if not nreasons else "NOT_AVAILABLE", reasons=nreasons)
        step("EVALUATING_STRATEGY")
        if self.strategy is None or not hasattr(self.strategy, "on_rebalance"):
            return finish("ERROR", ["STRATEGY_UNAVAILABLE"])
        meta = {"data_snapshot_id": run["data"]["snapshot_id"], "decision_cutoff_ms": T, "available_ms": run["data"]["available_at_ms"],
                "news_snapshot_id": (ctx or {}).get("news_snapshot_id"), "live": True, "quality_state": qstate}
        ok, res, info = self._call("strategy", "on_rebalance", self.strategy.on_rebalance, sym, T, it, dec, meta,
                                   t=now, validate=_is_list)
        run["calls"].append(info)
        recs = res if isinstance(res, list) else []
        out += recs
        self.deferred.append(("STRATEGY_RECORDS", now, sym, recs))
        if not ok:
            return finish("ERROR", ["STRATEGY_" + info["outcome"]])
        ev = next((r for r in recs if r.get("record_kind") == "evaluation"), None)
        if ev is None:
            return finish("ERROR", ["STRATEGY_NO_EVALUATION"])
        raw = ev.get("raw_technical_results") or {}
        sig = [r for r in raw.values() if r.get("result") in ("LONG", "SHORT")]
        run["counts"]["raw_candidates"] = sum(1 for r in sig if r.get("status") in (None, "EVALUATED"))
        run["counts"]["raw_signals_ignored"] = len(sig) - run["counts"]["raw_candidates"]
        run["strategy"] = {"strategy_version": self.strategy_version, "evaluation_id": ev.get("evaluation_id"),
                           "raw_technical_results": raw, "final_result": ev.get("final_result"),
                           "reason_codes": ev.get("reason_codes")}
        if self.coordinator is None:                             # no coordinator: the Strategy Agent's own candidate
            cand = next((r for r in recs if r.get("record_kind") == "signal"), None)
            run["counts"]["news_passed"] = 1 if cand else 0
            if cand is None:
                return finish("NO_TRADE", ev.get("reason_codes") or ["NO_CANDIDATE"])
            return self._forward(run, out, step, finish, sym, cand, ev, vreasons, nreasons, now,
                                 snap={"data": run.get("data"), "news": run.get("news"), "ctx": ctx, "coord": None, "cut": T})
        step("COORDINATING")
        pend = None
        if sym in self.reverse_pending:
            pend = {"kind": "REVERSE_OR_REPLACE", "signal_id": self.reverse_pending[sym]["cand"]["signal_id"]}
        ok, res, info = self._call("coordinator", "decide", self.coordinator.decide, sym, ev, now, pend,
                                   t=now, validate=_coord_answer, sym=sym)
        run["calls"].append(info)
        if not ok:
            return finish("ERROR", ["COORDINATOR_" + info["outcome"]])
        crecs, cand, action = res
        out += crecs
        dec_rec = next((r for r in crecs if r.get("record_kind") == "decision"), None)
        run["coordinator"] = None if dec_rec is None else {
            "decision_id": dec_rec["decision_id"], "decision_status": dec_rec["decision_status"], "intent": dec_rec["intent"],
            "strategy_id": dec_rec["strategy_id"], "reason_codes": dec_rec["reason_codes"],
            "score": dec_rec["strategy_quality_score"], "score_confidence": dec_rec["score_confidence"],
            "conflicting_strategy_ids": dec_rec["conflicting_strategy_ids"]}
        run["counts"]["news_passed"] = 1 if cand else 0
        if cand is None:
            codes = (run.get("coordinator") or {}).get("reason_codes") or ev.get("reason_codes") or ["NO_CANDIDATE"]
            return finish("NO_TRADE", codes)
        if action or cand.get("reverse_of") or cand.get("replace_of"):
            # S11 never adds to, reverses or replaces a position (the rebalance skips symbols with exposure)
            return finish("NO_TRADE", ["S11_NO_REVERSE_OR_REPLACE"]) + self._coord_outcome(cand, run, now)
        r = self._forward(run, out, step, finish, sym, cand, ev, vreasons, nreasons, now,
                          snap={"data": run.get("data"), "news": run.get("news"), "ctx": ctx, "coord": dec_rec, "cut": T})
        return r + ([] if run.get("_deferred") else self._coord_outcome(cand, run, now))

    def _coord_observe(self, t) -> list[dict]:
        if self.coordinator is None:
            return []
        ok, res, _ = self._call("coordinator", "observe", self.coordinator.observe, t, t=t, validate=_is_list)
        return res if isinstance(res, list) else []

    def _coord_outcome(self, cand, run, t) -> list[dict]:
        if self.coordinator is None:
            return []
        ok, res, _ = self._call("coordinator", "outcome", self.coordinator.outcome, cand, run, t, t=t, validate=_is_list)
        return res if isinstance(res, list) else []

    def strategy_version_key(self, sid):
        """Strategy code version + configuration hash: performance pools never mix versions."""
        from coordinator.scoring import config_version
        from strategy_agent.suite.strategies import VERSION
        try:
            entry = self.strategy.settings.get(sid)
        except Exception:                                        # noqa: BLE001
            entry = None
        cv = config_version(entry) if entry else "cfg?"
        return f"{VERSION.get(sid, '?')}+{cv}"

    def strategy_config_snapshot(self, sid, symbol=None) -> dict:
        """What defines the strategy's performance group, frozen at entry: market, time frame, parameters, hours,
        config hash and code version (Strateji Performansı groups never mix these)."""
        from coordinator.scoring import config_version
        from strategy_agent.suite.strategies import VERSION
        try:
            entry = self.strategy.settings.get(sid) or {}
        except Exception:                                        # noqa: BLE001
            entry = {}
        return {"market": "BINANCE_USDM_PERP", "order_env": self.mode, "symbol": symbol,
                "timeframe": entry.get("timeframe"), "params": entry.get("params"), "hours": entry.get("hours"),
                "config_hash": config_version(entry) if entry else None, "code_version": VERSION.get(sid),
                # OPT-004 T27: which optional filters were ON at entry (additive; model fields stay NOT_RECORDED)
                "opt_filters_enabled": sorted(k for k, v in ((entry.get("opt_filters") or {}).items())
                                              if isinstance(v, dict) and v.get("enabled") is True),
                "snapshot_schema": "cfg-2"}

    def _score_candidate(self, cand, ev, snap):
        """Common signal score + the strategy confidence valid NOW -> frozen on the candidate (entry snapshot).
        Display / ordering only: never a blocker and never a change of the order itself."""
        from . import signal_score as SS
        try:
            owner = cand.get("owner_strategy")
            raw = (ev or {}).get("raw_technical_results") or {}
            others = {k: r.get("result") for k, r in raw.items() if k != owner and r.get("status") in (None, "EVALUATED")}
            news = None
            hub = getattr(self, "news_hub", None)
            if hub is not None:
                news = hub.signal_news(cand.get("symbol"), (snap or {}).get("cut") or cand.get("created_ms"))
            if news is None:
                news = SS.news_items_from_context((snap or {}).get("ctx"))
            res = SS.compute(strategy_id=owner, direction=cand.get("direction"), strategy_result=raw.get(owner),
                             market_context=(ev or {}).get("market_context"), entry=cand.get("entry_reference_price"),
                             stop=cand.get("stop_price"), other_results=others, news=news,
                             target_r=cand.get("target_r"), target_price=cand.get("target_price"),
                             cost_ratio=self._cost_ratio(cand.get("symbol")))
        except Exception as e:                                   # noqa: BLE001 - a score never blocks the flow
            res = {"version": SS.VERSION, "status": "ERROR", "signal_score": None, "error": f"{type(e).__name__}: {e}"[:200]}
        cand["signal_score"] = res.get("signal_score")
        cand["signal_score_partial"] = res.get("signal_score_partial")
        cand["signal_score_status"] = res.get("status")
        cand["signal_score_rank"] = res.get("rank_score")
        cand["signal_score_detail"] = res
        nd = ((res.get("detail") or {}).get("news_context")) or {}
        nc = (res.get("contributions") or {}).get("news_context") or {}
        cand["news_summary"] = {"flag": nd.get("flag"), "status": nd.get("status"), "note": nd.get("note"),
                                "items_total": nd.get("items_total", 0),
                                "component": (res.get("components") or {}).get("news_context"),
                                "contribution_points": nc.get("points"), "contribution_max": nc.get("max"),
                                "items": [{k: x.get(k) for k in ("id", "title", "effect", "verified", "url", "publisher",
                                                                 "published_ms", "received_ms", "verification",
                                                                 "independent_sources", "level", "assets")}
                                          for x in (nd.get("items") or [])[:5]],
                                "news_snapshot_id": ((snap or {}).get("ctx") or {}).get("news_snapshot_id")}
        ver = self.strategy_version_key(cand.get("owner_strategy"))
        cand["strategy_version_key"] = ver
        cand["strategy_config"] = self.strategy_config_snapshot(cand.get("owner_strategy"), cand.get("symbol"))
        conf = None
        src = getattr(self, "confidence_source", None)
        if src is not None:
            try:
                conf = src(cand.get("owner_strategy"), ver)
            except Exception as e:                               # noqa: BLE001
                conf = {"status": "ERROR", "error": f"{type(e).__name__}: {e}"[:200]}
        cand["strategy_confidence_detail"] = conf or {"status": "UNAVAILABLE",
                                                      "note": "işlem defteri bağlı değil (Binance Demo yok)"}
        cand["strategy_confidence"] = (conf or {}).get("confidence")

    def _forward(self, run, out, step, finish, sym, cand, ev, vreasons, nreasons, now, snap=None):
        """Steps 8-12: blockers -> policy re-check -> Risk -> re-check -> Execution."""
        if "signal_score_detail" not in cand:
            self._score_candidate(cand, ev, snap)
        run["signal_score"] = cand.get("signal_score")
        # 8 forward the news-passed candidate to Risk only if nothing blocks it
        key = sha("ekey", sym, run["candle_id"], self.strategy_version, cand["signal_id"])
        run["idempotency_key"] = key
        if key in self.entry_keys:
            return finish("BLOCKED", ["DUPLICATE_ENTRY_KEY"])
        blockers = self._blockers(sym, now) + vreasons + nreasons + self._manual_same_signal(cand)
        pol_eval = self.strategy.syms[sym].policy
        recheck = self._policy_recheck(sym, ev, pol_eval, cand, now, run)
        blockers += recheck
        if self.execution is not None:
            blockers += sorted({g["code"] for g in self.execution.entry_gates(now, sym) if g["code"] != "RISK_HALT"})
        if blockers:
            step("BLOCKED", reasons=sorted(set(blockers)))
            return finish("BLOCKED", blockers)
        self.entry_keys.add(key)
        # full score, else the KNOWN part of a partial score (missing news component counts 0 for ordering only)
        score = cand.get("signal_score") if cand.get("signal_score") is not None else cand.get("signal_score_rank")
        if self.mode == "BINANCE_DEMO" and self.rank_window_ms > 0 and not run.get("priority"):
            # simultaneous eligible candidates: collected for a short window, then sent to Risk in the order of the
            # common signal score (higher first; no score last, then arrival order)
            step("RANKING", window_ms=self.rank_window_ms, score=score)
            self.ranking.add(run["run_id"])
            run["_deferred"] = True
            self.rank_queue.append({"run": run, "out": out, "step": step, "finish": finish, "sym": sym, "cand": cand,
                                    "ev": ev, "pol": pol_eval, "now": now, "snap": snap, "score": score,
                                    "seq": len(self.rank_queue), "deadline": now + self.rank_window_ms})
            return []
        return self._forward_risk(run, out, step, finish, sym, cand, ev, pol_eval, now, snap)

    def _flush_rank(self, t) -> list[dict]:
        if not self.rank_queue or t < min(x["deadline"] for x in self.rank_queue):
            return []
        items, self.rank_queue = self.rank_queue, []
        items.sort(key=lambda x: (x["score"] is None, -(x["score"] or 0), x["seq"]))
        out = []
        for rank, it in enumerate(items, 1):
            it["run"]["rank"] = {"position": rank, "of": len(items), "score": it["score"],
                                 "basis": "sinyal puanı (signal_score; tüm stratejilerde aynı formül)"}
            it["step"]("RANKED", position=rank, of=len(items), score=it["score"])
            recs = self._forward_risk(it["run"], it["out"], it["step"], it["finish"], it["sym"], it["cand"], it["ev"],
                                      it["pol"], t, it["snap"])
            self.ranking.discard(it["run"]["run_id"])
            out += recs + self._coord_outcome(it["cand"], it["run"], t)
        return out

    CAPACITY = ("POSITION_LIMIT", "TOTAL_RISK_LIMIT", "GROSS_NOTIONAL_LIMIT", "LEVERAGE_LIMIT", "RISK_BUDGET_BELOW_MIN_QTY",
                "SYMBOL_POSITION_LIMIT", "DUPLICATE_OR_EXISTING_POSITION")

    def _note_waiting(self, cand, ev, dec, run, snap, now):
        """An otherwise eligible signal refused only for capacity / budget reasons -> shown as waiting."""
        codes = set(dec.get("reason_codes") or [])
        allowed = set(self.CAPACITY) | ({"EXCHANGE_FILTER_REJECT"} if "RISK_BUDGET_BELOW_MIN_QTY" in codes else set())
        if not codes or not codes <= allowed or dec.get("decision") != "REJECT":
            return
        sid = cand["signal_id"]
        res = dec.get("reserved_before") or {}
        self.waiting[sid] = {
            "signal_id": sid, "symbol": cand["symbol"], "direction": cand["direction"],
            "strategy_id": cand.get("owner_strategy"), "score": cand.get("signal_score"),
            "score_basis": "signal_score", "strategy_confidence": cand.get("strategy_confidence"),
            "coordinator_score": (run.get("coordinator") or {}).get("score"),
            "score_confidence": (run.get("coordinator") or {}).get("score_confidence"),
            "reason_codes": sorted(codes), "risk_detail": {k: dec.get(k) for k in ("limits", "capacity", "sizing_detail", "detail")},
            "reserved_before": res, "valid_until_ms": cand.get("valid_until_ms"), "created_ms": cand.get("created_ms"),
            "first_seen_ms": (self.waiting.get(sid) or {}).get("first_seen_ms") or now, "last_checked_ms": now,
            "status": "WAITING", "attempts": (self.waiting.get(sid) or {}).get("attempts", 0),
            "_cand": cand, "_ev": ev, "_snap": snap}
        if len(self.waiting) > 60:
            for k in sorted(self.waiting, key=lambda k: self.waiting[k]["last_checked_ms"])[:len(self.waiting) - 60]:
                self.waiting.pop(k, None)

    def waiting_view(self, t) -> list[dict]:
        out = []
        for k, w in list(self.waiting.items()):
            exp = w["valid_until_ms"] is not None and t > w["valid_until_ms"]
            if exp and t - w["valid_until_ms"] > 3600_000:
                self.waiting.pop(k, None)
                continue
            out.append({**{x: v for x, v in w.items() if not x.startswith("_")},
                        "status": "EXPIRED" if exp and w["status"] == "WAITING" else w["status"],
                        "expires_in_ms": None if w["valid_until_ms"] is None else w["valid_until_ms"] - t,
                        "can_prioritize": not exp and w["status"] in ("WAITING", "STILL_REJECTED")})
        out.sort(key=lambda x: (x["status"] != "WAITING", x["score"] is None, -(x["score"] or 0)))
        return out

    def _cost_ratio(self, sym):
        """Round-trip cost estimate of the Risk Agent for the economic SHADOW record; None when unknown."""
        try:
            return float(self.risk.sym_costs(sym)[0]["cost_ratio"]) if self.risk is not None and self.risk.costs else None
        except Exception:                                    # noqa: BLE001 - informational only
            return None

    # ========================================================= multi-leg groups (S17 / S19)
    # The Strategy Agent hands a PAIR / BASKET group to the Orchestrator (never straight to the exchange).  The group
    # executor's book is the Risk Agent (execution_agent.group_engine.RiskAgentBook): news policy per leg ->
    # Risk Agent reservation -> kill-switch / execution entry gates -> legs.  Recorded here like every other run.
    group_executor = None

    @property
    def blocked_new_entries(self) -> bool:
        return bool(getattr(self.group_executor, "blocked_new_entries", False))

    @property
    def groups(self) -> dict:
        return getattr(self.group_executor, "groups", {}) if self.group_executor is not None else {}

    def group_policy(self, sym):
        """News policy of one leg symbol; None (= NEWS_WAIT) when the symbol is not followed by the Strategy Agent."""
        st = getattr(self.strategy, "syms", {}).get(sym) if self.strategy is not None else None
        return getattr(st, "policy", None) if st is not None else None

    def group_gates(self, t) -> list[dict]:
        """Account-level entry gates (kill-switch, demo gates, ledger, exit monitor) - the same as a single entry."""
        if self.execution is None:
            return [{"code": "EXECUTION_AGENT_MISSING"}]
        return list(self.execution.entry_gates(t))

    def submit_group(self, sig):
        t = int(time.time() * 1000)
        if self.group_executor is None:
            raise RuntimeError("MULTI_LEG_EXECUTOR_MISSING")
        grp = self.group_executor.submit_group(sig)
        book = getattr(self.group_executor, "book", None)
        dec = getattr(book, "last_decision", None) or {}
        self._event("GROUP_SUBMITTED", t, None, group_id=sig.get("group_id"), strategy_id=sig.get("strategy_id"),
                    legs=[lg.get("symbol") for lg in sig.get("legs") or []], state=grp.state,
                    risk_decision=dec.get("decision"), risk_reasons=dec.get("reason_codes"),
                    risk_decision_id=dec.get("record_id"))
        return grp

    def prioritize(self, signal_id, t, by="arayüz (yerel kullanıcı)") -> tuple[int, dict, list[dict]]:
        """User picks a waiting signal: it runs through the SAME blockers, policy re-check and a fresh Risk decision
        (every limit, daily loss, kill-switch, stop requirement), then execution - nothing is bypassed.
        An expired signal is never run."""
        self.now = max(self.now, int(t))
        w = self.waiting.get(signal_id)
        if w is None:
            return 404, {"error": "bekleyen sinyal bulunamadı"}, []
        if w["valid_until_ms"] is not None and t > w["valid_until_ms"]:
            w["status"] = "EXPIRED"
            return 409, {"error": "sinyalin geçerlilik süresi doldu; çalıştırılmadı", "code": "EXPIRED"}, []
        sym = w["symbol"]
        if sym not in self.syms or self.syms[sym]["busy"]:
            return 409, {"error": "sembol şu an işleniyor; tekrar deneyin"}, []
        w["attempts"] += 1
        cand, ev = w["_cand"], w["_ev"]
        rid = sha("oprio", self.run_id, signal_id, w["attempts"], t)
        run = {"record_id": rid, "run_id": rid, "symbol": sym, "candle_id": f"{sym}:priority:{signal_id}:{w['attempts']}",
               "bar_open_ms": cand.get("bar_open_ms"), "decision_cutoff_at_ms": cand.get("created_ms"),
               "started_at_ms": t, "versions": self.versions, "steps": [], "calls": [], "risk": None, "execution": None,
               "priority": {"by": by, "at_ms": t, "signal_id": signal_id, "attempt": w["attempts"]},
               "strategy": {"signal_id": signal_id, "owner": cand.get("owner_strategy")},
               "counts": {"raw_candidates": 0, "news_passed": 1, "risk_approved": 0, "orders_simulated": 0}}
        S = self.syms[sym]
        buf = []

        def step(name, **kw):
            run["steps"].append({"step": name, "at_ms": t, **kw})

        def finish(outcome, reasons):
            run["outcome"], run["outcome_reasons"] = outcome, sorted(set(reasons))
            run["finished_at_ms"] = t
            self.done.add(rid)
            for k in ("risk_approved", "orders_simulated"):
                S["counters"][k] += run["counts"][k]
            return buf + self._emit("run", run)
        step("USER_PRIORITY", by=by)
        S["busy"] = True
        try:
            recs = self._forward(run, buf, step, finish, sym, cand, ev, [], [], t, snap=w.get("_snap"))
        finally:
            S["busy"] = False
        w = self.waiting.get(signal_id, w)            # a fresh capacity refusal re-notes the entry
        w["last_checked_ms"] = t
        if run.get("outcome") in ("BINANCE_DEMO_ORDER_SUBMITTED", "SIMULATED_ORDER_SUBMITTED"):
            w["status"] = "SENT"
        else:
            w["status"] = "STILL_REJECTED"
            w["last_result"] = {"outcome": run.get("outcome"), "reasons": run.get("outcome_reasons")}
        return 200, {"ok": True, "outcome": run.get("outcome"), "reasons": run.get("outcome_reasons"),
                     "risk": run.get("risk"), "note": "Risk Ajanı tüm kuralları yeniden denetledi; hiçbir limit "
                                                      "atlanmadı"}, recs + self._drain(t)

    def _forward_risk(self, run, out, step, finish, sym, cand, ev, pol_eval, now, snap):
        # 9 risk decision (recorded as given)
        step("WAITING_FOR_RISK")
        ok, res, info = self._call("risk", "on_candidate", self.risk.on_candidate, cand, pol_eval, now, True,
                                   t=now, validate=_risk_answer(cand))
        run["calls"].append(info)
        if not ok:
            out += self._safe_release(cand["signal_id"], now, "ORCHESTRATOR_RISK_" + info["outcome"])
            return finish("ERROR", ["RISK_" + info["outcome"]])
        r_ok, dec, rrecs = res
        out += rrecs
        run["risk"] = {"decision_id": dec["record_id"], "decision": dec["decision"], "quantity": dec.get("quantity"),
                       "reason_codes": dec.get("reason_codes"), "risk_mode": dec.get("risk_mode"),
                       "approval_valid_until_ms": dec.get("approval_valid_until_ms"),
                       "planned_risk_usdt": dec.get("planned_risk_usdt"), "capacity": dec.get("capacity")}
        if dec["decision"] not in ("APPROVE", "APPROVE_REDUCED"):
            # the rejected signal is recorded the same way (what it was decided on); nothing is sent
            out += self._decision_snapshot(run, cand, ev, dec, None, now, snap,
                                           outcome="RISK_HALT" if dec["decision"] == "HALT_NEW_ENTRIES" else "RISK_REJECTED")
            if self.mode != "BACKTEST":
                self._note_waiting(cand, ev, dec, run, snap, now)
            return finish("RISK_HALT" if dec["decision"] == "HALT_NEW_ENTRIES" else "RISK_REJECTED",
                          dec.get("reason_codes") or [dec["decision"]])
        run["counts"]["risk_approved"] = 1
        # the context must still hold after the risk call (no stale context is used)
        again = self._policy_recheck(sym, ev, pol_eval, cand, now, run, label="after_risk")
        again += self._blockers(sym, now)
        if again:
            out += self._safe_release(cand["signal_id"], now, "ORCHESTRATOR_CONTEXT_CHANGED")
            step("BLOCKED", reasons=sorted(set(again)))
            return finish("BLOCKED", again)
        # 10-12 execution: only approved candidates; result recorded as returned
        demo = getattr(self.execution, "mode", None) == "BINANCE_DEMO"
        step("READY_FOR_BINANCE_DEMO" if demo else "READY_FOR_PAPER_EXECUTION")
        ok, res, info = self._call("execution", "on_approved", self.execution.on_approved, cand, pol_eval, dec, now,
                                   t=now, validate=_exec_answer)
        run["calls"].append(info)
        o = self._order_for(cand["signal_id"])
        if not ok:
            if o is None:
                out += self._safe_release(cand["signal_id"], now, "ORCHESTRATOR_EXECUTION_" + info["outcome"])
            self._exec_unknown(now, f"on_approved {info['outcome']}")
            run["execution"] = _order_view(o)
            return finish("ERROR", ["EXECUTION_" + info["outcome"]])
        submitted, _dec, xrecs = res
        out += xrecs + self._exec_events(xrecs, now)
        run["execution"] = _order_view(o)
        if submitted and o is not None and o["state"] not in ("REJECTED", "EXPIRED"):
            run["counts"]["orders_simulated"] = 1
            if cand["signal_id"] in self.waiting:
                self.waiting[cand["signal_id"]]["status"] = "SENT"
            out += self._decision_snapshot(run, cand, ev, dec, o, now, snap,
                                           outcome="BINANCE_DEMO_ORDER_SUBMITTED" if demo else "SIMULATED_ORDER_SUBMITTED")
            out += self._mirror("entry", now, sym, cand=cand, dec=dec, symbol=sym, paper_order_id=o["order_id"])
            if demo:
                return finish("BINANCE_DEMO_ORDER_SUBMITTED", ["BINANCE_DEMO_ORDER"])
            return finish("SIMULATED_ORDER_SUBMITTED", ["SIMULATED_ORDER"])
        return finish("EXECUTION_REJECTED", [(o or {}).get("reason") or "EXECUTION_REJECTED"])

    SNAPSHOT_IN_BACKTEST = False          # backtests do not feed İşlem Analizi; tests switch it on

    def _decision_snapshot(self, run, cand, ev, risk_dec, order, now, snap, outcome="SIMULATED_ORDER_SUBMITTED") -> list[dict]:
        """Display only (İşlem Karar Açıklaması): one immutable record of what this entry was decided on.
        Never changes the flow - a failure is recorded as an event and the order goes on unchanged."""
        if self.mode == "BACKTEST" and not self.SNAPSHOT_IN_BACKTEST:
            return []
        try:
            from coordinator import scoring as CSC
            from . import decision_snapshot as DS
            snap = snap or {}
            co = self.coordinator
            full = expl = None
            if co is not None and snap.get("coord") is not None:
                full = copy.deepcopy((getattr(co, "scores", None) or {}).get(f"{cand.get('owner_strategy')}|{cand['symbol']}"))
                expl = CSC.explain(co.scoring) if getattr(co, "scoring", None) and not CSC.validate_scoring(co.scoring) else None
            r = dict(run)
            if snap.get("cut") is not None and r.get("decision_cutoff_at_ms") is None:
                r["decision_cutoff_at_ms"] = snap["cut"]
            trail = None
            tr = getattr(self.risk, "trailing", None)
            if tr is not None and getattr(tr, "settings", None) is not None:
                trail = tr.settings.effective(cand.get("owner_strategy"), cand.get("timeframe"))
            rec = DS.build(orch_run_id=self.run_id, mode=self.mode, run=r, cand=cand, ev=ev,
                           data=snap.get("data") or run.get("data"), news_run=snap.get("news") or run.get("news"),
                           news_ctx=snap.get("ctx"), coord_dec=snap.get("coord"), coord_full_score=full,
                           scoring_explain=expl, risk_dec=risk_dec, order=order, t=now, outcome=outcome,
                           trailing=trail)
            return self._emit("decision_snapshot", rec)
        except Exception as e:                                   # noqa: BLE001 - display data must never stop trading
            return self._event("DECISION_SNAPSHOT_FAILED", now, cand.get("symbol"), signal_id=cand.get("signal_id"),
                               error=f"{type(e).__name__}: {e}")

    def _mirror(self, kind, t, sym, **job) -> list[dict]:
        """Forward to the TESTNET/DEMO adapter (never blocks: queued; it decides itself whether it may send)."""
        m = self.exchange_mirror
        if m is None or self.mode in ("BACKTEST", "BINANCE_DEMO") or getattr(self.execution, "mode", None) == "BINANCE_DEMO":
            return []                                 # BINANCE_DEMO: the Execution Agent itself sends to the demo account
        try:
            q = m.submit(kind, **job)
        except Exception as e:                           # noqa: BLE001 - PAPER is never affected
            return self._event("TESTNET_FORWARD_ERROR", t, sym, kind=kind, error=f"{type(e).__name__}: {e}")
        if q is None:
            return []
        return self._event("TESTNET_ORDER_FORWARDED", t, sym, kind=kind,
                           signal_id=(job.get("cand") or {}).get("signal_id"), note="TESTNET/DEMO hesabına iletildi")

    def _policy_recheck(self, sym, ev, pol_eval, cand, now, run, label="before_risk") -> list[str]:
        ok, pol_now, info = self._call("strategy", "current_policy", self.strategy.current_policy, sym, now, t=now,
                                       validate=lambda x: None if isinstance(x, dict) and "mode" in x else "no policy")
        run["calls"].append(info)
        if not ok:
            return ["NEWS_POLICY_UNAVAILABLE"]
        fp = self.strategy.policy.fingerprint
        same = pol_eval is not None and fp(pol_now) == fp(pol_eval)
        allowed = cand["direction"] in (pol_now.get("allowed_directions") or [])
        run.setdefault("policy_rechecks", []).append({"at": label, "mode": pol_now["mode"], "unchanged": same,
                                                     "direction_allowed": allowed,
                                                     "snapshot_id": pol_now.get("news_policy_snapshot_id")})
        if not same or not allowed:
            return ["CANDIDATE_INVALIDATED_POLICY_CHANGED"]
        return []

    def _safe_release(self, sid, t, why) -> list[dict]:
        if self.risk is None:
            return []
        ok, res, _ = self._call("risk", "release", self.risk.release, sid, t, why, t=t, validate=_is_list)
        return res if isinstance(res, list) else []

    def _order_for(self, sid):
        if self.execution is None:
            return None
        from execution_agent.agent import sha as xsha
        return self.execution.orders.get(xsha("entry", self.execution.run_id, sid))

    def _exec_unknown(self, t, why):
        if self.exec_uncertain is None:
            self.exec_uncertain = {"since_ms": t, "detail": why}
            self.deferred.append(("EXECUTION_STATE_UNKNOWN", t, None, {"detail": why}))

    # ============================================================ events
    def _strategy_events(self, recs, t) -> list[dict]:
        out = []
        for r in recs:
            k = r.get("record_kind")
            if k in ("exit_request", "stop_update") and self.execution is not None:
                sym = r.get("symbol")
                if k == "exit_request":
                    ok, res, _ = self._call("execution", "close_position", self.execution.close_position, sym, t,
                                            r.get("reason"), r.get("strategy_id"), t=t, validate=_is_list)
                    out += self._mirror("exit", t, sym, symbol=sym, reason=f"STRATEGY_EXIT:{r.get('reason')}",
                                        strategy_id=r.get("strategy_id"))
                    out += self._event("STRATEGY_EXIT_REQUESTED", t, sym, strategy_id=r.get("strategy_id"),
                                       position_id=r.get("position_id"), reason=r.get("reason"), ref_id=r.get("record_id"))
                else:
                    ok, res, _ = self._call("execution", "update_stop", self.execution.update_stop, sym,
                                            r.get("new_stop"), t, r.get("strategy_id"), t=t, validate=_is_list)
                    if r.get("new_stop") is not None:
                        out += self._mirror("stop", t, sym, symbol=sym, new_stop=float(r["new_stop"]),
                                            source="STRATEGY:" + str(r.get("strategy_id")))
                    out += self._event("STOP_UPDATE_REQUESTED", t, sym, strategy_id=r.get("strategy_id"),
                                       new_stop=r.get("new_stop"), old_stop=r.get("old_stop"), ref_id=r.get("record_id"))
                rr = res if isinstance(res, list) else []
                out += rr + self._exec_events(rr, t)
                continue
            if k != "policy_transition":
                continue
            sym = r.get("symbol")
            pol = self.strategy.syms[sym].policy if sym in getattr(self.strategy, "syms", {}) else None
            out += self._event("NEWS_POLICY_CHANGED", t, sym, from_mode=r.get("from_mode"), to_mode=r.get("to_mode"),
                               news_policy_snapshot_id=r.get("news_policy_snapshot_id"),
                               note="past decisions unchanged; old candidates are not re-run; open positions are not "
                                    "closed or reversed")
            if pol is not None and self.execution is not None:
                ok, res, _ = self._call("execution", "on_policy", self.execution.on_policy, sym, pol, t, t=t,
                                        validate=_is_list)
                rr = res if isinstance(res, list) else []
                out += rr + self._exec_events(rr, t)
        return out

    def _exec_events(self, recs, t) -> list[dict]:
        out, fill = [], False
        for r in recs:
            k = r.get("record_kind")
            if k == "control":
                out += self._event("KILL_SWITCH_CHANGED", t, None, engaged=r.get("engaged"), by=r.get("by"),
                                   note=r.get("note"), ref_id=r.get("record_id"))
                if r.get("engaged"):
                    ok, res, _ = self._call("execution", "cancel_entries", self.execution.cancel_entries, None, t,
                                            "KILL_SWITCH", t=t, validate=_is_list)
                    out += res if isinstance(res, list) else []
            elif k in ("order_event", "fill", "position_event", "warning"):
                fill = fill or k == "fill"
                out += self._event("EXECUTION_EVENT", t, r.get("symbol"), source_kind=k, ref_id=r.get("record_id"),
                                   order_id=r.get("order_id"), position_id=r.get("position_id"),
                                   order_kind=r.get("order_kind"), from_state=r.get("from_state"),
                                   to_state=r.get("to_state"), reason=r.get("reason") or r.get("code"),
                                   qty=r.get("qty"), price=r.get("price"), position_event=r.get("event"))
        if fill and self.risk is not None:               # a fill never triggers a new signal
            ok, res, _ = self._call("risk", "update", self.risk.update, t, True, t=t, validate=_is_list)
            out += res if isinstance(res, list) else []
        return out

    def _observe_quality(self, sym, q, t):
        S = self.syms[sym]
        st = q.get("state")
        prev = S["data_quality"]
        S["data_reasons"] = q.get("reason_codes") or []
        S["data_status"] = (q.get("data_status") or {}).get("code")
        S["data_status_why"] = (q.get("data_status") or {}).get("why")
        S["data_quality_seen_ms"] = t
        if st == prev:
            return
        S["data_quality"], S["data_since_ms"] = st, t
        self.deferred.append(("DATA_QUALITY_CHANGED", t, sym, {"from": prev, "to": st,
                                                             "reason_codes": S["data_reasons"]}))

    def _risk_update(self, t) -> list[dict]:
        if self.risk is None:
            return []
        ok, res, _ = self._call("risk", "update", self.risk.update, t, t=t, validate=_is_list)
        out = res if isinstance(res, list) else []
        fp = (tuple(self.risk.entry_block_reasons(t)), self.risk.risk_mode, bool(self.risk.problems))
        if fp != self.risk_fp:
            prev, self.risk_fp = self.risk_fp, fp
            out += self._event("RISK_STATE_CHANGED", t, None, block_reasons=list(fp[0]), risk_mode=fp[1],
                               config_invalid=fp[2], previous=list(prev[0]) if prev else None)
            if fp[0] and self.execution is not None:     # locks: pending entries are cancelled; exits continue
                ok, res, _ = self._call("execution", "cancel_entries", self.execution.cancel_entries, None, t,
                                        "RISK_HALT", list(fp[0]), t=t, validate=_is_list)
                out += res if isinstance(res, list) else []
        return out

    def _drain(self, t) -> list[dict]:
        out = []
        while self.deferred:
            kind, at, sym, d = self.deferred.pop(0)
            at = at if at is not None else t
            if kind == "STRATEGY_RECORDS":
                out += self._strategy_events(d, at)
            elif kind == "BAR":
                out += self._run_bar(d[0], d[1], at)
            elif kind == "DATA_QUALITY_CHANGED":
                out += self._event("DATA_QUALITY_CHANGED", at, sym, **d)
                if d["to"] not in DATA_OK and self.execution is not None:
                    ok, res, _ = self._call("execution", "cancel_entries", self.execution.cancel_entries, sym, at,
                                            "DATA_QUALITY_BLOCK", {"data_quality": d["to"]}, t=at, validate=_is_list)
                    out += res if isinstance(res, list) else []
            else:
                out += self._event(kind, at, sym, **d)
        return out

    # ========================================================= status
    def agent_status(self, t) -> dict:
        out = {}
        for a in self.agent_names:
            st = self.agents[a]
            s, reasons = self._agent_raw(a, t)
            err = st["last_error"]
            if err is not None and (st["last_ok_ms"] is None or (err.get("at_ms") or 0) >= st["last_ok_ms"]):
                s, reasons = "ERROR", [f"{err['call']}:{err['outcome']}"] + reasons
            elif a in ("data", "news") and st["error_until_ms"] is not None and t <= st["error_until_ms"]:
                s, reasons = "ERROR", [f"RECENT_{err['outcome'] if err else 'ERROR'}"] + reasons
            if s == "READY" and st["ok"] == 0 and a in ("strategy", "risk", "execution", "coordinator"):
                s, reasons = "WAITING", ["NOT_YET_CALLED"]
            out[a] = {"status": s, "reasons": reasons, "calls": st["calls"], "ok": st["ok"], "errors": st["errors"],
                      "timeouts": st["timeouts"], "invalid": st["invalid"], "last_call_ms": st["last_call_ms"],
                      "last_ok_ms": st["last_ok_ms"], "last_error": err}
        return out

    def _scan_active(self, s) -> bool:
        st = getattr(self.data, "syms", {}).get(s) if self.data is not None else None
        return bool(getattr(st, "scan_active", True)) if st is not None else False

    def _agent_raw(self, a, t):
        if a == "coordinator":
            st, why = self.coordinator.status(t)
            return {"READY": "READY", "ACTIVE": "READY", "CONFLICT": "DEGRADED", "DEGRADED": "DEGRADED",
                    "BLOCKED": "BLOCKED"}[st], ([f"COORDINATOR_{st}"] if st not in ("READY",) else []) + why
        if a == "data":
            if self.data is None:
                return "ERROR", ["NOT_CONNECTED"]
            core = {s: v for s, v in self.syms.items() if not v.get("scan")}
            qs = {s: v["data_quality"] for s, v in core.items()}
            if any(q is None for q in qs.values()):
                return "WAITING", ["NOT_YET_OBSERVED"]
            order = ["READY", "DEGRADED", "WAITING", "BLOCKED", "ERROR"]
            worst = max((QSTATUS.get(q, "ERROR") for q in qs.values()), key=order.index)
            reasons = sorted({r for v in core.values() for r in v["data_reasons"]})
            conn = getattr(self.data, "conn_state", None) or {}
            reasons += [f"CONNECTION_{k.upper()}_{v.get('state', '?').upper()}" for k, v in conn.items()
                        if k in ("market", "public") and v.get("state") not in ("up",)]
            # scanned coins never change the core status; their problems are listed separately
            scan = [s for s, v in self.syms.items() if v.get("scan") and self._scan_active(s)]
            bad = [s for s in scan if self.syms[s]["data_quality"] not in ("READY", "DEGRADED")]
            if bad:
                reasons.append(f"SCAN_NOT_READY_{len(bad)}_OF_{len(scan)}")
            return worst, reasons
        if a == "news":
            if self.news is None:
                return "BLOCKED", ["NEWS_AGENT_NOT_RUNNING"]
            order = ["READY", "DEGRADED", "WAITING", "BLOCKED", "ERROR"]
            sts, reasons = [], set()
            for s in self.core or self.syms:
                q = self.news.quality(self.news.coverage(s, t), 0)
                sts.append(QSTATUS.get(q["state"], "ERROR"))
                reasons |= set(q["reason_codes"])
            return max(sts, key=order.index), sorted(reasons)
        if a == "strategy":
            if self.strategy is None:
                return "ERROR", ["NOT_CONNECTED"]
            cold = [s for s, x in self.strategy.syms.items() if not (x.last_snap or {}).get("warm")]
            if cold:
                return "WAITING", [f"WARMUP:{','.join(cold)}"]
            if self.strategy.storage_failed:
                return "DEGRADED", ["STORAGE_FAILURE"]
            return "READY", []
        if a == "risk":
            if self.risk is None:
                return "ERROR", ["NOT_CONNECTED"]
            rb = self.risk.entry_block_reasons(t)
            if rb:
                return "BLOCKED", rb
            if self.risk.equity(t)[0] is None:
                return "WAITING", ["ACCOUNT_STATE_UNKNOWN"]
            if self.risk.risk_mode == "REDUCED":
                return "DEGRADED", ["DRAWDOWN_REDUCED_RISK"]
            return "READY", []
        if self.execution is None:
            return "ERROR", ["NOT_CONNECTED"]
        if self.execution.inconsistent:
            return "ERROR", ["LEDGER_INCONSISTENT"]
        if self.exec_uncertain is not None:
            return "ERROR", ["EXECUTION_STATE_UNKNOWN"]
        g = sorted({x["code"] for x in self.execution.entry_gates(t) if x["code"] != "RISK_HALT"})
        return ("BLOCKED", g) if g else ("READY", [])

    def _entry_gate_codes(self, t) -> list[str]:
        """Account-level entry gates (kill-switch, demo gates, ...) do not depend on the symbol: inside one
        state snapshot they are read ONCE, not once per symbol (was one SQLite read per symbol per message)."""
        memo = getattr(self, "_gate_memo", None)
        if memo is not None and memo[0] == t:
            return list(memo[1])
        return sorted({x["code"] for x in self.execution.entry_gates(t) if x["code"] != "RISK_HALT"})

    def symbol_state(self, sym, t) -> dict:
        """Top-level state and its reasons (kept separate).  BLOCKED lists every active blocking
        reason, most fundamental first; WAITING_* only when nothing blocks."""
        S = self.syms[sym]
        if S["busy"]:
            return {"state": S.get("step") or "EVALUATING_STRATEGY", "reasons": ["RUN_IN_PROGRESS"]}
        b = self._blockers(sym, t)
        if any(x.startswith("AGENT_ERROR") or x == "EXECUTION_STATE_UNKNOWN" for x in b):
            return {"state": "ERROR", "reasons": b}
        dq = S["data_quality"]
        if dq is not None and dq != "WARMING_UP" and dq not in DATA_OK:
            b += ["DATA_" + dq] + [r for r in S["data_reasons"] if r not in b]
        pol = self.strategy.syms[sym].policy if self.strategy is not None else None
        if pol is not None and pol["mode"] in ("WAIT", "HALTED") and \
                "NEWS_COVERAGE_UNAVAILABLE" not in (pol.get("reason_codes") or []):
            b += ["NEWS_" + pol["mode"]] + list(pol.get("reason_codes") or [])
        if self.risk is not None:
            b += self.risk.entry_block_reasons(t)
        if self.execution is not None:
            b += self._entry_gate_codes(t)
        if b:
            return {"state": "BLOCKED", "reasons": list(dict.fromkeys(b))}
        if dq is None or dq == "WARMING_UP":
            return {"state": "WAITING_FOR_DATA", "reasons": ["DATA_" + (dq or "NOT_YET_OBSERVED")] + S["data_reasons"]}
        if pol is None:
            return {"state": "WAITING_FOR_NEWS", "reasons": ["NEWS_POLICY_NOT_YET_EVALUATED"]}
        if pol["mode"] == "WAIT":
            return {"state": "WAITING_FOR_NEWS", "reasons": ["NEWS_COVERAGE_UNAVAILABLE"]}
        st = self.strategy.syms[sym]
        if not (st.last_snap or {}).get("warm"):
            return {"state": "WAITING_FOR_DATA", "reasons": ["STRATEGY_WARMUP"]}
        extra = ["NEWS_" + pol["mode"]] if pol["mode"] in ("LONG_ONLY", "SHORT_ONLY") else []
        if dq == "DEGRADED":
            return {"state": "DEGRADED", "reasons": S["data_reasons"] + extra}
        demo = getattr(self.execution, "mode", None) == "BINANCE_DEMO"
        return {"state": "READY_FOR_BINANCE_DEMO" if demo else "READY_FOR_PAPER_EXECUTION", "reasons": extra}

    def view(self, t) -> dict:
        locks = None
        if self.risk is not None:
            locks = {"drawdown_lock": self.risk.dd_lock, "daily_lock_day": self.risk.daily_lock_day,
                     "daily_lock_active": self.risk.daily_lock_day == self.risk._day(t) if self.risk.daily_lock_day
                     else False, "risk_mode": self.risk.risk_mode, "block_reasons": self.risk.entry_block_reasons(t)}
        conn = getattr(self.data, "conn_state", None)
        demo = self.mode == "BINANCE_DEMO"
        return {"now_ms": t, "mode": self.mode, "simulated_only": not demo,
                "label": ("BINANCE DEMO: onaylanan emirler Binance Demo hesabına gider (gerçek para değildir); LIVE kapalı"
                          if demo else "paper trading only; no order is sent to Binance"), "config_ok": not self.problems,
                "waiting_signals": len([w for w in self.waiting.values() if w["status"] == "WAITING"]),
                "config_problems": self.problems, "reconciliation_required": self.reconciliation,
                "reconciliation_since_ms": self.reconciliation_since, "execution_state_unknown": self.exec_uncertain,
                "storage_failed": self.storage_failed, "versions": self.versions,
                "agents": self.agent_status(t),
                "symbols": {s: {**self.symbol_state(s, t), "data_quality": v["data_quality"],
                                "data_reasons": v["data_reasons"], "last_run": v["last_run"],
                                "current_step": v.get("step"), "counters": v["counters"],
                                "scan": bool(v.get("scan")), "scan_active": self._scan_active(s)}
                            for s, v in self.syms.items()},
                "connection": conn, "kill_switch": self.execution.kill_switch() if self.execution else None,
                "risk_locks": locks, "llm": "not used by the orchestrator",
                "coordinator": self.coordinator.card(t) if self.coordinator is not None else None}

    # ============================================= persistence / restart
    def _ledger(self, t) -> dict:
        pos = sorted(p["symbol"] for p in (self.execution.positions.values() if self.execution else [])
                     if p["state"] != "CLOSED")
        return {"risk_dd_lock": bool(self.risk and self.risk.dd_lock),
                "risk_daily_lock_day": self.risk.daily_lock_day if self.risk else None,
                "open_positions": pos, "kill_switch": bool(self.execution and self.execution.kill_switch()),
                "runs_done": len(self.done)}

    def _state_snapshot(self, t) -> list[dict]:
        led = self._ledger(t)
        self._gate_memo = None
        if self.execution is not None:
            self._gate_memo = (t, sorted({x["code"] for x in self.execution.entry_gates(t) if x["code"] != "RISK_HALT"}))
        try:
            syms = {s: self.symbol_state(s, t) for s in self.syms}
        finally:
            self._gate_memo = None
        fp = json.dumps([led | {"runs_done": None}, syms, self.reconciliation], sort_keys=True, default=str)
        if fp == self.last_state_fp:
            return []
        self.last_state_fp = fp
        return self._emit("state", {"record_id": sha("ostate", self.run_id, t, fp), "symbol": None, "at_ms": t,
                                    "ledger": led, "symbols": syms, "reconciliation": self.reconciliation})

    def _restore(self, t=None):
        self.known = set()
        for k in ("run", "run_start", "event", "state", "ack"):
            self.known |= self.store.ids(self.run_id, k)
        runs = self.store.ids(self.run_id, "run")
        starts = {x[:-len("-start")] for x in self.store.ids(self.run_id, "run_start")}
        self.done = set(runs)
        probs = [f"run {r} started but never finished" for r in sorted(starts - runs)]
        for r in self.store.get(self.run_id, "run", limit=500):
            if r.get("idempotency_key") and r.get("outcome") != "BLOCKED":
                self.entry_keys.add(r["idempotency_key"])
            s = r.get("symbol")
            if s in self.syms and self.syms[s]["last_run"] is None:
                self.syms[s]["last_run"] = {k: r.get(k) for k in ("run_id", "candle_id", "bar_open_ms", "outcome",
                                                                  "outcome_reasons", "counts")}
            oid = ((r.get("execution") or {}).get("order_id"))
            if oid and self.execution is not None and oid not in self.execution.orders:
                probs.append(f"run {r['run_id']} references order {oid} missing from the execution ledger")
        prev = self.store.get(self.run_id, "state", limit=1)
        if prev:
            led = prev[0]["ledger"]
            if self.risk is not None:
                if led.get("risk_dd_lock") and not self.risk.dd_lock:
                    probs.append("drawdown lock was active before restart but the risk ledger has none")
                if led.get("risk_daily_lock_day") and led["risk_daily_lock_day"] != self.risk.daily_lock_day:
                    probs.append("daily loss lock before restart differs from the restored risk ledger")
            if self.execution is not None:
                now_pos = sorted(p["symbol"] for p in self.execution.positions.values() if p["state"] != "CLOSED")
                if now_pos != led.get("open_positions", []):
                    probs.append(f"open positions before restart {led.get('open_positions')} != restored {now_pos}")
                if led.get("kill_switch") and not self.execution.kill_switch():
                    probs.append("kill switch was engaged before restart but is not engaged now")
        if self.execution is not None and self.execution.inconsistent:
            probs += [f"execution: {x}" for x in self.execution.inconsistent]
        acks = self.store.get(self.run_id, "ack", limit=1)
        if probs:
            t0 = t if t is not None else 0
            if acks and acks[0].get("problems") == probs:
                pass                                         # exactly these were reviewed and acknowledged
            else:
                self.reconciliation = probs
                self.reconciliation_since = t0
                self._emit("event", {"record_id": sha("recon", self.run_id, t0, json.dumps(probs)), "symbol": None,
                                     "event": "STATE_RECONCILIATION_REQUIRED", "at_ms": t0, "problems": probs,
                                     "effect": "new entries stopped; positions, exits and locks are kept as loaded"})

    def _poll_ack(self, t) -> list[dict]:
        if not self.reconciliation or self.store is None or t - self.last_ack_poll < 1000:
            return []
        self.last_ack_poll = t
        acks = self.store.get(self.run_id, "ack", limit=1)
        if acks and acks[0].get("problems") == self.reconciliation and not (self.execution and self.execution.inconsistent):
            done = self.reconciliation
            self.reconciliation, self.reconciliation_since = [], None
            return self._event("RECONCILIATION_ACKNOWLEDGED", t, None, by=acks[0].get("by"), note=acks[0].get("note"),
                               problems=done)
        return []


# ---------------------------------------------------------------- validators
def _coord_answer(x):
    if not (isinstance(x, tuple) and len(x) == 3 and isinstance(x[0], list)):
        return "coordinator answer must be (records, candidate|None, action|None)"
    if x[1] is not None and not (isinstance(x[1], dict) and x[1].get("coordinator_decision_id")):
        return "coordinator candidate without decision id"
    return None


def _is_list(x):
    return None if isinstance(x, list) else f"expected a list of records, got {type(x).__name__}"


def _risk_answer(c):
    def v(x):
        if not (isinstance(x, tuple) and len(x) == 3):
            return "expected (ok, decision, records)"
        ok, d, recs = x
        if not isinstance(d, dict) or d.get("signal_id") != c["signal_id"] or "decision" not in d:
            return "decision missing or for another candidate"
        if d["decision"] not in ("APPROVE", "APPROVE_REDUCED", "REJECT", "HALT_NEW_ENTRIES"):
            return f"unknown decision {d['decision']!r}"
        if ok != (d["decision"] in ("APPROVE", "APPROVE_REDUCED")):
            return "ok flag contradicts the decision"
        if ok and not (d.get("quantity") or 0) > 0:
            return "approval without a quantity"
        return None
    return v


def _exec_answer(x):
    if not (isinstance(x, tuple) and len(x) == 3 and isinstance(x[2], list)):
        return "expected (submitted, decision, records)"
    return None


def _order_view(o):
    if o is None:
        return None
    return {"order_id": o["order_id"], "state": o["state"], "reason": o.get("reason"), "position_id": o.get("position_id"),
            "max_qty": o.get("max_qty"), "filled_qty": o.get("filled_qty")}
