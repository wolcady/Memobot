"""Orchestrator tests (scenarios 1-12 + config + full-stack integration).  Every packet, quote,
book level, news context and account value is a SYNTHETIC TEST FIXTURE.  No Binance access, no
account, no exchange order.

StubStrategy is a TEST DOUBLE of the Strategy Agent's orchestrated interface (on_bar / on_time /
on_news / current_policy / prefill_problems / syms[s].policy) so that each test controls the
candidate; its pre-fill rules are the real Strategy Agent code.  The last test uses the REAL
Strategy, News and Data agents end to end."""
import json
import sqlite3
from types import SimpleNamespace

import pytest

from execution_agent.agent import ExecutionAgent
from execution_agent.store import ExecutionStore
from orchestrator.orchestrator import Orchestrator
from orchestrator.view import handle_orchestrator_api
from risk_agent.manager import RiskManager
from strategy_agent.agent import StrategyAgent
from strategy_agent.policy import NewsPolicy
from strategy_agent.store import StrategyStore

from .test_execution import BAR, IV, LAT, T0, TD, C as XC, Mkt, cand

NOW = T0 + 2000
CUT = T0 + 1000


def pol(mode="NORMAL", allowed=("LONG", "SHORT"), sid="p"):
    return {"mode": mode, "allowed_directions": list(allowed), "constraints": [], "coverage": {"status": "OK"},
            "reason_codes": [] if mode == "NORMAL" else [f"FIXTURE_{mode}"], "news_policy_snapshot_id": f"{sid}-{mode}",
            "upcoming": [], "notes": []}


NORMAL, WAIT, HALT = pol(), pol("WAIT", ()), pol("HALTED", ())


class StubStrategy:
    """TEST DOUBLE (see module doc)."""
    orchestrated = True
    config_hash = "stub-strategy"
    storage_failed = False

    def __init__(self, c, calls):
        self.sc, self.calls, self.records = c.strategy, calls, []
        self.policy = NewsPolicy(c, None)                 # real fingerprint function
        self.syms = {s: SimpleNamespace(policy=None, last_snap={"warm": True}) for s in c.symbols}
        self.pol = {s: NORMAL for s in c.symbols}         # policy seen during on_bar
        self.now_pol = None                               # policy returned by a later current_policy()
        self.direction = {s: "LONG" for s in c.symbols}
        self.stop = {"BTCUSDT": 98.0, "ETHUSDT": 98.0}
        self.raise_on_bar = False

    def variant_id(self):
        return "stub"

    def on_bar(self, sym, candle, meta):
        self.calls.append(("strategy.on_bar", sym))
        if self.raise_on_bar:
            raise RuntimeError("fixture strategy failure")
        t, p = meta["decision_cutoff_ms"], self.pol[sym]
        self.syms[sym].policy = p
        d = self.direction[sym]
        raw = {"S1_EMA_PULLBACK": {"result": d or "NONE"}, "S2_EMA_CROSS": {"result": "NONE"},
               "S4_TD9_PULLBACK": {"result": "NONE"}}
        sid = f"sig-{sym}-{candle['open_time_ms']}"
        allowed = d is not None and d in p["allowed_directions"]
        blocked = [] if allowed or d is None else [{"direction": d, "strategies": ["S1_EMA_PULLBACK"],
                                                    "policy_mode": p["mode"], "reason": "NEWS_" + p["mode"]}]
        ev = {"record_kind": "evaluation", "record_id": "ev-" + sid, "evaluation_id": "ev-" + sid, "symbol": sym,
              "raw_technical_results": raw, "final_result": d if allowed else "HOLD",
              "entry_permission": "ALLOWED" if allowed else ("BLOCKED" if d else "NOT_APPLICABLE"),
              "blocked": blocked, "reason_codes": [] if allowed else (["NEWS_" + p["mode"]] if d else ["NO_TECHNICAL_SIGNAL"]),
              "signal_id": sid if allowed else None, "news_policy_snapshot_id": p["news_policy_snapshot_id"],
              "news_policy_mode": p["mode"], "allowed_directions": p["allowed_directions"], "policy": p,
              "strategy_versions": {"S1_EMA_PULLBACK": "fixture"}, "config_hash": self.config_hash}
        out = [ev]
        if allowed:
            c = cand(sym=sym, d=d, stop=self.stop[sym] if d == "LONG" else 102.0, sid=sid, t=t,
                     bar=candle["open_time_ms"], valid_until_ms=candle["open_time_ms"] + 2 * IV)
            out.append({**c, "record_kind": "signal", "record_id": sid})
        self.records += out
        return out

    def on_time(self, t, force=False):
        return []

    def on_news(self, p, t):
        return []

    def current_policy(self, sym, t):
        self.calls.append(("strategy.current_policy", sym))
        return self.now_pol or self.syms[sym].policy or self.pol[sym]

    def prefill_problems(self, c, fill, at, model="ORDER_BOOK", pol=None):
        return StrategyAgent.prefill_problems(self, c, fill, at, model, pol)


class StubNews:
    """TEST DOUBLE of the News Agent's coverage/quality queries (all fixture sources healthy)."""

    def coverage(self, sym, t):
        return {}

    def quality(self, cov, failures):
        return {"state": "READY", "reason_codes": []}


def C(**x):
    c = XC(**x)
    c.orchestrator.allow_test_fixture = True
    return c


def stack(c=None, stores=None, calls=None, clock=None, prices=None, restore_ms=TD, **x):
    c = c or C(**x)
    stores = stores or {}
    calls = calls if calls is not None else []
    m = Mkt()
    for s in m.syms:
        m.snap(s, TD)
        m.px(s, (prices or {}).get(s, 100.0), TD)
    rm = RiskManager(c, "REPLAY", run_id="r-o", data=m, store=stores.get("risk"))
    rm.update(TD, force=True)
    ex = ExecutionAgent(c, "TEST_FIXTURE", run_id="x-o", data=m, risk=rm, store=stores.get("exec") or ExecutionStore(),
                        restore_ms=restore_ms)
    st = StubStrategy(c, calls)
    ex.attach_strategy(st)
    orc = Orchestrator(c, "TEST_FIXTURE", data=m, news=StubNews(), strategy=st, risk=rm, execution=ex,
                       store=stores.get("orch"), run_id="o", restore_ms=restore_ms, clock=clock)
    # spies (call order only; behaviour unchanged)
    for name, obj in (("risk.on_candidate", rm), ("execution.on_approved", ex)):
        meth = name.split(".")[1]
        orig = getattr(obj, meth)

        def wrap(*a, _o=orig, _n=name, **k):
            calls.append((_n, a[0]["symbol"]))
            return _o(*a, **k)
        setattr(obj, meth, wrap)
    return SimpleNamespace(c=c, m=m, rm=rm, ex=ex, st=st, o=orc, calls=calls)


def packet(sym="BTCUSDT", bo=BAR, state="READY", cut=CUT, reasons=()):
    return {"event_type": "bar_closed", "symbol": sym, "snapshot_id": f"d-{sym}-{bo}", "bar_open_time_ms": bo,
            "decision_cutoff_at_ms": cut, "available_at_ms": cut, "data_mode": "TEST_FIXTURE", "schema_version": "fx",
            "candle": {"open_time_ms": bo, "open": 100, "high": 100.4, "low": 99.6, "close": 100.0, "closed": True},
            "quality": {"state": state, "reason_codes": list(reasons)}, "book_sync": {"state": "SYNCED"}}


def ctx(p, cut=None):
    return {"event_type": "news_context", "news_snapshot_id": "n-" + p["snapshot_id"], "data_snapshot_id": p["snapshot_id"],
            "decision_cutoff_at_ms": p["decision_cutoff_at_ms"] if cut is None else cut,
            "available_at_ms": p["decision_cutoff_at_ms"], "quality": {"state": "READY", "reason_codes": []},
            "coverage": {"required_missing": []}, "counts": {}}


def bar(S, p=None, now=NOW, c=None):
    p = p or packet()
    out = S.o.on_data([p], [c if c is not None else ctx(p)], now)
    return out + S.o.after(now)


def runs(S, sym=None):
    return [r for r in S.o.records if r["record_kind"] == "run" and (sym is None or r["symbol"] == sym)]


def events(S, e):
    return [r for r in S.o.records if r["record_kind"] == "event" and r["event"] == e]


def names(S):
    return [n for n, _ in S.calls]


def arrive(S, t=NOW + LAT + 1):
    S.o.before(t)
    return S.o.after(t)


# 1 -------------------------------------------------------------------------------------------
def test_01_agents_called_in_order_and_results_recorded_unchanged():
    S = stack()
    bar(S)
    n = names(S)
    assert n.index("strategy.on_bar") < n.index("strategy.current_policy") < n.index("risk.on_candidate") \
        < n.index("execution.on_approved")
    r = runs(S)[0]
    assert [s["step"] for s in r["steps"]] == ["WAITING_FOR_DATA", "WAITING_FOR_NEWS", "EVALUATING_STRATEGY",
                                               "WAITING_FOR_RISK", "READY_FOR_PAPER_EXECUTION"]
    assert r["outcome"] == "SIMULATED_ORDER_SUBMITTED" and r["counts"] == {
        "raw_candidates": 1, "raw_signals_ignored": 0, "news_passed": 1, "risk_approved": 1, "orders_simulated": 1}
    ev = [x for x in S.st.records if x["record_kind"] == "evaluation"][0]
    assert r["strategy"]["raw_technical_results"] == ev["raw_technical_results"]       # unchanged
    assert r["decision_cutoff_at_ms"] == CUT == r["news"]["decision_cutoff_at_ms"]
    assert r["data"]["snapshot_id"] == "d-BTCUSDT-" + str(BAR) and r["news"]["news_snapshot_id"].startswith("n-")
    dec = [x for x in S.rm.records if x["record_kind"] == "decision"][0]
    assert r["risk"]["decision_id"] == dec["record_id"] and r["risk"]["quantity"] == dec["quantity"]
    assert r["execution"]["state"] == "SUBMITTED_SIMULATED"
    arrive(S)                                            # execution re-validates and fills on its own
    assert S.ex.orders[r["execution"]["order_id"]]["state"] in ("FILLED", "PARTIALLY_FILLED")
    assert events(S, "EXECUTION_EVENT")
    assert all(c["outcome"] == "OK" for c in r["calls"]) and all("duration_ms_wall" in c for c in r["calls"])


# 2 -------------------------------------------------------------------------------------------
def test_02_same_bar_twice_creates_no_second_candidate_or_order():
    S = stack()
    p = packet()
    bar(S, p)
    n_bar = names(S).count("strategy.on_bar")
    n_ord = len(S.ex.orders)
    bar(S, p, now=NOW + 50)
    assert names(S).count("strategy.on_bar") == n_bar and names(S).count("execution.on_approved") == 1
    assert len(S.ex.orders) == n_ord and len(runs(S)) == 1 and events(S, "DUPLICATE_RUN_IGNORED")
    sig = [x for x in S.st.records if x["record_kind"] == "signal"][0]  # same candidate via another path
    dec = [x for x in S.rm.records if x["record_kind"] == "decision"][0]
    ok, _, recs = S.ex.on_approved(sig, NORMAL, dec, NOW + 60)
    assert recs == [] and len(S.ex.orders) == n_ord


# 3 -------------------------------------------------------------------------------------------
def test_03_data_agent_failure_blocks_new_entries():
    S = stack()
    bar(S, packet(state="STALE", reasons=["SOURCE_UNAVAILABLE"]))
    r = runs(S)[0]
    assert r["outcome"] == "BLOCKED" and "DATA_STALE" in r["outcome_reasons"]
    assert "risk.on_candidate" not in names(S) and not S.ex.orders
    S = stack()
    rec = SimpleNamespace(recv_ms=NOW - 100, symbol="BTCUSDT")

    def boom(_):
        raise ConnectionError("fixture: data agent failed")
    assert S.o.data_process(boom, rec) == []
    bar(S)
    r = runs(S)[0]
    assert r["outcome"] == "BLOCKED" and "AGENT_ERROR_DATA" in r["outcome_reasons"]
    assert "risk.on_candidate" not in names(S)
    a = S.o.view(NOW)["agents"]["data"]
    assert a["status"] == "ERROR" and "ConnectionError" in a["last_error"]["error"]
    # a failure on a BTC record does not invalidate ETH
    bar(S, packet(sym="ETHUSDT"), now=NOW + 10)
    assert runs(S, "ETHUSDT")[0]["outcome"] == "SIMULATED_ORDER_SUBMITTED"
    assert S.o.symbol_state("BTCUSDT", NOW + 10)["state"] == "ERROR"


# 4 -------------------------------------------------------------------------------------------
def test_04_news_wait_and_halted_never_reach_risk_or_execution():
    for p_ in (WAIT, HALT):
        S = stack()
        S.st.pol["BTCUSDT"] = p_
        bar(S)
        r = runs(S)[0]
        assert r["outcome"] == "NO_TRADE" and r["strategy"]["blocked_by_news"]
        assert r["counts"]["raw_candidates"] == 1 and r["counts"]["news_passed"] == 0
        assert "risk.on_candidate" not in names(S) and "execution.on_approved" not in names(S)
        assert S.o.symbol_state("BTCUSDT", NOW)["state"] == "BLOCKED"
        assert S.o.symbol_state("BTCUSDT", NOW)["reasons"][0] == "NEWS_" + p_["mode"]


# 5 -------------------------------------------------------------------------------------------
def test_05_policy_change_during_evaluation_invalidates_the_old_candidate():
    S = stack()
    S.st.now_pol = HALT                                  # news arrives between strategy and risk
    bar(S)
    r = runs(S)[0]
    assert r["outcome"] == "BLOCKED" and "CANDIDATE_INVALIDATED_POLICY_CHANGED" in r["outcome_reasons"]
    assert "risk.on_candidate" not in names(S) and not S.rm.pending
    S = stack()                                          # ... or during the risk call
    orig = S.rm.on_candidate

    def flip(*a, **k):
        res = orig(*a, **k)
        S.st.now_pol = WAIT
        return res
    S.rm.on_candidate = flip
    bar(S)
    r = runs(S)[0]
    assert r["risk"]["decision"] == "APPROVE" and r["outcome"] == "BLOCKED"
    assert "execution.on_approved" not in names(S) and not S.rm.pending and not S.ex.orders
    assert r["policy_rechecks"][-1]["at"] == "after_risk"


# 6 -------------------------------------------------------------------------------------------
def test_06_no_risk_approval_no_execution_call():
    S = stack(c=None, **{})
    S.c.risk.liquidation.brackets = SimpleNamespace()     # risk rejects: no brackets
    bar(S)
    r = runs(S)[0]
    assert r["risk"]["decision"] == "REJECT" and "LIQUIDATION_BUFFER_UNKNOWN" in r["outcome_reasons"]
    assert "execution.on_approved" not in names(S)
    S = stack()                                           # risk agent raises
    S.rm.on_candidate = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("fixture risk failure"))
    bar(S)
    assert runs(S)[0]["outcome"] == "ERROR" and "execution.on_approved" not in names(S)
    clk = [0.0]
    S = stack(clock=lambda: clk[0])                        # risk answer arrives after its timeout
    slow = S.rm.on_candidate

    def late(*a, **k):
        res = slow(*a, **k)
        clk[0] += 5.0                                      # 5 s > timeouts_ms.risk (1000)
        return res
    S.rm.on_candidate = late
    bar(S)
    r = runs(S)[0]
    assert r["outcome"] == "ERROR" and r["outcome_reasons"] == ["RISK_TIMEOUT"]
    assert "execution.on_approved" not in names(S) and not S.rm.pending          # reservation released
    S = stack()                                           # invalid answer (approval without quantity)
    orig = S.rm.on_candidate

    def bad(*a, **k):
        ok, d, recs = orig(*a, **k)
        return ok, dict(d, quantity=0), recs
    S.rm.on_candidate = bad
    bar(S)
    assert runs(S)[0]["outcome_reasons"] == ["RISK_INVALID_RESPONSE"] and "execution.on_approved" not in names(S)


# 7 -------------------------------------------------------------------------------------------
def test_07_risk_lock_stops_entries_but_exits_continue():
    S = stack()
    bar(S)
    arrive(S)
    pos = [p for p in S.ex.positions.values() if p["state"] != "CLOSED"][0]
    S.rm.daily_lock_day = S.rm._day(NOW)                 # daily loss lock (fixture)
    S.o.after(NOW + 600)
    assert events(S, "RISK_STATE_CHANGED")[-1]["block_reasons"] == ["DAILY_LOSS_LIMIT"]
    st = S.o.symbol_state("ETHUSDT", NOW + 600)
    assert st["state"] == "BLOCKED" and st["reasons"] == ["DAILY_LOSS_LIMIT"]
    bar(S, packet(sym="ETHUSDT"), now=NOW + 700)
    r = runs(S, "ETHUSDT")[0]
    assert r["risk"]["decision"] == "HALT_NEW_ENTRIES" and r["outcome"] == "RISK_HALT"
    assert names(S).count("execution.on_approved") == 1
    t = NOW + 5000
    S.o.before(t)
    S.m.snap("BTCUSDT", t, bids=[(97.89, 50)], asks=[(97.91, 50)], u=700)
    S.m.px("BTCUSDT", 97.9, t)
    S.o.after(t)
    arrive(S, t + LAT + 1)
    assert pos["state"] == "CLOSED" and pos["exit_reason"] == "STOP"


# 8 -------------------------------------------------------------------------------------------
def test_08_kill_switch_cancels_pending_entries_and_keeps_protective_exits(tmp_path):
    xs = ExecutionStore(str(tmp_path / "exec.db"))
    S = stack(stores={"exec": xs}, entry_remainder="WORK_UNTIL_WINDOW", entry_fill_window_ms=60_000)
    S.m.snap("BTCUSDT", TD, asks=[(100.01, 3), (100.20, 100)], u=300)
    S.m.px("BTCUSDT", 100.0, TD)
    bar(S)
    arrive(S)
    eo = list(S.ex.orders.values())[0]
    assert eo["state"] == "PARTIALLY_FILLED"
    xs.set_control("kill_switch", True, NOW + 1500, "operator", "fixture")       # as the admin CLI does
    S.o.after(NOW + 1500)
    assert events(S, "KILL_SWITCH_CHANGED")[-1]["engaged"] is True
    assert eo["state"] == "CANCEL_PENDING"
    arrive(S, NOW + 1500 + LAT + 1)
    assert eo["state"] == "CANCELED"
    bar(S, packet(sym="ETHUSDT"), now=NOW + 2000)
    assert "KILL_SWITCH" in runs(S, "ETHUSDT")[0]["outcome_reasons"]
    assert names(S).count("risk.on_candidate") == 1
    pos = [p for p in S.ex.positions.values() if p["state"] != "CLOSED"][0]
    assert S.ex.orders[pos["stop_order_id"]]["state"] == "SUBMITTED_SIMULATED"
    t = NOW + 6000
    S.o.before(t)
    S.m.snap("BTCUSDT", t, bids=[(97.89, 50)], asks=[(97.91, 50)], u=700)
    S.m.px("BTCUSDT", 97.9, t)
    S.o.after(t)
    arrive(S, t + LAT + 1)
    assert pos["state"] == "CLOSED"
    assert S.ex.kill_switch() is not None                # never reset by itself


# 9 -------------------------------------------------------------------------------------------
def test_09_btc_and_eth_independent_total_risk_stays_with_the_risk_manager():
    S = stack()
    bar(S, packet(state="STALE"))                        # BTC data problem ...
    bar(S, packet(sym="ETHUSDT"), now=NOW + 10)          # ... does not stop ETH
    assert runs(S, "BTCUSDT")[0]["outcome"] == "BLOCKED"
    assert runs(S, "ETHUSDT")[0]["outcome"] == "SIMULATED_ORDER_SUBMITTED"
    S = stack()
    S.c.risk.normal.total_reserved_risk_pct = 0.25       # room for one trade in total (fixture)
    bar(S)
    bar(S, packet(sym="ETHUSDT"), now=NOW + 10)
    e = runs(S, "ETHUSDT")[0]
    dec = [d for d in S.rm.records if d["record_kind"] == "decision" and d["symbol"] == "ETHUSDT"][0]
    assert e["risk"]["decision"] == dec["decision"] and e["risk"]["quantity"] == dec["quantity"]
    # the remaining total-risk room is what binds; the Risk Manager's verdict is recorded as given
    assert dec["sizing"]["binding"] == "total_reserved_risk" and e["risk"]["reason_codes"] == dec["reason_codes"]
    assert e["outcome"] in ("RISK_REJECTED", "SIMULATED_ORDER_SUBMITTED")


# 10 ------------------------------------------------------------------------------------------
def test_10_restart_keeps_locks_positions_and_run_ids(tmp_path):
    stores = lambda: {"exec": ExecutionStore(str(tmp_path / "exec.db")),          # noqa: E731
                      "risk": StrategyStore(str(tmp_path / "risk.db")), "orch": StrategyStore(str(tmp_path / "o.db"))}
    S = stack(stores=stores())
    bar(S)
    arrive(S)
    S.rm.dd_lock = {"since_ms": NOW + 700, "drawdown_pct": 6.1, "unlock": "manual"}   # fixture lock
    S.rm._state_record(NOW + 700, "DRAWDOWN_LOCK")
    S.o.after(NOW + 800)
    rid = runs(S)[0]["run_id"]
    S2 = stack(stores=stores(), restore_ms=NOW + 900)
    assert rid in S2.o.done and S2.o.reconciliation == []
    assert S2.rm.dd_lock is not None and [p["symbol"] for p in S2.ex.positions.values() if p["state"] != "CLOSED"] == ["BTCUSDT"]
    bar(S2, now=NOW + 1000)
    assert events(S2, "DUPLICATE_RUN_IGNORED") and "strategy.on_bar" not in names(S2)
    assert S2.o.symbol_state("ETHUSDT", NOW + 1000)["reasons"] == ["DRAWDOWN_LOCK"]
    # an unfinished run is an incomplete state -> reconciliation required, entries stop
    db = sqlite3.connect(str(tmp_path / "o.db"))
    db.execute("INSERT INTO records VALUES('zz-start','run_start','o','ETHUSDT',1,NULL,'{}')")
    db.commit()
    S3 = stack(stores=stores(), restore_ms=NOW + 1100)
    assert S3.o.reconciliation and S3.o.symbol_state("ETHUSDT", NOW + 1100)["state"] == "BLOCKED"
    assert events(S3, "STATE_RECONCILIATION_REQUIRED")
    st = StrategyStore(str(tmp_path / "o.db"))
    st.put("ack", {"record_id": "ack-1", "run_id": "o", "symbol": None, "at_ms": NOW + 1200, "by": "operator",
                   "note": "reviewed", "problems": S3.o.reconciliation})
    S3.o.after(NOW + 3000)
    assert S3.o.reconciliation == [] and events(S3, "RECONCILIATION_ACKNOWLEDGED")
    assert S3.rm.dd_lock is not None                     # the risk lock is NOT reset by any of this


# 11 ------------------------------------------------------------------------------------------
def test_11_future_data_never_enters_a_past_decision():
    S = stack()
    bar(S, packet(cut=NOW + 5000))                       # cutoff after the processing time
    assert "CUTOFF_IN_FUTURE" in runs(S)[0]["outcome_reasons"] and "risk.on_candidate" not in names(S)
    S = stack()
    p = packet()
    bar(S, p, c=ctx(p, cut=CUT + 60_000))                # news snapshot from another (later) cutoff
    assert "NEWS_CUTOFF_MISMATCH" in runs(S)[0]["outcome_reasons"]
    S = stack()
    bar(S)
    r = runs(S)[0]
    frozen = json.dumps(r, sort_keys=True, default=str)
    S.st.now_pol = HALT                                  # later news: a new event, no rewrite
    S.o.on_data([], [], NOW + 900)
    S.o.after(NOW + 900)
    assert json.dumps(r, sort_keys=True, default=str) == frozen
    # deterministic replay: identical inputs -> identical decision context and ordering
    def ctxrec(S_):
        out = []
        for x in S_.o.records:
            y = json.loads(json.dumps(x, default=str))
            for c in y.get("calls", []):
                c.pop("duration_ms_wall", None)
            out.append(y)
        return out
    A, B = stack(), stack()
    for S_ in (A, B):
        bar(S_)
        bar(S_, packet(sym="ETHUSDT"), now=NOW + 10)
        arrive(S_)
    assert ctxrec(A) == ctxrec(B)


# 12 ------------------------------------------------------------------------------------------
def test_12_ui_shows_agent_errors_and_block_reasons_honestly():
    S = stack()
    v = S.o.view(NOW)
    assert v["agents"]["strategy"]["status"] == "WAITING" and v["agents"]["risk"]["status"] == "WAITING"
    assert v["agents"]["data"]["status"] == "WAITING"           # not yet observed: not shown as READY
    S.st.raise_on_bar = True
    bar(S)
    code, v = handle_orchestrator_api(S.o, "/api/orchestrator/state", {}, NOW)
    assert code == 200 and v["agents"]["strategy"]["status"] == "ERROR"
    assert "fixture strategy failure" in v["agents"]["strategy"]["last_error"]["error"]
    assert runs(S)[0]["outcome"] == "ERROR" and v["symbols"]["BTCUSDT"]["last_run"]["outcome"] == "ERROR"
    S.st.raise_on_bar = False
    S.st.pol["ETHUSDT"] = WAIT
    bar(S, packet(sym="ETHUSDT"), now=NOW + 10)
    v = S.o.view(NOW + 10)
    assert v["symbols"]["ETHUSDT"]["state"] == "BLOCKED" and v["symbols"]["ETHUSDT"]["reasons"][0] == "NEWS_WAIT"
    assert v["simulated_only"] and "Binance" in v["label"]
    assert v["kill_switch"] is None and v["risk_locks"]["block_reasons"] == []
    code, rs = handle_orchestrator_api(S.o, "/api/orchestrator/runs", {"symbol": "ETHUSDT"}, NOW)
    assert rs[0]["outcome"] == "NO_TRADE" and rs[0]["outcome_reasons"] == ["NEWS_WAIT"]


# config --------------------------------------------------------------------------------------
def test_invalid_configuration_stops_new_entries():
    c = C()
    c.symbols = ["BTCUSDT", "SOLUSDT"]
    assert any("symbols" in p for p in Orchestrator(c, "TEST_FIXTURE").problems)
    c = XC()                                             # TEST_FIXTURE outside test configuration
    assert any("TEST_FIXTURE" in p for p in Orchestrator(c, "TEST_FIXTURE").problems)
    c = C()
    c.orchestrator.mode = None
    assert any("explicitly" in p for p in Orchestrator(c, "PAPER_REALTIME").problems)
    S = stack(c=C())
    S.o.problems = ["fixture problem"]
    bar(S)
    assert runs(S)[0]["outcome_reasons"] == ["CONFIG_INVALID"] and "risk.on_candidate" not in names(S)


# full stack: real Data engine + News + Strategy + Risk + Execution through the Pipeline -------
def test_full_stack_replay_with_real_agents():
    from data_agent.pipeline import Pipeline
    from news_agent.engine import NewsEngine
    from orchestrator.build import build_stack
    from .helpers import BASE, SYM, Feed, book_ticker, depth_ev, mark, prepared_engine, snapshot, ws_kline
    from .helpers import candle as dcandle
    from .news_fixtures import Clock, ok_all
    closes = [100 - 0.05 * i for i in range(80)] + [96.0] * 15          # same S2 fixture as strategy test 25
    hist = [dcandle(BASE - (len(closes) - i) * IV, close=f"{c_:.2f}", o=f"{c_:.2f}", h=f"{c_ + 0.3:.2f}",
                    l=f"{c_ - 0.3:.2f}") for i, c_ in enumerate(closes)]
    f = Feed()
    eng = prepared_engine(f, BASE - IV, n_hist=0, mode="REPLAY")
    c = XC()
    c.symbols = [SYM]
    c.strategy.warmup_bars = 60
    eng.cfg = c
    for cnd in hist:
        eng.syms[SYM].candles[cnd.open_time_ms] = cnd
    eng.syms[SYM].info = {"status": "TRADING", "step_size": "0.001", "min_qty": "0.001", "min_notional": "5"}
    news = NewsEngine(c, "REPLAY")
    ok_all(news, Clock(start_seq=20_000), BASE + IV - 120_000)
    orc = build_stack(c, "HISTORICAL_REPLAY", eng, news, run_prefix="fs")
    orc.strategy.warm(SYM, [c_.to_dict() for c_ in hist])
    pipe = Pipeline(c, eng, news=news)
    pipe.orchestrator, pipe.strategy = orc, orc.strategy
    t = BASE + IV - 3000
    pipe.handle(f.rec("ws.depth", depth_ev(99, 101, 98, t=t), t))
    pipe.handle(f.rec("rest.depth", {"lastUpdateId": 100, "bids": [["98.48", "50"]], "asks": [["98.52", "50"]]},
                      t + 1, meta={}))
    for k, tt in enumerate(range(BASE + IV - 2000, BASE + IV + 2300, 500)):
        pipe.handle(f.rec("ws.bookTicker", book_ticker(bid="98.48", ask="98.52", t=tt), tt))
        pipe.handle(f.rec("ws.markPrice", mark(p="98.50", t=tt), tt))
        pipe.handle(f.rec("ws.depth", depth_ev(102 + k, 102 + k, 101 + k, t=tt), tt))
        if tt == BASE + IV - 500 + 500:
            pipe.handle(f.rec("ws.kline", ws_kline(dcandle(BASE, close="98.50", o="96.00", h="98.60", l="95.90")),
                              BASE + IV + 100))
    pipe.tick(BASE + IV + 2400)
    rs = [r for r in orc.records if r["record_kind"] == "run"]
    assert rs, [r.get("event") for r in orc.records]
    r = rs[0]
    assert r["symbol"] == SYM and r["strategy"]["raw_technical_results"]["S2_EMA_CROSS"]["result"] == "LONG"
    assert r["counts"]["raw_candidates"] >= 1 and r["counts"]["news_passed"] == 1
    assert [s["step"] for s in r["steps"]][:3] == ["WAITING_FOR_DATA", "WAITING_FOR_NEWS", "EVALUATING_STRATEGY"]
    # the real Data Agent reports DEGRADED (usable; reasons recorded), so the chain goes all the way:
    assert r["data"]["data_mode"] == "REPLAY" and r["data"]["quality_state"] == "DEGRADED"
    assert [s["step"] for s in r["steps"]] == ["WAITING_FOR_DATA", "WAITING_FOR_NEWS", "EVALUATING_STRATEGY",
                                               "WAITING_FOR_RISK", "READY_FOR_PAPER_EXECUTION"]
    dec = [d for d in orc.risk.records if d["record_kind"] == "decision"][0]
    assert r["risk"]["decision"] == dec["decision"] == "APPROVE" and r["risk"]["quantity"] == dec["quantity"]
    assert r["outcome"] == "SIMULATED_ORDER_SUBMITTED" and r["news"]["news_snapshot_id"]
    o = orc.execution.orders[r["execution"]["order_id"]]
    tt = BASE + IV + 2700                                # next record after the simulated arrival (+2650)
    pipe.handle(f.rec("ws.bookTicker", book_ticker(bid="98.48", ask="98.52", t=tt), tt))
    assert o["state"] == "FILLED" and o["avg_fill_price"] == pytest.approx(98.52)
    fl = list(orc.execution.fills.values())[0]
    assert fl["execution_mode"] == "HISTORICAL_REPLAY" and fl["data_available_at_ms"] <= fl["at_ms"]
    assert orc.risk.positions[SYM]["qty"] == pytest.approx(o["filled_qty"])
    # the daily strategy report reads REAL orchestrator records (shapes as written by the real agents)
    from reports import daily as D
    st = StrategyStore()
    for x in orc.records:
        if x["record_kind"] in ("run", "decision_snapshot"):
            st.put(x["record_kind"], x)
    runs_, snaps_ = D.orchestrator_records(st, BASE - IV, BASE + 3 * IV)
    S_ = D.strategy_day(runs_, snaps_)
    assert runs_ and S_["S2_EMA_CROSS"]["raw_signals"] == 1
    assert S_["S2_EMA_CROSS"]["conditions"]                                   # list-shaped conditions counted
    assert snaps_                                                             # real decision snapshot: status is read
    if snaps_:
        assert "NOT_RECORDED" not in S_["S2_EMA_CROSS"]["data_status_at_decision"], S_["S2_EMA_CROSS"]["data_status_at_decision"]
        assert snaps_[0]["data"].get("last_closed_candle_open_ms") is not None
    from datetime import datetime, timezone
    from types import SimpleNamespace as NS
    day = D.local_day(BASE)
    ctx_ = NS(link=None, orchestrator=NS(store=st), engine=None, storage=None)
    body_, md_, _, _ = D.build(ctx_, day, BASE + 2 * 86_400_000)
    assert "# Memobot Günlük Strateji Raporu" in md_ and body_["summary"]["closed"] == 0
