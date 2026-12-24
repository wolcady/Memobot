"""Execution Agent - PAPER TRADING ONLY.

Turns a valid Strategy Agent candidate + current news policy + a valid, unexpired Risk
Manager approval into a *simulated* order, fills it against the bot's own recorded/received
order book, keeps the simulated position, its reduce-only protective exits (stop / target,
OCO-like) and the PnL ledger.  It never creates signals, never sizes (the quantity is the
Risk Manager's approved maximum or less), never moves the strategy stop, and has no exchange
trade endpoint, account API or API key anywhere.

Modes (fixed at construction, never switched automatically, no silent fallback):
  PAPER_REALTIME        live public market data from the Data Agent (engine mode LIVE)
  HISTORICAL_REPLAY     recorded, time-stamped market events (engine mode REPLAY)
  CANDLE_APPROXIMATION  closed 15m OHLC only; labelled approximation, no order-book claims
  TEST_FIXTURE          automated tests only; never shown as paper / live results

Time: every decision uses the time of the record being processed; the agent never reads the
wall clock.  The simulated order reaches the "exchange" after ``simulated_latency_ms`` (an
assumption, not a measurement) and is filled against the book state as of that moment:
``before(t)`` runs before the Data Agent applies a record received at t, so a fill can only
use market data received up to the arrival time.
"""
from __future__ import annotations

import copy
import hashlib
import json
from decimal import Decimal

from data_agent import common as DC
from data_agent.storage import StorageError

from .constants import DATA_MODE_FOR, MODES, NEWS_REASON, TERMINAL, TRANSITIONS, WORKING
from .demo import DemoMixin
from .liquidity import LiquidityLedger, dq, vwap, walk

EXEC_VERSION = "1.0.0"
IV = DC.INTERVAL_MS
ZERO = Decimal(0)
QUALITY_OK = ("READY", "DEGRADED")


def sha(*a) -> str:
    return hashlib.sha256("|".join(str(x) for x in a).encode()).hexdigest()[:24]


def f(x):
    return None if x is None else float(x)


class ExecutionAgent(DemoMixin):
    record_sink = None                            # optional callable(kind, record), see backtest/ledger.py
    records_max = 5000                            # in-memory window for the UI (performance.agent_record_window)
    def __init__(self, cfg, mode, run_id=None, data=None, risk=None, store=None, funding=None, restore_ms=None):
        if mode not in MODES:
            raise ValueError(f"unknown execution mode {mode!r}")
        self.cfg, self.x, self.mode = cfg, cfg.execution, mode
        self.data, self.risk, self.store = data, risk, store
        self.funding_input = funding                  # CANDLE_APPROXIMATION: {sym: [{t, rate, mark_price}]}
        self.exchange = None                          # BINANCE_DEMO: exchange adapter (binance_link/testnet_exec.py)
        self.strategy = None                          # strategy gate: current_policy / prefill_problems
        xd = json.loads(DC.dumps(_deep(cfg.execution)))
        self.config_hash = hashlib.sha256(json.dumps(xd, sort_keys=True).encode()).hexdigest()[:16]
        self.run_id = run_id or f"{mode.lower()}-exec-{self.config_hash}"
        self.problems = self._validate()
        self.latency = int(self.x.simulated_latency_ms or 0)
        self.orders: dict[str, dict] = {}
        self.positions: dict[str, dict] = {}
        self.fills: dict[str, dict] = {}
        self.ledger = LiquidityLedger()
        self.records: list[dict] = []
        self.known: set[str] = set()
        self.kill_mem = None                          # kill switch when no store is attached (tests)
        self.kill_seen = None
        self.inconsistent: list[str] = []
        self.storage_failed = False
        self.monitor_down: dict[str, dict] = {}       # position_id -> episode
        self.exit_wait: dict[str, dict] = {}          # order_id -> episode (no valid book for an exit)
        self.now = 0
        self.last_control_ms = -10**12
        self.last_consistency_ms = -10**12
        self._batch_recs, self._batch_orders, self._batch_pos = [], {}, {}
        self.versions = {"execution": EXEC_VERSION, "execution_config_hash": self.config_hash,
                         "risk_config_hash": getattr(risk, "config_hash", None)}
        if store is not None:
            self._restore(restore_ms)

    # ================================================================ config
    def _validate(self) -> list[str]:
        p, x = [], self.x
        fr = x.taker_fee_rate
        if not isinstance(fr, (int, float)) or isinstance(fr, bool) or not (0 <= fr < 0.01):
            p.append("taker_fee_rate is not configured (Binance fee depends on the account tier; set it "
                     "explicitly, e.g. 0.0005 = 5 bps) -> no new paper entries, PnL not calibrated")
        sl = x.max_entry_slippage_bps
        if not isinstance(sl, (int, float)) or isinstance(sl, bool) or sl <= 0:
            p.append("max_entry_slippage_bps must be a positive number")
        if not isinstance(x.simulated_latency_ms, int) or x.simulated_latency_ms < 0:
            p.append("simulated_latency_ms must be an integer >= 0")
        if x.trigger_price_source not in ("MARK_PRICE", "CONTRACT_PRICE"):
            p.append("trigger_price_source must be chosen explicitly: MARK_PRICE or CONTRACT_PRICE")
        rs = getattr(getattr(self.cfg, "risk", None), "stop_trigger", None)
        if rs is not None and x.trigger_price_source in ("MARK_PRICE", "CONTRACT_PRICE") and rs != x.trigger_price_source:
            p.append(f"trigger source conflict: execution {x.trigger_price_source} vs risk.stop_trigger {rs}")
        if x.entry_remainder not in ("WORK_UNTIL_WINDOW", "CANCEL"):
            p.append("entry_remainder must be WORK_UNTIL_WINDOW or CANCEL")
        return p

    def attach_strategy(self, strategy) -> None:
        self.strategy = strategy

    # ============================================================== records
    def _emit(self, kind, rec) -> list[dict]:
        rec["record_kind"], rec["event_type"], rec["run_id"] = kind, f"execution_{kind}", self.run_id
        rec["execution_mode"], rec["simulated"] = self.mode, self.mode != "BINANCE_DEMO"
        rec["test_fixture"] = self.mode == "TEST_FIXTURE"
        rec.setdefault("versions", self.versions)
        if rec["record_id"] in self.known:
            return []
        self.known.add(rec["record_id"])
        self.records.append(rec)
        del self.records[:-self.records_max]
        if self.record_sink is not None:          # e.g. backtest run ledger: every record, not a window
            self.record_sink(kind, rec)
        self._batch_recs.append((kind, rec))
        return [rec]

    def _dirty(self, o=None, p=None):
        if o is not None:
            self._batch_orders[o["order_id"]] = o
        if p is not None:
            self._batch_pos[p["position_id"]] = p

    def _flush(self, out) -> list[dict]:
        """One atomic write per processing step (fill + order + position together)."""
        if self.store is not None and (self._batch_recs or self._batch_orders or self._batch_pos):
            try:
                self.store.commit(self._batch_recs, list(self._batch_orders.values()), list(self._batch_pos.values()))
                if self.storage_failed:
                    self.storage_failed = False
            except StorageError as e:
                if not self.storage_failed:
                    self.storage_failed = True
                    out.append(self._warning_rec("STORAGE_FAILURE", None, self.now, str(e)))
        self._batch_recs, self._batch_orders, self._batch_pos = [], {}, {}
        return out

    def _warning_rec(self, code, ref, t, detail, sym=None) -> dict:
        r = {"record_id": sha("warn", self.run_id, code, ref, t), "symbol": sym, "at_ms": t, "at_utc": DC.iso(t),
             "code": code, "ref_id": ref, "detail": detail}
        self._emit("warning", r)
        return r

    # ================================================================ state
    def _to(self, o, new, t, reason=None, detail=None) -> bool:
        group = "ENTRY" if o["kind"] == "ENTRY" else "EXIT"
        old = o["state"]
        if new not in TRANSITIONS[group].get(old, set()):
            self._emit("order_event", {"record_id": sha("illegal", o["order_id"], old, new, t), "symbol": o["symbol"],
                                       "at_ms": t, "ref_id": o["order_id"], "order_id": o["order_id"],
                                       "from_state": old, "to_state": new, "accepted": False,
                                       "reason": "ILLEGAL_TRANSITION", "detail": detail})
            return False
        o["state"] = new
        o["updated_ms"] = t
        if reason and new in ("REJECTED", "CANCEL_PENDING", "CANCELED", "EXPIRED"):
            o["reason"] = reason
            o["reason_detail"] = detail
        o["transitions"].append({"from": old, "to": new, "at_ms": t, "reason": reason})
        self._dirty(o)
        self._emit("order_event", {"record_id": sha("oev", o["order_id"], len(o["transitions"]), new),
                                   "symbol": o["symbol"], "at_ms": t, "at_utc": DC.iso(t), "ref_id": o["order_id"],
                                   "order_id": o["order_id"], "candidate_id": o.get("candidate_id"),
                                   "position_id": o.get("position_id"), "order_kind": o["kind"],
                                   "from_state": old, "to_state": new, "accepted": True, "reason": reason,
                                   "detail": detail, "order": _slim_order(o)})
        if o["kind"] == "ENTRY" and new in TERMINAL and new != "FILLED":
            self._sync_boost(o["symbol"])  # entry didn't result in a position - drop the fast mirror cadence
        return True

    def _new_order(self, oid, kind, sym, direction, side, t, **kw) -> dict:
        o = {"order_id": oid, "run_id": self.run_id, "kind": kind, "symbol": sym, "direction": direction,
             "side": side, "state": "CREATED", "created_ms": t, "updated_ms": t, "execution_mode": self.mode,
             "order_type": "SIMULATED_MARKET" if kind == "ENTRY" else
             ("SIMULATED_STOP_MARKET" if kind == "STOP" else "SIMULATED_TAKE_PROFIT_MARKET"),
             "liquidity": "TAKER", "reduce_only": kind != "ENTRY", "latency_assumption_ms": self.latency,
             "latency_note": "simulation assumption (configurable), not a measured latency",
             "requested_qty": 0.0, "max_qty": 0.0, "filled_qty": 0.0, "unfilled_qty": 0.0, "avg_fill_price": None,
             "fill_ids": [], "fees_usdt": 0.0, "reason": None, "reason_detail": None, "transitions": [],
             "data_used": [], "config_hash": self.config_hash, "test_fixture": self.mode == "TEST_FIXTURE"}
        o.update(kw)
        self.orders[oid] = o
        self._dirty(o)
        o["transitions"].append({"from": None, "to": "CREATED", "at_ms": t, "reason": None})
        self._emit("order_event", {"record_id": sha("oev", oid, 1, "CREATED"), "symbol": sym, "at_ms": t,
                                   "at_utc": DC.iso(t), "ref_id": oid, "order_id": oid, "order_kind": kind,
                                   "candidate_id": o.get("candidate_id"), "position_id": o.get("position_id"),
                                   "from_state": None, "to_state": "CREATED", "accepted": True,
                                   "order": _slim_order(o)})
        if kind == "ENTRY":
            self._sync_boost(sym)          # give it the fast mirror cadence as soon as an entry attempt starts
        return o

    # =========================================================== kill switch
    def kill_switch(self) -> dict | None:
        if self.store is not None:
            c = self.store.control("kill_switch")
            return c if c and c["value"] else None
        return self.kill_mem

    def set_kill_switch(self, on: bool, by: str, note: str, t: int) -> list[dict]:
        """Operator action only (admin CLI / API / tests).  The agent never calls this itself."""
        if not by:
            raise ValueError("operator name required")
        if self.store is not None:
            self.store.set_control("kill_switch", bool(on), t, by, note)
        else:
            self.kill_mem = {"value": True, "at_ms": t, "by": by, "note": note} if on else None
        return self._flush(self._poll_controls(t, force=True))

    CONSISTENCY_RECHECK_MS = 15_000  # self.inconsistent used to be computed ONCE, at _restore() (process startup),
                                      # and never again - so once set it could only grow (line ~781 appends), never
                                      # clear, even after the underlying state became consistent again seconds or
                                      # minutes later (e.g. a stuck "CLOSING" trade in the exchange adapter's own
                                      # ledger that its OWN lazy reconcile() settles shortly after restart, racing
                                      # ahead of or behind this restore).  Result: LEDGER_INCONSISTENT could block
                                      # every new entry until the NEXT full restart, for a condition that may have
                                      # resolved itself within seconds - and whether it did was pure timing luck.
                                      # Now it is re-evaluated periodically, so it clears on its own once true.

    def _poll_controls(self, t, force=False) -> list[dict]:
        if not force and t - self.last_control_ms < 1000:
            return []
        self.last_control_ms = t
        k = self.kill_switch()
        key = (k or {}).get("at_ms") if k else None
        out = []
        if (k is not None) != (self.kill_seen is not None) or (k and key != self.kill_seen.get("at_ms")):
            self.kill_seen = k
            out += self._emit("control", {"record_id": sha("kill", self.run_id, bool(k), key or t), "symbol": None,
                                          "at_ms": t, "control": "KILL_SWITCH", "engaged": bool(k),
                                          "by": (k or {}).get("by"), "note": (k or {}).get("note"),
                                          "effect": "new entries stopped, working entry orders cancelled; "
                                                    "protective exits and closes keep running" if k else
                                                    "released by operator"})
            if k:
                for o in list(self.orders.values()):
                    if o["kind"] == "ENTRY" and o["state"] in WORKING:
                        out += self._cancel(o, t, "KILL_SWITCH")
        if t - self.last_consistency_ms >= self.CONSISTENCY_RECHECK_MS:
            self.last_consistency_ms = t
            was = self.inconsistent
            now_probs = self.check_consistency()
            if now_probs != was:
                self.inconsistent = now_probs
                if now_probs:
                    out.append(self._warning_rec("LEDGER_INCONSISTENT", None, t, now_probs))
                else:
                    out.append(self._warning_rec("LEDGER_RECONCILED", None, t,
                                                 f"önceki uyuşmazlık(lar) giderildi: {was}"))
        return out

    # ================================================================ gates
    def entry_gates(self, t, sym=None) -> list[dict]:
        g = []
        if self.problems:
            g.append({"code": "SIM_CONFIG_INCOMPLETE", "detail": self.problems})
        k = self.kill_switch()
        if k:
            g.append({"code": "KILL_SWITCH", "detail": {"by": k.get("by"), "note": k.get("note"), "since_ms": k.get("at_ms")}})
        if self.inconsistent:
            g.append({"code": "LEDGER_INCONSISTENT", "detail": self.inconsistent})
        if self.mode == "BINANCE_DEMO":
            g += self.demo_gates(t)
        if self.monitor_down:
            g.append({"code": "EXIT_MONITOR_UNAVAILABLE", "detail": list(self.monitor_down.values())})
        if self.exit_wait:
            g.append({"code": "EXIT_MONITOR_UNAVAILABLE", "detail": list(self.exit_wait.values())})
        dm = getattr(self.data, "mode", None)
        if self.data is None or dm not in DATA_MODE_FOR[self.mode]:
            g.append({"code": "MODE_DATA_MISMATCH",
                      "detail": f"execution mode {self.mode} needs data mode {DATA_MODE_FOR[self.mode]}, got {dm}"})
        if self.storage_failed:
            g.append({"code": "STORAGE_FAILURE", "detail": "execution ledger write failed"})
        if self.risk is None:
            g.append({"code": "RISK_HALT", "detail": "no Risk Manager attached: no approval possible"})
        else:
            rb = self.risk.entry_block_reasons(t)
            if rb:
                g.append({"code": "RISK_HALT", "detail": rb})
        return g

    def exposure(self, sym) -> bool:
        if any(p["symbol"] == sym and p["state"] != "CLOSED" for p in self.positions.values()):
            return True
        return any(o["symbol"] == sym and o["kind"] == "ENTRY" and o["state"] not in TERMINAL
                   for o in self.orders.values())

    def _pos_for(self, sym):
        for p in self.positions.values():
            if p["symbol"] == sym and p["state"] != "CLOSED":
                return p
        return None

    def _sync_boost(self, sym) -> None:
        """24.12.2026: keep a scanned (non-core) symbol's mirror cadence matched to whether it currently has
        exposure (an open position or a live ENTRY order) - see data_agent.engine.Engine.boost(). self.exposure()
        already expresses exactly that condition. Safe no-op if self.data doesn't support boosting (plain Engine
        without a worker, a test double, ...)."""
        if self.data is None or not hasattr(self.data, "boost"):
            return
        if self.exposure(sym):
            self.data.boost(sym)
        else:
            self.data.unboost(sym)

    # ========================================================== market data
    def _st(self, sym):
        return self.data.syms.get(sym) if self.data is not None and hasattr(self.data, "syms") else None

    def _book(self, sym, t):
        st = self._st(sym)
        bk = getattr(st, "book", None) if st is not None else None
        if bk is None:
            return None, "ORDER_BOOK_UNAVAILABLE"
        if bk.state != "SYNCED":
            return None, "ORDER_BOOK_NOT_SYNCED"
        last = bk.last_event_recv_ms if bk.last_event_recv_ms is not None else bk.synced_at_ms
        if last is None or last > t or t - last > self.x.book_max_age_ms:
            return None, "ORDER_BOOK_STALE"
        bids, asks = bk.levels()
        if not bids or not asks:
            return None, "ORDER_BOOK_EMPTY"
        return {"bids": bids, "asks": asks, "u": bk.last_u, "event_ms": bk.last_event_ms, "available_ms": last}, None

    def _quote(self, sym, t):
        st = self._st(sym)
        q = getattr(st, "bt", None) if st is not None else None
        if q is None or q["recv_ms"] > t or t - q["recv_ms"] > self.x.quote_max_age_ms:
            return None
        return q

    def trigger_price(self, sym, t):
        st = self._st(sym)
        if st is None:
            return None, None
        if self.x.trigger_price_source == "MARK_PRICE":
            m = getattr(st, "mark", None)
            if m is None or m["recv_ms"] > t or t - m["recv_ms"] > self.x.trigger_price_max_age_ms:
                return None, None
            return Decimal(str(m["mark"])), m
        lt = getattr(st, "last_trade", None)
        if lt is None or lt["recv_ms"] > t or t - lt["recv_ms"] > self.x.trigger_price_max_age_ms:
            return None, None
        return Decimal(str(lt["price"])), lt

    def _quality(self, sym, t):
        st = self._st(sym)
        if st is None:
            return None
        if hasattr(self.data, "health"):
            try:
                return self.data.health(st, t)["state"]
            except Exception:
                return None
        return getattr(st, "quality_state", None)

    def _market_problems(self, sym, t) -> tuple[list[str], dict | None]:
        """Everything a new simulated entry needs: synced fresh book, fresh bid/ask, fresh
        trigger price, acceptable data quality.  Never estimated, never synthesised."""
        probs = []
        bk, why = self._book(sym, t)
        if why:
            probs.append(why)
        if self._quote(sym, t) is None:
            probs.append("QUOTE_STALE")
        if self.trigger_price(sym, t)[0] is None:
            probs.append("TRIGGER_PRICE_UNAVAILABLE")
        q = self._quality(sym, t)
        if q not in QUALITY_OK:
            probs.append("DATA_QUALITY_BLOCK")
        return probs, bk

    # ============================================================ candidate
    def on_candidate(self, c, pol, t, data_ok=True):
        """Strategy candidate -> CREATED -> AWAITING_RISK_APPROVAL -> APPROVED -> SUBMITTED_SIMULATED.
        Returns (submitted, risk_decision or None, records).  Idempotent per candidate."""
        now = max(int(t), self.now)
        oid = sha("entry", self.run_id, c["signal_id"])
        if oid in self.orders:                         # reprocessing the same candidate
            o = self.orders[oid]
            return o["state"] not in ("REJECTED", "EXPIRED"), o.get("risk_decision"), []
        side = "BUY" if c["direction"] == "LONG" else "SELL"
        o = self._new_order(oid, "ENTRY", c["symbol"], c["direction"], side, now, candidate_id=c["signal_id"],
                            candidate=_slim_cand(c), strategy_id=c.get("owner_strategy"),
                            supporting_strategies=c.get("supporting_strategies"), decision_ms=int(t),
                            stop_price=c.get("stop_price"), target_r=c.get("target_r"), target_price=c.get("target_price"),
                            data_snapshot_id=c.get("data_snapshot_id"),
                            news_policy_snapshot_id=(pol or {}).get("news_policy_snapshot_id"),
                            news_policy_mode=(pol or {}).get("mode"), risk_approval_id=None, position_id=None)
        out = []
        gates = self.entry_gates(now, c["symbol"])
        if gates:
            self._to(o, "REJECTED", now, gates[0]["code"], gates)
            return False, None, self._flush(out)
        self._to(o, "AWAITING_RISK_APPROVAL", now)
        if self.exposure_excluding(c["symbol"], oid):
            self._to(o, "REJECTED", now, "DUPLICATE_EXPOSURE", "open position or working entry on this symbol")
            return False, None, self._flush(out)
        ok, dec, rout = self.risk.on_candidate(c, pol, now, data_ok=data_ok)
        out += rout
        return self._after_risk(o, c, pol, dec, ok, now, out)

    def on_approved(self, c, pol, dec, t):
        """Orchestrated path: the Orchestrator already obtained the Risk Manager's decision and forwards
        only APPROVE / APPROVE_REDUCED.  The decision is still validated here (fields, expiry, live
        reservation) and every check is repeated before the fill.  Idempotent per candidate."""
        now = max(int(t), self.now)
        oid = sha("entry", self.run_id, c["signal_id"])
        if oid in self.orders:
            o = self.orders[oid]
            return o["state"] not in ("REJECTED", "EXPIRED"), o.get("risk_decision"), []
        side = "BUY" if c["direction"] == "LONG" else "SELL"
        o = self._new_order(oid, "ENTRY", c["symbol"], c["direction"], side, now, candidate_id=c["signal_id"],
                            candidate=_slim_cand(c), strategy_id=c.get("owner_strategy"),
                            supporting_strategies=c.get("supporting_strategies"), decision_ms=int(t),
                            stop_price=c.get("stop_price"), target_r=c.get("target_r"), target_price=c.get("target_price"),
                            data_snapshot_id=c.get("data_snapshot_id"),
                            news_policy_snapshot_id=(pol or {}).get("news_policy_snapshot_id"),
                            news_policy_mode=(pol or {}).get("mode"), risk_approval_id=None, position_id=None,
                            via="ORCHESTRATOR")
        out = []

        def reject(code, detail=None):
            self._to(o, "REJECTED", now, code, detail)
            if self.risk is not None:
                out.extend(self.risk.release(c["signal_id"], now, "EXECUTION_" + code))
            return False, dec, self._flush(out)
        gates = self.entry_gates(now, c["symbol"])
        if gates:
            return reject(gates[0]["code"], gates)
        self._to(o, "AWAITING_RISK_APPROVAL", now)
        if self.exposure_excluding(c["symbol"], oid):
            return reject("DUPLICATE_EXPOSURE", "open position or working entry on this symbol")
        if not isinstance(dec, dict) or dec.get("signal_id") != c["signal_id"]:
            return reject("RISK_APPROVAL_INCOMPLETE", "decision missing or for another candidate")
        ok = dec.get("decision") in ("APPROVE", "APPROVE_REDUCED")
        if ok and self.risk.reservation(c["signal_id"]) is None:
            return reject("RISK_RESERVATION_MISSING")
        return self._after_risk(o, c, pol, dec, ok, now, out)

    def cancel_entries(self, sym, t, reason, detail=None) -> list[dict]:
        """Cancel working (unfilled) entry orders of a symbol.  Never touches positions or exits."""
        out = []
        now = max(int(t), self.now)
        for o in list(self.orders.values()):
            if o["kind"] == "ENTRY" and o["state"] in WORKING and (sym is None or o["symbol"] == sym):
                out += self._cancel(o, now, reason, detail)
        return self._flush(out)

    def _after_risk(self, o, c, pol, dec, ok, now, out):
        o["risk_approval_id"] = dec["record_id"]
        o["risk_decision"] = {k: dec.get(k) for k in ("record_id", "decision", "reason_codes", "quantity",
                                                       "max_quantity", "approval_valid_until_ms", "stop_price",
                                                       "planned_risk_usdt", "notional", "risk_mode", "limits")}
        if not ok:
            self._to(o, "REJECTED", now, "RISK_REJECTED", {"decision": dec["decision"], "reason_codes": dec["reason_codes"]})
            return False, dec, self._flush(out)
        incomplete = [k for k in ("max_quantity", "approval_valid_until_ms", "stop_price", "limits")
                      if dec.get(k) is None]
        if dec.get("stop_price") != c.get("stop_price") or not dec.get("quantity") or incomplete:
            self._to(o, "REJECTED", now, "RISK_APPROVAL_INCOMPLETE", {"missing": incomplete})
            out += self.risk.release(c["signal_id"], now, "EXECUTION_APPROVAL_INCOMPLETE")
            return False, dec, self._flush(out)
        if now > dec["approval_valid_until_ms"]:
            self._to(o, "REJECTED", now, "RISK_APPROVAL_EXPIRED")
            out += self.risk.release(c["signal_id"], now, "EXECUTION_APPROVAL_EXPIRED")
            return False, dec, self._flush(out)
        self._to(o, "APPROVED", now)
        q = float(dec["max_quantity"])
        o.update(requested_qty=q, max_qty=q, unfilled_qty=q, approval_valid_until_ms=dec["approval_valid_until_ms"])
        probs = []
        if now > c["valid_until_ms"]:
            probs.append("CANDIDATE_EXPIRED")
        if pol is None:
            probs.append("NEWS_POLICY_UNKNOWN")
        elif c["direction"] not in pol.get("allowed_directions", []):
            probs.append(NEWS_REASON.get(pol.get("mode"), "NEWS_DIRECTION_BLOCK"))
        if self.mode == "BINANCE_DEMO":
            q = self._quality(c["symbol"], now)
            if q not in QUALITY_OK:
                probs.append("DATA_QUALITY_BLOCK")
        elif self.mode != "CANDLE_APPROXIMATION":
            mp, _ = self._market_problems(c["symbol"], now)
            probs += mp
        if probs:
            self._to(o, "REJECTED", now, probs[0], probs)
            out += self.risk.release(c["signal_id"], now, "EXECUTION_" + probs[0])
            return False, dec, self._flush(out)
        if self.mode == "BINANCE_DEMO":
            return self.demo_submit(o, c, pol, dec, now, out)
        o["submit_ms"] = now
        o["arrival_ms"] = now + self.latency
        o["attempts"] = 0
        self._to(o, "SUBMITTED_SIMULATED", now, detail="simulated order (paper); nothing is sent to any exchange")
        return True, dec, self._flush(out)

    def exposure_excluding(self, sym, oid) -> bool:
        if self._pos_for(sym) is not None:
            return True
        return any(o["symbol"] == sym and o["kind"] == "ENTRY" and o["state"] not in TERMINAL and o["order_id"] != oid
                   for o in self.orders.values())

    # ================================================================ policy
    def on_policy(self, sym, pol, t) -> list[dict]:
        """New news policy: cancel unfilled entries that are no longer allowed.  Open positions
        are never closed, reversed or resized because of news; their exits stay as they are."""
        out = []
        now = max(int(t), self.now)
        for o in list(self.orders.values()):
            if o["symbol"] == sym and o["kind"] == "ENTRY" and o["state"] in WORKING and \
                    o["direction"] not in pol["allowed_directions"]:
                out += self._cancel(o, now, NEWS_REASON.get(pol["mode"], "NEWS_DIRECTION_BLOCK"),
                                    {"policy_mode": pol["mode"], "snapshot_id": pol.get("news_policy_snapshot_id")})
        p = self._pos_for(sym)
        if p is not None and pol["mode"] != "NORMAL":
            out += self._emit("position_event", {
                "record_id": sha("pnews", p["position_id"], pol.get("news_policy_snapshot_id"), pol["mode"]),
                "symbol": sym, "at_ms": now, "ref_id": p["position_id"], "position_id": p["position_id"],
                "event": "NEWS_POLICY_CHANGED", "policy_mode": pol["mode"],
                "note": "no automatic close, reversal or resize; protective stop and target stay active"})
        return self._flush(out)

    # ================================================================ cancel
    def _cancel(self, o, t, reason, detail=None) -> list[dict]:
        if o["state"] not in WORKING:
            return []
        if o["state"] == "SUBMITTED_EXCHANGE":
            return self.demo_cancel(o, t, reason, detail)
        if o["state"] == "APPROVED":
            self._to(o, "REJECTED", t, reason, detail)
            if o["kind"] == "ENTRY" and self.risk is not None:
                return self.risk.release(o["candidate_id"], t, "EXECUTION_" + reason)
            return []
        self._to(o, "CANCEL_PENDING", t, reason, detail)
        o["cancel_confirm_ms"] = t + self.latency
        return []

    def _confirm_cancel(self, o, t) -> list[dict]:
        self._to(o, "CANCELED", t, o.get("reason"), o.get("reason_detail"))
        o["unfilled_qty"] = max(0.0, o["max_qty"] - o["filled_qty"])
        out = []
        if o["kind"] == "ENTRY" and self.risk is not None:
            # the reservation of the unfilled remainder is released only now, after the confirmation
            out += self.risk.release(o["candidate_id"], t, "ENTRY_REMAINDER_CANCELED:" + str(o.get("reason")))
        return out

    # ============================================================ time hooks
    def before(self, t) -> list[dict]:
        """Run BEFORE the Data Agent applies a record received at t: everything due strictly
        before t is processed with the market state as of its due time."""
        return self._step(t, strict=True)

    def after(self, t) -> list[dict]:
        """Run after a record at t (and after the strategy): due items at t, trigger monitoring,
        follow-up fills on new book updates, data checks, expiry, controls."""
        return self._step(t, strict=False)

    def tick(self, t) -> list[dict]:
        return self._step(t, strict=False)

    def _step(self, t, strict) -> list[dict]:
        t = int(t)
        if self.mode == "CANDLE_APPROXIMATION":
            self.now = max(self.now, t)
            return self._flush(self._poll_controls(t))
        if self.mode == "BINANCE_DEMO":                 # nothing simulated: state comes from Binance Demo
            self.now = max(self.now, t)
            if strict:
                return []
            return self._flush(self._poll_controls(t) + self.demo_sync(t))
        out = []
        while True:                                   # due items in time order
            due = self._next_due(t, strict)
            if due is None:
                break
            at, kind, o = due
            self.now = max(self.now, at)
            if kind == "cancel":
                out += self._confirm_cancel(o, at)
            elif kind == "entry":
                out += self._entry_attempt(o, at)
            else:
                out += self._exit_attempt(o, at)
        self.now = max(self.now, t)                   # (strict: the record at t is not applied yet)
        if not strict:
            out += self._poll_controls(t)
            out += self._monitor(t)
            out += self._working(t)
        return self._flush(out)

    def _next_due(self, t, strict):
        best = None
        for o in self.orders.values():
            st = o["state"]
            cand = None
            if st == "CANCEL_PENDING" and o.get("cancel_confirm_ms") is not None:
                cand = (o["cancel_confirm_ms"], "cancel", o)
            elif o["kind"] == "ENTRY" and st == "SUBMITTED_SIMULATED" and o.get("attempts") == 0:
                cand = (o["arrival_ms"], "entry", o)
            elif o["kind"] != "ENTRY" and st in ("SUBMITTED_SIMULATED", "PARTIALLY_FILLED") and \
                    o.get("triggered_ms") is not None and o.get("exit_attempts", 0) == 0:
                cand = (o["arrival_ms"], "exit", o)
            if cand is None or (cand[0] >= t if strict else cand[0] > t):
                continue
            if best is None or cand[0] < best[0] or (cand[0] == best[0] and cand[2]["order_id"] < best[2]["order_id"]):
                best = cand
        return best

    # ================================================================ entry
    def _entry_attempt(self, o, t) -> list[dict]:
        o["attempts"] = o.get("attempts", 0) + 1
        first = o["filled_qty"] <= 0
        if o.get("first_attempt_ms") is None:
            o["first_attempt_ms"] = t
        self._dirty(o)
        c = o["candidate"]
        sid = o["candidate_id"]
        out = []

        def stop(code, detail=None):
            if o["state"] == "SUBMITTED_SIMULATED" and first and o["attempts"] == 1:
                self._to(o, "EXPIRED" if code in ("CANDIDATE_EXPIRED", "RISK_APPROVAL_EXPIRED") else "REJECTED",
                         t, code, detail)
                return self.risk.release(sid, t, "EXECUTION_" + code) if self.risk is not None else []
            return self._cancel(o, t, code, detail)

        gates = self.entry_gates(t, o["symbol"])
        if gates:
            return stop(gates[0]["code"], gates)
        if t > c["valid_until_ms"]:
            return stop("CANDIDATE_EXPIRED")
        if t > o["approval_valid_until_ms"]:
            return stop("RISK_APPROVAL_EXPIRED")
        res = self.risk.reservation(sid)
        if res is None or res["qty"] <= 0:
            return stop("RISK_RESERVATION_MISSING")
        pol = self.strategy.current_policy(o["symbol"], t) if self.strategy is not None else None
        if pol is None:
            return stop("NEWS_POLICY_UNKNOWN")
        if o["direction"] not in pol["allowed_directions"]:
            return stop(NEWS_REASON.get(pol["mode"], "NEWS_DIRECTION_BLOCK"), {"policy_mode": pol["mode"]})
        probs, bk = self._market_problems(o["symbol"], t)
        if probs:
            return stop(probs[0], probs)
        if not first and bk["u"] == o.get("last_book_u"):
            return []                                   # same book update: never filled twice
        levels = bk["asks"] if o["side"] == "BUY" else bk["bids"]
        if o.get("ref_touch") is None:
            o["ref_touch"] = str(levels[0][0])
            o["ref_book_u"] = bk["u"]
            sgn = Decimal(1) if o["side"] == "BUY" else Decimal(-1)
            o["limit_price"] = str(Decimal(o["ref_touch"]) * (1 + sgn * dq(self.x.max_entry_slippage_bps) / 10000))
        limit = Decimal(o["limit_price"])
        want = dq(_fmt(o["max_qty"])) - dq(_fmt(o["filled_qty"]))
        want = min(want, dq(_fmt(res["qty"])))          # never above what the Risk Manager still reserves
        parts, stopped = walk(levels, want, limit, o["side"], self.ledger, o["symbol"])
        if not parts:
            o["last_book_u"] = bk["u"]
            return self._after_no_fill(o, t, "MAX_SLIPPAGE_REACHED" if stopped == "LIMIT" else "INSUFFICIENT_LIQUIDITY")
        px = vwap(parts)
        sp = self.strategy.prefill_problems(c, float(px), t, "ORDER_BOOK", pol) if self.strategy is not None else []
        if sp:
            return stop("STRATEGY_PREFILL_REJECT", sp)
        if first:
            ok, rdec, rout = self.risk.pre_fill(c, float(px), t, pol)
            out += rout
            o["risk_prefill_decision_id"] = rdec["record_id"]
            if not ok:
                # the Risk Manager already released the reservation (pre_fill rejection)
                self._to(o, "REJECTED", t, "RISK_PREFILL_REJECT",
                         {"decision": rdec["decision"], "reason_codes": rdec["reason_codes"]})
                return out
            q2 = dq(_fmt(rdec["quantity"]))
            if q2 < dq(_fmt(o["max_qty"])):
                o["max_qty"] = float(q2)                # re-sized at the real price: never larger
            want = min(want, q2)
            parts, stopped = walk(levels, want, limit, o["side"], self.ledger, o["symbol"])
            if not parts:
                return out + self._after_no_fill(o, t, "MAX_SLIPPAGE_REACHED" if stopped == "LIMIT"
                                                 else "INSUFFICIENT_LIQUIDITY")
        else:
            rb = self.risk.entry_block_reasons(t)
            if rb:
                return out + self._cancel(o, t, "RISK_HALT", rb)
        out += self._apply_entry_fill(o, parts, bk, t)
        rem = dq(_fmt(o["max_qty"])) - dq(_fmt(o["filled_qty"]))
        if rem > 0:
            o["remainder_reason"] = "MAX_SLIPPAGE_REACHED" if stopped == "LIMIT" else "INSUFFICIENT_LIQUIDITY"
            if self.x.entry_remainder == "CANCEL":
                out += self._cancel(o, t, o["remainder_reason"])
        return out

    def _after_no_fill(self, o, t, why) -> list[dict]:
        """Nothing fillable within the slippage cap / unused liquidity: no worse price is invented."""
        o["remainder_reason"] = why
        self._dirty(o)
        if self.x.entry_remainder == "CANCEL" or t - o["first_attempt_ms"] >= self.x.entry_fill_window_ms:
            return self._cancel(o, t, why)
        return []

    def _working(self, t) -> list[dict]:
        """Follow-up sweeps for unfilled remainders (each on a NEW book update), fill window,
        validity and data checks for working entries; follow-up exit fills."""
        out = []
        for o in sorted(self.orders.values(), key=lambda x: x["order_id"]):
            if o["kind"] == "ENTRY" and o["state"] in ("SUBMITTED_SIMULATED", "PARTIALLY_FILLED") and o.get("attempts", 0) > 0:
                if t - o["first_attempt_ms"] >= self.x.entry_fill_window_ms:
                    out += self._cancel(o, t, o.get("remainder_reason") or "ENTRY_FILL_WINDOW_ENDED")
                    continue
                if t > o["candidate"]["valid_until_ms"]:
                    out += self._cancel(o, t, "CANDIDATE_EXPIRED")
                    continue
                probs, bk = self._market_problems(o["symbol"], t)
                if probs:
                    out += self._cancel(o, t, probs[0], probs)
                    continue
                if bk["u"] != o.get("last_book_u"):
                    out += self._entry_attempt(o, t)
            elif o["kind"] != "ENTRY" and o["state"] in ("SUBMITTED_SIMULATED", "PARTIALLY_FILLED") and \
                    o.get("triggered_ms") is not None and o.get("exit_attempts", 0) > 0:
                out += self._exit_attempt(o, t)
        return out

    def _fill_rec(self, o, parts, bk, t, qty, px, fee, idx) -> dict:
        bb, ba = bk["bids"][0][0], bk["asks"][0][0]
        mid = (bb + ba) / 2
        touch = ba if o["side"] == "BUY" else bb
        sgn = 1 if o["side"] == "BUY" else -1
        ref = Decimal(o["ref_touch"]) if o.get("ref_touch") else touch
        fid = sha("fill", o["order_id"], bk["u"], idx)
        rec = {"record_id": fid, "fill_id": fid, "order_id": o["order_id"], "order_kind": o["kind"],
               "candidate_id": o.get("candidate_id"), "position_id": o.get("position_id"),
               "risk_approval_id": o.get("risk_approval_id"), "strategy_id": o.get("strategy_id"),
               "symbol": o["symbol"], "direction": o["direction"], "side": o["side"], "at_ms": t, "at_utc": DC.iso(t),
               "ref_id": o["order_id"], "qty": float(qty), "price": float(px),
               "levels": [{"price": float(p), "qty": float(q), "level_qty_seen": float(lq)} for p, q, lq in parts],
               "liquidity": "TAKER", "fee_rate": self.x.taker_fee_rate, "fee_usdt": float(fee),
               "best_bid": float(bb), "best_ask": float(ba), "mid": float(mid),
               "spread_bps": float((ba - bb) / mid * 10000), "half_spread_cost_bps": float(abs(touch - mid) / mid * 10000),
               "slippage_bps_vs_touch": float(sgn * (px - touch) / touch * 10000),
               "slippage_bps_vs_order_ref": float(sgn * (px - ref) / ref * 10000),
               "book_update_id": bk["u"], "data_event_time_ms": bk["event_ms"], "data_available_at_ms": bk["available_ms"],
               "order_submit_ms": o.get("submit_ms"), "order_arrival_ms": o.get("arrival_ms"),
               "latency_assumption_ms": self.latency, "fill_model": "ORDER_BOOK_WALK_TAKER",
               "note": "simulated fill against the bot's local order book; not an exchange execution"}
        o["data_used"].append({"book_update_id": bk["u"], "event_time_ms": bk["event_ms"],
                               "available_at_ms": bk["available_ms"], "used_at_ms": t})
        return rec

    def _apply_entry_fill(self, o, parts, bk, t) -> list[dict]:
        qty = sum((p[1] for p in parts), ZERO)
        px = vwap(parts)
        fee = qty * px * dq(self.x.taker_fee_rate)
        for p, q, lq in parts:
            self.ledger.consume(o["symbol"], "ask" if o["side"] == "BUY" else "bid", p, lq, q)
        pos = self._pos_for(o["symbol"])
        new_pos = pos is None
        if new_pos:
            pid = sha("pos", o["order_id"])
            o["position_id"] = pid
            pos = {"position_id": pid, "run_id": self.run_id, "symbol": o["symbol"], "direction": o["direction"],
                   "side": 1 if o["direction"] == "LONG" else -1, "state": "OPEN", "qty": 0.0, "entry_qty": 0.0,
                   "avg_entry": None, "stop": o["stop_price"], "initial_stop": o["stop_price"], "stop_source": "INITIAL",
                   "target": None, "target_r": o.get("target_r"),
                   "target_price_fixed": o.get("target_price"),
                   "target_formula": (f"fixed price from the strategy ({o.get('target_price')})" if o.get("target_price")
                                      is not None else "long: avg + R*(avg-stop); short: avg - R*(stop-avg); R = strategy "
                                      f"target_r ({o.get('target_r')}), from the current simulated average fill"
                                      if o.get("target_r") else "no target (exit by stop or strategy signal)"),
                   "trigger_source": self.x.trigger_price_source, "entry_order_id": o["order_id"],
                   "candidate_id": o["candidate_id"], "risk_approval_id": o["risk_approval_id"],
                   "strategy_id": o.get("strategy_id"), "max_qty_approved": o["max_qty"], "opened_ms": t,
                   "closed_ms": None, "exit_qty": 0.0, "avg_exit": None, "entry_fees": 0.0, "exit_fees": 0.0,
                   "gross_realized": 0.0, "qty_history": [], "funding_expected": [], "mark_seen_ms": None,
                   "exit_reason": None, "stop_order_id": None, "target_order_id": None, "exit_order_id": None,
                   "execution_mode": self.mode, "test_fixture": self.mode == "TEST_FIXTURE",
                   "entry_fill_ids": [], "exit_fill_ids": [], "gap": None}
            self.positions[pid] = pos
        rec = self._fill_rec(o, parts, bk, t, qty, px, fee, len(o["fill_ids"]))
        rec["position_id"] = pos["position_id"]
        self.fills[rec["fill_id"]] = rec
        out = self._emit("fill", rec)
        tot = dq(_fmt(o["filled_qty"])) + qty
        o["avg_fill_price"] = float(((dq(_fmt(o["avg_fill_price"] or 0)) * dq(_fmt(o["filled_qty"]))) + px * qty) / tot)
        o["filled_qty"] = float(tot)
        o["unfilled_qty"] = max(0.0, o["max_qty"] - o["filled_qty"])
        o["fees_usdt"] += float(fee)
        o["fill_ids"].append(rec["fill_id"])
        o["last_book_u"] = bk["u"]
        # position: only the actually filled quantity
        pq = dq(_fmt(pos["qty"]))
        avg = (dq(_fmt(pos["avg_entry"] or 0)) * pq + px * qty) / (pq + qty)
        pos["qty"] = float(pq + qty)
        pos["entry_qty"] = pos["qty"]
        pos["avg_entry"] = float(avg)
        pos["entry_fees"] += float(fee)
        pos["entry_fill_ids"].append(rec["fill_id"])
        pos["qty_history"].append([t, pos["qty"]])
        stop = Decimal(str(pos["stop"]))
        if pos.get("target_price_fixed") is not None:
            pos["target"] = float(pos["target_price_fixed"])
        elif pos.get("target_r"):
            r = Decimal(str(pos["target_r"]))
            pos["target"] = float(avg + r * (avg - stop) if pos["side"] == 1 else avg - r * (stop - avg))
        else:
            pos["target"] = None
        _level_log(pos, t, "ENTRY_FILL")             # bookkeeping only (charts): which levels were active when
        if pos["qty"] > pos["max_qty_approved"] + 1e-12:  # invariant (cannot happen by construction)
            self.inconsistent.append(f"position {pos['position_id']} above approved quantity")
        remaining = o["max_qty"] - o["filled_qty"] > 1e-12
        self._to(o, "PARTIALLY_FILLED" if remaining else "FILLED", t)
        out += self._exits_for(pos, t)               # protection attached in the same step
        self._observe_funding(pos, t)
        self._dirty(o, pos)
        out += self._emit("position_event", {"record_id": sha("pfill", pos["position_id"], rec["fill_id"]),
                                             "symbol": pos["symbol"], "at_ms": t, "ref_id": pos["position_id"],
                                             "position_id": pos["position_id"],
                                             "event": "OPENED" if new_pos else "INCREASED",
                                             "position": _slim_pos(pos)})
        if self.risk is not None:
            out += self.risk.on_fill(o["candidate_id"], float(qty), float(px), t, partial=remaining, fee_usdt=float(fee))
        return out

    # ================================================================ exits
    def _exits_for(self, pos, t) -> list[dict]:
        """Create (first fill) or resize (later fills) the reduce-only stop and target."""
        out = []
        exit_side = "SELL" if pos["side"] == 1 else "BUY"
        for kind, key, price in (("STOP", "stop_order_id", pos["stop"]), ("TARGET", "target_order_id", pos["target"])):
            if price is None:
                continue
            oid = pos[key]
            if oid is None:
                oid = sha(kind.lower(), pos["position_id"])
                pos[key] = oid
                o = self._new_order(oid, kind, pos["symbol"], pos["direction"], exit_side, t,
                                    position_id=pos["position_id"], candidate_id=pos["candidate_id"],
                                    risk_approval_id=pos["risk_approval_id"], strategy_id=pos["strategy_id"],
                                    oco_group=pos["position_id"], trigger_source=pos["trigger_source"],
                                    trigger_price=price, stop_price=pos["stop"], target_price=pos["target"],
                                    requested_qty=pos["qty"], max_qty=pos["qty"], unfilled_qty=pos["qty"],
                                    triggered_ms=None, exit_attempts=0)
                self._to(o, "SUBMITTED_SIMULATED", t, detail="simulated reduce-only trigger order (armed)")
            else:
                o = self.orders[oid]
                if o["state"] == "SUBMITTED_SIMULATED" and o.get("triggered_ms") is None:
                    o.update(requested_qty=pos["qty"], max_qty=pos["qty"], unfilled_qty=pos["qty"],
                             trigger_price=price, target_price=pos["target"])
                    self._dirty(o)
                    out += self._emit("order_event", {"record_id": sha("resize", oid, pos["qty"], price),
                                                      "symbol": pos["symbol"], "at_ms": t, "ref_id": oid,
                                                      "order_id": oid, "order_kind": kind, "from_state": o["state"],
                                                      "to_state": o["state"], "accepted": True, "reason": "RESIZED",
                                                      "order": _slim_order(o)})
        return out

    def _monitor(self, t) -> list[dict]:
        out = []
        for pos in sorted(self.positions.values(), key=lambda p: p["position_id"]):
            if pos["state"] != "OPEN":
                continue
            self._observe_funding(pos, t)
            px, _src = self.trigger_price(pos["symbol"], t)
            pid = pos["position_id"]
            if px is None:
                if pid not in self.monitor_down:
                    self.monitor_down[pid] = {"position_id": pid, "symbol": pos["symbol"], "since_ms": t,
                                              "source": pos["trigger_source"]}
                    out += self._emit("warning", {"record_id": sha("mon", pid, t), "symbol": pos["symbol"], "at_ms": t,
                                                  "code": "EXIT_MONITOR_UNAVAILABLE", "ref_id": pid,
                                                  "detail": f"{pos['trigger_source']} missing/stale: the position "
                                                            "stays OPEN (not shown closed); new entries stopped"})
                continue
            if pid in self.monitor_down:
                ep = self.monitor_down.pop(pid)
                out += self._emit("warning", {"record_id": sha("monok", pid, t), "symbol": pos["symbol"], "at_ms": t,
                                              "code": "EXIT_MONITOR_RESTORED", "ref_id": pid,
                                              "detail": {"down_since_ms": ep["since_ms"]}})
            stop = Decimal(str(pos["stop"]))
            tgt = None if pos["target"] is None else Decimal(str(pos["target"]))
            if pos["side"] == 1:
                hit_stop, hit_tgt = px <= stop, tgt is not None and px >= tgt
            else:
                hit_stop, hit_tgt = px >= stop, tgt is not None and px <= tgt
            if hit_stop:                               # stop has priority if both conditions hold
                out += self._trigger(pos, self.orders[pos["stop_order_id"]], t, px, "STOP_TRIGGERED")
            elif hit_tgt:
                out += self._trigger(pos, self.orders[pos["target_order_id"]], t, px, "TARGET_TRIGGERED")
        return out

    def _trigger(self, pos, o, t, px, why) -> list[dict]:
        """OCO-like: the triggered exit becomes a simulated market order; the other exit is
        cancelled in the same step, so the position can never be closed twice or reversed."""
        sib = self.orders.get(pos["target_order_id"] if o["kind"] == "STOP" else pos["stop_order_id"])
        o.update(triggered_ms=t, trigger_value=float(px), arrival_ms=t + self.latency, exit_attempts=0,
                 requested_qty=pos["qty"], max_qty=pos["qty"], unfilled_qty=pos["qty"])
        self._dirty(o)
        out = self._emit("order_event", {"record_id": sha("trig", o["order_id"]), "symbol": pos["symbol"], "at_ms": t,
                                         "ref_id": o["order_id"], "order_id": o["order_id"], "order_kind": o["kind"],
                                         "from_state": o["state"], "to_state": o["state"], "accepted": True,
                                         "reason": why, "trigger_source": pos["trigger_source"],
                                         "trigger_value": float(px), "trigger_level": o["trigger_price"],
                                         "note": "trigger price is NOT the fill price; fill comes from the book"})
        if sib is not None and sib["state"] == "SUBMITTED_SIMULATED":
            self._to(sib, "CANCEL_PENDING", t, "OCO_SIBLING_TRIGGERED")
            self._to(sib, "CANCELED", t, "OCO_SIBLING_TRIGGERED")
        pos["state"] = "CLOSE_PENDING"
        pos["exit_order_id"] = o["order_id"]
        pos["exit_reason"] = "TRAILING_STOP" if o["kind"] == "STOP" and pos.get("stop_source") == "TRAILING_STOP" \
            else o["kind"]
        self._dirty(p=pos)
        out += self._emit("position_event", {"record_id": sha("pcp", pos["position_id"]), "symbol": pos["symbol"],
                                             "at_ms": t, "ref_id": pos["position_id"], "position_id": pos["position_id"],
                                             "event": "CLOSE_PENDING", "position": _slim_pos(pos)})
        eo = self.orders.get(pos["entry_order_id"])
        if eo is not None and eo["state"] in WORKING:
            out += self._cancel(eo, t, "POSITION_EXIT_TRIGGERED")
        return out

    # ------------------------------------------------- strategy-driven management
    def manual_close(self, position_id, t, by, note="") -> tuple[bool, str, list[dict]]:
        """Operator request from the UI: close the WHOLE simulated position with a simulated
        reduce-only market order.  PAPER only - nothing is sent to Binance.  Same exit path as a
        strategy exit (stop/target cancelled in the same step, fill from the local order book after
        the simulated latency, or CLOSE_PENDING while no valid book exists - no invented price).
        Kill-switch and risk locks never block it (they only block NEW entries)."""
        if self.mode not in ("BINANCE_DEMO", "PAPER_REALTIME", "HISTORICAL_REPLAY", "TEST_FIXTURE", "CANDLE_APPROXIMATION"):
            return False, "MODE_NOT_SUPPORTED", []
        pos = self.positions.get(position_id)
        if pos is None:
            return False, "POSITION_NOT_FOUND", []
        if pos["state"] == "CLOSE_PENDING":
            return False, "ALREADY_CLOSING", []
        if pos["state"] != "OPEN" or pos["qty"] <= 0:
            return False, "POSITION_NOT_OPEN", []
        now = max(int(t), self.now)
        qty0 = pos["qty"]
        out = self.close_position(pos["symbol"], now, "MANUAL_CLOSE", None, manual={"by": by, "note": note})
        if pos["state"] != "CLOSE_PENDING":
            return False, "CLOSE_NOT_ACCEPTED", out
        out += self._flush(self._emit("manual_close", {
            "record_id": sha("mclose", pos["position_id"], "req", now), "symbol": pos["symbol"], "at_ms": now,
            "at_utc": DC.iso(now), "ref_id": pos["position_id"], "position_id": pos["position_id"],
            "strategy_id": pos.get("strategy_id"), "direction": pos["direction"], "mode": self.mode,
            "status": "REQUESTED", "requested_ms": now, "requested_qty": qty0, "exit_order_id": pos["exit_order_id"],
            "by": by, "note": note, "exit_reason": "MANUAL_CLOSE",
            "info": ("Binance Demo'ya reduce-only piyasa kapatma emri gönderildi (gerçek para değildir)"
                     if self.mode == "BINANCE_DEMO" else
                     "simulated reduce-only market close of the remaining quantity; nothing is sent to Binance")}))
        return True, "CLOSE_REQUESTED", out

    def _manual_result(self, pos, t, status, pnl=None) -> list[dict]:
        """Result record of a manual close: fills of the manual exit order, fees, slippage vs the touch."""
        o = self.orders.get(pos.get("exit_order_id")) or {}
        fl = [self.fills[i] for i in o.get("fill_ids", []) if i in self.fills]
        qty = sum(x["qty"] for x in fl)
        fee = sum(x["fee_usdt"] for x in fl)
        slip = sum(x["qty"] * abs(x["price"] - (x["best_bid"] if x["side"] == "SELL" else x["best_ask"]))
                   for x in fl if x.get("best_bid") is not None and x.get("best_ask") is not None)
        avg = sum(x["qty"] * x["price"] for x in fl) / qty if qty else None
        mc = pos.get("manual_close") or {}
        return self._emit("manual_close", {
            "record_id": sha("mclose", pos["position_id"], status, t), "symbol": pos["symbol"], "at_ms": t,
            "at_utc": DC.iso(t), "ref_id": pos["position_id"], "position_id": pos["position_id"],
            "strategy_id": pos.get("strategy_id"), "direction": pos["direction"], "mode": self.mode,
            "status": status, "requested_ms": mc.get("requested_ms"), "closed_ms": pos.get("closed_ms"),
            "exit_order_id": o.get("order_id"), "fill_ids": [x["fill_id"] for x in fl], "filled_qty": qty,
            "avg_exit_price": avg, "exit_fees_usdt": fee, "slippage_vs_touch_usdt": slip,
            "remaining_qty": pos["qty"], "by": mc.get("by"), "note": mc.get("note"), "exit_reason": "MANUAL_CLOSE",
            "pnl": pnl, "error": None})

    def close_position(self, sym, t, reason, strategy_id=None, manual=None) -> list[dict]:
        """Strategy exit request: a simulated reduce-only market close of the WHOLE position.
        Only the strategy that owns the position may request it.  Stop and target are cancelled
        in the same step (no double close); the fill comes from the book (or the labelled candle
        assumption), never from a price chosen by the strategy."""
        now = max(int(t), self.now)
        pos = self._pos_for(sym)
        if pos is None or pos["state"] != "OPEN" or pos["qty"] <= 0:
            return []
        if strategy_id is not None and pos.get("strategy_id") != strategy_id:
            return self._flush([self._warning_rec("STRATEGY_EXIT_REFUSED", pos["position_id"], now,
                                                  f"{strategy_id} does not own this position", sym)])
        if self.mode == "BINANCE_DEMO":
            return self.demo_close(pos, now, reason, manual)
        oid = sha("sexit", pos["position_id"], now)
        o = self._new_order(oid, "EXIT", sym, pos["direction"], "SELL" if pos["side"] == 1 else "BUY", now,
                            order_type="SIMULATED_MARKET_CLOSE", position_id=pos["position_id"],
                            candidate_id=pos["candidate_id"], risk_approval_id=pos["risk_approval_id"],
                            strategy_id=pos["strategy_id"], trigger_source=None, trigger_price=None,
                            stop_price=pos["stop"], target_price=pos["target"], requested_qty=pos["qty"],
                            max_qty=pos["qty"], unfilled_qty=pos["qty"], exit_attempts=0, strategy_reason=reason)
        if manual is not None:
            o.update(manual_request=manual)
        self._to(o, "SUBMITTED_SIMULATED", now, detail=(f"manual close by {manual['by']}" if manual is not None
                                                         else f"strategy exit: {reason}"))
        o.update(triggered_ms=now, trigger_value=None, arrival_ms=now + self.latency)
        for key in ("stop_order_id", "target_order_id"):
            x = self.orders.get(pos[key])
            if x is not None and x["state"] == "SUBMITTED_SIMULATED" and x.get("triggered_ms") is None:
                why = "MANUAL_CLOSE" if manual is not None else "STRATEGY_EXIT"
                self._to(x, "CANCEL_PENDING", now, why)
                self._to(x, "CANCELED", now, why)
        pos["state"], pos["exit_order_id"] = "CLOSE_PENDING", oid
        pos["exit_reason"] = "MANUAL_CLOSE" if manual is not None else f"STRATEGY_EXIT:{reason}"
        if manual is not None:
            pos["manual_close"] = {**manual, "requested_ms": now}
        self._dirty(o, pos)
        out = self._emit("position_event", {"record_id": sha("psexit", pos["position_id"], now), "symbol": sym,
                                            "at_ms": now, "ref_id": pos["position_id"], "position_id": pos["position_id"],
                                            "event": "MANUAL_CLOSE_REQUESTED" if manual is not None
                                            else "STRATEGY_EXIT_REQUESTED", "reason": reason, "manual": manual,
                                            "position": _slim_pos(pos)})
        eo = self.orders.get(pos["entry_order_id"])
        if eo is not None and eo["state"] in WORKING:
            out += self._cancel(eo, now, "POSITION_EXIT_TRIGGERED")
        return self._flush(out)

    def update_stop(self, sym, new_stop, t, strategy_id=None, source=None, trail_state=None) -> list[dict]:
        """Stop tightening - from the owning strategy (strategy_id) or the common Risk Manager trailing
        stop (source="TRAILING_STOP", applied through the PAPER stop adapter): accepted only in the
        position's favour (risk can never be widened); the Risk Manager is informed, its reservation is kept."""
        now = max(int(t), self.now)
        pos = self._pos_for(sym)
        if pos is None or pos["state"] != "OPEN":
            return []
        if strategy_id is not None and pos.get("strategy_id") != strategy_id:
            return []
        new_stop = float(new_stop)
        better = new_stop > pos["stop"] if pos["side"] == 1 else new_stop < pos["stop"]
        if not better:
            return self._flush([self._warning_rec("STOP_UPDATE_REFUSED", pos["position_id"], now,
                                                  f"{new_stop} would widen risk (current {pos['stop']})", sym)])
        if self.mode == "BINANCE_DEMO":                 # applied only after Binance Demo confirms the new stop
            res = self.demo_stop(pos, new_stop, now, source or ("STRATEGY:" + str(strategy_id)))
            return self._flush(self._emit("position_event", {
                "record_id": sha("pstopsent", pos["position_id"], now, new_stop), "symbol": sym, "at_ms": now,
                "ref_id": pos["position_id"], "position_id": pos["position_id"], "event": "STOP_UPDATE_SENT",
                "requested_stop": new_stop, "current_stop": pos["stop"], "strategy_id": strategy_id,
                "status": res["status"], "blockers": res.get("blockers"),
                "note": "Binance Demo doğrulaması bekleniyor; stop henüz DEĞİŞMEDİ"}))
        old = pos["stop"]
        pos["stop"] = new_stop
        pos["stop_source"] = source or ("STRATEGY:" + strategy_id if strategy_id else "STOP_UPDATE")
        if trail_state is not None:
            pos["trail"] = trail_state
        _level_log(pos, now, source or "STOP_UPDATED")
        so = self.orders.get(pos["stop_order_id"])
        if so is not None and so["state"] == "SUBMITTED_SIMULATED" and so.get("triggered_ms") is None:
            so["trigger_price"], so["stop_price"] = new_stop, new_stop
            self._dirty(so)
        if self.risk is not None:
            self.risk.stop_change(sym, new_stop, now)
        self._dirty(p=pos)
        return self._flush(self._emit("position_event", {
            "record_id": sha("pstop", pos["position_id"], now, new_stop), "symbol": sym, "at_ms": now,
            "ref_id": pos["position_id"], "position_id": pos["position_id"], "event": "STOP_UPDATED",
            "old_stop": old, "new_stop": new_stop, "strategy_id": strategy_id, "source": pos["stop_source"],
            "trail_update": (trail_state or {}).get("updates", [None])[-1] if trail_state else None,
            "note": "trailing stop in the position's favour; risk reservation unchanged"}))

    def set_trail_state(self, position_id, state, t) -> list[dict]:
        """Persist the common trailing-stop state of a position (restart continues from it)."""
        pos = self.positions.get(position_id)
        if pos is None:
            return []
        pos["trail"] = state
        self._dirty(p=pos)
        return []

    def _exit_attempt(self, o, t) -> list[dict]:
        pos = self.positions[o["position_id"]]
        o["exit_attempts"] = o.get("exit_attempts", 0) + 1
        self._dirty(o)
        bk, why = self._book(o["symbol"], t)
        if why:
            if o["order_id"] not in self.exit_wait:
                self.exit_wait[o["order_id"]] = {"order_id": o["order_id"], "symbol": o["symbol"], "since_ms": t,
                                                 "reason": why}
                return [self._warning_rec("EXIT_WAITING_FOR_VALID_BOOK", o["order_id"], t,
                                          f"{why}: exit not filled from an estimated price; position stays "
                                          "CLOSE_PENDING; new entries stopped", o["symbol"])]
            return []
        if bk["u"] == o.get("last_book_u"):
            return []
        self.exit_wait.pop(o["order_id"], None)
        levels = bk["bids"] if o["side"] == "SELL" else bk["asks"]
        left = min(dq(_fmt(o["max_qty"])) - dq(_fmt(o["filled_qty"])), dq(_fmt(pos["qty"])))   # reduce-only
        if left <= 0:
            return []
        parts, _ = walk(levels, left, None, o["side"], self.ledger, o["symbol"])
        o["last_book_u"] = bk["u"]
        if not parts:
            return []
        qty = sum((p[1] for p in parts), ZERO)
        px = vwap(parts)
        fee = qty * px * dq(self.x.taker_fee_rate)
        for p, q, lq in parts:
            self.ledger.consume(o["symbol"], "ask" if o["side"] == "BUY" else "bid", p, lq, q)
        rec = self._fill_rec(o, parts, bk, t, qty, px, fee, len(o["fill_ids"]))
        if o.get("trigger_price") is not None:
            lvl = Decimal(str(o["trigger_price"]))
            rec["trigger_level"] = float(lvl)
            rec["vs_trigger_level_bps"] = float((px - lvl) / lvl * 10000) * (1 if pos["side"] == 1 else -1)
        else:                                          # strategy exit: a market close, no trigger level
            rec["trigger_level"], rec["vs_trigger_level_bps"] = None, None
        self.fills[rec["fill_id"]] = rec
        out = self._emit("fill", rec)
        tot = dq(_fmt(o["filled_qty"])) + qty
        o["avg_fill_price"] = float(((dq(_fmt(o["avg_fill_price"] or 0)) * dq(_fmt(o["filled_qty"]))) + px * qty) / tot)
        o["filled_qty"] = float(tot)
        o["fees_usdt"] += float(fee)
        o["fill_ids"].append(rec["fill_id"])
        avg_e = Decimal(str(pos["avg_entry"]))
        gross = Decimal(pos["side"]) * qty * (px - avg_e)
        eq = dq(_fmt(pos["exit_qty"]))
        pos["avg_exit"] = float((dq(_fmt(pos["avg_exit"] or 0)) * eq + px * qty) / (eq + qty))
        pos["exit_qty"] = float(eq + qty)
        pos["qty"] = float(dq(_fmt(pos["qty"])) - qty)
        if pos["qty"] < 1e-12:
            pos["qty"] = 0.0
        pos["exit_fees"] += float(fee)
        pos["gross_realized"] += float(gross)
        pos["exit_fill_ids"].append(rec["fill_id"])
        pos["qty_history"].append([t, pos["qty"]])
        if o["kind"] == "STOP" and pos.get("gap") is None:
            beyond = (px < lvl) if pos["side"] == 1 else (px > lvl)
            pos["gap"] = {"filled_beyond_stop": bool(beyond), "first_exit_vwap": float(px), "stop": float(lvl)}
        done = pos["qty"] <= 0
        o["unfilled_qty"] = 0.0 if done else float(dq(_fmt(pos["qty"])))
        self._to(o, "FILLED" if done else "PARTIALLY_FILLED", t)
        if self.risk is not None:
            out += self.risk.on_reduce(pos["symbol"], float(qty), float(px), t, o["kind"], fee_usdt=float(fee))
        if done:
            out += self._close_position(pos, t)
        else:
            self._dirty(p=pos)
            out += self._emit("position_event", {"record_id": sha("pred", pos["position_id"], rec["fill_id"]),
                                                 "symbol": pos["symbol"], "at_ms": t, "ref_id": pos["position_id"],
                                                 "position_id": pos["position_id"], "event": "PARTIALLY_CLOSED",
                                                 "position": _slim_pos(pos),
                                                 "note": "remaining quantity stays open (CLOSE_PENDING)"})
            if pos.get("exit_reason") == "MANUAL_CLOSE":
                out += self._manual_result(pos, t, "PARTIALLY_CLOSED")
        return out

    def _close_position(self, pos, t) -> list[dict]:
        pos["state"] = "CLOSED"
        pos["closed_ms"] = t
        out = []
        for key in ("stop_order_id", "target_order_id"):          # close every link
            o = self.orders.get(pos[key])
            if o is not None and o["state"] in WORKING:
                self._to(o, "CANCEL_PENDING", t, "POSITION_CLOSED")
                self._to(o, "CANCELED", t, "POSITION_CLOSED")
        eo = self.orders.get(pos["entry_order_id"])
        if eo is not None and eo["state"] in WORKING:
            out += self._cancel(eo, t, "POSITION_EXIT_TRIGGERED")
        pnl = self.pnl(pos, t)
        pos["final_pnl"] = pnl
        self._dirty(p=pos)
        self.monitor_down.pop(pos["position_id"], None)
        if pos.get("exit_reason") == "MANUAL_CLOSE":
            out += self._manual_result(pos, t, "CLOSED", pnl)
        out += self._emit("position_event", {"record_id": sha("pclose", pos["position_id"]), "symbol": pos["symbol"],
                                             "at_ms": t, "ref_id": pos["position_id"], "position_id": pos["position_id"],
                                             "event": "CLOSED", "position": _slim_pos(pos), "pnl": pnl})
        self._sync_boost(pos["symbol"])    # no exposure left (position closed, entry/stop/target just cancelled above)
        return out

    # ======================================================= funding & PnL
    def _observe_funding(self, pos, t) -> None:
        st = self._st(pos["symbol"])
        m = getattr(st, "mark", None) if st is not None else None
        if m is None or m.get("recv_ms") is None or m["recv_ms"] > t or m.get("next_funding_ms") is None:
            return
        nf = int(m["next_funding_ms"])
        pos["mark_seen_ms"] = max(pos.get("mark_seen_ms") or 0, m["recv_ms"])
        if nf > pos["opened_ms"] and nf not in pos["funding_expected"]:
            pos["funding_expected"].append(nf)
            pos["funding_expected"].sort()
            self._dirty(p=pos)

    def _qty_at(self, pos, ts):
        q = 0.0
        for at, qty in pos["qty_history"]:
            if at <= ts:
                q = qty
        return q

    def funding(self, pos, until):
        """(amount or None, status, reasons, events).  Missing data is never zero."""
        side = pos["side"]
        if self.mode == "BINANCE_DEMO":
            x = pos.get("exchange") or {}
            ok = x.get("funding_status") == "OK" and x.get("funding_usdt") is not None
            return ((x["funding_usdt"] if ok else None), "COMPLETE" if ok else "INCOMPLETE",
                    [] if ok else [f"FUNDING_{x.get('funding_status') or 'UNKNOWN'}"], [])
        if self.mode == "CANDLE_APPROXIMATION":
            if self.funding_input is None:
                return None, "INCOMPLETE", ["FUNDING_DATA_NOT_PROVIDED"], []
            evs = [e for e in self.funding_input.get(pos["symbol"], []) if pos["opened_ms"] < e["t"] <= until]
            amt, ev_out, reasons = 0.0, [], []
            for e in evs:
                if e.get("mark_price") is None:
                    reasons.append("FUNDING_MARK_PRICE_MISSING")
                    continue
                a = -side * float(e["rate"]) * self._qty_at(pos, e["t"]) * float(e["mark_price"])
                amt += a
                ev_out.append({"funding_time_ms": e["t"], "rate": float(e["rate"]), "amount_usdt": a})
            return (None if reasons else amt), ("INCOMPLETE" if reasons else "COMPLETE"), reasons, ev_out
        st = self._st(pos["symbol"])
        hist = getattr(st, "funding_hist", {}) if st is not None else {}
        if pos.get("mark_seen_ms") is None:
            return None, "INCOMPLETE", ["FUNDING_SCHEDULE_UNKNOWN"], []
        reasons, ev_out, amt = [], [], 0.0
        due = [ft for ft in pos["funding_expected"] if pos["opened_ms"] < ft <= until]
        if pos["funding_expected"] and max(pos["funding_expected"]) <= until and pos["mark_seen_ms"] < max(pos["funding_expected"]):
            reasons.append("FUNDING_SCHEDULE_STALE")     # no mark update seen after the last known funding time
        for ft in due:
            rec = None
            for k, v in hist.items():
                if abs(int(k) - ft) <= 60_000 and (v.get("recv_ms") is None or v["recv_ms"] <= self.now):
                    rec = v
                    break
            if rec is None:
                reasons.append(f"FUNDING_RECORD_MISSING:{DC.iso(ft)}")
                continue
            if rec.get("mark_price") is None:
                reasons.append(f"FUNDING_MARK_PRICE_MISSING:{DC.iso(ft)}")
                continue
            a = -side * float(rec["rate"]) * self._qty_at(pos, ft) * float(rec["mark_price"])
            amt += a
            ev_out.append({"funding_time_ms": ft, "rate": float(rec["rate"]), "mark_price": float(rec["mark_price"]),
                           "qty": self._qty_at(pos, ft), "amount_usdt": a})
        return (None if reasons else amt), ("INCOMPLETE" if reasons else "COMPLETE"), reasons, ev_out

    def pnl(self, pos, t) -> dict:
        fees = pos["entry_fees"] + pos["exit_fees"]
        after_fees = pos["gross_realized"] - fees
        until = pos["closed_ms"] if pos["state"] == "CLOSED" else t
        famt, fstatus, freasons, fevs = self.funding(pos, until)
        unreal, ureason = None, None
        if pos["state"] != "CLOSED" and pos["qty"] > 0:
            if self.mode == "BINANCE_DEMO":
                m = self.demo_mark(pos["symbol"], t)
                if m is not None:
                    unreal = pos["side"] * pos["qty"] * (float(m["mark"]) - pos["avg_entry"])
                    ureason = "BINANCE_DEMO_MARK_PRICE"
                else:
                    ureason = "MARK_PRICE_UNAVAILABLE"
            elif self.mode == "CANDLE_APPROXIMATION":
                lc = getattr(self._st(pos["symbol"]), "last_close", None)
                if lc is not None:
                    unreal = pos["side"] * pos["qty"] * (float(lc["price"]) - pos["avg_entry"])
                    ureason = "CANDLE_CLOSE_APPROX"
            else:
                st = self._st(pos["symbol"])
                m = getattr(st, "mark", None) if st is not None else None
                if m is not None and m["recv_ms"] <= t and t - m["recv_ms"] <= self.x.trigger_price_max_age_ms:
                    unreal = pos["side"] * pos["qty"] * (float(m["mark"]) - pos["avg_entry"])
                else:
                    ureason = "MARK_PRICE_UNAVAILABLE"
        status = "COMPLETE" if fstatus == "COMPLETE" else "INCOMPLETE"
        if self.problems:
            status = "NOT_CALIBRATED"
        return {"gross_realized_usdt": pos["gross_realized"], "entry_fees_usdt": pos["entry_fees"],
                "exit_fees_usdt": pos["exit_fees"], "realized_after_fees_usdt": after_fees,
                "funding_usdt": famt, "funding_status": fstatus, "funding_missing_reasons": freasons,
                "funding_events": fevs,
                "realized_after_funding_usdt": None if famt is None else after_fees + famt,
                "net_pnl_status": status, "unrealized_usdt": unreal, "unrealized_basis": ureason or
                ("MARK_PRICE" if unreal is not None else None),
                "fee_rate": self.x.taker_fee_rate, "fee_rate_source": self.x.fee_rate_source,
                "note": ("Binance Demo sonucu (gerçek para değildir); beklenen veya garanti kâr değildir"
                         if self.mode == "BINANCE_DEMO" else "simulated paper result; not an expected or guaranteed profit")}

    # ==================================================== candle approximation
    def on_candle(self, sym, bar, t) -> list[dict]:
        """CANDLE_APPROXIMATION only (closed 15m OHLC, no order book).  Called with each closed
        bar BEFORE the strategy evaluates it.  Labelled assumptions (execution.candle.entry_fill):
          NEXT_BAR_CLOSE  entry = close of the first bar that closes after the order
          NEXT_BAR_OPEN   entry = open of the bar following the signal bar (the order is sent
                          a few hundred ms after that open; the open is used as the approximation)
          + adverse slippage; never the close of the candidate's own bar; full approved quantity
          (no depth data -> no partial-fill model).  Strategy exits fill the same way.
          exits: STOP_FIRST if stop and target are both inside one bar (also on the entry bar);
          an open beyond the stop is a gap: exit at the open (first available price), "gap"."""
        if self.mode != "CANDLE_APPROXIMATION":
            raise RuntimeError("on_candle is only for CANDLE_APPROXIMATION")
        self.now = max(self.now, t)
        out = []
        slip = dq(self.x.candle.slippage_bps) / 10000
        at_open = getattr(self.x.candle, "entry_fill", "NEXT_BAR_CLOSE") == "NEXT_BAR_OPEN"
        # 1) strategy exits requested before this bar
        for o in sorted(self.orders.values(), key=lambda x: x["order_id"]):
            if o["symbol"] == sym and o["kind"] == "EXIT" and o["state"] == "SUBMITTED_SIMULATED" \
                    and o.get("exit_attempts", 0) == 0 and o["arrival_ms"] < bar.close_ms:
                pos = self.positions[o["position_id"]]
                base = dq(bar.o) if at_open else dq(bar.c)
                sgn = Decimal(-1) if pos["side"] == 1 else Decimal(1)
                out += self._candle_fill_exit(pos, o, base * (1 + sgn * slip), o["arrival_ms"] if at_open else bar.close_ms,
                                              bar, "NEXT_BAR_OPEN_APPROX" if at_open else "NEXT_BAR_CLOSE_APPROX", False,
                                              "strategy exit at the " + ("open of the next bar" if at_open else
                                                                         "close of the next bar") + " + slippage")
        # 2) entries (open mode: before this bar's range is checked, so the entry bar counts)
        if at_open:
            out += self._candle_entries(sym, bar, slip, True)
        # 3) stop / target inside this bar (stop first)
        for pos in sorted(self.positions.values(), key=lambda p: p["position_id"]):
            if pos["symbol"] != sym or pos["state"] != "OPEN" or pos["opened_ms"] >= bar.close_ms:
                continue
            side = pos["side"]
            stop = Decimal(str(pos["stop"]))
            tgt = None if pos["target"] is None else Decimal(str(pos["target"]))
            o_, h, l = dq(bar.o), dq(bar.h), dq(bar.l)
            fresh = at_open and bar.open_ms <= pos["opened_ms"] < bar.close_ms   # entered in this bar: no gap
            hit = None
            if side == 1:
                if o_ <= stop and not fresh:
                    hit = ("STOP", o_, True)
                elif l <= stop:
                    hit = ("STOP", stop, False)
                elif tgt is not None and h >= tgt:
                    hit = ("TARGET", tgt, False)
            else:
                if o_ >= stop and not fresh:
                    hit = ("STOP", o_, True)
                elif h >= stop:
                    hit = ("STOP", stop, False)
                elif tgt is not None and l <= tgt:
                    hit = ("TARGET", tgt, False)
            if hit:
                out += self._candle_exit(pos, hit, bar, t, slip)
        # 4) entries (close mode)
        if not at_open:
            out += self._candle_entries(sym, bar, slip, False)
        for o in list(self.orders.values()):
            if o["state"] == "CANCEL_PENDING" and o.get("cancel_confirm_ms", 0) <= t:
                out += self._confirm_cancel(o, t)
        return self._flush(out)

    def _candle_entries(self, sym, bar, slip, at_open) -> list[dict]:
        out = []
        for o in sorted(self.orders.values(), key=lambda x: x["order_id"]):
            if o["symbol"] != sym or o["kind"] != "ENTRY" or o["state"] != "SUBMITTED_SIMULATED":
                continue
            if at_open:
                if not (bar.open_ms <= o["arrival_ms"] < bar.close_ms):
                    if o["arrival_ms"] < bar.open_ms:          # missed (data gap): never filled late
                        self._to(o, "EXPIRED", bar.open_ms, "CANDIDATE_EXPIRED")
                        out += self.risk.release(o["candidate_id"], bar.open_ms, "EXECUTION_CANDIDATE_EXPIRED")
                    continue
            elif bar.close_ms <= o["arrival_ms"]:
                continue                               # this bar closed before the order existed
            # time = simulated arrival (never before the decision); price = this bar's open (approximation)
            out += self._candle_entry(o, bar, o["arrival_ms"] if at_open else bar.close_ms, slip, at_open)
        return out

    def _candle_entry(self, o, bar, at, slip, at_open=False) -> list[dict]:
        c, sid = o["candidate"], o["candidate_id"]
        sgn = Decimal(1) if o["side"] == "BUY" else Decimal(-1)
        base = dq(bar.o) if at_open else dq(bar.c)
        px = base * (1 + sgn * slip)
        model = "NEXT_BAR_OPEN_APPROX" if at_open else "NEXT_BAR_CLOSE_APPROX"
        o["attempts"] = 1
        o["first_attempt_ms"] = at
        if at > c["valid_until_ms"]:
            self._to(o, "EXPIRED", at, "CANDIDATE_EXPIRED")
            return self.risk.release(sid, at, "EXECUTION_CANDIDATE_EXPIRED")
        gates = self.entry_gates(at, o["symbol"])
        pol = self.strategy.current_policy(o["symbol"], at) if self.strategy is not None else None
        probs = [g["code"] for g in gates]
        if pol is None:
            probs.append("NEWS_POLICY_UNKNOWN")
        elif o["direction"] not in pol["allowed_directions"]:
            probs.append(NEWS_REASON.get(pol["mode"], "NEWS_DIRECTION_BLOCK"))
        if not probs and self.strategy is not None:
            sp = self.strategy.prefill_problems(c, float(px), at, "NEXT_BAR_CLOSE", pol)
            if sp:
                probs.append("STRATEGY_PREFILL_REJECT")
                o["prefill_problems"] = sp
        if probs:
            self._to(o, "REJECTED", at, probs[0], probs)
            return self.risk.release(sid, at, "EXECUTION_" + probs[0])
        ok, rdec, out = self.risk.pre_fill(c, float(px), at, pol)
        if not ok:
            self._to(o, "REJECTED", at, "RISK_PREFILL_REJECT", rdec["reason_codes"])
            return out
        qty = dq(_fmt(min(o["max_qty"], rdec["quantity"])))
        o["max_qty"] = float(qty)
        fake_bk = {"bids": [(px, qty)], "asks": [(px, qty)], "u": f"candle:{bar.open_ms}", "event_ms": at,
                   "available_ms": at}
        o["ref_touch"] = str(base)
        out += self._apply_entry_fill(o, [(px, qty, qty)], fake_bk, at)
        f_ = self.fills[o["fill_ids"][-1]]
        f_.update(fill_model=model, spread_bps=None, half_spread_cost_bps=None,
                  best_bid=None, best_ask=None, mid=None, slippage_bps_vs_touch=float(slip * 10000),
                  note=("CANDLE_APPROXIMATION: " + ("open of the bar after the signal" if at_open else
                                                    "close of the bar after the order") +
                        " + configured slippage; no order book, no spread data, full quantity assumed; "
                        "not a realistic fill claim"))
        return out                                     # (same dict object as the queued record)

    def _candle_fill_exit(self, pos, o, px, at, bar, model, gap, note) -> list[dict]:
        qty = dq(_fmt(pos["qty"]))
        fake_bk = {"bids": [(px, qty)], "asks": [(px, qty)], "u": f"candle:{bar.open_ms}:{o['order_id'][:6]}",
                   "event_ms": at, "available_ms": at}
        o["arrival_ms"] = at
        o["exit_attempts"] = 1
        st = self._st(pos["symbol"])
        saved = getattr(st, "book", None)
        st.book = _StaticBook(fake_bk)
        try:
            out = self._exit_attempt(o, at)
        finally:
            st.book = saved
        f_ = self.fills[o["fill_ids"][-1]]
        f_.update(fill_model=model, gap=gap, spread_bps=None, half_spread_cost_bps=None, best_bid=None,
                  best_ask=None, mid=None, note=note + "; CANDLE_APPROXIMATION")
        return out

    def _candle_exit(self, pos, hit, bar, t, slip) -> list[dict]:
        kind, base, gap = hit
        o = self.orders[pos["stop_order_id"] if kind == "STOP" else pos["target_order_id"]]
        sgn = Decimal(-1) if pos["side"] == 1 else Decimal(1)       # selling a long pays slippage down
        px = base * (1 + sgn * slip)
        at = bar.close_ms
        out = self._trigger(pos, o, at, base, kind + "_TRIGGERED")
        out += self._candle_fill_exit(pos, o, px, at, bar, "OHLC_STOP_FIRST_APPROX", gap,
                                      ("gap: bar opened beyond the stop; exit at the open (first available price)" if gap
                                       else f"{kind.lower()} level inside the bar (intrabar order unknown; stop checked first)")
                                      + " + configured slippage")
        if gap:
            pos["gap"] = {"filled_beyond_stop": True, "gap_open": float(base), "stop": pos["stop"], "label": "gap"}
        return out

    # ============================================================== restore
    def _restore(self, t=None) -> None:
        orders, pos, fills, ids = self.store.load(self.run_id)
        self.known = set(ids)
        self.orders = {o["order_id"]: o for o in orders}
        self.positions = {p["position_id"]: p for p in pos}
        self.fills = {x["fill_id"]: x for x in fills}
        self.inconsistent = self.check_consistency()
        t = t if t is not None else max([o["updated_ms"] for o in orders] + [0])
        self.now = max(self.now, t)
        out = []
        for o in sorted(self.orders.values(), key=lambda x: x["order_id"]):
            if o["kind"] != "ENTRY" or o["state"] in TERMINAL or o["state"] == "SUBMITTED_EXCHANGE":
                continue                                  # BINANCE_DEMO: resolved from the exchange records (sync)
            if o["state"] in ("CREATED", "AWAITING_RISK_APPROVAL", "APPROVED"):
                self._to(o, "REJECTED", t, "RESTART_BEFORE_SUBMIT")
            elif o["state"] in ("SUBMITTED_SIMULATED", "PARTIALLY_FILLED"):
                # the Risk Manager drops unconfirmed reservations on restart; the remainder is cancelled
                self._to(o, "CANCEL_PENDING", t, "RESTART_UNFILLED_REMAINDER")
                self._to(o, "CANCELED", t, "RESTART_UNFILLED_REMAINDER")
            elif o["state"] == "CANCEL_PENDING":
                self._to(o, "CANCELED", t, o.get("reason") or "RESTART_UNFILLED_REMAINDER")
        if self.inconsistent:
            out.append(self._warning_rec("LEDGER_INCONSISTENT", None, t, self.inconsistent))
        self._flush(out)
        # 24.12.2026: a restart always starts with an empty Engine.boosted (it lives in the worker's memory, not
        # the ledger) - re-apply it for every symbol that still has exposure, so an already-open position doesn't
        # silently fall back to the ~1s scanned-tier mirror cadence until its next order event.
        for sym in {p["symbol"] for p in self.positions.values() if p["state"] != "CLOSED"} | \
                   {o["symbol"] for o in self.orders.values() if o["kind"] == "ENTRY" and o["state"] not in TERMINAL}:
            self._sync_boost(sym)

    def check_consistency(self) -> list[str]:
        """Order book of the simulator vs fills vs positions vs the Risk Manager's ledger.
        Problems stop new entries; nothing is deleted or shown as normal."""
        probs = []
        by_order: dict[str, Decimal] = {}
        for fl in self.fills.values():
            by_order[fl["order_id"]] = by_order.get(fl["order_id"], ZERO) + dq(_fmt(fl["qty"]))
        for o in self.orders.values():
            got = by_order.get(o["order_id"], ZERO)
            if abs(got - dq(_fmt(o["filled_qty"]))) > Decimal("1e-9"):
                probs.append(f"order {o['order_id']}: filled_qty {o['filled_qty']} != fills {got}")
            if o["filled_qty"] > o["max_qty"] + 1e-12:
                probs.append(f"order {o['order_id']}: filled above approved maximum")
        for p in self.positions.values():
            ent = sum((dq(_fmt(self.fills[i]["qty"])) for i in p["entry_fill_ids"] if i in self.fills), ZERO)
            ext = sum((dq(_fmt(self.fills[i]["qty"])) for i in p["exit_fill_ids"] if i in self.fills), ZERO)
            if len([i for i in p["entry_fill_ids"] + p["exit_fill_ids"] if i not in self.fills]):
                probs.append(f"position {p['position_id']}: fill records missing")
            # OPEN olmayan (gerçek maruziyeti sıfır) bir pozisyonda bu toplam uyuşmazlığı artık ENTRY GATE değil:
            # BINANCE_DEMO'da borsadan gelen gerçek kapanış kaydı, bizim yerel fill kayıtlarımızdan farklı
            # parçalanmış olabilir (ör. kısmi + tam kapanış iki ayrı borsa fill'i, yerelde tek kayıt). Pozisyon
            # zaten "qty" ile kapalı olduğu AYRICA doğrulanıyor (bir alt satır: "CLOSED with quantity"); kapanmış
            # bir pozisyonun geçmiş fill muhasebesindeki bu fark artık bir risk sinyali değil, adli/arşiv bilgisi -
            # botu kalıcı olarak (yeniden başlatılana kadar) yeni girişten ALIKOYMAMALI.
            if p["state"] != "CLOSED" and abs((ent - ext) - dq(_fmt(p["qty"]))) > Decimal("1e-9"):
                probs.append(f"position {p['position_id']}: qty {p['qty']} != entry {ent} - exit {ext}")
            if p["state"] == "OPEN" and self.mode == "BINANCE_DEMO":
                pass                                       # protection is verified on Binance (UNPROTECTED_POSITION gate)
            elif p["state"] == "OPEN":
                for k in ("stop_order_id", "target_order_id"):
                    if k == "target_order_id" and p.get("target") is None:
                        continue
                    o = self.orders.get(p[k])
                    if o is None or o["state"] != "SUBMITTED_SIMULATED":
                        probs.append(f"position {p['position_id']}: protective {k} not armed")
            if p["state"] == "CLOSE_PENDING" and self.mode != "BINANCE_DEMO":
                o = self.orders.get(p.get("exit_order_id"))
                if o is None or o["state"] in TERMINAL:
                    probs.append(f"position {p['position_id']}: CLOSE_PENDING without a working exit")
            if p["state"] == "CLOSED" and p["qty"] > 0:
                probs.append(f"position {p['position_id']}: CLOSED with quantity")
        if self.risk is not None:
            open_x = {p["symbol"]: p for p in self.positions.values() if p["state"] != "CLOSED"}
            for sym, rp in self.risk.positions.items():
                xp = open_x.get(sym)
                if xp is None:
                    probs.append(f"risk ledger has a {sym} position that the execution ledger does not")
                elif abs(rp["qty"] - xp["qty"]) > 1e-9:
                    probs.append(f"{sym}: risk qty {rp['qty']} != execution qty {xp['qty']}")
            for sym in open_x:
                if sym not in self.risk.positions:
                    probs.append(f"execution ledger has a {sym} position that the risk ledger does not")
        return probs

    # ================================================================= view
    def _current(self, sym, t) -> dict:
        """Current prices for the UI (real data only; None when not available / stale)."""
        st = self._st(sym)
        m = getattr(st, "mark", None) if st is not None else None
        q = getattr(st, "bt", None) if st is not None else None
        lc = getattr(st, "last_close", None) if st is not None else None
        return {"mark": float(m["mark"]) if m and m.get("recv_ms") is not None and t - m["recv_ms"] <= 10_000 else None,
                "bid": float(q["bid"]) if q and t - q["recv_ms"] <= 10_000 else None,
                "ask": float(q["ask"]) if q and t - q["recv_ms"] <= 10_000 else None,
                "last_close": float(lc["price"]) if lc else None}

    def view(self, t) -> dict:
        syms = {}
        for sym in getattr(self.cfg, "symbols", []):
            if self.mode in ("CANDLE_APPROXIMATION", "BINANCE_DEMO"):
                syms[sym] = {"order_book": "NOT_AVAILABLE (CANDLE_APPROXIMATION)", "book_age_ms": None}
                continue
            st = self._st(sym)
            bk = getattr(st, "book", None) if st is not None else None
            last = (bk.last_event_recv_ms if bk is not None and bk.last_event_recv_ms is not None
                    else getattr(bk, "synced_at_ms", None))
            q = getattr(st, "bt", None) if st is not None else None
            tp, _ = self.trigger_price(sym, t)
            _b, why = self._book(sym, t)
            syms[sym] = {"order_book_state": getattr(bk, "state", None), "order_book_ok": why is None,
                         "order_book_problem": why, "book_age_ms": None if last is None else t - last,
                         "book_update_id": getattr(bk, "last_u", None),
                         "quote_age_ms": None if q is None else t - q["recv_ms"],
                         "trigger_price": f(tp), "trigger_source": self.x.trigger_price_source,
                         "data_quality": self._quality(sym, t)}
        gates = self.entry_gates(t)
        orders = sorted(self.orders.values(), key=lambda o: -o["updated_ms"])
        pos = sorted(self.positions.values(), key=lambda p: -(p["closed_ms"] or p["opened_ms"]))
        closed = [p for p in pos if p["state"] == "CLOSED"]
        tot = {"gross_realized_usdt": sum(p["gross_realized"] for p in closed),
               "fees_usdt": sum(p["entry_fees"] + p["exit_fees"] for p in closed)}
        pn = [self.pnl(p, t) for p in closed]            # recomputed: a late funding record completes it
        tot["realized_after_fees_usdt"] = tot["gross_realized_usdt"] - tot["fees_usdt"]
        fs = [x["funding_usdt"] for x in pn]
        tot["funding_usdt"] = None if any(v is None for v in fs) else sum(fs)
        tot["realized_after_funding_usdt"] = None if tot["funding_usdt"] is None else \
            tot["realized_after_fees_usdt"] + tot["funding_usdt"]
        tot["net_pnl_status"] = "NOT_CALIBRATED" if self.problems else (
            "INCOMPLETE" if tot["funding_usdt"] is None else "COMPLETE")
        demo = self.mode == "BINANCE_DEMO"
        return {"now_ms": t, "execution_mode": self.mode, "test_fixture": self.mode == "TEST_FIXTURE",
                "simulated_only": not demo,
                "label": ("BINANCE DEMO: emirler Binance Demo hesabına gider (gerçek para değildir); dolum, stop ve "
                          "çıkışlar Binance Demo'nun bildirdiği değerlerdir" if demo else
                          "simulated orders (paper); nothing is sent to Binance"),
                "config_ok": not self.problems, "config_problems": self.problems,
                "assumptions": {"simulated_latency_ms": self.latency, "latency_note": "assumption, not measured",
                                "taker_fee_rate": self.x.taker_fee_rate, "fee_rate_source": self.x.fee_rate_source,
                                "max_entry_slippage_bps": self.x.max_entry_slippage_bps,
                                "entry_remainder": self.x.entry_remainder,
                                "entry_fill_window_ms": self.x.entry_fill_window_ms,
                                "book_max_age_ms": self.x.book_max_age_ms,
                                "trigger_price_source": self.x.trigger_price_source,
                                "order_types": ["SIMULATED_MARKET (taker) entry",
                                                "SIMULATED_STOP_MARKET reduce-only", "SIMULATED_TAKE_PROFIT_MARKET reduce-only"],
                                "not_implemented": ["limit / maker (passive) orders", "real exchange orders"]},
                "entries_allowed": not gates, "entry_gates": gates,
                "kill_switch": self.kill_switch(), "ledger_inconsistent": self.inconsistent,
                "market": syms,
                "working_orders": [_slim_order(o) for o in orders if o["state"] not in TERMINAL],
                "recent_orders": [_slim_order(o) for o in orders[:30]],
                "open_positions": [_slim_pos(p) | {"pnl": self.pnl(p, t), "current": self._current(p["symbol"], t),
                                                   "manual_close_supported": True}
                                   for p in pos if p["state"] != "CLOSED"],
                "closed_positions": [_slim_pos(p) | {"pnl": self.pnl(p, t)} for p in closed[:20]],
                "totals": tot, "storage_failed": self.storage_failed}


class _StaticBook:
    """Candle approximation only: one price level built from the labelled OHLC assumption."""

    def __init__(self, bk):
        self.state, self.last_u, self.last_event_ms = "SYNCED", bk["u"], bk["event_ms"]
        self.last_event_recv_ms, self.synced_at_ms = bk["available_ms"], bk["available_ms"]
        self._b, self._a = bk["bids"], bk["asks"]

    def levels(self):
        return self._b, self._a


def _fmt(x) -> str:
    return format(Decimal(str(x)), "f") if x is not None else "0"


def _level_log(pos, t, why):
    """Append-only history of the position's stop / target (recorded, never back-dated).  Used by the
    İşlem Analizi chart to draw each level only for the time it was in force."""
    h = pos.setdefault("level_history", [])
    if h and h[-1]["stop"] == pos["stop"] and h[-1]["target"] == pos["target"]:
        return
    h.append({"at_ms": int(t), "stop": pos["stop"], "target": pos["target"], "why": why})


def _slim_cand(c):
    keep = ("signal_id", "symbol", "direction", "supporting_strategies", "owner_strategy", "evaluation_id",
            "bar_open_ms", "created_ms", "available_ms", "valid_until_ms", "entry_reference_price", "stop_price",
            "target_r", "target_price", "data_snapshot_id", "frozen", "permission_at_creation", "setup_id",
            "tf_bar_open_ms", "timeframe")
    d = {k: c.get(k) for k in keep}
    if c.get("data_interval"):                       # Strategy 11: its closed 1m bar (re-checked by Risk pre-fill)
        d["data_interval"] = c["data_interval"]
    return copy.deepcopy(d)


def _slim_order(o):
    return {k: v for k, v in o.items() if k not in ("candidate", "transitions")} | \
        {"transitions_n": len(o.get("transitions", []))}


def _slim_pos(p):
    return {k: v for k, v in p.items() if k not in ("qty_history",)}


def _deep(o):
    if hasattr(o, "__dict__"):
        return {k: _deep(v) for k, v in vars(o).items()}
    if isinstance(o, list):
        return [_deep(x) for x in o]
    return o
