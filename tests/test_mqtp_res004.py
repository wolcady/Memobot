"""MQTP RES-004: gölge politikaları (research/shadow.py) + salt-okunur yükleyici (tools/res_shadow.py)."""
import copy
import hashlib
import json
import sqlite3

import numpy as np
import pytest

from research import shadow as S
from statlib.engine import StatEngine

pytest.importorskip("arch")
FAST = {"reps": 300, "seed": 2}


def _snap(i, taken=True, score=65.0, would_block=False, risk_pct=0.25, reserved=50.0, equity=10_000.0):
    return {"record_id": f"dsnap-{i}", "ref_id": f"sig-{i}", "content_hash": f"h{i}", "symbol": "BTCUSDT",
            "at_ms": 1_766_000_000_000 + i * 900_000,
            "outcome": "SIMULATED_ORDER_SUBMITTED" if taken else "RISK_REJECTED",
            "risk_decision": "APPROVE" if taken else "REJECT", "ids": {"signal_id": f"sig-{i}"},
            "decision": {"strategy_id": "S01"},
            "scores": {"signal_score": score, "signal_score_detail": {"detail": {"economic_observe": {
                "status": "SCORED", "would_block": would_block, "movement_cost_ratio": 2.0 if would_block else 5.0,
                "expected_net_return_r": 1.0}}}},
            "risk": {"planned_risk_pct_equity": risk_pct, "reserved_after": {"risk": reserved}, "equity": equity,
                     "quantity": 0.01}}


def _book(n=200, seed=4):
    """would_block işlemler kaybettiriyor; düşük puanlılar da.  Karşılık gelen R'ler."""
    r = np.random.default_rng(seed)
    snaps, out = [], {}
    for i in range(n):
        wb = bool(r.random() < 0.3)
        sc = float(r.uniform(40, 90))
        snaps.append(_snap(i, would_block=wb, score=sc, risk_pct=float(r.uniform(0.1, 0.4)),
                           reserved=float(r.uniform(20, 120))))
        out[f"sig-{i}"] = float(r.normal(-0.6 if wb else 0.3, 1.0))
    snaps.append(_snap(n, taken=False))                                     # risk reddi: karşı-olgusal yok
    snaps.append(_snap(n + 1))                                              # henüz kapanmamış
    return snaps, out


def test_policies_never_mutate_snapshot_and_are_marked_shadow():
    snaps, _ = _book(20)
    before = copy.deepcopy(snaps)
    recs = S.evaluate(snaps)
    assert snaps == before
    assert len(recs) == len(snaps) * len(S.default_policies())
    assert all(r["applied_to_decision"] is False for r in recs)
    assert len({r["record_id"] for r in recs}) == len(recs)                 # (karar, politika) başına tek kayıt
    assert S.evaluate(snaps)[0]["record_id"] == recs[0]["record_id"]        # deterministik


def test_builtin_policy_outputs_and_unrated():
    ctx = S.Ctx()
    s = _snap(1, would_block=True, score=55, risk_pct=0.3, reserved=90, equity=10_000)
    assert S.econ_filter(s, ctx)["action"] == "SKIP"
    assert S.min_signal_score(s, ctx, threshold=60)["action"] == "SKIP"
    assert S.risk_pct_cap(s, ctx, cap_pct=0.15)["size_factor"] == pytest.approx(0.5)
    assert S.risk_pct_cap(_snap(2, risk_pct=0.1), ctx, cap_pct=0.15)["size_factor"] == 1.0    # hiç büyütmez
    assert S.total_risk_cap(s, ctx, cap_pct=0.75)["action"] == "SKIP"           # %0,9 > %0,75
    empty = {"ids": {"signal_id": "x"}, "outcome": "SIMULATED_ORDER_SUBMITTED"}
    for fn in (S.econ_filter, S.min_signal_score, S.risk_pct_cap, S.total_risk_cap):
        assert fn(empty, ctx)["status"] == "UNRATED"                          # veri yok -> tahmin yok


def test_policy_errors_isolated_and_outputs_validated():
    def boom(snap, ctx):
        raise RuntimeError("çöktü")

    def bad_action(snap, ctx):
        return {"status": "OK", "action": "MAYBE"}

    def bad_size(snap, ctx):
        return {"status": "OK", "size_factor": -1}

    def mutate(snap, ctx):
        snap["outcome"] = "DEĞİŞTİ"
        return {"status": "OK", "action": "TAKE"}
    pols = [S.Policy("boom", "signal", boom), S.Policy("bad_action", "risk", bad_action),
            S.Policy("bad_size", "size", bad_size), S.Policy("mutate", "signal", mutate)]
    snaps = [_snap(1)]
    recs = {r["policy"]: r for r in S.evaluate(snaps, pols)}
    assert recs["boom"]["shadow"]["status"] == "ERROR" and "çöktü" in recs["boom"]["shadow"]["reason"]
    assert recs["bad_action"]["shadow"]["status"] == "ERROR" and recs["bad_size"]["shadow"]["status"] == "ERROR"
    assert snaps[0]["outcome"] == "SIMULATED_ORDER_SUBMITTED"
    with pytest.raises(ValueError):
        S.Policy("x", "order", boom)


def test_paired_series_counts_and_no_counterfactual():
    snaps, out = _book(50)
    ps = S.paired_series(S.evaluate(snaps), out)
    c = ps["econ_filter"]["counts"]
    assert c["decisions"] == 52 and c["not_taken_no_counterfactual"] == 1 and c["no_outcome_yet"] == 1
    assert c["paired"] == 50
    b = ps["econ_filter"]
    for sid, R in b["champion"].items():
        assert b["challenger"][sid] in (R, 0.0)
    rs = ps["risk_pct_cap_0.15"]
    assert all(abs(rs["challenger"][k]) <= abs(rs["champion"][k]) + 1e-12 for k in rs["champion"])


def test_compare_finds_helpful_filter_and_stays_shadow():
    snaps, out = _book(240)
    res = S.compare_policies(S.evaluate(snaps), out, **FAST)
    ef = res["policies"]["econ_filter"]["comparison"]
    assert ef["status"] == "OK" and ef["challengers"]["econ_filter"]["verdict"] == "CHALLENGER_BETTER"
    assert ef["promotion"] == "NONE" and res["joint"]["status"] == "OK"
    assert "econ_filter" in res["joint"]["challengers"]


def test_model_calls_go_through_engine_with_run_log(tmp_path):
    e = StatEngine(str(tmp_path), clock=lambda: 1_766_102_400_000)
    assert e.apply({"confirm": True, "global_enabled": True, "models": {"SM13": {"enabled": True}},
                    "run_log": {"enabled": True}})[0] == 200

    def vol_policy(snap, ctx):
        r = ctx.model("SM13", np.linspace(100, 110, 150), cache_key=(snap["symbol"], snap["ref_id"]))
        if r["status"] != "OK":
            return {"status": "UNRATED", "reason": r["status"]}
        return {"status": "OK", "size_factor": 1.0}
    rec = S.evaluate([_snap(1)], [S.Policy("vol", "size", vol_policy)], engine=e)[0]
    assert rec["shadow"]["status"] == "OK" and rec["model_calls"][0]["model_id"] == "SM13"
    assert rec["model_calls"][0]["code_hash"]
    assert e.runlog.read("20251219")[0]["source"] == "shadow"
    off = S.evaluate([_snap(1)], [S.Policy("vol", "size", vol_policy)], engine=StatEngine())[0]
    assert off["shadow"] == {"status": "UNRATED", "reason": "MODEL_OFF"}          # model kapalı -> tahmin yok


# ------------------------------------------------------------------ salt-okunur yükleyici
def _mkdbs(d, snaps, out):
    o = sqlite3.connect(d / "orchestrator.db")
    o.execute("CREATE TABLE records(record_id TEXT PRIMARY KEY, kind TEXT, run_id TEXT, symbol TEXT, at_ms INTEGER, "
              "ref_id TEXT, body TEXT)")
    for s in snaps:
        o.execute("INSERT INTO records VALUES(?,?,?,?,?,?,?)", (s["record_id"], "decision_snapshot", "r", s["symbol"],
                                                              s["at_ms"], s["ref_id"], json.dumps(s)))
    o.execute("INSERT INTO records VALUES('x','risk_decision','r','BTCUSDT',1,'sig-0','{}')")
    o.commit()
    o.close()
    t = sqlite3.connect(d / "trade_ledger.db")
    t.execute("CREATE TABLE cycles(cycle_id TEXT PRIMARY KEY, status TEXT, signal_id TEXT, opened_ms INTEGER, "
              "r_multiple REAL, body TEXT NOT NULL)")
    for i, (sid, R) in enumerate(out.items()):
        t.execute("INSERT INTO cycles VALUES(?,?,?,?,?,?)", (f"c{i}", "CLOSED", sid, 1_766_000_000_000, R, "{}"))
    t.execute("INSERT INTO cycles VALUES('open','OPEN','sig-z',1_766_000_000_000,NULL,'{}')")
    t.commit()
    t.close()


def _digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_loader_is_read_only_and_writes_only_out(tmp_path):
    from tools import res_shadow as T
    snaps, out = _book(240)
    data = tmp_path / "data"
    data.mkdir()
    _mkdbs(data, snaps, out)
    before = {p.name: _digest(p) for p in data.iterdir()}
    assert len(T.load_snapshots(str(data / "orchestrator.db"))) == len(snaps)
    assert len(T.load_outcomes(str(data / "trade_ledger.db"))) == 240
    with pytest.raises(sqlite3.OperationalError):
        T._ro(str(data / "orchestrator.db")).execute("DELETE FROM records")
    s = T.run(str(data), str(tmp_path / "out"), **FAST)
    assert {p.name: _digest(p) for p in data.iterdir()} == before                 # bot veritabanları değişmedi
    assert s["snapshots"] == len(snaps) and s["policies"]["econ_filter"]["verdict"] == "CHALLENGER_BETTER"
    names = sorted(p.name for p in (tmp_path / "out").iterdir())
    assert names[0].startswith("comparisons_") and names[1].startswith("shadow_decisions_")
    assert names[2] == "shadow_summary.json"


def test_loader_missing_dbs(tmp_path):
    from tools import res_shadow as T
    s = T.run(str(tmp_path), str(tmp_path / "out"), **FAST)
    assert s["snapshots"] == 0 and s["outcomes"] == 0 and s["policies"] == {}
