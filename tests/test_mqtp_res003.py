"""MQTP RES-003: Champion–Challenger karşılaştırması (research/champion.py, arch SPA/StepM/StationaryBootstrap)."""
import ast
import builtins
import json
from pathlib import Path

import numpy as np
import pytest

from research import champion as C

pytest.importorskip("arch")
FAST = {"reps": 400, "seed": 3}


def _data(n=400, seed=5):
    r = np.random.default_rng(seed)
    champ = {f"2026-{i:04d}": float(v) for i, v in enumerate(r.normal(0.0005, 0.01, n))}
    noise = lambda: r.normal(0, 0.004)                                  # noqa: E731
    ch = {"iyi": {k: v + 0.003 + noise() for k, v in champ.items()},
          "ayni": {k: v + noise() for k, v in champ.items()},
          "kotu": {k: v - 0.003 + noise() for k, v in champ.items()}}
    return champ, ch


def test_verdicts_and_multiple_comparison():
    champ, ch = _data()
    r = C.compare(champ, ch, data_ref="sentetik", **FAST)
    assert r["status"] == "OK" and r["promotion"] == "NONE" and r["data_ref"] == "sentetik"
    v = {k: x["verdict"] for k, x in r["challengers"].items()}
    assert v == {"iyi": "CHALLENGER_BETTER", "ayni": "INCONCLUSIVE", "kotu": "CHAMPION_BETTER"}
    assert "iyi" in r["stepm_superior"] and "kotu" not in r["stepm_superior"]           # tek yönlü StepM
    assert r["any_challenger_better"] and r["best_challenger"] == "iyi"
    # hüküm StepM + iki yönlü GA ister: sınırda kalan "ayni" (bu örnekte t~1,9) üstün sayılmaz
    assert r["alignment"]["n_aligned"] == 400 and r["alignment"]["coverage"] == 1.0
    assert r["block_size"] >= 1 and r["library"]["arch"]


def test_null_challengers_not_promoted():
    """Hepsi şampiyonla aynı dağılımdan: hiçbiri 'daha iyi' çıkmamalı (çoklu karşılaştırma düzeltmesi)."""
    r0 = np.random.default_rng(9)
    champ = {str(i): float(v) for i, v in enumerate(r0.normal(0, 0.01, 300))}
    ch = {f"a{j}": {k: float(r0.normal(0, 0.01)) for k in champ} for j in range(6)}
    r = C.compare(champ, ch, **FAST)
    assert r["status"] == "OK" and r["stepm_superior"] == []
    assert all(x["verdict"] != "CHALLENGER_BETTER" for x in r["challengers"].values())
    assert r["spa_pvalues"]["consistent"] > 0.05


def test_loss_kind_inverts_direction():
    champ, ch = _data()
    loss_champ = {k: -v for k, v in champ.items()}
    loss_ch = {nm: {k: -v for k, v in s.items()} for nm, s in ch.items()}
    r = C.compare(loss_champ, loss_ch, kind="loss", **FAST)
    assert r["challengers"]["iyi"]["verdict"] == "CHALLENGER_BETTER"
    assert r["challengers"]["kotu"]["verdict"] == "CHAMPION_BETTER"


def test_deterministic_with_same_seed():
    champ, ch = _data()
    a, b = C.compare(champ, ch, **FAST), C.compare(champ, ch, **FAST)
    assert a["comparison_id"] == b["comparison_id"]
    assert json.dumps(a["challengers"], sort_keys=True) == json.dumps(b["challengers"], sort_keys=True)
    assert C.compare(champ, ch, reps=400, seed=4)["comparison_id"] != a["comparison_id"]


def test_alignment_same_data_rule():
    champ, ch = _data(200)
    keys = list(champ)
    part = {nm: {k: s[k] for k in keys[:150]} for nm, s in ch.items()}      # adaylar dönemin 3/4'ü
    r = C.compare(champ, part, **FAST)
    assert r["status"] == "NOT_COMPARABLE" and r["alignment"]["coverage"] == 0.75
    assert "champion" not in r and "challengers" not in r                 # sayı yok
    ok = C.compare(champ, part, min_coverage=0.7, **FAST)
    assert ok["status"] == "OK" and ok["alignment"]["n_aligned"] == 150


def test_insufficient_invalid_and_positional():
    champ, ch = _data(20)
    r = C.compare(champ, ch, **FAST)
    assert r["status"] == "INSUFFICIENT_SAMPLE" and "challengers" not in r
    bad = dict(champ)
    bad[next(iter(bad))] = float("nan")
    assert C.compare(bad, ch, min_pairs=10, **FAST)["status"] == "INVALID_INPUT"
    assert C.compare(champ, {}, **FAST)["status"] == "INVALID_INPUT"
    assert C.compare(champ, ch, kind="sharpe", **FAST)["status"] == "INVALID_INPUT"
    assert C.compare(champ, {"champion": champ}, min_pairs=10, **FAST)["status"] == "INVALID_INPUT"
    lst = list(champ.values())
    assert C.compare(lst, {"x": lst}, min_pairs=10, **FAST)["status"] == "INVALID_INPUT"     # anahtarsız
    assert C.compare(lst, {"x": lst[:-1]}, positional=True, min_pairs=10, **FAST)["status"] == "INVALID_INPUT"
    r = C.compare(lst, {"x": [v + 0.01 for v in lst]}, positional=True, min_pairs=10, **FAST)
    assert r["status"] == "OK" and r["challengers"]["x"]["mean_diff"] == pytest.approx(0.01)


def test_library_missing(monkeypatch):
    real = builtins.__import__

    def fake(name, *a, **k):
        if name == "arch" or name.startswith("arch."):
            raise ImportError("yok", name="arch")
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", fake)
    champ, ch = _data(50)
    r = C.compare(champ, ch, **FAST)
    assert r["status"] == "LIBRARY_MISSING" and r["promotion"] == "NONE"


def test_record_jsonl(tmp_path):
    champ, ch = _data(60)
    r = C.compare(champ, ch, **FAST)
    p = C.record(str(tmp_path), r, at_ms=1_766_102_400_000)
    assert p.endswith("comparisons_20251219.jsonl")
    rec = json.loads(Path(p).read_text(encoding="utf-8").splitlines()[0])
    assert rec["comparison_id"] == r["comparison_id"] and rec["at_ms"] == 1_766_102_400_000


def test_research_package_cannot_reach_orders_or_live_code():
    """Araştırma kodu emir gönderemez, canlı kodu / risk limitlerini değiştiremez: bu paketleri import etmez."""
    forbidden = {"execution_agent", "binance_link", "risk_agent", "orchestrator", "memobot", "coordinator",
                 "data_agent", "strategy_agent"}
    root = Path(__file__).resolve().parents[1] / "research"
    for f in root.rglob("*.py"):
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            mods = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            for m in mods:
                assert m.split(".")[0] not in forbidden, (f.name, m)


def test_constant_difference_excluded_from_multiple_testing(recwarn):
    champ, ch = _data(100)
    ch = {"ayni_kopya": dict(champ), "sabit_iyi": {k: v + 0.001 for k, v in champ.items()}, "iyi": ch["iyi"]}
    r = C.compare(champ, ch, **FAST)
    c = r["challengers"]
    assert c["ayni_kopya"]["verdict"] == "IDENTICAL" and c["ayni_kopya"]["constant_difference"]
    assert c["sabit_iyi"]["verdict"] == "CHALLENGER_BETTER" and c["sabit_iyi"]["constant_difference"]
    assert c["iyi"]["verdict"] == "CHALLENGER_BETTER" and r["spa_pvalues"] is not None
    assert not [w for w in recwarn if "variance of 0" in str(w.message)]
    only = C.compare(champ, {"ayni_kopya": dict(champ)}, **FAST)
    assert only["spa_pvalues"] is None and only["stepm_superior"] == [] and not only["any_challenger_better"]
