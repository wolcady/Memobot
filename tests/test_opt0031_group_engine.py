"""OPT-003.1 C8 - the 16 acceptance scenarios of the multi-leg engine on a MOCK exchange (nothing is sent anywhere)."""
import threading

import pytest

from execution_agent import group_engine as GE
from execution_agent.multileg import group_gate


class Mock:
    """script: {client_order_id: result | [results...]}; default: FILLED at the requested qty."""

    def __init__(self, script=None, query=None, stop_ok=True, prices=None):
        self.script, self.q, self.stop_ok = dict(script or {}), dict(query or {}), stop_ok
        self.sent, self.stops = [], []
        self.prices = prices or {"AUSDT": 10.0, "BUSDT": 20.0, "CUSDT": 5.0}

    def submit(self, symbol, side, qty, cid, reduce_only=False):
        self.sent.append((symbol, side, qty, cid, reduce_only))
        r = self.script.get(cid)
        if isinstance(r, list):
            r = r.pop(0)
        return r if r is not None else {"status": "FILLED", "filled_qty": qty, "avg_price": self.prices[symbol]}

    def query(self, symbol, cid):
        return self.q.get(cid)

    def place_stop(self, symbol, side, qty, px, cid):
        self.stops.append((symbol, side, qty, px))
        return {"status": "NEW" if self.stop_ok else "REJECTED"}

    def cancel(self, symbol, cid):
        return {"status": "CANCELED"}


def sig(gid="g1", beta=2.0, qa=10.0, qb=1.0, strategy="S17_COINTEGRATION_PAIRS", kind="PAIR", legs=None, budget=50.0):
    legs = legs or [
        {"symbol": "AUSDT", "side": "BUY", "requested_quantity": qa, "target_notional": qa * 10, "expected_entry_price": 10.0,
         "catastrophic_stop": 9.0, "expected_cost": 0.1, "client_order_id": f"{gid}-A", "execution_cycle_id": "c1"},
        {"symbol": "BUSDT", "side": "SELL", "requested_quantity": qb * beta * 5, "target_notional": qb * beta * 100,
         "expected_entry_price": 20.0, "catastrophic_stop": 21.0, "expected_cost": 0.1, "client_order_id": f"{gid}-B",
         "execution_cycle_id": "c1"}]
    return {"signal_type": kind, "group_id": gid, "strategy_id": strategy, "strategy_version": "1", "signal_id": gid,
            "model_versions": {"SM10": "1"}, "legs": legs, "target_weights": [0.5, -0.5], "hedge_ratio": beta,
            "group_risk_budget": budget, "expected_group_cost": 0.2, "required_margin": None,
            "required_position_slots": len(legs), "maximum_execution_delay": 3000, "execution_constraints": {},
            "recovery_policy": "CLOSE_REDUCE_ONLY"}


class MemBook:
    """TEST DOUBLE ONLY (the old in-engine book): exercises the engine's reserve / release calls on a mock exchange.
    The real book is the Risk Agent (RiskAgentBook -> RiskManager.reserve_group), tested below.  Atomic group reservation.  `limits`: max_total_risk, max_margin, max_positions, max_positions_per_symbol (1),
    leverage.  `guard_check(strategy_id, symbols) -> list[str]`: daily stop / daily loss / entry guards for the
    strategy and for every leg symbol (empty = allowed)."""

    def __init__(self, limits: dict, guard_check=None):
        self.limits = dict(limits)
        self.guard_check = guard_check
        self._lock = threading.Lock()
        self.reservations: dict[str, dict] = {}
        self.owner: dict[str, tuple] = {}                 # symbol -> (strategy_id, group_id or position id)
        self.used = {"risk": 0.0, "margin": 0.0, "slots": 0}

    def set_external(self, risk=0.0, margin=0.0, slots=0, owners=None):
        """Single-symbol positions already open (from the Risk Agent) - they share the same limits."""
        with self._lock:
            self.used = {"risk": float(risk), "margin": float(margin), "slots": int(slots)}
            for s, o in (owners or {}).items():
                self.owner[s] = o

    def reserve(self, sig: dict) -> tuple[bool, list[str]]:
        legs = sig["legs"]
        lev = float(self.limits.get("leverage") or 1.0)
        risk = sum(GE.leg_stop_loss(lg) for lg in legs) + float(sig.get("expected_group_cost") or 0)
        margin = float(sig.get("required_margin") or sum(lg["target_notional"] for lg in legs) / lev)
        slots = len(legs)
        with self._lock:                                   # check + book in one critical section (no race)
            why = []
            if sig["group_id"] in self.reservations:
                return False, ["DUPLICATE_GROUP"]
            if risk > float(sig["group_risk_budget"]) + 1e-9:
                why.append(f"GROUP_RISK_ABOVE_BUDGET:{risk:.2f}>{sig['group_risk_budget']}")
            if self.used["risk"] + risk > float(self.limits["max_total_risk"]) + 1e-9:
                why.append("TOTAL_RISK_LIMIT")
            if self.used["margin"] + margin > float(self.limits["max_margin"]) + 1e-9:
                why.append("MARGIN_INSUFFICIENT")
            if self.used["slots"] + slots > int(self.limits["max_positions"]):
                why.append("POSITION_SLOTS_INSUFFICIENT")
            for lg in legs:
                o = self.owner.get(lg["symbol"])
                if o is not None:
                    why.append(f"SYMBOL_OWNED:{lg['symbol']}:{o[0]}")      # C6: one-way mode would merge positions
                mq = lg.get("min_qty")
                if mq is not None and lg["requested_quantity"] < mq:
                    why.append(f"MIN_QTY:{lg['symbol']}")
            if self.guard_check is not None:
                why += list(self.guard_check(sig["strategy_id"], [lg["symbol"] for lg in legs]) or [])
            if why:
                return False, why
            self.reservations[sig["group_id"]] = {"risk": risk, "margin": margin, "slots": slots,
                                                  "symbols": [lg["symbol"] for lg in legs]}
            self.used["risk"] += risk
            self.used["margin"] += margin
            self.used["slots"] += slots
            for lg in legs:
                self.owner[lg["symbol"]] = (sig["strategy_id"], sig["group_id"])
            return True, []

    def release(self, group_id, keep_symbols=()):
        """Only after reconciliation.  keep_symbols: legs that are still open stay owned (and keep their slot)."""
        with self._lock:
            r = self.reservations.pop(group_id, None)
            if r is None:
                return None
            kept = [s for s in r["symbols"] if s in keep_symbols]
            frac = len(kept) / len(r["symbols"]) if r["symbols"] else 0.0
            self.used["risk"] -= r["risk"] * (1 - frac)
            self.used["margin"] -= r["margin"] * (1 - frac)
            self.used["slots"] -= r["slots"] - len(kept)
            if kept:
                self.reservations[group_id] = {"risk": r["risk"] * frac, "margin": r["margin"] * frac,
                                               "slots": len(kept), "symbols": kept}
            for s in r["symbols"]:
                if s not in kept and self.owner.get(s, (None, None))[1] == group_id:
                    self.owner.pop(s, None)
            return r


LIM = {"max_total_risk": 100.0, "max_margin": 10_000.0, "max_positions": 4, "leverage": 1}


def engine(mock, t=None, guard=None, lim=LIM):
    t = t or [0]
    return GE.GroupExecutor(mock, MemBook(lim, guard), clock=lambda: t[0]), t


def test_01_normal_pair_entry_with_leg_stops():
    m = Mock()
    ex, _ = engine(m)
    g = ex.submit_group(sig())
    assert g.state == "ACTIVE" and len(m.stops) == 2 and g.hedge_error_pct() == pytest.approx(0.0)
    assert [h["new_state"] for h in g.history][:6] == ["GROUP_CREATED", "VALIDATING", "RISK_RESERVED", "EXECUTION_PENDING",
                                                         "ORDERS_SUBMITTED", "FULLY_HEDGED"]


def test_02_first_leg_rejected_nothing_else_sent():
    m = Mock({"g1-A": {"status": "REJECTED", "filled_qty": 0}})
    ex, _ = engine(m)
    g = ex.submit_group(sig())
    assert g.state == "FAILED" and [s[3] for s in m.sent] == ["g1-A"] and ex.book.used["slots"] == 0


def test_03_second_leg_rejected_first_closed_reduce_only():
    m = Mock({"g1-B": {"status": "REJECTED", "filled_qty": 0}, "g1-B-R1": {"status": "REJECTED", "filled_qty": 0}})
    ex, _ = engine(m)
    g = ex.submit_group(sig())
    closes = [s for s in m.sent if s[4]]
    assert g.state == "FAILED" and closes == [("AUSDT", "SELL", 10.0, closes[0][3], True)]
    assert ex.book.used["slots"] == 0 and "AUSDT" not in ex.book.owner


def test_04_partial_fill_completed_in_recovery():
    m = Mock({"g1-B": {"status": "PARTIALLY_FILLED", "filled_qty": 4.0, "avg_price": 20.0}})
    ex, _ = engine(m)
    g = ex.submit_group(sig())
    assert g.state == "ACTIVE" and g.legs[1]["filled_qty"] == pytest.approx(10.0) and g.recovery_attempts == 1


def test_05_timeout_reconciled_by_query_no_resend():
    m = Mock({"g1-B": {"status": "TIMEOUT"}}, query={"g1-B": {"status": "FILLED", "filled_qty": 10.0, "avg_price": 20.0}})
    ex, _ = engine(m)
    g = ex.submit_group(sig())
    assert g.state == "ACTIVE" and [s[3] for s in m.sent].count("g1-B") == 1


def test_06_duplicate_group_and_no_double_leg():
    m = Mock()
    ex, _ = engine(m)
    ex.submit_group(sig())
    ok, why = ex.book.reserve(sig())
    assert not ok and why == ["DUPLICATE_GROUP"]
    assert len({s[3] for s in m.sent}) == len(m.sent)


def test_07_hedge_error_above_limit_closes():
    m = Mock({"g1-B": {"status": "FILLED", "filled_qty": 10.0, "avg_price": 30.0}})    # notional ratio 3 vs beta 2
    ex, _ = engine(m)
    g = ex.submit_group(sig())
    assert g.state == "FAILED" and any(s[4] for s in m.sent)


def test_08_risk_reservation_is_atomic_under_threads():
    ex, _ = engine(Mock(), lim={**LIM, "max_total_risk": 25.0})
    res = []
    th = [threading.Thread(target=lambda i=i: res.append(ex.book.reserve(sig(f"g{i}", qa=10, qb=1.0))[0])) for i in range(8)]
    for x in th:
        x.start()
    for x in th:
        x.join()
    assert res.count(True) == 1 and ex.book.used["risk"] <= 25.0


def test_09_margin_insufficient():
    ex, _ = engine(Mock(), lim={**LIM, "max_margin": 50.0})
    g = ex.submit_group(sig())
    assert g.state == "FAILED" and "MARGIN_INSUFFICIENT" in g.history[-1]["reason"]


def test_10_position_slots_insufficient():
    ex, _ = engine(Mock(), lim={**LIM, "max_positions": 1})
    g = ex.submit_group(sig())
    assert g.state == "FAILED" and "POSITION_SLOTS_INSUFFICIENT" in g.history[-1]["reason"]


def test_11_group_exit_releases():
    m = Mock()
    ex, _ = engine(m)
    ex.submit_group(sig())
    g = ex.exit_group("g1")
    assert g.state == "CLOSED" and ex.book.used["slots"] == 0 and ex.book.used["risk"] == pytest.approx(0)
    p = g.pnl()
    assert p["group_net_pnl"] == pytest.approx(0.0) and p["initial_risk"] == pytest.approx(10 * 1 + 10 * 1)


def test_12_catastrophic_leg_stop_never_leaves_group_active():
    m = Mock()
    ex, _ = engine(m)
    ex.submit_group(sig())
    g = ex.on_leg_closed_externally("g1", "AUSDT", 10.0, 9.0, "LEG_STOP")
    assert g.state == "CLOSED" and "RECOVERY_REQUIRED" in [h["new_state"] for h in g.history]
    assert g.pnl()["realized_gross"] < 0


def test_13_restart_recovery_detects_mismatch_and_blocks(tmp_path):
    j = GE.Journal(str(tmp_path / "groups.jsonl"))
    ex = GE.GroupExecutor(Mock(), MemBook(LIM), clock=lambda: 0, journal=j)
    ex.submit_group(sig())
    ex2 = GE.GroupExecutor(Mock(), MemBook(LIM), clock=lambda: 0, journal=GE.Journal(str(tmp_path / "groups.jsonl")))
    assert ex2.recover_on_start({"AUSDT": 10.0, "BUSDT": -10.0}) == [] and not ex2.blocked_new_entries
    iss = ex2.recover_on_start({"AUSDT": 10.0})
    assert iss and iss[0]["symbol"] == "BUSDT" and ex2.blocked_new_entries
    with pytest.raises(GE.TransitionError):
        ex2.submit_group(sig("g2"))


def test_14_manual_leg_close_triggers_recovery():
    m = Mock()
    ex, _ = engine(m)
    ex.submit_group(sig())
    g = ex.on_leg_closed_externally("g1", "BUSDT", 10.0, 20.0, "MANUAL_LEG_CLOSE")
    assert g.state == "CLOSED" and g.history[-2]["reason"] == "MANUAL_LEG_CLOSE"


def test_15_group_partial_tp_keeps_hedge_ratio():
    m = Mock()
    ex, _ = engine(m)
    ex.submit_group(sig())
    g = ex.partial_tp("g1", 0.5)
    assert g.state == "ACTIVE" and g.open_qty(0) == pytest.approx(5.0) and g.open_qty(1) == pytest.approx(5.0)
    assert g.last_partial["hedge_error_after"] == pytest.approx(0.0)


def test_16_conflicting_strategy_ownership_blocks():
    ex, _ = engine(Mock())
    ex.book.set_external(owners={"AUSDT": ("S02_EMA_TREND", "pos-1")})
    g = ex.submit_group(sig())
    assert g.state == "FAILED" and "SYMBOL_OWNED:AUSDT:S02_EMA_TREND" in g.history[-1]["reason"]


def test_stop_not_placed_goes_to_recovery_and_closes():
    m = Mock(stop_ok=False)
    ex, _ = engine(m)
    g = ex.submit_group(sig())
    assert g.state == "FAILED" and any(s[4] for s in m.sent)


def test_guard_check_and_schema_and_gate_stays_closed():
    ex, _ = engine(Mock(), guard=lambda sid, syms: ["DAILY_STOP_LIMIT"] if syms else [])
    assert ex.submit_group(sig()).state == "FAILED"
    bad = sig()
    bad["legs"][0]["catastrophic_stop"] = 11.0
    assert any("yanlış tarafta" in e for e in GE.validate_signal(bad))
    assert "MULTI_LEG_EXECUTION_NOT_ENABLED" in group_gate(bad, None, ex)       # default settings: still closed


def test_basket_quantities_weights():
    q = GE.basket_quantities(1000, {"AUSDT": 0.5, "BUSDT": -0.5}, {"AUSDT": 10, "BUSDT": 20}, {"AUSDT": 0.1, "BUSDT": 0.1}, {})
    assert q["AUSDT"]["side"] == "BUY" and q["BUSDT"]["qty"] == pytest.approx(25.0)


# ============================================================================ OPT-UNIFIED: the real book is the Risk Agent
# Every price / quote / filter below is a SYNTHETIC TEST FIXTURE (tests.test_risk); nothing is sent anywhere.
def _risk_book(gates=(), pol=None):
    from tests.test_risk import NORMAL, T0, rm
    m, _ = rm()
    p = NORMAL if pol is None else pol
    book = GE.RiskAgentBook(m, lambda s: (p if p != "NONE" else None), lambda t: list(gates), clock=lambda: T0 + 2000)
    return m, book


def rsig(gid="rg1", qa=10.0, qb=10.0):
    return sig(gid, legs=[
        {"symbol": "BTCUSDT", "side": "BUY", "requested_quantity": qa, "target_notional": qa * 100,
         "expected_entry_price": 100.0, "catastrophic_stop": 97.0, "expected_cost": 0.1, "client_order_id": f"{gid}-A",
         "execution_cycle_id": "c1"},
        {"symbol": "ETHUSDT", "side": "SELL", "requested_quantity": qb, "target_notional": qb * 100,
         "expected_entry_price": 100.0, "catastrophic_stop": 103.0, "expected_cost": 0.1, "client_order_id": f"{gid}-B",
         "execution_cycle_id": "c1"}], budget=1e9)


def test_unified_group_reserved_in_risk_agent_and_scaled_down():
    m, book = _risk_book()
    s = rsig()
    ok, why = book.reserve(s)
    assert ok and why == []
    d = book.last_decision
    assert d["decision"] == "APPROVE_REDUCED" and 0 < d["scale"] < 1          # 25 USDT budget < requested risk
    qa, qb = (lg["requested_quantity"] for lg in s["legs"])
    assert qa < 10 and qb < 10 and qa == pytest.approx(qb, abs=0.001)          # same factor on every leg
    assert m.reserved()["slots"] == 2 and m.reserved()["risk"] <= 25.0 + 1e-6  # in the SAME book as single entries
    assert book.reserve(rsig())[1] == ["DUPLICATE_GROUP"] or not book.reserve(rsig())[0]
    book.release("rg1")
    assert m.reserved()["slots"] == 0


def test_unified_kill_switch_blocks_and_releases():
    m, book = _risk_book(gates=[{"code": "KILL_SWITCH"}])
    ok, why = book.reserve(rsig())
    assert not ok and why == ["GATE_KILL_SWITCH"] and m.reserved()["slots"] == 0
    mock = Mock(prices={"BTCUSDT": 100.0, "ETHUSDT": 100.0})
    g = GE.GroupExecutor(mock, book, clock=lambda: 0).submit_group(rsig("rg2"))
    assert g.state == "FAILED" and mock.sent == [] and mock.stops == []


def test_unified_news_wait_and_single_position_conflict():
    m, book = _risk_book(pol="NONE")
    ok, why = book.reserve(rsig())
    assert not ok and "NEWS_WAIT:BTCUSDT" in why
    from tests.test_risk import approve, cand
    m2, book2 = _risk_book()
    assert approve(m2, cand(sid="single"))[0]                                  # a single-symbol BTC entry
    ok, why = book2.reserve(rsig())
    assert not ok and "DUPLICATE_OR_EXISTING_POSITION:BTCUSDT" in why


def test_unified_group_caps_only_tighten_and_engine_without_risk_agent_refuses():
    from tests.test_risk import NORMAL, T0, rm
    m, _ = rm()
    b = GE.RiskAgentBook(m, lambda s: NORMAL, lambda t: [], clock=lambda: T0 + 2000, caps={"max_group_risk_usdt": 15.0})
    s = rsig()
    assert b.reserve(s)[0] and b.last_decision["planned_risk_usdt"] <= 15.0 + 1e-6
    mock = Mock()
    g = GE.GroupExecutor(mock, GE.NoRiskAgentBook(), clock=lambda: 0).submit_group(sig("nr"))
    assert g.state == "FAILED" and mock.sent == []


def test_orchestrator_routes_group_and_strategy_never_reaches_exchange_directly():
    from orchestrator.orchestrator import Orchestrator
    assert hasattr(Orchestrator, "submit_group") and hasattr(Orchestrator, "group_gates")
    import inspect

    from strategy_agent.suite import agent as SA
    src = inspect.getsource(SA)
    assert "group_engine(" not in src and "RiskBook" not in src


def test_tiny_risk_room_refuses_instead_of_rounding_up():
    from tests.test_risk import NORMAL, T0, rm
    m, _ = rm()
    b = GE.RiskAgentBook(m, lambda s: NORMAL, lambda t: [], clock=lambda: T0 + 2000, caps={"max_group_risk_usdt": 5.0})
    ok, why = b.reserve(rsig())
    assert not ok and "RISK_BUDGET_BELOW_MIN_QTY:BTCUSDT" in why and m.reserved()["slots"] == 0
