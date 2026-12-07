"""optimizer/ paketi: Optuna arama uzayı, QuantStats tarzı metrikler, DSR/PBO/dilim tutarlılığı doğrulaması,
Optuna orkestrasyon mantığı (sahte/stub bir optuna ile - GERÇEK optuna bu kum havuzunda kurulu değil, ağ erişimi
kapalı olduğu için kurulamadı) ve run_one'a bağlanan değerlendirme katmanı.  Her mum serisi SENTETİK TEST
FIXTURE'ıdır (tests/fixtures_market.py), asla piyasa verisi değil."""
from __future__ import annotations

import math
import random
import sys
import types

import pytest

from strategy_agent.suite.settings import SettingsStore
from strategy_agent.suite.strategies import CLASSES

from .fixtures_market import FILTERS, IV, series
from .test_execution import C

T0 = 1_760_000_000_000 - 1_760_000_000_000 % IV


# =============================================================== space.py
def test_tunable_params_excludes_fixed_single_value_params():
    from optimizer.space import tunable_params
    tp = tunable_params(CLASSES["S01_ALPHATREND"])
    assert set(tp) == {"ap", "coeff", "use_mfi"}


class _FakeTrial:
    """suggest_int/float/categorical: optuna.trial.Trial ile aynı imza, rastgele (ama sınırlar içinde) seçer."""

    def __init__(self, seed=0):
        self.rnd = random.Random(seed)
        self.params = {}

    def suggest_int(self, name, low, high, step=1):
        v = self.rnd.randrange(low, high + 1, step)
        self.params[name] = v
        return v

    def suggest_float(self, name, low, high, step=None):
        if step is None:
            v = self.rnd.uniform(low, high)
        else:
            v = self.rnd.choice([low + i * step for i in range(int((high - low) / step) + 1)])
        self.params[name] = v
        return v

    def suggest_categorical(self, name, choices):
        v = self.rnd.choice(choices)
        self.params[name] = v
        return v


def test_suggest_respects_bounds_and_fixed_override():
    from optimizer.space import suggest
    cls = CLASSES["S01_ALPHATREND"]
    for seed in range(20):
        p = suggest(_FakeTrial(seed), cls, fixed={"use_mfi": True})
        assert 2 <= p["ap"] <= 100 and 0.1 <= p["coeff"] <= 5.0001
        assert p["use_mfi"] is True                                   # fixed override honoured, never searched


def test_search_space_view_has_no_optuna_dependency():
    from optimizer.space import search_space_view
    v = search_space_view(CLASSES["S20_SUPERTREND"])
    assert set(v) == {"period", "mult"} and v["period"]["type"] == "int" and v["period"]["range"] == [2, 100]


# =============================================================== perf.py
def test_quantstats_like_on_a_clean_uptrend_and_a_known_drawdown():
    from optimizer.perf import quantstats_like
    rnd = random.Random(7)
    curve = []
    eq = 10_000.0
    for d in range(120):
        drift = -0.01 if 40 <= d < 45 else 0.004                       # a clear 5-day drawdown in the middle
        eq *= (1 + drift + rnd.gauss(0, 0.002))
        curve.append((T0 + d * 86_400_000 + 1000, eq))
    out = quantstats_like(curve, 10_000.0)
    assert out["status"] == "OK"
    assert out["sharpe"] is not None and out["sharpe"] > 0                 # net uptrend -> positive Sharpe
    assert out["max_drawdown_pct"] < -3                                    # the inserted dip shows up
    assert out["var_95_pct"] <= 0 <= 10                                    # VaR is a left-tail (non-positive) number
    assert out["n_return_obs"] == len(curve) - 1


def test_quantstats_like_insufficient_data():
    from optimizer.perf import quantstats_like
    assert quantstats_like([(T0, 100.0)], 100.0)["status"] == "INSUFFICIENT"
    assert quantstats_like([], 100.0)["status"] == "INSUFFICIENT"


# =============================================================== validate.py
def _synthetic_daily_returns(seed, n=120, mu=0.001, sd=0.01):
    rnd = random.Random(seed)
    return [rnd.gauss(mu, sd) for _ in range(n)]


def test_dsr_of_best_runs_and_penalizes_more_trials():
    from optimizer.validate import dsr_of_best
    rets = _synthetic_daily_returns(1)
    few = dsr_of_best(rets, n_trials=1)
    many = dsr_of_best(rets, n_trials=500)
    assert few["status"] == "OK" and many["status"] == "OK"
    assert many["dsr"] <= few["dsr"]                                  # more trials searched -> harder to clear the bar


def test_pbo_of_top_insufficient_then_ok():
    from optimizer.validate import pbo_of_top
    assert pbo_of_top([_synthetic_daily_returns(i) for i in range(3)])["status"] == "INSUFFICIENT"
    out = pbo_of_top([_synthetic_daily_returns(i, n=80) for i in range(6)])
    assert out["status"] == "OK" and 0.0 <= out["pbo"] <= 1.0


def test_fold_consistency_matches_by_period_semantics():
    from optimizer.validate import fold_consistency
    start, end = T0, T0 + 4 * 7 * 86_400_000
    trades = [{"status": "CLOSED", "net_usdt": 10.0, "entry_ms": start + k * 7 * 86_400_000 + 1000}
              for k in range(4)]                                      # one winning trade per week-fold
    out = fold_consistency(trades, start, end, folds=4)
    assert len(out["folds"]) == 4 and out["consistency"] == 1.0
    assert all(f["trades"] == 1 for f in out["folds"])


def test_verdict_thresholds():
    from optimizer.validate import verdict
    assert verdict({"dsr": 0.9}, {"pbo": 0.1}, 0.8) == "ANLAMLI"
    assert verdict({"dsr": 0.6}, {"pbo": 0.2}, 0.8) == "ŞÜPHELİ"
    assert verdict({"dsr": 0.3}, {"pbo": 0.1}, 0.8) == "GÜRÜLTÜ"
    assert verdict(None, None, None) == "YETERSİZ_VERİ"


# =============================================================== study.py (sahte optuna ile)
class _FakeOptunaTrial:
    def __init__(self, number, rnd):
        self.number, self.rnd, self.params, self.value = number, rnd, {}, None

    def suggest_int(self, name, low, high, step=1):
        v = self.rnd.randrange(low, high + 1, step)
        self.params[name] = v
        return v

    def suggest_float(self, name, low, high, step=None):
        v = self.rnd.uniform(low, high)
        self.params[name] = v
        return v

    def suggest_categorical(self, name, choices):
        v = self.rnd.choice(list(choices))
        self.params[name] = v
        return v


class _TrialPruned(Exception):
    pass


class _FakeStudy:
    def __init__(self):
        self.trials = []

    def optimize(self, objective, n_trials, n_jobs=1, gc_after_trial=True, timeout=None, callbacks=None):
        rnd = random.Random(42)                       # gerçek optuna API'si: timeout + callbacks(study, trial)
        for i in range(n_trials):
            t = _FakeOptunaTrial(i, rnd)
            try:
                t.value = objective(t)
            except _TrialPruned:
                t.value = None
            self.trials.append(t)
            for cb in callbacks or []:
                cb(self, t)

    @property
    def best_trial(self):
        done = [t for t in self.trials if t.value is not None]
        return max(done, key=lambda t: t.value) if done else None

    @property
    def best_value(self):
        bt = self.best_trial
        return bt.value if bt else None


def _install_fake_optuna(monkeypatch):
    mod = types.ModuleType("optuna")
    mod.TrialPruned = _TrialPruned
    mod.logging = types.SimpleNamespace(set_verbosity=lambda *a, **k: None, WARNING=30)
    mod.samplers = types.SimpleNamespace(TPESampler=lambda **k: object())
    mod.create_study = lambda **k: _FakeStudy()
    mod.importance = types.SimpleNamespace(get_param_importances=lambda study: {"ap": 0.7, "coeff": 0.3})
    monkeypatch.setitem(sys.modules, "optuna", mod)


def test_run_study_orchestration_with_fake_optuna(monkeypatch):
    _install_fake_optuna(monkeypatch)
    from optimizer.study import run_study
    cls = CLASSES["S01_ALPHATREND"]

    def evaluate(params):
        # a deterministic "objective" from the params themselves, no real backtest needed for this unit test
        obj = None if params["ap"] < 5 else params["coeff"]            # some trials are pruned (ap < 5)
        return {"objective": obj, "params": params}

    out = run_study(cls, evaluate, n_trials=30)
    assert out["n_trials_total"] == 30
    assert out["n_trials_completed"] <= 30
    assert out["best_value"] is not None
    assert out["importances"] == {"ap": 0.7, "coeff": 0.3}
    # every ranked trial number is strictly in descending objective order
    vals = [out["trials_meta"][n]["objective"] for n in out["ranked_trial_numbers"]]
    assert vals == sorted(vals, reverse=True)
    assert out["best_params"] == out["trials_meta"][out["best_trial_number"]]["params"]


# =============================================================== runner.py (gerçek run_one, sentetik mumlar)
def test_make_evaluate_fn_end_to_end_on_synthetic_candles():
    from datetime import datetime, timezone

    from optimizer.runner import make_evaluate_fn, make_raw, summarize
    from optimizer.space import suggest
    sid = "S01_ALPHATREND"
    cand = {"BTCUSDT": series(3, 4000, 60000, T0)}
    st = SettingsStore(None, ["BTCUSDT"])
    st.update(sid, {"symbols": ["BTCUSDT"], "timeframe": "15m"})
    now_ms = T0 + 4000 * IV
    start = datetime.fromtimestamp((T0 + 800 * IV) / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
    end = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
    raw = make_raw(sid, ["BTCUSDT"], start, end, include_funding=False)
    trial_results: list = []
    evaluate = make_evaluate_fn(C(), st, now_ms, sid, raw, cand, FILTERS, None, trial_results)

    r = evaluate(suggest(_FakeTrial(0), CLASSES[sid]))
    assert "error" not in r, r.get("error")
    assert r["metrics"]["trades"] >= 0
    assert r["qs"]["status"] in ("OK", "INSUFFICIENT")

    study_out = {"ranked_trial_numbers": [0], "n_trials_total": 1, "n_trials_completed": 1,
                "importances": {"ap": 1.0}}
    out = summarize(sid, study_out, trial_results, folds=2)
    assert out["strategy_id"] == sid and out["best"] and out["best"][0]["verdict"] in \
        ("ANLAMLI", "ŞÜPHELİ", "GÜRÜLTÜ", "YETERSİZ_VERİ")


def test_summarize_maps_by_optuna_trial_number_and_explains_empty_runs():
    """Aynı study adıyla 2. koşu: Optuna numaraları 0'dan başlamaz; sonuç trials_meta üzerinden eşlenmeli.
    Hiç geçerli deneme yoksa 'best' boş + neden (diagnostics.reason) görünür olmalı."""
    from optimizer.runner import summarize
    sid = "S01_ALPHATREND"
    errs = [{"error": ["semboller ... içinden en az bir tane olmalı"]}] * 3
    out = summarize(sid, {"ranked_trial_numbers": [], "n_trials_total": 3, "n_trials_completed": 0,
                          "importances": {}, "trials_meta": {10: errs[0], 11: errs[1], 12: errs[2]}}, errs)
    assert out["best"] == [] and out["diagnostics"]["n_errors"] == 3
    assert "doğrulamada reddedildi" in out["diagnostics"]["reason"]
    assert out["diagnostics"]["sample_errors"] == ["semboller ... içinden en az bir tane olmalı"]
