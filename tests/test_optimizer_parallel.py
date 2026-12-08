"""optimizer.study.run_study_parallel: çok süreçli koşunun tesisatı (pay dağıtımı, deneme sonuçlarının süreçlerden
toplanması, sıralama, hata kodu).  Gerçek optuna bu kum havuzunda yok: süreçler arası dosya üzerinden çalışan küçük
bir sahte optuna (fcntl kilitli) enjekte edilir.  Gerçek Optuna API'si: JournalStorage + JournalFileBackend,
create_study / load_study, TPESampler(constant_liar=True)."""
from __future__ import annotations

import pytest

fcntl = pytest.importorskip("fcntl")       # Windows: paralel çalışma zaten fork yok -> run_study (tek süreç)
import multiprocessing as mp
import os
import pickle
import sys
import types

import pytest

pytestmark = pytest.mark.skipif("fork" not in mp.get_all_start_methods(), reason="fork yok")


class _Pruned(Exception):
    pass


class _T:
    def __init__(self, number, value=None, params=None):
        self.number, self.value, self.params = number, value, params or {}

    def suggest_int(self, name, lo, hi, step=1):
        v = lo + (self.number * 7) % (hi - lo + 1)
        self.params[name] = v
        return v

    def suggest_float(self, name, lo, hi, step=None, log=False):
        v = lo + (hi - lo) * ((self.number * 37) % 100) / 100
        self.params[name] = v
        return v

    def suggest_categorical(self, name, choices):
        v = choices[self.number % len(choices)]
        self.params[name] = v
        return v


class _Study:
    def __init__(self, path):
        self.path = path

    def _locked(self, fn):
        with open(self.path + ".lock", "a+") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            try:
                return fn()
            finally:
                fcntl.flock(lk, fcntl.LOCK_UN)

    def _read(self):
        out = []
        if os.path.exists(self.path):
            with open(self.path, "rb") as fh:
                while True:
                    try:
                        out.append(pickle.load(fh))
                    except EOFError:
                        break
        return out

    def optimize(self, objective, n_trials, n_jobs=1, gc_after_trial=True, timeout=None, callbacks=None):
        for _ in range(n_trials):
            def new():
                n = len(self._read())
                with open(self.path, "ab") as fh:
                    pickle.dump(("RESERVED", n), fh)
                return n
            n = self._locked(new)
            t = _T(n)
            try:
                v = objective(t)
            except _Pruned:
                v = None
            self._locked(lambda: open(self.path, "ab").write(pickle.dumps(("DONE", n, v, t.params))))

    @property
    def trials(self):
        done = {r[1]: r for r in self._read() if r[0] == "DONE"}
        return [_T(n, r[2], r[3]) for n, r in sorted(done.items())]


def _fake_optuna():
    m = types.ModuleType("optuna")
    m.TrialPruned = _Pruned
    m.logging = types.SimpleNamespace(set_verbosity=lambda *a: None, WARNING=30)
    m.samplers = types.SimpleNamespace(TPESampler=lambda **k: ("tpe", k))
    jb = types.ModuleType("optuna.storages.journal")
    jb.JournalFileBackend = lambda p: p
    m.storages = types.SimpleNamespace(JournalStorage=lambda b: b, journal=jb)
    m.create_study = lambda direction, storage, study_name: _Study(storage)
    m.load_study = lambda study_name, storage, sampler=None: _Study(storage)
    m.importance = types.SimpleNamespace(get_param_importances=lambda st: {"x": 1.0})
    return m, jb


@pytest.fixture
def fake_optuna(monkeypatch):
    m, jb = _fake_optuna()
    monkeypatch.setitem(sys.modules, "optuna", m)
    monkeypatch.setitem(sys.modules, "optuna.storages", m.storages)
    monkeypatch.setitem(sys.modules, "optuna.storages.journal", jb)
    return m


def test_parallel_collects_every_trial_from_every_process(fake_optuna, capfd):
    from optimizer.study import run_study_parallel
    from strategy_agent.suite.strategies import CLASSES
    cls = CLASSES["S04_DONCHIAN"]
    pids = set()

    def evaluate(params):
        n = sum(int(v) if isinstance(v, (int, float)) else len(str(v)) for v in params.values())
        return {"objective": None if n % 5 == 0 else float(n % 13), "pid": os.getpid(), "params": params}
    out = run_study_parallel(cls, evaluate, 22, 4, label="S04")
    assert out["n_trials_total"] == 22 and len(out["trials_meta"]) == 22
    pids = {r["pid"] for r in out["trials_meta"].values()}
    assert len(pids) == 4 and os.getpid() not in pids                    # gerçekten 4 ayrı süreç
    vals = [out["trials_meta"][n]["objective"] for n in out["ranked_trial_numbers"]]
    assert vals == sorted(vals, reverse=True) and None not in vals
    assert out["n_trials_completed"] == len(vals) and out["importances"] == {"x": 1.0}
    assert "S04: deneme 22/22" in capfd.readouterr().out


def test_worker_crash_is_an_error_not_a_silent_partial_result(fake_optuna):
    from optimizer.study import run_study_parallel
    from strategy_agent.suite.strategies import CLASSES

    def evaluate(params):
        os._exit(3)
    with pytest.raises(RuntimeError, match="çıkış kodları"):
        run_study_parallel(CLASSES["S04_DONCHIAN"], evaluate, 4, 2)
