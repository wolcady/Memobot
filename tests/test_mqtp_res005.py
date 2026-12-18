"""MQTP RES-005: aynı veri ve koşullarda kontrollü A/B (research/ab.py).  Mumlar SENTETİK test fikstürüdür."""
import json

import pytest

from research import ab as AB

pytest.importorskip("arch")
DAY = 86_400_000
T = 1_766_016_000_000                                       # 2025-12-18 00:00 UTC
FAST = {"reps": 300, "seed": 1, "min_pairs": 20}


def _curve(drift, days=60, noise_seed=0):
    import random
    r = random.Random(noise_seed)
    e, out = 1000.0, []
    for d in range(days):
        e *= 1 + drift + r.gauss(0, 0.002)
        out.append((T + d * DAY + 3_600_000, e))
    return out


def fake_runner(drifts, calls=None, mutate=False, flaky=False):
    seen = {}

    def run(base_cfg, p, candles, market, filters, funding, active, entries, label):
        name = label.replace("ab-", "").replace("-aa", "")
        if calls is not None:
            calls.append((label, dict(p), sorted(active)))
        if mutate and name == "B":
            candles["BTCUSDT"].append("bozuk")
        k = seen[name] = seen.get(name, 0) + 1
        seed = k if flaky else 0
        return {"curve": _curve(drifts[name], noise_seed=seed), "trades": [{"pnl": drifts[name], "trade_id": label}],
                "metrics": {"trades": 1, "net_return_pct": drifts[name] * 100}}
    return run


def _arms(n=2, **extra):
    arms = [{"name": "A", "active": ["S01"], "entries": {"S01": {"params": {"x": 1}}}},
            {"name": "B", "active": ["S01"], "entries": {"S01": {"params": {"x": 2}}}}]
    arms += [{"name": f"V{i}", "active": ["S01"], "entries": {"S01": {"params": {"x": 10 + i}}}} for i in range(n - 2)]
    for a in arms[1:]:
        a.update(extra)
    return arms


CFG = {"risk": {"per_trade_pct": 0.25}}
P = {"run_id": "x", "symbols": ["BTCUSDT"], "start_ms": T, "end_ms": T + 60 * DAY, "capital": 1000, "fee_bps": 5,
     "slippage_bps": 2, "include_fees": True, "include_slippage": True, "include_funding": False}


def test_daily_returns_keyed_and_diff():
    c = [(T + 3_600_000, 1010.0), (T + 7_200_000, 1020.0), (T + DAY, 1009.8)]
    r = AB.daily_returns_keyed(c, 1000)
    assert list(r) == ["2025-12-18", "2025-12-19"]
    assert r["2025-12-18"] == pytest.approx(0.02) and r["2025-12-19"] == pytest.approx(-0.01)
    assert AB.diff({"a": 1, "b": {"c": 2}}, {"a": 1, "b": {"c": 3}, "d": 4}) == {"b.c": [2, 3], "d": [None, 4]}


def test_ab_ok_same_data_same_conditions():
    calls = []
    r = AB.run_ab(CFG, P, {"BTCUSDT": [1, 2]}, None, {}, None, _arms(),
                  hypothesis="x=2 daha iyi", runner=fake_runner({"A": 0.0, "B": 0.003}, calls), **FAST)
    assert r["status"] == "OK" and r["aa_check"] == {"ran": True, "identical": True}
    assert r["comparison"]["challengers"]["B"]["verdict"] == "CHALLENGER_BETTER" and r["promotion"] == "NONE"
    assert r["comparison"]["alignment"]["coverage"] == 1.0
    assert r["arms"][1]["diff_vs_control"] == {"entries.S01.params.x": [1, 2]}
    assert [c[0] for c in calls] == ["ab-A", "ab-B", "ab-A-aa"]
    ps = [c[1] for c in calls]
    assert all({k: v for k, v in q.items()} == ps[0] for q in ps)                # aynı koşullar, aynı run_id
    assert ps[0]["run_id"] == f"ab-{r['experiment_id'][:8]}"
    r2 = AB.run_ab(CFG, P, {"BTCUSDT": [1, 2]}, None, {}, None, _arms(),
                   hypothesis="x=2 daha iyi", runner=fake_runner({"A": 0.0, "B": 0.003}), **FAST)
    assert r2["experiment_id"] == r["experiment_id"]


def test_invalid_designs():
    run = fake_runner({"A": 0, "B": 0})
    assert AB.run_ab(CFG, P, {}, None, {}, None, _arms()[:1], runner=run)["status"] == "INVALID_DESIGN"
    dup = _arms()
    dup[1]["name"] = "A"
    assert AB.run_ab(CFG, P, {}, None, {}, None, dup, runner=run)["status"] == "INVALID_DESIGN"
    r = AB.run_ab(CFG, P, {}, None, {}, None, _arms(p_overrides={"fee_bps": 0}), runner=run)
    assert r["status"] == "INVALID_DESIGN" and "fee_bps" in r["errors"][0]          # ilan edilmemiş koşul farkı
    bad = _arms()
    bad[1]["entries"] = None
    assert AB.run_ab(CFG, P, {}, None, {}, None, bad, runner=run)["status"] == "INVALID_DESIGN"


def test_declared_factor_allowed_and_recorded():
    calls = []
    arms = _arms(p_overrides={"trailing": {"enabled": True}})
    r = AB.run_ab(CFG, P, {"BTCUSDT": [1]}, None, {}, None, arms, factor_keys=("trailing",),
                  runner=fake_runner({"A": 0.0, "B": 0.0}, calls), **FAST)
    assert r["status"] == "OK" and r["arms"][1]["diff_vs_control"]["p.trailing"] == [None, {"enabled": True}]
    assert "trailing" not in r["conditions"] and calls[1][1]["trailing"] == {"enabled": True}
    assert "trailing" not in calls[0][1]


def test_data_mutation_and_non_determinism_block_result():
    r = AB.run_ab(CFG, P, {"BTCUSDT": [1, 2]}, None, {}, None, _arms(),
                  runner=fake_runner({"A": 0, "B": 0}, mutate=True), **FAST)
    assert r["status"] == "DATA_MUTATED" and "comparison" not in r
    r = AB.run_ab(CFG, P, {"BTCUSDT": [1]}, None, {}, None, _arms(),
                  runner=fake_runner({"A": 0, "B": 0}, flaky=True), **FAST)
    assert r["status"] == "NON_DETERMINISTIC" and "comparison" not in r
    r = AB.run_ab(CFG, P, {"BTCUSDT": [1]}, None, {}, None, _arms(), aa_check=False,
                  runner=fake_runner({"A": 0, "B": 0}, flaky=True), **FAST)
    assert r["aa_check"] == {"ran": False} and r["status"] == "OK"


def test_run_failure_and_short_window():
    def boom(*a):
        raise RuntimeError("motor hatası")
    assert AB.run_ab(CFG, P, {}, None, {}, None, _arms(), runner=boom)["status"] == "RUN_FAILED"
    r = AB.run_ab(CFG, P, {"BTCUSDT": [1]}, None, {}, None, _arms(),
                  runner=fake_runner({"A": 0, "B": 0}), reps=300, min_pairs=100)
    assert r["status"] == "COMPARE_FAILED" and r["comparison"]["status"] == "INSUFFICIENT_SAMPLE"


def test_record(tmp_path):
    r = AB.run_ab(CFG, P, {"BTCUSDT": [1]}, None, {}, None, _arms(), runner=fake_runner({"A": 0, "B": 0}),
                  **FAST)
    pth = AB.record(str(tmp_path), r, at_ms=T)
    assert pth.endswith("ab_20251218.jsonl")
    assert json.loads(open(pth, encoding="utf-8").read())["experiment_id"] == r["experiment_id"]


def test_real_backtest_engine_ab():
    """Gerçek backtest motoru (run_one), sentetik mumlar: 15m ve 1h aynı veride; A/A birebir aynı."""
    from tests.fixtures_market import FILTERS, IV, series
    from tests.test_backtest_ledger import T0, _entries, _p
    from tests.test_execution import C
    n = 2600
    cand = {"BTCUSDT": series(1, n, 60000, T0)}
    arms = [{"name": "A", "active": ["S01_ALPHATREND"], "entries": _entries()},
            {"name": "B", "active": ["S01_ALPHATREND"], "entries": _entries("1h")}]
    r = AB.run_ab(C(), _p(end_ms=T0 + n * IV), cand, None, FILTERS, None, arms, hypothesis="15m vs 1h",
                  reps=300, min_pairs=10)
    assert r["status"] == "OK", r.get("reason")
    assert r["aa_check"] == {"ran": True, "identical": True}
    assert r["comparison"]["alignment"]["coverage"] == 1.0
    assert r["arms"][1]["diff_vs_control"] == {"entries.S01_ALPHATREND.timeframe": ["15m", "1h"]}
    assert r["per_arm"]["A"]["trades"] > 0 and r["promotion"] == "NONE"
