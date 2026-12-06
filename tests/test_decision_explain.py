"""İşlem Karar Açıklaması: an immutable decision snapshot per entry, explained only from recorded
values.  All market data, news contexts, scores and accounts here are SYNTHETIC TEST FIXTURES."""
import copy
import json
from types import SimpleNamespace

import pytest

from memobot import decision as D
from orchestrator import decision_snapshot as DS
from orchestrator.orchestrator import Orchestrator
from strategy_agent.store import StrategyStore

from .test_orchestrator import arrive, bar, ctx, packet, runs, stack


def _snaps(S):
    return [r for r in S.o.records if r["record_kind"] == "decision_snapshot"]


def _pos(S):
    return list(S.ex.positions.values())


# ------------------------------------------------------------------ written once, at the decision
def test_snapshot_written_when_entry_submitted_and_linked_to_the_position(tmp_path):
    store = StrategyStore(str(tmp_path / "orch.db"))
    S = stack(stores={"orch": store})
    p = packet()
    n = dict(ctx(p), events=[{"event_id": "e1", "event_version": 1, "summary_tr": "TEST FIXTURE haber özeti",
                              "impact": "LOW", "direction": "NEUTRAL", "available_at_ms": p["decision_cutoff_at_ms"] - 5,
                              "items": [{"title": "fixture", "publisher": "fixture"}]}])
    bar(S, p, c=n)
    assert runs(S)[0]["outcome"] == "SIMULATED_ORDER_SUBMITTED"
    sn = _snaps(S)
    assert len(sn) == 1
    s = sn[0]
    assert s["decision"]["direction"] == "LONG" and s["decision"]["decision_cutoff_at_ms"] == p["decision_cutoff_at_ms"]
    assert s["data"]["quality_state"] == "READY" and s["data"]["delay_after_cutoff_ms"] == 0
    assert s["news"]["status"] == "RECORDED" and s["news"]["events"][0]["summary_tr"] == "TEST FIXTURE haber özeti"
    assert s["risk"]["decision"] in ("APPROVE", "APPROVE_REDUCED") and s["risk"]["planned_risk_usdt"] > 0
    assert s["coordinator"] is None                                  # no coordinator in this stack: not invented
    assert s["probability"]["status"] == "NOT_CALIBRATED"
    assert s["content_hash"] == DS.content_hash(s)
    arrive(S)                                                        # fills -> position
    pos = _pos(S)[0]
    assert store.by_ref("decision_snapshot", pos["candidate_id"])[0]["record_id"] == s["record_id"]
    # stored copy survives the JSON round trip with the same content hash
    stored = store.by_ref("decision_snapshot", pos["candidate_id"])[0]
    assert stored["content_hash"] == DS.content_hash(stored)


def test_no_snapshot_for_blocked_or_rejected_entries():
    S = stack()
    bar(S, packet(state="STALE", reasons=("QUOTE_STALE",)))
    assert runs(S)[0]["outcome"] != "SIMULATED_ORDER_SUBMITTED"
    assert _snaps(S) == []


def test_snapshot_failure_never_changes_the_trading_flow(monkeypatch):
    def boom(**k):
        raise RuntimeError("fixture failure")
    monkeypatch.setattr(DS, "build", boom)
    S = stack()
    bar(S)
    assert runs(S)[0]["outcome"] == "SIMULATED_ORDER_SUBMITTED"
    ev = [r for r in S.o.records if r["record_kind"] == "event" and r.get("event") == "DECISION_SNAPSHOT_FAILED"]
    assert ev and "fixture failure" in ev[0]["error"]
    assert _snaps(S) == []


# ------------------------------------------------------------------ explanation from the record only
def test_explanation_uses_only_the_snapshot_and_ignores_later_results(tmp_path):
    store = StrategyStore(str(tmp_path / "orch.db"))
    S = stack(stores={"orch": store})
    bar(S)
    arrive(S)
    pos = _pos(S)[0]
    code, v = D.explain(S.ex, S.o, pos["position_id"])
    assert code == 200 and v["available"] is True
    assert v["integrity"]["verified"] is True
    assert "Risk Yöneticisi onayladı" in v["summary"] and "Veri kalitesi yeterli (READY)" in v["summary"]
    assert "Koordinatörü bu kararda çalışmıyordu" in v["summary"]
    assert v["score"]["status"] != "RATED" and v["score"]["value"] is None if "value" in v["score"] else True
    assert v["score"]["coordinator_score"]["status"] == "NOT_RECORDED"           # coordinator was not running
    assert v["risk"]["required_check"] is True and "bonus" in v["risk"]["note"]
    assert v["probability"]["status"] == "NOT_CALIBRATED" and "%" not in v["probability"]["text"]
    before = json.dumps(v["summary"])
    # later state (position result, live data) must not change the recorded reasoning
    pos["realized_pnl_fixture"] = -999.0
    pos["state"] = "CLOSED"
    _, v2 = D.explain(S.ex, S.o, pos["position_id"])
    assert json.dumps(v2["summary"]) == before
    for word in ("kâr etti", "zarar etti", "doğru karar", "yanlış karar"):
        assert word not in v2["summary"]


def test_old_trade_without_snapshot_is_not_back_filled():
    S = stack()
    bar(S)
    arrive(S)
    pos = _pos(S)[0]
    S.o.records = [r for r in S.o.records if r["record_kind"] != "decision_snapshot"]
    code, v = D.explain(S.ex, S.o, pos["position_id"])
    assert code == 200 and v["available"] is False
    assert v["message"] == "Bu işlem için karar açıklaması kaydedilmemiş."
    assert "summary" not in v and "score" not in v


def test_tampered_or_mismatched_snapshot_is_not_shown():
    S = stack()
    bar(S)
    arrive(S)
    pos = _pos(S)[0]
    s = _snaps(S)[0]
    s["risk"]["planned_risk_usdt"] = 1.0                           # changed after it was written
    code, v = D.explain(S.ex, S.o, pos["position_id"])
    assert v["available"] is False and v["message"] == "Karar kaydı doğrulanamadı."


def test_explain_errors_are_not_reported_as_missing_records():
    S = stack()
    bar(S)
    arrive(S)
    pos = _pos(S)[0]
    assert D.explain(S.ex, None, pos["position_id"])[0] == 503
    assert D.explain(S.ex, S.o, "no-such-trade")[0] == 404

    class Broken:
        def by_ref(self, *a):
            raise RuntimeError("disk")
    o = SimpleNamespace(store=Broken(), records=[])
    assert D.explain(S.ex, o, pos["position_id"])[0] == 503


# ------------------------------------------------------------------ score: shown as the coordinator used it
def _co(score_used, record=None):
    from coordinator import scoring as SC
    from data_agent.config import load_config
    sc = load_config("config.yaml").raw["coordinator"]["scoring"]
    return {"score_used": score_used, "score_record": record, "scoring_explain": SC.explain(sc),
            "selected_checks": {"data_quality_ok": True, "news_allows_direction": True}}


def test_rated_score_breakdown_uses_recorded_components_and_configured_weights():
    from coordinator import scoring as SC
    from data_agent.config import load_config
    sc = load_config("config.yaml").raw["coordinator"]["scoring"]
    comps = {"expectancy_r": 0.6, "cost_robustness": 0.5, "drawdown": 0.8, "tail": 0.4, "consistency": 0.75, "sample": 0.3}
    total = round(100 * sum(sc["weights"][k] * v for k, v in comps.items()), 2)
    rec = {"score": total, "components": comps, "metrics": {"expectancy_r": 0.22, "trades_with_r": 45}, "period": {}}
    out = D._score(_co({"status": "RATED", "score": total, "confidence": "LOW", "source": "BACKTEST", "reasons": []}, rec))
    assert out["status"] == "RATED" and out["value"] == total and out["source_scale"] == "0–100"
    assert "olasılığı DEĞİLDİR" in out["label"]
    assert out["breakdown_total"] == pytest.approx(total, abs=0.02)
    assert {b["component"] for b in out["breakdown"]} == set(SC.COMPONENTS)
    assert "Veri kalitesi, haber politikası ve Risk Yöneticisi sonucu bu puanın formülünde yok" in out["not_in_score"]


def test_score_without_recorded_components_or_unrated_is_not_invented():
    out = D._score(_co({"status": "RATED", "score": 61.0, "confidence": "LOW", "source": "PAPER", "reasons": []}, None))
    assert out["breakdown"] is None and "kaydedilmemiş" in out["breakdown_note"]
    out = D._score(_co({"status": "UNRATED", "score": None, "confidence": "UNRATED", "source": "BACKTEST",
                        "reasons": ["TOO_FEW_TRADES:3<30"]}))
    assert out["status"] == "UNRATED" and out["value"] is None and "TOO_FEW_TRADES" in out["text"]
    assert D._score(None)["status"] == "NOT_RECORDED"


# ------------------------------------------------------------------ coordinator stack: unchanged trades
def test_coordinator_flow_snapshots_do_not_change_any_trade(monkeypatch):
    from .test_coordinator import _bt
    base = _bt()
    caught = []
    orig = Orchestrator._emit

    def emit(self, kind, rec):
        if kind == "decision_snapshot":
            caught.append(json.loads(json.dumps(rec, default=str)))
        return orig(self, kind, rec)
    monkeypatch.setattr(Orchestrator, "SNAPSHOT_IN_BACKTEST", True)
    monkeypatch.setattr(Orchestrator, "_emit", emit)
    with_snap = _bt()
    key = lambda r: [(t["symbol"], t["direction"], t["entry_ms"], t["exit_ms"], t["strategy_id"], t["net_usdt"])
                     for t in r["trades"]]                                         # noqa: E731
    assert key(with_snap) == key(base)                                             # display data only
    by = {s["ref_id"]: s for s in caught}
    assert len(by) == len(caught)                                                  # one per signal
    for t in with_snap["trades"]:
        s = by[t["candidate_id"]]
        assert s["decision"]["strategy_id"] == t["strategy_id"] and s["decision"]["direction"] == t["direction"]
        assert s["coordinator"]["decision_status"] == "SELECTED"
        assert s["coordinator"]["strategy_id"] == t["strategy_id"]
        assert s["strategy_result"]["result"] == t["direction"]
        assert s["content_hash"] == DS.content_hash(s)
        ex = SimpleNamespace(positions={t["position_id"]: {"symbol": t["symbol"], "direction": t["direction"],
                                                           "strategy_id": t["strategy_id"],
                                                           "candidate_id": t["candidate_id"]}})
        code, v = D.explain(ex, SimpleNamespace(store=None, records=[dict(s, record_kind="decision_snapshot")]),
                            t["position_id"])
        assert code == 200 and v["available"], v
        assert v["score"]["status"] in ("RATED", "PARTIAL", "NOT_RECORDED", "NO_STRATEGY_RESULT")
        assert v["score"]["coordinator_score"]["status"] in ("RATED", "UNRATED")
        assert v["decision"]["strategy_name"] in v["summary"]


def test_api_route_requires_trade_id():
    import asyncio
    from memobot import api as A
    ctx = A.Ctx(SimpleNamespace(execution=None, orchestrator=None))
    assert asyncio.run(A.handle(ctx, "GET", "/api/trades/decision", {}, None, 0))[0] == 400
    assert asyncio.run(A.handle(ctx, "GET", "/api/trades/decision", {"trade_id": "x"}, None, 0))[0] == 503
