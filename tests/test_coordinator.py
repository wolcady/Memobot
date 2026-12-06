"""Strategy Coordinator tests.  All market data is a synthetic TEST FIXTURE."""
import copy
import json
import random

import pytest

from coordinator import scoring as SC
from coordinator.agent import StrategyCoordinator, decide_pure
from coordinator.policy import PolicyStore, validate as vpol
from data_agent.config import DEFAULTS, load_config

POL = copy.deepcopy(DEFAULTS["coordinator"]["policy"])
SCORING = copy.deepcopy(DEFAULTS["coordinator"]["scoring"])
T = 1_795_000_000_000


def sig(sid, d, score=None, codes=(), reverse=False, tf="15m"):
    return {"strategy_id": sid, "strategy_name": sid, "symbol": "BTCUSDT", "direction": d, "timeframe": tf,
            "tf_bar_open_ms": T - 900_000, "candle_close_ms": T, "strategy_config_version": "cv-" + sid,
            "reverse": reverse, "reason_codes": list(codes), "plan": {},
            "score": {"status": "RATED", "score": score, "confidence": "MEDIUM", "source": "BACKTEST"}
            if score is not None else {"status": "UNRATED", "score": None, "confidence": "UNRATED", "source": "BACKTEST"}}


def inp(signals, pos=None, **kw):
    d = {"symbol": "BTCUSDT", "t": T + 500, "signals": signals, "position": pos, "pending": None, "challenge": None,
         "owner_score": None, "last_replace_ms": None, "replace_mode_allowed": True, "config_problems": [], "mode": "PAPER"}
    d.update(kw)
    return d


def pos(owner="S02_EMA_TREND", d="LONG", opened=T - 10 * 3_600_000):
    return {"position_id": "p1", "strategy_id": owner, "direction": d, "state": "OPEN", "opened_ms": opened}


# --------------------------------------------------------------------- flat
def test_opposite_signals_with_unrated_candidate_is_conflict_not_a_winner():
    r = decide_pure(inp([sig("S02_EMA_TREND", "LONG", 80), sig("S04_DONCHIAN", "SHORT")]), POL)
    assert r["decision_status"] == "CONFLICT" and r["selected"] is None and r["reason_codes"] == ["UNRATED_IN_CONFLICT"]
    assert r["target_direction"] == "FLAT"


def test_opposite_signals_score_margin_rule_and_order_independence():
    a, b = sig("S02_EMA_TREND", "LONG", 70), sig("S04_DONCHIAN", "SHORT", 64)
    r = decide_pure(inp([a, b]), POL)                                   # margin 6 < 10
    assert r["decision_status"] == "CONFLICT" and r["reason_codes"] == ["SCORE_MARGIN_BELOW_THRESHOLD"]
    b2 = sig("S04_DONCHIAN", "SHORT", 55)
    r1 = decide_pure(inp([a, b2]), POL)
    r2 = decide_pure(inp([b2, a]), POL)                                 # arrival order never decides
    assert r1["decision_status"] == "SELECTED" and r1["strategy_id"] == "S02_EMA_TREND" and r1["intent"] == "OPEN"
    assert json.dumps(r1, sort_keys=True, default=str) == json.dumps(r2, sort_keys=True, default=str)
    assert {x["strategy_id"] for x in r1["rejected"]} == {"S04_DONCHIAN"}


def test_single_direction_selection_and_unrated_policy():
    r = decide_pure(inp([sig("S04_DONCHIAN", "LONG"), sig("S02_EMA_TREND", "LONG")]), POL)
    assert r["strategy_id"] == "S02_EMA_TREND" and "UNRATED_PRIORITY_ORDER" in r["reason_codes"]   # fixed order
    r = decide_pure(inp([sig("S04_DONCHIAN", "LONG", 60), sig("S02_EMA_TREND", "LONG", 40)]), POL)
    assert r["strategy_id"] == "S04_DONCHIAN"                                                     # score first
    r = decide_pure(inp([sig("S04_DONCHIAN", "LONG")]), {**POL, "unrated_single_signal": "BLOCK"})
    assert r["decision_status"] == "UNRATED" and r["selected"] is None
    r = decide_pure(inp([sig("S04_DONCHIAN", "LONG", 30)]), {**POL, "min_score_to_open": 50})
    assert r["decision_status"] == "REJECTED" and r["reason_codes"] == ["SCORE_BELOW_MIN"]


def test_stale_invalid_and_config_problems_never_open():
    r = decide_pure(inp([sig("S02_EMA_TREND", "LONG", 90, codes=["SIGNAL_STALE"])]), POL)
    assert r["decision_status"] == "STALE" and r["selected"] is None
    r = decide_pure(inp([sig("S02_EMA_TREND", "LONG", 90, codes=["DATA_QUALITY_STALE"])]), POL)
    assert r["decision_status"] == "REJECTED"
    r = decide_pure(inp([sig("S02_EMA_TREND", "LONG", 90)], config_problems=["x"]), POL)
    assert r["decision_status"] == "NO_TRADE" and r["reason_codes"] == ["CONFIG_INVALID"]
    r = decide_pure(inp([sig("S02_EMA_TREND", "LONG", 90)], pending={"kind": "X"}), POL)
    assert r["reason_codes"] == ["CHANGE_PENDING"] and r["selected"] is None


# ------------------------------------------------------------ open position
def test_hold_existing_keeps_position_against_other_strategy():
    r = decide_pure(inp([sig("S04_DONCHIAN", "SHORT", 99)], pos=pos(), owner_score={"status": "RATED", "score": 10}), POL)
    assert r["decision_status"] == "CONFLICT" and r["intent"] == "HOLD" and r["action"] is None
    assert r["target_direction"] == "LONG" and r["conflicting_strategy_ids"] == ["S04_DONCHIAN"]
    assert r["reason_codes"] == ["OPPOSING_SIGNAL_HELD_EXISTING"]


def test_same_direction_never_adds_and_owner_reverse_rule():
    r = decide_pure(inp([sig("S04_DONCHIAN", "LONG", 99)], pos=pos()), POL)
    assert r["decision_status"] == "NO_TRADE" and r["reason_codes"] == ["SAME_DIRECTION_NO_ADD"]
    r = decide_pure(inp([sig("S02_EMA_TREND", "SHORT", None, reverse=True)], pos=pos()), POL)
    assert r["intent"] == "REVERSE" and r["proposed_position_change"]["close_position_id"] == "p1"
    r = decide_pure(inp([sig("S02_EMA_TREND", "SHORT", None)], pos=pos()), POL)          # own signal, no reverse rule
    assert r["selected"] is None


def test_score_based_replace_needs_every_condition():
    P = {**POL, "position_policy": "SCORE_BASED_REPLACE", "replace_confirm_bars": 2, "replace_cooldown_minutes": 60}
    ch = {"strategy_id": "S04_DONCHIAN", "direction": "SHORT", "count": 2}
    base = dict(pos=pos(), owner_score={"status": "RATED", "score": 50}, challenge=ch)
    ok = decide_pure(inp([sig("S04_DONCHIAN", "SHORT", 70)], **base), P)
    assert ok["decision_status"] == "SELECTED" and ok["intent"] == "CLOSE" and ok["action"]["kind"] == "REPLACE"
    assert ok["action"]["close_strategy_id"] == "S02_EMA_TREND"                        # only the owner's allocation
    assert decide_pure(inp([sig("S04_DONCHIAN", "SHORT", 60)], **base), P)["action"] is None       # margin 10 < 15
    r = decide_pure(inp([sig("S04_DONCHIAN", "SHORT", 70)], **{**base, "challenge": {**ch, "count": 1}}), P)
    assert r["action"] is None and "REPLACE_CONFIRMING:1/2" in r["reason_codes"]
    r = decide_pure(inp([sig("S04_DONCHIAN", "SHORT", 70)], **{**base, "pos": pos(opened=T)}), P)
    assert r["action"] is None and "REPLACE_COOLDOWN" in r["reason_codes"]
    r = decide_pure(inp([sig("S04_DONCHIAN", "SHORT")], **base), P)
    assert r["action"] is None and "REPLACE_UNRATED" in r["reason_codes"]
    r = decide_pure(inp([sig("S04_DONCHIAN", "SHORT", 70)], **{**base, "replace_mode_allowed": False}), P)
    assert r["action"] is None and "REPLACE_DISABLED_IN_LIVE" in r["reason_codes"]


# ------------------------------------------------------------------- scoring
def _trades(n, seed=1, mean=0.3, days=120):
    rnd = random.Random(seed)
    t0 = T - days * 86_400_000
    return [{"status": "CLOSED", "net_usdt": rnd.gauss(mean, 1.0) * 10, "risk_usdt": 10.0, "notional_usdt": 1000.0,
             "exit_ms": t0 + int((i + 0.5) * days * 86_400_000 / n), "funding_status": "COMPLETE"} for i in range(n)], \
        (t0, T)


def test_score_gates_unrated_and_rated_with_breakdown():
    tr, per = _trades(10)
    r = SC.compute(tr, SCORING, per, {"strategy_id": "S", "symbol": "BTCUSDT"})
    assert r["status"] == "UNRATED" and r["score"] is None and any(x.startswith("TOO_FEW_TRADES") for x in r["reasons"])
    tr, per = _trades(140)
    r = SC.compute(tr, SCORING, per, {})
    assert r["status"] == "RATED" and 0 <= r["score"] <= 100 and r["confidence"] in ("MEDIUM", "HIGH")
    w = SCORING["weights"]
    assert r["score"] == pytest.approx(100 * sum(w[k] * r["components"][k] for k in w), abs=0.01)
    assert r["label"].startswith("kalite puanı")
    tr2 = [dict(x, funding_status="INCOMPLETE") for x in tr]
    assert SC.compute(tr2, SCORING, per, {})["reasons"] == ["FUNDING_NOT_INCLUDED"]
    bad = copy.deepcopy(SCORING)
    bad["weights"]["sample"] = 0.5
    assert SC.validate_scoring(bad)
    assert SC.validate_scoring(SCORING) == []


def test_config_version_and_symbol_context_are_not_mixed():
    e = {"timeframe": "1h", "params": {"length": 20}, "hours": {"mode": "24_7"}}
    assert SC.config_version(e) != SC.config_version({**e, "params": {"length": 21}})
    co = StrategyCoordinator.__new__(StrategyCoordinator)
    co.scores = {"S04_DONCHIAN|BTCUSDT": {"strategy_config_version": "aaa", "status": "RATED", "score": 70,
                                         "confidence": "HIGH", "source": "BACKTEST", "reasons": []}}
    co.score_meta = {"source": "BACKTEST"}
    assert co.score_for("S04_DONCHIAN", "BTCUSDT", "aaa")["score"] == 70
    assert co.score_for("S04_DONCHIAN", "BTCUSDT", "bbb")["status"] == "UNRATED"              # other version
    assert co.score_for("S04_DONCHIAN", "ETHUSDT", "aaa")["status"] == "UNRATED"              # BTC not used for ETH


def test_policy_validation_and_versioned_store(tmp_path):
    assert vpol(POL) == []
    assert vpol({**POL, "allow_same_direction_add": True})                     # not supported by execution
    assert vpol({**POL, "position_policy": "ALLOW_OPPOSING_ALLOCATIONS"})
    st = PolicyStore(POL, str(tmp_path / "p.json"))
    ok, err, _ = st.update({"min_score_margin": 500})
    assert not ok and st.version == 1
    ok, err, new = st.update({"position_policy": "SCORE_BASED_REPLACE"})
    assert ok and st.version == 2
    st2 = PolicyStore(POL, str(tmp_path / "p.json"))
    assert st2.get()["position_policy"] == "SCORE_BASED_REPLACE" and st2.version == 2
    (tmp_path / "p.json").write_text(json.dumps({"version": 3, "policy": {"min_score_margin": -1}}), encoding="utf-8")
    assert PolicyStore(POL, str(tmp_path / "p.json")).problems()                 # invalid file -> fail closed


# ------------------------------------------------- integration through the stack
def _bt(monkeypatch=None, scores=None, policy=None):
    from strategy_agent.suite.settings import SettingsStore
    from backtest.engine import run_one
    from coordinator.agent import StrategyCoordinator as SCo
    from .fixtures_market import FILTERS, IV, series
    from .test_execution import C
    T0 = 1_760_000_000_000 - 1_760_000_000_000 % IV
    cand = {"BTCUSDT": series(1, 4300, 60000, T0), "ETHUSDT": series(2, 4300, 1700, T0)}
    c = C()
    c.strategy.engine = "SUITE10"
    if policy:
        for k, v in policy.items():
            setattr(c.coordinator.policy, k, v)
    if scores and monkeypatch is not None:
        def fake(self, t):
            st = self.strategy.settings.all()
            self.scores = {f"{sid}|{sym}": {"strategy_config_version": SC.config_version(st[sid]), "status": "RATED",
                                            "score": sc, "confidence": "HIGH", "source": "TEST_FIXTURE", "reasons": []}
                           for sid, sc in scores.items() for sym in ("BTCUSDT", "ETHUSDT")}
            self.score_meta = {"source": "TEST_FIXTURE", "problems": []}
            return []
        monkeypatch.setattr(SCo, "refresh_scores", fake)
    sel = ["S01_ALPHATREND", "S02_EMA_TREND", "S04_DONCHIAN", "S06_VWAP_RECLAIM", "S07_SQUEEZE"]
    p = {"symbols": ["BTCUSDT", "ETHUSDT"], "start_ms": T0 + 3500 * IV, "end_ms": T0 + 4300 * IV, "capital": 10000,
         "fee_bps": 5, "slippage_bps": 2, "include_fees": True, "include_slippage": True, "include_funding": False,
         "strategies": sel}
    ent = {k: v for k, v in SettingsStore(None).all().items() if k in sel}
    return run_one(c, p, cand, None, FILTERS, None, sel, ent, "coord")


def _no_overlap(trades):
    for sym in ("BTCUSDT", "ETHUSDT"):
        ts = sorted([t for t in trades if t["symbol"] == sym], key=lambda x: x["entry_ms"])
        for a, b in zip(ts, ts[1:]):
            assert a["exit_ms"] is not None and b["entry_ms"] >= a["exit_ms"], (a, b)   # one allocation at a time


def test_default_hold_existing_never_closes_another_strategys_position():
    r = _bt()
    co = r["coordinator"]
    # every SELECTED decision goes to Risk; approved ones become simulated orders, rejected ones (e.g. the
    # daily loss limit) do not - the coordinator never bypasses Risk
    fl = r["flow"]
    assert co["decisions"] > 0 and co["by_status"].get("SELECTED", 0) == fl["risk_approved"] + fl["risk_rejected"]
    assert len(r["trades"]) <= fl["orders_simulated"] == fl["risk_approved"]
    assert "OPPOSING_SIGNAL_HELD_EXISTING" in co["by_reason"]
    assert not any("COORDINATOR" in str(t["exit_reason"]) for t in r["trades"])
    _no_overlap(r["trades"])


def test_score_based_replace_closes_owner_first_then_needs_risk_again(monkeypatch):
    r = _bt(monkeypatch, scores={"S01_ALPHATREND": 10, "S02_EMA_TREND": 30, "S04_DONCHIAN": 50, "S06_VWAP_RECLAIM": 70,
                                 "S07_SQUEEZE": 90},
            policy={"position_policy": "SCORE_BASED_REPLACE", "replace_confirm_bars": 1, "replace_cooldown_minutes": 0})
    replaced = [t for t in r["trades"] if "COORDINATOR_SCORE_BASED_REPLACE" in str(t["exit_reason"])]
    assert replaced, r["coordinator"]
    _no_overlap(r["trades"])
    for t in replaced:                                        # the challenger opened only after the close
        nxt = [x for x in r["trades"] if x["symbol"] == t["symbol"] and x["entry_ms"] >= t["exit_ms"]]
        if nxt:
            assert min(nxt, key=lambda x: x["entry_ms"])["entry_ms"] >= t["exit_ms"]
    assert r["flow"]["risk_approved"] == r["flow"]["orders_simulated"]


def test_decision_is_reproducible_and_not_duplicated():
    from strategy_agent.suite.agent import SuiteStrategyAgent
    from strategy_agent.suite.settings import SettingsStore
    from .fixtures_market import IV, series
    from .test_execution import C
    c = C()
    c.strategy.engine = "SUITE10"
    st = SettingsStore(None)
    ag = SuiteStrategyAgent(c, "LIVE", run_id="rep", scenario="TECHNICAL_ONLY", settings=st)
    ag.coordinated = True
    co = StrategyCoordinator(c, "PAPER_REALTIME", ag)
    co.refresh_scores(T)
    T0 = 1_760_000_000_000 - 1_760_000_000_000 % IV
    cs = series(9, 4100, 60000, T0)
    ag.warm("BTCUSDT", cs[:3800])
    seen = 0
    for x in cs[3800:]:
        t = x.open_time_ms + IV + 1
        recs = ag.on_bar("BTCUSDT", {**x.to_dict(), "closed": True},
                         {"decision_cutoff_ms": t, "available_ms": t, "live": True, "data_snapshot_id": f"s{t}",
                          "quality_state": "READY"})
        ev = next(r for r in recs if r["record_kind"] == "evaluation")
        assert not any(r["record_kind"] == "signal" for r in recs)            # strategies no longer merge
        out, cand, act = co.decide("BTCUSDT", ev, t)
        dec = next((r for r in out if r["record_kind"] == "decision"), None)
        if dec is None:
            continue
        seen += 1
        again = decide_pure(dec["inputs"], dec["policy"])                      # same inputs -> same decision
        assert again["decision_status"] == dec["decision_status"] and again["strategy_id"] == dec["strategy_id"]
        for k in ("decision_id", "symbol", "decision_timestamp", "decision_candle_timestamp", "strategy_id",
                  "strategy_config_version", "strategy_timeframe", "target_direction", "intent",
                  "strategy_quality_score", "score_confidence", "conflicting_strategy_ids", "current_virtual_positions",
                  "proposed_position_change", "reason_codes", "decision_status"):
            assert k in dec
        assert dec["decision_status"] in ("SELECTED", "REJECTED", "CONFLICT", "UNRATED", "STALE", "RISK_PENDING",
                                          "NO_TRADE")
        if cand:
            assert cand["coordinator_decision_id"] == dec["decision_id"] and cand["strategy_config_version"]
        assert co.decide("BTCUSDT", ev, t) == ([], None, None)                 # the same candle is never re-decided
    assert seen > 0


def test_api_coordinator_view_and_policy_update():
    import asyncio
    from memobot import api as A
    from strategy_agent.suite.agent import SuiteStrategyAgent
    from strategy_agent.suite.settings import SettingsStore
    from .test_execution import C
    c = C()
    c.strategy.engine = "SUITE10"
    ag = SuiteStrategyAgent(c, "LIVE", run_id="api", scenario="TECHNICAL_ONLY", settings=SettingsStore(None))
    co = StrategyCoordinator(c, "PAPER_REALTIME", ag)
    co.refresh_scores(T)

    class Srv:
        cfg, coordinator = c, co
    run = lambda *a: asyncio.new_event_loop().run_until_complete(A.handle(A.Ctx(Srv()), *a))   # noqa: E731
    code, v = run("GET", "/api/coordinator", {}, None, T)
    assert code == 200 and v["policy"]["position_policy"] == "HOLD_EXISTING" and len(v["scores"]) == 2 * len(__import__("strategy_agent.suite.strategies", fromlist=["ORDER"]).ORDER)
    assert all(s["status"] == "UNRATED" for s in v["scores"])                   # no results -> no invented score
    assert "olasılığı" in json.dumps(v["scoring"], ensure_ascii=False)
    assert run("POST", "/api/coordinator/policy", {}, {"allow_same_direction_add": True}, T)[0] == 400
    code, r = run("POST", "/api/coordinator/policy", {}, {"position_policy": "SCORE_BASED_REPLACE"}, T)
    assert code == 200 and r["policy_version"] == 2
