"""MQTP RES-006: model aileleri (research/families.py, tools/res_families.py).  Veriler SENTETİK."""
import json
from pathlib import Path

import numpy as np
import pytest

from research import families as F
from statlib import registry as R

pytest.importorskip("arch")
ROOT = Path(__file__).resolve().parents[1]


def _garch(n, seed, w=1e-5, a=0.1, b=0.85):
    r = np.random.default_rng(seed)
    s2, out = w / (1 - a - b), np.empty(n)
    for i in range(n):
        out[i] = r.normal() * s2 ** 0.5
        s2 = w + a * out[i] ** 2 + b * s2
    return out


def test_every_model_in_exactly_one_family_and_tasks_exist():
    ids = [m for f in F.FAMILIES for m in f["members"]]
    assert sorted(ids) == sorted(R.BY_ID) and len(ids) == 35
    reg = {t["code"] for t in json.loads((ROOT / "MQTP_TASK_REGISTER.json").read_text(encoding="utf-8"))["tasks"]}
    for f in F.FAMILIES:
        assert f["evidence"] in F.EVIDENCE and f["why"]
        if f["evidence"] == "need_target":
            assert f["task"] in reg
        if f["evidence"] in ("forecast", "redundancy"):
            assert set(f["compare"]) <= set(f["members"]) and len(f["compare"]) >= 2
        if f["evidence"] == "forecast":
            assert f["champion"] in f["compare"]


def test_volatility_forecast_picks_true_model():
    """GARCH(1,1) üretimi veride en iyiler kümesinde GARCH (SM27) kalır; tarihsel (SM13) dışarıda."""
    p = 100 * np.exp(np.cumsum(_garch(3000, 1)))
    v = F.vol_forecasts(p, max_origins=200)
    assert v["origins_tried"] == 200 and len(v["keys"]) == 200 and v["fails"] == {"SM13": 0, "SM14": 0, "SM27": 0}
    vd = F.forecast_verdict(v["keys"], F.qlike(v["forecasts"], v["realized"]), v["members"], "SM13", reps=400)
    assert vd["status"] == "OK" and vd["best"] == "SM27" and "SM27" in vd["mcs_included"]
    assert "SM13" in vd["mcs_excluded"]
    assert vd["vs_champion"]["status"] == "OK" and vd["vs_champion"]["kind"] == "loss"


def test_no_lookahead_in_forecasts():
    """Başlangıç t'deki tahmin yalnız t'ye kadarki veriye bağlı: geleceği bozmak geçmiş tahminleri değiştirmez."""
    p = 100 * np.exp(np.cumsum(_garch(1200, 2)))
    a = F.vol_forecasts(p, window=500, step=50, max_origins=50)
    q = p.copy()
    q[900:] *= np.exp(np.random.default_rng(9).normal(0, 0.05, len(q) - 900))
    b = F.vol_forecasts(q, window=500, step=50, max_origins=50)
    for k, fa, fb in zip(a["keys"], a["forecasts"], b["forecasts"]):
        if int(k) < 899:
            assert fa == fb


def test_covariance_and_qlike():
    X = np.random.default_rng(1).normal(0, 0.01, (900, 3))
    c = F.cov_forecasts(X, window=240, step=10, max_origins=60)
    assert len(c["keys"]) == 60 and c["members"] == ["SM15", "SM16"]
    vd = F.forecast_verdict(c["keys"], c["losses"], c["members"], "SM15", reps=300)
    assert vd["status"] == "OK" and set(vd["mean_loss"]) == {"SM15", "SM16"}
    assert F.qlike([[2.0]], [2.0]) == [[0.0]] and F.qlike([[1.0]], [2.0])[0][0] > 0
    assert F.forecast_verdict(["1"], [[1.0, 2.0]], ["SM15", "SM16"], "SM15")["status"] == "INSUFFICIENT_SAMPLE"


def test_redundancy_detection():
    s = {"keys": [str(i) for i in range(50)], "members": ["A", "B", "C"],
         "values": [[i, 2 * i + 1, float(np.sin(i * 7.1))] for i in range(50)]}
    v = F.redundancy_verdict(s)
    assert v["candidates"] == [("A", "B")] and v["status"] == "OK"
    assert F.redundancy_verdict({**s, "keys": s["keys"][:5], "values": s["values"][:5]})["status"] == "INSUFFICIENT_SAMPLE"


def test_evaluate_and_recommendations_end_to_end(tmp_path):
    from statlib.engine import StatEngine
    e = StatEngine(str(tmp_path), clock=lambda: 1_766_102_400_000)
    e.apply({"confirm": True, "run_log": {"enabled": True}})
    a = _garch(2000, 3)
    b = 0.6 * a + 0.8 * _garch(2000, 4)
    res = F.evaluate({"BTCUSDT": 100 * np.exp(np.cumsum(a)), "ETHUSDT": 50 * np.exp(np.cumsum(b))}, engine=e,
                     max_origins=80, reps=300)
    for k in ("volatility", "covariance", "correlation", "descriptive"):
        assert res[k]["verdict"]["status"] == "OK", (k, res[k]["verdict"])
    recs = {r["family"]: r for r in F.recommendations(F.static_view(), res)}
    assert len(recs) == len(F.FAMILIES)
    assert recs["regime"]["label"] == "NEED_TARGET" and recs["regime"]["task"] == "REG-001"
    assert recs["trend"]["label"] == "STRUCTURAL"
    assert recs["volatility"]["label"] in ("KEEP_ALL", "CANDIDATE_DOMINATED")
    assert recs["descriptive"]["label"] in ("KEEP_ALL", "CANDIDATE_REDUNDANT")
    assert {r["source"] for r in e.runlog.read("20251219")} == {"research"}       # motor üzerinden, kayıtlı
    assert {r["label"] for r in F.recommendations(F.static_view(), None)} == {"NEED_DATA", "STRUCTURAL", "NEED_TARGET"}


def test_static_doc_up_to_date():
    from tools.res_families import DOC, static_doc
    assert (ROOT / DOC).read_text(encoding="utf-8").replace("\r\n", "\n") == static_doc(), \
        "python -m tools.res_families --static"


def test_lake_loader_and_cli(tmp_path):
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    pytest.importorskip("duckdb")
    from data_agent.lake import COLS, _schema
    from tools import res_families as T
    lake = tmp_path / "lake"
    t0, iv, n = 1_735_689_600_000, 900_000, 1400                      # 2025-01-01, 15m
    for k, sym in enumerate(("BTCUSDT", "ETHUSDT")):
        px = 100 * np.exp(np.cumsum(_garch(n, 10 + k)))
        rows = {c: [] for c in COLS}
        for i in range(n):
            if sym == "ETHUSDT" and i == 7:
                continue                                                  # eksik bar: ortak eksende düşer
            vals = (t0 + i * iv, t0 + (i + 1) * iv - 1, px[i], px[i], px[i], px[i], 1.0, px[i], 1, 0.5, px[i] / 2)
            for c, v in zip(COLS, vals):
                rows[c].append(v)
        d = lake / "klines" / "15m" / sym
        d.mkdir(parents=True)
        pq.write_table(pa.table(rows, schema=_schema()), d / "2025-01.parquet")
    prices, common = T.load_closes(str(lake), ["BTCUSDT", "ETHUSDT"], "15m", t0, t0 + n * iv)
    assert common == n - 1 and len(prices["BTCUSDT"]) == len(prices["ETHUSDT"]) == n - 1
    out = tmp_path / "out"
    rc = T.main(["--lake", str(lake), "--start", "2025-01-01", "--end", "2025-02-01", "--out", str(out),
                 "--max-origins", "40", "--reps", "200"])
    assert rc == 0
    names = sorted(p.suffix for p in out.iterdir())
    assert names == [".json", ".md"]
    j = json.loads(next(out.glob("*.json")).read_text(encoding="utf-8"))
    assert j["meta"]["bars"] == n - 1 and len(j["recommendations"]) == len(F.FAMILIES)


def test_lake_1m_fallback(tmp_path):
    pa = pytest.importorskip("pyarrow")
    pq = pytest.importorskip("pyarrow.parquet")
    pytest.importorskip("duckdb")
    from data_agent.lake import COLS, _schema
    from tools import res_families as T
    t0, n = 1_735_689_600_000, 60                                     # 60 x 1m = 4 x 15m
    rows = {c: [] for c in COLS}
    for i in range(n):
        vals = (t0 + i * 60_000, t0 + (i + 1) * 60_000 - 1, 1.0, 1.0, 1.0, float(i), 1.0, 1.0, 1, 0.5, 0.5)
        for c, v in zip(COLS, vals):
            rows[c].append(v)
    d = tmp_path / "klines" / "1m" / "BTCUSDT"
    d.mkdir(parents=True)
    pq.write_table(pa.table(rows, schema=_schema()), d / "x.parquet")
    prices, common = T.load_closes(str(tmp_path), ["BTCUSDT"], "15m", t0, t0 + n * 60_000)
    assert common == 4 and prices["BTCUSDT"] == [14.0, 29.0, 44.0, 59.0]          # her 15m'nin son 1m kapanışı
    assert T.load_closes.source == {"BTCUSDT": "1m->15m"}
