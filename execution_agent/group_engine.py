"""MEMOBOT-OPT-003.1 C1-C8 - multi-leg (PAIR / BASKET) execution engine.

Exchange-agnostic: every exchange call goes through an `adapter` object
    submit(symbol, side, qty, client_order_id, reduce_only=False) -> {"status", "filled_qty", "avg_price"}
    query(symbol, client_order_id) -> same dict, or None when the exchange does not know the id
    place_stop(symbol, side, qty, stop_price, client_order_id) -> {"status"}   (catastrophic, reduce-only)
    cancel(symbol, client_order_id) -> {"status"}
statuses: NEW | PARTIALLY_FILLED | FILLED | REJECTED | CANCELED | EXPIRED | TIMEOUT (TIMEOUT = no answer in time).
Tests use a mock adapter.  NOTHING here is attached to Binance: `multileg.group_gate` stays closed until the user
enables multi-leg execution AND a real adapter is attached (OPT003_TECHNICAL_DECISIONS #3).

Safety rules implemented here
  * two orders on two symbols are never assumed atomic; every unknown result is reconciled by client order id
    before anything else is sent (no blind resend -> no duplicate orders)
  * the whole group's risk / margin / slots are reserved atomically (one lock) BEFORE the first order; a reservation
    is released only after the fills were reconciled
  * every physical leg gets its own catastrophic stop on the exchange; the group stop is never the only protection
  * a leg stop / manual leg close never leaves the group looking ACTIVE: the group goes to RECOVERY_REQUIRED
  * a symbol owned by another strategy / group (one-way mode merges positions) blocks the multi-leg entry
  * every state transition is appended to a JSONL journal (restart recovery reads it back)
"""
from __future__ import annotations

import json
import math
import os
import threading

from .multileg import _floor_step

STATES = ("GROUP_CREATED", "VALIDATING", "RISK_RESERVED", "EXECUTION_PENDING", "ORDERS_SUBMITTED", "PARTIALLY_FILLED",
          "PARTIALLY_HEDGED", "FULLY_HEDGED", "ACTIVE", "EXIT_REQUESTED", "PARTIALLY_CLOSED", "CLOSED",
          "RECOVERY_REQUIRED", "FAILED")
ALLOWED = {
    "GROUP_CREATED": {"VALIDATING", "FAILED"},
    "VALIDATING": {"RISK_RESERVED", "FAILED"},
    "RISK_RESERVED": {"EXECUTION_PENDING", "FAILED"},
    "EXECUTION_PENDING": {"ORDERS_SUBMITTED", "FAILED", "RECOVERY_REQUIRED"},
    "ORDERS_SUBMITTED": {"PARTIALLY_FILLED", "PARTIALLY_HEDGED", "FULLY_HEDGED", "RECOVERY_REQUIRED", "FAILED"},
    "PARTIALLY_FILLED": {"PARTIALLY_HEDGED", "FULLY_HEDGED", "RECOVERY_REQUIRED"},
    "PARTIALLY_HEDGED": {"FULLY_HEDGED", "RECOVERY_REQUIRED"},
    "FULLY_HEDGED": {"ACTIVE", "RECOVERY_REQUIRED"},
    "ACTIVE": {"EXIT_REQUESTED", "PARTIALLY_CLOSED", "RECOVERY_REQUIRED"},
    "EXIT_REQUESTED": {"PARTIALLY_CLOSED", "CLOSED", "RECOVERY_REQUIRED"},
    "PARTIALLY_CLOSED": {"ACTIVE", "EXIT_REQUESTED", "CLOSED", "RECOVERY_REQUIRED"},
    "RECOVERY_REQUIRED": {"FULLY_HEDGED", "ACTIVE", "EXIT_REQUESTED", "CLOSED", "FAILED"},
    "CLOSED": set(),
    "FAILED": set(),
}
TERMINAL = {"CLOSED", "FAILED"}
DEFAULTS = {"enabled": False, "max_leg_execution_delay_ms": 3000, "max_partial_fill_duration_ms": 10_000,
            "max_leg_price_deviation_bps": 30.0, "max_hedge_error_pct": 5.0, "max_recovery_attempts": 2,
            "max_unhedged_notional": 500.0, "max_recovery_cost": 5.0}
SIGNAL_FIELDS = ("group_id", "strategy_id", "strategy_version", "signal_id", "model_versions", "legs", "target_weights",
                 "hedge_ratio", "group_risk_budget", "expected_group_cost", "required_margin", "required_position_slots",
                 "maximum_execution_delay", "execution_constraints", "recovery_policy")
LEG_FIELDS = ("symbol", "side", "requested_quantity", "target_notional", "expected_entry_price", "catastrophic_stop",
              "expected_cost", "client_order_id", "execution_cycle_id")
FILLED_LIKE = ("FILLED", "PARTIALLY_FILLED")


class TransitionError(ValueError):
    pass


# ============================================================================================== C1 schema
def validate_signal(sig: dict) -> list[str]:
    err = []
    st = sig.get("signal_type")
    if st not in ("PAIR", "BASKET"):
        return [f"signal_type PAIR/BASKET olmalı ({st})"]
    miss = [k for k in SIGNAL_FIELDS if k not in sig]
    if miss:
        err.append(f"eksik alan: {miss}")
    legs = sig.get("legs") or []
    if st == "PAIR" and len(legs) != 2:
        err.append("PAIR tam olarak 2 bacak ister")
    if st == "BASKET" and len(legs) < 2:
        err.append("BASKET en az 2 bacak ister")
    if len({lg.get("symbol") for lg in legs}) != len(legs):
        err.append("aynı sembol iki bacakta olamaz")
    for i, lg in enumerate(legs):
        m = [k for k in LEG_FIELDS if lg.get(k) is None]
        if m:
            err.append(f"bacak {i}: eksik {m}")
            continue
        if lg["side"] not in ("BUY", "SELL"):
            err.append(f"bacak {i}: side BUY/SELL")
        if not (lg["requested_quantity"] > 0 and lg["expected_entry_price"] > 0):
            err.append(f"bacak {i}: miktar ve fiyat > 0")
        cs = lg["catastrophic_stop"]
        if (lg["side"] == "BUY" and not cs < lg["expected_entry_price"]) or \
                (lg["side"] == "SELL" and not cs > lg["expected_entry_price"]):
            err.append(f"bacak {i}: katastrofik stop yanlış tarafta")
    if sig.get("required_position_slots") is not None and sig["required_position_slots"] != len(legs):
        err.append("required_position_slots = fiziksel bacak sayısı olmalı")
    if not (isinstance(sig.get("group_risk_budget"), (int, float)) and sig["group_risk_budget"] > 0):
        err.append("group_risk_budget > 0 olmalı")
    return err


def leg_stop_loss(lg) -> float:
    """USDT loss of one leg if its catastrophic stop is hit (no gap) - the leg's worst-case contribution."""
    return abs(lg["expected_entry_price"] - lg["catastrophic_stop"]) * lg["requested_quantity"]


# ============================================================================================== C2 / C6 book
class RiskAgentBook:
    """The group's reservation lives in the Risk Agent (RiskManager.reserve_group): the same limits, slots,
    exposure, entry guards and news policy as every single-symbol entry - there is no parallel book.
    Order before any leg is sent: news policy (per leg) -> Risk Agent -> kill-switch / execution entry gates.
    policy_fn(symbol) -> news policy or None (None = NEWS_WAIT, never NORMAL); gates_fn(t) -> list of gate dicts."""

    RISK_TIMEOUT_S = 10.0

    def __init__(self, risk, policy_fn, gates_fn, clock, caps=None, loop=None, loop_thread_id=None, timeout_s=None):
        self.risk, self.policy_fn, self.gates_fn, self.clock = risk, policy_fn, gates_fn, clock
        self.caps = dict(caps or {})
        self._lock = threading.Lock()
        self.last_decision = None
        # OPT-004: RiskManager has no lock and lives on the main asyncio loop.  Calls from another thread (the UI's
        # group-test button runs in asyncio.to_thread) are executed ON that loop; no loop (tests) = direct call.
        self.loop, self.loop_thread_id = loop, loop_thread_id
        self.timeout_s = float(timeout_s if timeout_s is not None else self.RISK_TIMEOUT_S)
        self.last_error = None

    def attach_loop(self, loop) -> None:
        """Call from the loop's own thread (the thread id is recorded)."""
        self.loop, self.loop_thread_id = loop, threading.get_ident()

    def _on_loop(self, fn, cancel=True):
        """Run fn on the loop thread.  Returns (done, value).  Already on the loop thread / no loop: direct call
        (never wait on our own loop = no deadlock).  done=False: timed out or loop unavailable (fail closed)."""
        import asyncio
        import concurrent.futures
        loop = self.loop
        self.last_error = None
        if loop is None or threading.get_ident() == self.loop_thread_id:
            return True, fn()
        if loop.is_closed():
            self.last_error = "RISK_AGENT_LOOP_CLOSED"
            return False, None

        gate, st = threading.Lock(), {"abandoned": False}

        async def _co():
            with gate:                                      # the caller gave up before we started: do nothing.
                if st["abandoned"]:                         # Python 3.12 runs a cancelled-before-start coroutine's
                    return None                             # first step anyway (MQTP AUD-005, CI on 3.12)
            return fn()
        try:
            fut = asyncio.run_coroutine_threadsafe(_co(), loop)
        except RuntimeError:
            self.last_error = "RISK_AGENT_LOOP_CLOSED"
            return False, None
        try:
            return True, fut.result(timeout=self.timeout_s)
        except concurrent.futures.TimeoutError:
            if cancel:
                with gate:
                    st["abandoned"] = True                  # not started yet -> never runs fn; running -> finishes late
                fut.cancel()
            self.last_error = "RISK_AGENT_TIMEOUT"
            return False, None

    def _reserve(self, sig: dict) -> tuple[bool, list[str]]:
        with self._lock:
            t = self.clock()
            pols = {lg["symbol"]: self.policy_fn(lg["symbol"]) for lg in sig["legs"]}
            ok, dec = self.risk.reserve_group(sig, t, pols, self.caps)
            self.last_decision = dec
            if not ok:
                return False, list(dec.get("reason_codes") or ["RISK_REJECT"])
            gates = [g.get("code") for g in (self.gates_fn(t) or []) if g.get("code") != "RISK_HALT"]
            if gates:                                       # kill-switch / demo gates: nothing is sent
                self.risk.release_group(sig["group_id"], t, "ENTRY_GATE")
                return False, sorted({f"GATE_{c}" for c in gates})
            q = dec["leg_quantities"]                       # approved (possibly reduced) quantities
            for lg in sig["legs"]:
                lg["requested_quantity"] = q[lg["symbol"]]
                lg["target_notional"] = q[lg["symbol"]] * lg["expected_entry_price"]
            return True, []

    def reserve(self, sig: dict) -> tuple[bool, list[str]]:
        if self.risk is None or not hasattr(self.risk, "reserve_group"):
            return False, ["RISK_AGENT_MISSING"]
        done, res = self._on_loop(lambda: self._reserve(sig))
        if done:
            return res
        # timed out: the reservation may still complete late - queue a release behind it on the loop (FIFO) so a
        # late reservation cannot stay in the book
        self._late_release(sig.get("group_id"))
        return False, ["RISK_AGENT_TIMEOUT"] if self.last_error == "RISK_AGENT_TIMEOUT" else [self.last_error]

    def _late_release(self, group_id) -> None:
        loop = self.loop
        if loop is None or loop.is_closed() or group_id is None:
            return

        def _rel():
            try:
                self.risk.release_group(group_id, self.clock(), "RISK_AGENT_TIMEOUT")
            except Exception as e:                          # noqa: BLE001 - cleanup only
                self.last_error = f"LATE_RELEASE_FAILED:{type(e).__name__}"
        try:
            loop.call_soon_threadsafe(_rel)
        except RuntimeError:
            pass

    def release(self, group_id, keep_symbols=()):
        if self.risk is None:
            return None

        def _rel():
            with self._lock:
                return self.risk.release_group(group_id, self.clock(), "GROUP_RELEASED", keep_symbols)
        done, res = self._on_loop(_rel, cancel=False)       # a release is never withdrawn: it runs when the loop is free
        if not done and self.last_error == "RISK_AGENT_TIMEOUT":
            return None                                     # a cancelled call never runs; a running one finishes late
        return res


class NoRiskAgentBook:
    """Until the app attaches the Risk Agent every group is refused (fail closed)."""

    def reserve(self, sig):
        return False, ["RISK_AGENT_NOT_ATTACHED"]

    def release(self, group_id, keep_symbols=()):
        return None


# ============================================================================================== C3 group
class Group:
    def __init__(self, sig: dict, now_ms: int, journal=None, params=None):
        self.sig = sig
        self.group_id = sig["group_id"]
        self.params = {**DEFAULTS, **(params or {})}
        self.state = "GROUP_CREATED"
        self.journal = journal
        self.legs = [dict(lg, filled_qty=0.0, avg_price=None, order_status=None, stop_status=None, closed_qty=0.0,
                          exit_price=None, commission=0.0, funding=0.0) for lg in sig["legs"]]
        self.history = []
        self.recovery_attempts = 0
        self.mfe = self.mae = 0.0
        self._log(None, "GROUP_CREATED", now_ms, "created")

    def _log(self, prev, new, at, reason, event=None):
        rec = {"group_id": self.group_id, "at_ms": at, "previous_state": prev, "new_state": new, "reason": reason,
               "exchange_event": event, "fills": [lg["filled_qty"] for lg in self.legs],
               "remaining_risk": self.remaining_risk()}
        self.history.append(rec)
        if self.journal is not None:
            self.journal.append(rec, self)

    def to(self, state, at, reason, event=None):
        if state not in ALLOWED[self.state]:
            raise TransitionError(f"{self.group_id}: {self.state} -> {state}")
        prev, self.state = self.state, state
        self._log(prev, state, at, reason, event)

    def open_qty(self, i):
        lg = self.legs[i]
        return max(0.0, lg["filled_qty"] - lg["closed_qty"])

    def remaining_risk(self) -> float:
        return sum(abs((lg["avg_price"] or lg["expected_entry_price"]) - lg["catastrophic_stop"]) *
                   max(0.0, lg["filled_qty"] - lg["closed_qty"]) for lg in self.legs)

    def hedge_state(self):
        ratios = [lg["filled_qty"] / lg["requested_quantity"] for lg in self.legs]
        if all(r >= 1 - 1e-9 for r in ratios):
            return "FULLY_HEDGED"
        if any(r > 0 for r in ratios):
            return "PARTIALLY_HEDGED"
        return "UNFILLED"

    def hedge_error_pct(self):
        """PAIR: |notional_B/notional_A - |beta|| / |beta| on the FILLED quantities (C/D7)."""
        if self.sig["signal_type"] != "PAIR":
            ws = self.sig.get("target_weights") or []
            tot = sum((lg["avg_price"] or 0) * self.open_qty(i) for i, lg in enumerate(self.legs))
            if not tot or len(ws) != len(self.legs):
                return None
            return max(abs((lg["avg_price"] or 0) * self.open_qty(i) / tot - abs(w)) for i, (lg, w) in
                       enumerate(zip(self.legs, ws))) * 100
        a, b = self.legs
        na, nb = (a["avg_price"] or 0) * self.open_qty(0), (b["avg_price"] or 0) * self.open_qty(1)
        beta = abs(float(self.sig["hedge_ratio"]))
        if na <= 0 or beta <= 0:
            return None
        return abs(nb / na - beta) / beta * 100

    # ------------------------------------------------------------------ C7 PnL
    def pnl(self, marks: dict | None = None) -> dict:
        realized = unreal = comm = fund = 0.0
        legs = []
        for i, lg in enumerate(self.legs):
            sg = 1 if lg["side"] == "BUY" else -1
            ep = lg["avg_price"]
            r = (lg["exit_price"] - ep) * sg * lg["closed_qty"] if (ep and lg["exit_price"] and lg["closed_qty"]) else 0.0
            u = None
            m = (marks or {}).get(lg["symbol"])
            if ep and m is not None:
                u = (m - ep) * sg * self.open_qty(i)
            realized += r
            unreal += u or 0.0
            comm += lg["commission"]
            fund += lg["funding"]
            legs.append({"symbol": lg["symbol"], "realized_gross": r, "unrealized": u, "commission": lg["commission"],
                         "funding": lg["funding"]})
        net = realized - comm + fund
        init = sum(leg_stop_loss(lg) for lg in self.sig["legs"])
        tot = net + unreal
        self.mfe, self.mae = max(self.mfe, tot), min(self.mae, tot)
        return {"group_net_pnl": net, "realized_gross": realized, "unrealized": unreal, "commission": comm,
                "funding": fund, "initial_risk": init, "r_multiple": (tot / init) if init else None,
                "mfe": self.mfe, "mae": self.mae,
                "profit_capture": (tot / self.mfe) if self.mfe > 0 else None, "legs": legs,
                "formula": "GroupNetPnL = Σ bacak brüt − Σ komisyon + Σ işaretli funding (bacaklar günlük toplamda "
                           "ayrıca sayılmaz)"}

    def view(self):
        return {"group_id": self.group_id, "strategy_id": self.sig["strategy_id"], "signal_type": self.sig["signal_type"],
                "state": self.state, "legs": self.legs, "history": self.history,
                "hedge_error_pct": self.hedge_error_pct(), "recovery_attempts": self.recovery_attempts}


class Journal:
    """Append-only JSONL of every transition (C3 persistence, A5 restart)."""

    def __init__(self, path=None):
        self.path, self.mem = path, []

    def append(self, rec, group):
        row = {**rec, "legs": [{k: lg.get(k) for k in ("symbol", "side", "requested_quantity", "filled_qty", "avg_price",
                                                         "closed_qty", "client_order_id", "catastrophic_stop",
                                                         "stop_status")} for lg in group.legs],
               "strategy_id": group.sig["strategy_id"], "signal_type": group.sig["signal_type"]}
        self.mem.append(row)
        if self.path:
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")

    def last_states(self) -> dict:
        rows = list(self.mem)
        if self.path and os.path.exists(self.path) and not rows:
            with open(self.path, encoding="utf-8") as fh:
                rows = [json.loads(x) for x in fh if x.strip()]
        out = {}
        for r in rows:
            out[r["group_id"]] = r
        return out


# ============================================================================================== engine
class GroupExecutor:
    def __init__(self, adapter, book, clock, journal=None, notify=None, params=None):
        self.adapter, self.book, self.clock = adapter, book, clock
        self.journal = journal or Journal()
        self.notify = notify or (lambda *_: None)
        self.params = {**DEFAULTS, **(params or {})}
        self.groups: dict[str, Group] = {}
        self.blocked_new_entries = False                    # A5: set while an uncertain group exists

    def submit_group(self, sig: dict) -> Group:
        now = self.clock()
        if self.blocked_new_entries:
            raise TransitionError("RECOVERY_PENDING: belirsiz grup var, yeni giriş yok")
        g = Group(sig, now, self.journal, self.params)
        self.groups[g.group_id] = g
        g.to("VALIDATING", now, "schema")
        err = validate_signal(sig)
        if err:
            g.to("FAILED", now, "INVALID_SIGNAL:" + "; ".join(err))
            return g
        ok, why = self.book.reserve(sig)
        if not ok:
            g.to("FAILED", now, "RESERVATION_REFUSED:" + ",".join(why))
            return g
        for lg, sl in zip(g.legs, sig["legs"]):            # the Risk Agent may have reduced the quantities
            lg["requested_quantity"], lg["target_notional"] = sl["requested_quantity"], sl["target_notional"]
        g.to("RISK_RESERVED", now, "reserved")
        g.to("EXECUTION_PENDING", now, "submitting")
        self._submit_legs(g)
        return g

    # ------------------------------------------------------------------ C4 legging
    def _result(self, lg, res):
        """Never trust a missing answer: TIMEOUT / None -> query by client order id (reconciliation)."""
        if res is None or res.get("status") == "TIMEOUT":
            q = self.adapter.query(lg["symbol"], lg["client_order_id"])
            res = q if q is not None else {"status": "UNKNOWN", "filled_qty": 0.0}
        return res

    def _apply(self, lg, res):
        lg["order_status"] = res.get("status")
        lg["filled_qty"] = float(res.get("filled_qty") or 0.0)
        if res.get("avg_price"):
            lg["avg_price"] = float(res["avg_price"])
        lg["commission"] = float(res.get("commission") or lg["commission"])

    def _stop_leg(self, lg, qty):
        side = "SELL" if lg["side"] == "BUY" else "BUY"
        r = self.adapter.place_stop(lg["symbol"], side, qty, lg["catastrophic_stop"], lg["client_order_id"] + "-SL")
        lg["stop_status"] = (r or {}).get("status") or "UNKNOWN"
        return lg["stop_status"] in ("NEW", "ACCEPTED")

    def _submit_legs(self, g: Group):
        now = self.clock()
        submitted = False
        for i, lg in enumerate(g.legs):
            if lg["order_status"] is not None:                 # never send the same leg twice
                continue
            res = self._result(lg, self.adapter.submit(lg["symbol"], lg["side"], lg["requested_quantity"],
                                                       lg["client_order_id"]))
            self._apply(lg, res)
            if not submitted:
                g.to("ORDERS_SUBMITTED", now, f"leg {i} sent", event=res)
                submitted = True
            if lg["filled_qty"] > 0 and not self._stop_leg(lg, lg["filled_qty"]):
                g.to("RECOVERY_REQUIRED", self.clock(), f"STOP_NOT_PLACED:{lg['symbol']}")
                return self._recover(g, can_complete=False)
            if res.get("status") in ("REJECTED", "CANCELED", "EXPIRED", "UNKNOWN"):
                break                                          # do not open further legs on a broken group
        hs = g.hedge_state()
        if hs == "FULLY_HEDGED" and (g.hedge_error_pct() or 0) <= g.params["max_hedge_error_pct"]:
            g.to("FULLY_HEDGED", self.clock(), "all legs filled")
            g.to("ACTIVE", self.clock(), "hedged")
            return g
        if hs == "UNFILLED" and all(lg["order_status"] in ("REJECTED", "CANCELED", "EXPIRED") or
                                     lg["order_status"] is None for lg in g.legs):
            g.to("FAILED", self.clock(), "NO_FILL")
            self.book.release(g.group_id)
            self.notify("GROUP_FAILED", g.view())
            return g
        g.to("RECOVERY_REQUIRED", self.clock(), "HEDGE_INCOMPLETE" if hs != "FULLY_HEDGED" else "HEDGE_ERROR")
        return self._recover(g, can_complete=hs != "FULLY_HEDGED")

    def _recover(self, g: Group, can_complete=True):
        """C4 steps: reconcile all orders, complete the hedge only inside time / attempt / notional limits, else
        reduce-only close what is open.  The group is never recorded as a success; reservation released after."""
        now = self.clock()
        for lg in g.legs:                                     # 1-2: real fill quantities
            if lg["order_status"] not in (None, "REJECTED"):
                q = self.adapter.query(lg["symbol"], lg["client_order_id"])
                if q is not None:
                    self._apply(lg, q)
        first = min([h["at_ms"] for h in g.history if h["new_state"] == "ORDERS_SUBMITTED"] or [now])
        unhedged = sum((lg["avg_price"] or lg["expected_entry_price"]) * g.open_qty(i) for i, lg in enumerate(g.legs)
                       if g.hedge_state() != "FULLY_HEDGED")
        within = (now - first) <= g.params["max_partial_fill_duration_ms"] and \
            g.recovery_attempts < g.params["max_recovery_attempts"] and unhedged <= g.params["max_unhedged_notional"]
        if can_complete and within:
            g.recovery_attempts += 1
            for i, lg in enumerate(g.legs):
                miss = lg["requested_quantity"] - lg["filled_qty"]
                if miss <= 1e-12:
                    continue
                cid = f"{lg['client_order_id']}-R{g.recovery_attempts}"     # new id: never a blind resend
                res = self._result({**lg, "client_order_id": cid}, self.adapter.submit(lg["symbol"], lg["side"], miss, cid))
                if res.get("status") in FILLED_LIKE:
                    add = float(res.get("filled_qty") or 0)
                    if add > 0:
                        lg["avg_price"] = ((lg["avg_price"] or 0) * lg["filled_qty"] + float(res.get("avg_price") or
                                                                                              lg["expected_entry_price"]) * add) / (lg["filled_qty"] + add)
                        lg["filled_qty"] += add
                        self._stop_leg(lg, lg["filled_qty"])
            if g.hedge_state() == "FULLY_HEDGED" and (g.hedge_error_pct() or 0) <= g.params["max_hedge_error_pct"]:
                g.to("FULLY_HEDGED", self.clock(), "hedge completed in recovery")
                g.to("ACTIVE", self.clock(), "hedged")
                return g
        # 5: risk-reducing close of every open leg (reduce-only)
        self._close_all(g, "RECOVERY_CLOSE")
        g.to("FAILED", self.clock(), "FAILED_GROUP_EXECUTION")
        self.book.release(g.group_id, keep_symbols=[lg["symbol"] for i, lg in enumerate(g.legs) if g.open_qty(i) > 0])
        self.notify("GROUP_RECOVERY", g.view())
        return g

    def _close_all(self, g: Group, why, frac=1.0):
        for i, lg in enumerate(g.legs):
            q = g.open_qty(i) * frac
            if q <= 1e-12:
                continue
            side = "SELL" if lg["side"] == "BUY" else "BUY"
            cid = f"{lg['client_order_id']}-X{len(g.history)}"
            res = self._result({**lg, "client_order_id": cid},
                               self.adapter.submit(lg["symbol"], side, q, cid, reduce_only=True))
            if res.get("status") in FILLED_LIKE:
                done = float(res.get("filled_qty") or 0)
                px = float(res.get("avg_price") or lg["avg_price"])
                lg["exit_price"] = ((lg["exit_price"] or 0) * lg["closed_qty"] + px * done) / (lg["closed_qty"] + done) \
                    if lg["closed_qty"] + done > 0 else px
                lg["closed_qty"] += done
        return g

    # ------------------------------------------------------------------ exits / events
    def exit_group(self, group_id, reason="EXIT_SIGNAL"):
        g = self.groups[group_id]
        g.to("EXIT_REQUESTED", self.clock(), reason)
        self._close_all(g, reason)
        if all(g.open_qty(i) <= 1e-12 for i in range(len(g.legs))):
            g.to("CLOSED", self.clock(), reason)
            self.book.release(group_id)
        else:
            g.to("PARTIALLY_CLOSED", self.clock(), "close incomplete")
            g.to("RECOVERY_REQUIRED", self.clock(), "EXIT_INCOMPLETE")
        return g

    def partial_tp(self, group_id, fraction):
        """C7: proportional close of every leg -> the hedge ratio / basket weights stay unchanged (within tolerance)."""
        g = self.groups[group_id]
        if not 0 < fraction < 1:
            raise ValueError("fraction 0..1")
        before = g.hedge_error_pct()
        self._close_all(g, "GROUP_PARTIAL_TP", fraction)
        g.to("PARTIALLY_CLOSED", self.clock(), f"partial tp {fraction:.2f}")
        after = g.hedge_error_pct()
        if after is not None and after > g.params["max_hedge_error_pct"]:
            g.to("RECOVERY_REQUIRED", self.clock(), "HEDGE_ERROR_AFTER_PARTIAL_TP")
            return g
        g.to("ACTIVE", self.clock(), "partial tp done")
        g.last_partial = {"hedge_error_before": before, "hedge_error_after": after}
        return g

    def on_leg_closed_externally(self, group_id, symbol, qty, price, reason="LEG_STOP"):
        """C5: a catastrophic leg stop or a manual close of one leg -> the group never stays ACTIVE."""
        g = self.groups[group_id]
        for lg in g.legs:
            if lg["symbol"] == symbol:
                lg["exit_price"] = price
                lg["closed_qty"] = min(lg["filled_qty"], lg["closed_qty"] + qty)
        g.to("RECOVERY_REQUIRED", self.clock(), reason)
        self.notify("GROUP_LEG_CLOSED", g.view())
        # remaining legs are now an unhedged directional exposure: close them (reduce-only)
        self._close_all(g, "HEDGE_LOST")
        if all(g.open_qty(i) <= 1e-12 for i in range(len(g.legs))):
            g.to("CLOSED", self.clock(), "closed after " + reason)
            self.book.release(group_id)
        return g

    # ------------------------------------------------------------------ A5 restart
    def recover_on_start(self, exchange_positions: dict) -> list[dict]:
        """Rebuild from the journal and compare with the exchange (symbol -> signed qty).  Any group whose recorded
        open quantities do not match the exchange -> RECOVERY_REQUIRED and NO new entries until resolved."""
        issues = []
        for gid, last in self.journal.last_states().items():
            if last["new_state"] in TERMINAL:
                continue
            for lg in last["legs"]:
                want = (lg["filled_qty"] or 0) - (lg["closed_qty"] or 0)
                want = want if lg["side"] == "BUY" else -want
                have = float(exchange_positions.get(lg["symbol"]) or 0.0)
                if not math.isclose(want, have, rel_tol=1e-9, abs_tol=1e-12):
                    issues.append({"group_id": gid, "symbol": lg["symbol"], "journal_qty": want, "exchange_qty": have,
                                   "last_state": last["new_state"]})
            if not any(i["group_id"] == gid for i in issues) and last["new_state"] not in ("ACTIVE", "FULLY_HEDGED"):
                issues.append({"group_id": gid, "symbol": None, "journal_qty": None, "exchange_qty": None,
                               "last_state": last["new_state"], "reason": "INTERRUPTED_TRANSITION"})
        self.blocked_new_entries = bool(issues)
        return issues


def basket_quantities(gross_notional, weights: dict, prices: dict, steps: dict, min_qty: dict) -> dict:
    """Signed target weights (Σ|w| = 1) -> quantities on step sizes; reports the realised weights."""
    out, tot = {}, 0.0
    for s, w in weights.items():
        q = _floor_step(abs(w) * gross_notional / prices[s], steps[s])
        out[s] = {"qty": q, "side": "BUY" if w > 0 else "SELL", "notional": q * prices[s],
                  "below_min_qty": q < float(min_qty.get(s, 0))}
        tot += q * prices[s]
    for s in out:
        out[s]["realised_weight"] = (out[s]["notional"] / tot) if tot else None
    return out
