"""Adım 2: kabul kapıları (optimizer/gates.py) + otomatik ayar döngüsü (memobot/tuner.py) + rapor bölümü."""
from __future__ import annotations

import copy

from optimizer import gates as G
from memobot.tuner import Tuner
from strategy_agent.suite.settings import SettingsStore

SID = "S04_DONCHIAN"


def _res(dsr=0.97, pbo=0.2, cons=1.0, trades=80, sh=2.5, base_sh=1.0, h_ret=3.0, hb_ret=1.0, h_sh=1.5, hb_sh=0.5,
         params=None, base=None):
    params = params or {"length": 64, "stop_atr": 3.0, "target_r": 2.0}
    base = base or {"length": 20, "stop_atr": 2.0, "target_r": 2.0}
    return {"strategy_id": SID, "strategy_name": "Donchian", "n_trials_completed": 200, "n_trials_total": 200,
            "pbo": {"status": "OK", "pbo": pbo},
            "best": [{"rank": 1, "params": params, "metrics": {"trades": trades, "net_return_pct": 4.9,
                                                               "max_drawdown_pct": 2.0},
                      "quantstats": {"status": "OK", "sharpe": sh}, "dsr": {"status": "OK", "dsr": dsr},
                      "fold_consistency": {"consistency": cons}, "verdict": "ANLAMLI"}],
            "baseline": {"params": base, "in_sample": {"sharpe": base_sh, "metrics": {"net_return_pct": 1.0, "trades": 40}},
                         "holdout": {"sharpe": hb_sh, "metrics": {"net_return_pct": hb_ret, "trades": 6}}},
            "holdout": {"start": "2026-11-07", "end": "2026-12-06", "days": 30,
                        "candidates": [{"rank": 1, "params": params, "sharpe": h_sh,
                                        "metrics": {"net_return_pct": h_ret, "trades": 7}}]}}


def test_gates_pass_only_when_every_check_holds():
    d = G.evaluate(_res())
    assert d["status"] == "PASSED" and all(c["ok"] for c in d["checks"])
    assert d["candidate"]["diff"] == {"length": [20, 64], "stop_atr": [2.0, 3.0]}
    for kw, label in ((dict(dsr=0.5), "DSR"), (dict(pbo=0.9), "PBO"), (dict(cons=0.5), "tutarlılığı"),
                      (dict(trades=10), "işlem sayısı"), (dict(sh=1.05), "mevcut ayardan iyi"),
                      (dict(h_ret=-1.0), "net getiri"), (dict(h_sh=0.1), "Sharpe")):
        d = G.evaluate(_res(**kw))
        assert d["status"] == "REJECTED" and any(label in r for r in d["reasons"]), (kw, d["reasons"])


def test_07_12_real_run_shape_is_rejected_and_explains_why():
    r = _res(dsr=0.54, pbo=0.5857)
    r.pop("baseline"), r.pop("holdout")                   # 07.12 koşusu: baseline / holdout yoktu
    d = G.evaluate(r)
    assert d["status"] == "REJECTED"
    assert any("DSR" in x for x in d["reasons"]) and any("PBO" in x for x in d["reasons"])
    assert any("görülmemiş" in x for x in d["reasons"])


def test_same_params_and_no_data():
    p = {"length": 20, "stop_atr": 2.0, "target_r": 2.0}
    assert G.evaluate(_res(params=p, base=dict(p)))["reasons"] == ["en iyi aday zaten mevcut ayar"]
    assert G.evaluate({"error": ["x"]})["status"] == "NO_DATA"
    assert G.validate_gates({"min_dsr": 2})[1] and G.validate_gates({"min_trades": 10})[0]["min_trades"] == 10


class FakeBT:
    """BacktestService'in override katmanı (aynı imzalar)."""
    def __init__(self, settings):
        self.settings, self.ov, self.rev = settings, {}, 0

    def strategy_override_view(self, sid):
        live = self.settings.get(sid)
        eff = {**live["params"], **(self.ov.get(sid) or {})}
        return {"revision": f"r{self.rev}", "effective": {"params": eff}}

    def save_strategy_override(self, sid, body, rev):
        if rev != f"r{self.rev}":
            return 409, {"error": "rev"}
        self.ov[sid] = body["params"]
        self.rev += 1
        return 200, {"ok": True}

    def reset_strategy_override(self, sid, rev):
        self.ov.pop(sid, None)
        self.rev += 1
        return 200, {"ok": True}


def _tuner(tmp_path):
    st = SettingsStore(None, ["BTCUSDT", "ETHUSDT"])
    bt = FakeBT(st)
    return Tuner(str(tmp_path), bt, st, None, clock=lambda: 1_000), bt, st


def _doc(run_id, res):
    return {"id": run_id, "finished_ms": 1, "cfg": {"symbols": ["BTCUSDT"], "start": "a", "end": "b", "n_trials": 200,
                                                    "mode": "cloud", "trigger": "scheduled"}, "results": {SID: res}}


def test_passed_candidate_goes_to_backtest_layer_only_and_waits_for_approval(tmp_path):
    tu, bt, st = _tuner(tmp_path)
    live0 = copy.deepcopy(st.get(SID)["params"])
    res = _res(base=dict(live0), params={**live0, "length": live0["length"] + 7})
    out = tu.process(_doc("run1", res))
    assert out[0]["status"] == "PASSED" and out[0]["applied"]["ok"]
    assert bt.ov[SID]["length"] == live0["length"] + 7 and st.get(SID)["params"] == live0     # canlı DEĞİŞMEDİ
    assert [v["version"] for v in tu.pending()] == [1] and tu.outbox and "onay bekliyor" in tu.outbox[0][0]
    assert tu.process(_doc("run1", res)) == []                                                 # aynı koşu bir kez
    code, _ = tu.approve(SID, 1, True)
    assert code == 200 and st.get(SID)["params"]["length"] == live0["length"] + 7 and SID not in bt.ov
    assert tu.versions[SID][0]["live"] == "APPROVED" and not tu.pending()
    assert tu.approve(SID, 1, True)[0] == 409


def test_reject_restores_backtest_layer_and_new_version_supersedes(tmp_path):
    tu, bt, st = _tuner(tmp_path)
    live0 = st.get(SID)["params"]
    tu.process(_doc("r1", _res(base=dict(live0), params={**live0, "length": live0["length"] + 1})))
    tu.process(_doc("r2", _res(base=dict(live0), params={**live0, "length": live0["length"] + 2})))
    assert [v["live"] for v in tu.versions[SID]] == ["SUPERSEDED", "PENDING"]
    assert tu.reject(SID, 2, False)[0] == 400
    assert tu.reject(SID, 2, True)[0] == 200 and SID not in bt.ov and st.get(SID)["params"] == live0
    # kalıcı: yeniden açılınca kayıtlar duruyor
    tu2 = Tuner(str(tmp_path), bt, st, None)
    assert [v["live"] for v in tu2.versions[SID]] == ["SUPERSEDED", "REJECTED"] and len(tu2.decisions) == 2


def test_rejected_run_changes_nothing_and_report_section_renders(tmp_path):
    from reports.daily import _tuning_lines
    tu, bt, st = _tuner(tmp_path)
    tu.process(_doc("r9", _res(dsr=0.3, pbo=0.9)))
    assert bt.ov == {} and not tu.pending()
    txt = "\n".join(_tuning_lines(tu.report_view(0, 10_000)))
    assert "BULUT OPTİMİZASYONU" in txt and "kapıda kaldı" in txt and "DSR" in txt and "Onay bekleyenler" in txt
    # kapıdan kalsa da ChatGPT yorumu için araştırma özeti: aday parametreleri, eğilim, görülmemiş dönem, kontroller
    assert "length=64" in txt and "Parametre eğilimi" in txt and "Görülmemiş dönem" in txt and "✗ " in txt
    assert "Durum:" in txt and "Strateji geçmişi" in txt
    later = "\n".join(_tuning_lines(tu.report_view(20_000, 30_000)))          # o gün koşu yok -> son koşu
    assert "Son işlenen koşu" in later and "r9" in later
    tu.process(_doc("r10", _res(base=dict(st.get(SID)["params"]),
                                params={**st.get(SID)["params"], "length": 99})))
    txt = "\n".join(_tuning_lines(tu.report_view(0, 10_000)))
    assert "KAPIDAN GEÇTİ" in txt and "→99" in txt and "v1" in txt


def test_history_view_lists_versions_decisions_and_best(tmp_path):
    tu, bt, st = _tuner(tmp_path)
    live0 = st.get(SID)["params"]
    r1 = _res(base=dict(live0), params={**live0, "length": live0["length"] + 1}, h_ret=2.0)
    r2 = _res(base=dict(live0), params={**live0, "length": live0["length"] + 2}, h_ret=5.0)
    tu.process(_doc("a", r1))
    tu.process(_doc("b", r2))
    tu.process(_doc("c", _res(dsr=0.1)))
    h = tu.history_view()
    assert [v["version"] for v in h["versions"]] == [1, 2] or len(h["versions"]) == 2
    assert len(h["decisions"]) == 3 and h["best"][SID]["version"] == 2 and h["live_version"][SID] == 0
    tu.approve(SID, 2, True)
    assert tu.history_view(SID)["live_version"][SID] == 2 and tu.history_view("YOK")["versions"] == []
