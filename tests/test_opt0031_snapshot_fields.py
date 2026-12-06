"""OPT-003.1 B2 - the decision snapshot carries every required field (null when the decision did not have it), the
canonical hash survives a JSON round trip, and a later settings change never alters a stored snapshot."""
import copy
import json

from orchestrator import decision_snapshot as DS

CAND = {"signal_id": "s1", "symbol": "BTCUSDT", "direction": "LONG", "owner_strategy": "S02_EMA_TREND",
        "stop_price": 99.0, "target_price": 104.0, "target_r": 2.0, "signal_score": 61.5,
        "strategy_version_key": "1.0.0+abc", "strategy_config_version": "cfg-1",
        "market_context": {"market_regime": "TREND_UP", "volatility_regime": "NORMAL"},
        "model_versions": {"SM13": "1.0.0"}, "model_config_hashes": {"SM13": "h1"},
        "statistical_features": {"hv": 0.4}, "coordinator_decision_id": "cd-1"}
RISK = {"record_id": "rd-1", "decision": "APPROVE", "planned_risk_usdt": 5.0, "sizing": {"cost_ratio": 0.08}}


def _snap(cand=CAND):
    return DS.build(orch_run_id="r", mode="BINANCE_DEMO", run={"decision_cutoff_at_ms": 10}, cand=cand, ev={},
                    data={"available_at_ms": 11, "quality": {"state": "READY"}}, news_run=None, news_ctx=None,
                    coord_dec=None, coord_full_score=None, scoring_explain=None, risk_dec=RISK, order=None, t=12)


def test_required_fields_present():
    s = _snap()
    assert s["ids"]["signal_id"] == "s1" and s["ids"]["decision_id"] == "cd-1" and s["ids"]["risk_decision_id"] == "rd-1"
    assert s["strategy_config_hash"] == "cfg-1" and s["scores"]["signal_score"] == 61.5
    assert s["statistics"]["model_versions"] == {"SM13": "1.0.0"} and s["statistics"]["model_config_hashes"] == {"SM13": "h1"}
    assert s["statistics"]["market_regime"] == "TREND_UP" and s["statistics"]["volatility_regime"] == "NORMAL"
    assert s["data_status"] == "READY" and s["risk_decision"] == "APPROVE"
    assert s["initial"] == {"stop": 99.0, "target": 104.0, "target_r": 2.0, "risk_usdt": 5.0,
                            "expected_costs": {"cost_ratio": 0.08}}
    bare = _snap({k: v for k, v in CAND.items() if k not in ("model_versions", "market_context")})
    assert bare["statistics"]["model_versions"] is None and bare["statistics"]["market_regime"] is None   # null, not 0


def test_canonical_hash_round_trip_and_immutability():
    s = _snap()
    stored = json.loads(json.dumps(s))
    assert DS.verify(stored) == (True, "CANONICAL")
    before = copy.deepcopy(stored)
    CAND["strategy_config_version"] = "cfg-2"                     # settings change later
    try:
        assert stored == before and DS.verify(stored)[0]
    finally:
        CAND["strategy_config_version"] = "cfg-1"
    stored["initial"]["stop"] = 98.0
    assert DS.verify(stored) == (False, None)                     # tampering detected
