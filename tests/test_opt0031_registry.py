"""OPT-003.1 G1/G4/G5/G7/H9 - registry counts, status fields, connection modes, required-model protection and the two
core models that had no reference test (SM15 covariance, SM19 conditional probability)."""
import numpy as np
import pytest

from statlib import core as K
from statlib import registry as R
from statlib.engine import StatEngine


def test_sm15_covariance_matches_hand_computation():
    X = np.array([[1.0, 2.0], [2.0, 1.0], [3.0, 4.0], [4.0, 3.0], [5.0, 5.0]])
    c = np.array(K.covariance(X)["cov"])
    assert c[0, 0] == pytest.approx(2.5) and c[1, 1] == pytest.approx(2.5) and c[0, 1] == pytest.approx(2.0)
    assert K.covariance(X[:2])["status"] != "OK"
    lw = K.ledoit_wolf(np.random.default_rng(1).normal(size=(300, 4)))
    assert 0 <= lw["intensity" if "intensity" in lw else "shrinkage"] <= 1


def test_sm19_conditional_probability_counts():
    o = [1, 1, 0, 0, 1, 0, 1, 1]
    c = [1, 1, 1, 0, 0, 0, 1, 0]
    r = K.conditional_probability(o, c)
    assert r["p_win"] == pytest.approx(5 / 8) and r["p_win_given"] == pytest.approx(3 / 4) and r["n_given"] == 4
    assert K.conditional_probability(o, [0] * 8)["status"] == "INSUFFICIENT_SAMPLE"


def test_counts_are_derived_and_three_status_fields_exist():
    c = R.counts()
    assert sum(c["by_implementation_status"].values()) == len(R.MODELS) == 35
    for m in R.MODELS:
        assert m["implementation_status"] in R.IMPL_STATES and m["economic_validation"] in R.ECON_STATES
        assert set(m["capabilities"]) <= set(R.CONNECTION_MODES)


def test_decision_modes_are_refused_observe_shadow_allowed(tmp_path):
    e = StatEngine(str(tmp_path))
    ok = {"confirm": True, "global_enabled": True, "models": {"SM13": {"enabled": True}}}
    assert e.apply(ok)[0] == 200
    for mode in ("SCORE_MODIFIER", "ENTRY_FILTER", "EXIT_ASSIST", "RISK_ASSIST"):
        code, out = e.apply({"confirm": True, "links": {"S05": {"SM13": {"mode": mode}}}})
        assert code == 400, mode
    assert e.apply({"confirm": True, "links": {"S05": {"SM13": {"mode": "SHADOW_SCORE"}}}})[0] == 200
    # an offline model cannot be linked as a per-bar score
    e.apply({"confirm": True, "models": {"SM32": {"enabled": True}}})
    assert e.apply({"confirm": True, "links": {"S05": {"SM32": {"mode": "SHADOW_SCORE"}}}})[0] == 400
    assert e.view()["summary"]["validated"] == 0


def test_required_model_cannot_be_disabled(tmp_path):
    e = StatEngine(str(tmp_path))
    assert e.apply({"confirm": True, "links": {"S05": {"SM13": {"mode": "REQUIRED"}}}})[0] == 400   # model off
    assert e.apply({"confirm": True, "global_enabled": True, "models": {"SM13": {"enabled": True}},
                    "links": {"S05": {"SM13": {"mode": "REQUIRED"}}}})[0] == 200
    code, out = e.apply({"confirm": True, "models": {"SM13": {"enabled": False}}, "cascade": True})
    assert code == 400 and "REQUIRED" in out["error"]
    assert e.apply({"confirm": True, "links": {"S05": {"SM13": None}}, "models": {"SM13": {"enabled": False}}})[0] == 200
