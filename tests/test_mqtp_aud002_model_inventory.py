"""MQTP AUD-002: model envanteri (tools/model_inventory.py) hedefli testleri."""
from tools.model_inventory import PLAN_TASK, _uses, build


def test_inventory_covers_all_35_models():
    d = build()
    ids = [m["model_id"] for m in d["models"]]
    assert ids == [f"SM{i:02d}" for i in range(1, 36)]
    assert set(PLAN_TASK) == set(ids)
    for m in d["models"]:
        assert m["function"] and m["formula"] and m["inputs"]
        assert m["engine_default"] == {"enabled": False, "mode": "OFF"}
        assert m["economic_validation"] == "NOT_EVALUATED"
    # hiçbir karar modu karar yoluna bağlı değil
    assert d["engine"]["wired_decision_modes"] == []


def test_known_direct_callers():
    d = {m["model_id"]: m for m in build()["models"]}
    mods = lambda mid: {c["module"] for c in d[mid]["direct_callers"]}  # noqa: E731
    assert "strategy_agent/suite/s17_19.py" in mods("SM10")
    assert "optimizer/validate.py" in mods("SM32")
    assert "orchestrator/stat_shadow.py" in mods("SM35")


def test_uses_requires_real_import():
    assert _uses("from statlib.core import zscore, beta\n", "beta")
    assert _uses("from statlib.core import a\nfrom statlib.core2 import (\n    pbo_cscv,\n)\n", "pbo_cscv")
    assert _uses("from statlib import core as K\nK.beta(x, y)\n", "beta")
    assert not _uses("beta = 1  # statlib\n", "beta")
    assert not _uses("from statlib import core as K\nK.beta_binomial_shrink(1, 2, 3, 4)\n", "beta")
