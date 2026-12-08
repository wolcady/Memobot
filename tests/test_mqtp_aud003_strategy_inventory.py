"""MQTP AUD-003: strateji / karar kuralları envanteri (tools/strategy_inventory.py) hedefli testleri."""
from pathlib import Path

from tools.strategy_inventory import build

CFG = str(Path(__file__).resolve().parents[1] / "config.yaml")


def test_all_suite_strategies_listed():
    d = build(CFG)
    ids = [s["strategy_id"] for s in d["strategies"]]
    assert len(ids) == 21 and ids[0] == "S01_ALPHATREND" and ids[-1] == "S21_ELLIOTT_WAVE"
    assert d["totals"]["core"] == 10 and d["totals"]["research"] == 11
    # araştırma stratejileri varsayılan kapalı
    assert all(not s["default_active"] for s in d["strategies"] if s["group"] == "RESEARCH")
    for s in d["strategies"]:
        assert s["default_timeframe"] in s["timeframes"]


def test_decision_rules_and_safe_defaults():
    d = build(CFG)
    assert abs(sum(d["signal_score"]["weights"].values()) - 1.0) < 1e-9
    steps = d["orchestrator_steps"]
    assert steps.index("EVALUATING_STRATEGY") < steps.index("COORDINATING") < steps.index("WAITING_FOR_RISK")
    assert d["config"]["multileg"]["enabled"] is False
    assert d["opt_filters"]["enabled_by_default"] == []
    assert d["coordinator_policy"]["config_default"]["position_policy"] in d["coordinator_policy"]["position_policies"]
