"""MQTP RES-007: aktivasyon / devre dışı / sürüm / geri alma (statlib/engine.py, research/lifecycle.py)."""
import json

import numpy as np
import pytest

from research import lifecycle as L
from statlib.engine import StatEngine, config_version

T0 = 1_766_102_400_000


# ------------------------------------------------------------------ StatEngine: emeklilik
def test_retire_blocks_enable_and_unretire(tmp_path):
    e = StatEngine(str(tmp_path), clock=lambda: T0)
    assert e.apply({"confirm": True, "models": {"SM13": {"enabled": True}}})[0] == 200
    assert e.apply({"confirm": True, "retire": {"SM13": {"reason": ""}}})[0] == 400          # gerekçe zorunlu
    code, out = e.apply({"confirm": True, "retire": {"SM13": {"reason": "MCS dışında (RES-006)"}}}, by="kullanıcı")
    assert code == 200 and not e.cfg["models"]["SM13"]["enabled"] and e.view()["retired"] == ["SM13"]
    m = next(x for x in e.view()["models"] if x["model_id"] == "SM13")
    assert m["lifecycle"]["state"] == "RETIRED" and m["lifecycle"]["by"] == "kullanıcı"
    code, out = e.apply({"confirm": True, "models": {"SM13": {"enabled": True}}})
    assert code == 400 and "emekli" in out["error"]
    assert e.apply({"confirm": True, "unretire": ["SM14"]})[0] == 400
    assert e.apply({"confirm": True, "unretire": ["SM13"], "models": {"SM13": {"enabled": True}}})[0] == 200
    assert StatEngine(str(tmp_path)).cfg["models"]["SM13"]["enabled"]                         # kalıcı


def test_retire_respects_dependencies_and_required_links(tmp_path):
    e = StatEngine(str(tmp_path))
    assert e.apply({"confirm": True, "models": {"SM01": {"enabled": True}, "SM02": {"enabled": True}}})[0] == 200
    code, out = e.apply({"confirm": True, "retire": {"SM01": {"reason": "x"}}})
    assert code == 400 and "SM01" in out["error"]                                           # SM02 ona bağlı
    assert e.apply({"confirm": True, "retire": {"SM01": {"reason": "x"}}, "cascade": True})[0] == 200
    assert not e.cfg["models"]["SM02"]["enabled"]


# ------------------------------------------------------------------ StatEngine: sürüm + geri alma
def test_versions_and_exact_rollback(tmp_path):
    e = StatEngine(str(tmp_path), clock=lambda: T0)
    v0 = config_version(e.cfg)
    e.apply({"confirm": True, "global_enabled": True, "models": {"SM13": {"enabled": True, "params": {"window": 50}}}},
            by="a")
    v1 = config_version(e.cfg)
    e.save_profile("p1")
    e.apply({"confirm": True, "models": {"SM13": {"params": {"window": 200}}, "SM14": {"enabled": True}},
             "run_log": {"enabled": True}}, by="b")
    v2 = config_version(e.cfg)
    vs = e.versions()
    assert [x["version"] for x in vs] == [v2, v1, v0] and vs[-1]["kind"] == "baseline" and "config" not in vs[0]
    assert e.rollback(v1)[0] == 400                                                          # confirm
    assert e.rollback("yok", confirm=True)[0] == 404
    code, out = e.rollback(v1, by="kullanıcı", confirm=True)
    assert code == 200 and config_version(e.cfg) == v1
    assert e.cfg["models"]["SM13"]["params"]["window"] == 50 and not e.cfg["models"]["SM14"]["enabled"]
    assert e.cfg["run_log"]["enabled"] is False and "p1" in e.cfg["profiles"]                # profiller korunur
    assert e.rollback(v1, confirm=True)[0] == 409
    assert e.versions()[0]["kind"] == "rollback" and e.versions()[0]["rolled_back_to"] == v1
    assert e.audit_tail(1)[0]["kind"] == "STAT_MODELS_ROLLBACK"
    e2 = StatEngine(str(tmp_path))                                                           # dosyadan
    assert config_version(e2.cfg) == v1 and e2.rollback(v2, by="k", confirm=True)[0] == 200
    assert config_version(e2.cfg) == v2


def test_rollback_is_validated(tmp_path):
    e = StatEngine(str(tmp_path))
    e.apply({"confirm": True, "models": {"SM13": {"enabled": True}}})
    v_on = config_version(e.cfg)
    e.apply({"confirm": True, "retire": {"SM13": {"reason": "x"}}})
    e.apply({"confirm": True, "unretire": ["SM13"]})
    e.apply({"confirm": True, "retire": {"SM13": {"reason": "y"}}})
    assert e.rollback(v_on, by="k", confirm=True)[0] == 200                  # o sürümde emeklilik yoktu: geçerli
    assert e.cfg["models"]["SM13"]["enabled"] and not e.cfg["model_status"]


# ------------------------------------------------------------------ yaşam döngüsü
def _evidence(name="econ_filter"):
    pytest.importorskip("arch")
    from research import champion as C
    r = np.random.default_rng(1)
    champ = {str(i): float(v) for i, v in enumerate(r.normal(0, 1, 200))}
    res = C.compare(champ, {name: {k: v + 0.5 for k, v in champ.items()} | {"0": champ["0"] + 0.4}},
                    reps=300, seed=1, data_ref="test")
    return L.evidence_from(res, name)


def test_happy_path_and_apply_where(tmp_path):
    reg = L.Registry(str(tmp_path), clock=lambda: T0)
    assert reg.register("shadow_policy", "econ_filter", "1.0.0", by="claude")[0] == 200
    iid = "shadow_policy:econ_filter@1.0.0"
    assert reg.register("shadow_policy", "econ_filter", "1.0.0")[0] == 409
    for a in ("start_shadow",):
        assert reg.transition(iid, a)[0] == 200
    ev = _evidence()
    assert ev["verdict"] == "CHALLENGER_BETTER" and ev["comparison_id"]
    assert reg.transition(iid, "record_evidence", evidence=ev)[0] == 200
    assert reg.transition(iid, "request_promotion", by="claude")[0] == 200
    assert reg.transition(iid, "approve", by="claude")[0] == 400                             # confirm yok
    code, out = reg.transition(iid, "approve", by="kullanıcı", confirm=True)
    assert code == 200 and out["applied_by_research"] is False and out["apply_where"]
    assert reg.transition(iid, "validate_live", by="kullanıcı", confirm=True)[0] == 400       # kanıt yok
    assert reg.transition(iid, "validate_live", by="kullanıcı", confirm=True,
                          evidence={"ref": "canary-2027-01"})[0] == 200
    assert reg.transition(iid, "rollback", by="kullanıcı", confirm=True)[0] == 400           # gerekçe
    assert reg.transition(iid, "rollback", by="kullanıcı", confirm=True, reason="canlıda kötüleşti")[0] == 200
    assert reg.transition(iid, "reopen")[0] == 200 and reg.items[iid]["state"] == "PROPOSED"
    assert len(reg.items[iid]["evidence"]) == 2


def test_evidence_required_and_invalid_transitions(tmp_path):
    reg = L.Registry(None)
    reg.register("model", "SM14", "1.0.0")
    iid = "model:SM14@1.0.0"
    assert reg.transition(iid, "approve", by="k", confirm=True)[0] == 409                     # PROPOSED'dan olmaz
    reg.transition(iid, "start_shadow")
    for bad in ({}, {"status": "OK", "verdict": "INCONCLUSIVE", "comparison_id": "x"},
                {"status": "OK", "verdict": "CHALLENGER_BETTER"}):
        assert reg.transition(iid, "record_evidence", evidence=bad)[0] == 409
    assert reg.transition(iid, "teleport")[0] == 400 and reg.transition("yok", "retire")[0] == 404
    assert reg.register("order", "x", "1")[0] == 400


def test_single_unvalidated_change_at_a_time(tmp_path):
    reg = L.Registry(None)
    ev = {"status": "OK", "verdict": "CHALLENGER_BETTER", "comparison_id": "c1"}
    for ref in ("A", "B"):
        reg.register("strategy_params", ref, "1")
        iid = f"strategy_params:{ref}@1"
        reg.transition(iid, "start_shadow")
        reg.transition(iid, "record_evidence", evidence=ev)
    assert reg.transition("strategy_params:A@1", "request_promotion")[0] == 200
    code, out = reg.transition("strategy_params:B@1", "request_promotion")
    assert code == 409 and out["busy"] == ["strategy_params:A@1"]
    reg.transition("strategy_params:A@1", "approve", by="k", confirm=True)
    assert reg.transition("strategy_params:B@1", "request_promotion")[0] == 409               # A doğrulanmadı
    reg.transition("strategy_params:A@1", "validate_live", by="k", confirm=True, evidence={"ref": "r"})
    assert reg.transition("strategy_params:B@1", "request_promotion")[0] == 200
    assert reg.view()["unvalidated_live"] == ["strategy_params:B@1"]


def test_persistence_replay_and_tamper_detection(tmp_path):
    reg = L.Registry(str(tmp_path), clock=lambda: T0)
    reg.register("model", "SM27", "1.0.0")
    reg.transition("model:SM27@1.0.0", "start_shadow")
    reg2 = L.Registry(str(tmp_path))
    assert reg2.items["model:SM27@1.0.0"]["state"] == "SHADOW" and reg2.verify() == {"ok": True, "records": 2}
    p = tmp_path / "lifecycle_history.jsonl"
    lines = p.read_text(encoding="utf-8").splitlines()
    rec = json.loads(lines[1])
    rec["to"] = "APPROVED"
    p.write_text(lines[0] + "\n" + json.dumps(rec) + "\n", encoding="utf-8")
    assert L.Registry(str(tmp_path)).verify() == {"ok": False, "broken_at": 1}


def test_retire_model_writes_both_or_neither(tmp_path):
    (tmp_path / "e").mkdir()
    e = StatEngine(str(tmp_path / "e"))
    reg = L.Registry(str(tmp_path / "r"))
    assert L.retire_model(e, reg, "SM14", "MCS dışında", by="kullanıcı")[0] == 400           # confirm yok
    code, out = L.retire_model(e, reg, "SM14", "MCS dışında", by="kullanıcı", confirm=True,
                               evidence={"comparison_id": "f1"})
    assert code == 200 and out["item"]["state"] == "RETIRED" and e.view()["retired"] == ["SM14"]
    e.apply({"confirm": True, "global_enabled": True, "models": {"SM13": {"enabled": True}},
             "links": {"S05": {"SM13": {"mode": "REQUIRED"}}}})
    code, _ = L.retire_model(e, reg, "SM13", "x", by="k", confirm=True)
    assert code == 400 and "model:SM13@1.0.0" not in reg.items and "SM13" not in e.view()["retired"]
