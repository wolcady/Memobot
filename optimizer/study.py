"""Optuna orkestrasyonu: Bayesian (TPE) arama + fANOVA parametre önem analizi (optuna.importance).  optuna burada
LAZY import edilir (yalnızca run_study() çağrıldığında) - paket kurulu değilse (bu kum havuzu gibi; ağ erişimi
kapalı olduğu için pip install edilemedi) geri kalan her şey, ve mevcut test paketinin tamamı, ETKİLENMEZ.
Kullanıcının kendi makinesinde `pip install optuna` (requirements.txt'e eklendi) yeterlidir.

Bu modül BacktestService'i / run_one'ı BİLMEZ: `evaluate_fn(params: dict) -> {"objective": float | None, ...}`
dışarıdan verilir (runner.py sağlar).  Böylece gerçek optuna kurulu olmadan da (sys.modules'a enjekte edilen
sahte bir optuna ile) bu dosyanın kendi mantığı (deneme döngüsü, en iyi seçim, önem analizi çağrısı, sıralama)
test edilebilir - bkz. tests/test_optimizer_study.py."""
from __future__ import annotations

import math


def run_study(cls, evaluate_fn, n_trials: int, storage_path: str | None = None, study_name: str | None = None,
              fixed: dict | None = None, seed: int | None = None, timeout_s: float | None = None,
              on_trial=None):
    """timeout_s: bu süreden sonra YENİ deneme başlatılmaz (süren deneme biter) - bulut işi 6 saat sınırında
    öldürülüp sonuçsuz kalmasın diye.  on_trial(i, n): her deneme sonunda ilerleme (yalnızca sayı)."""
    import optuna

    from . import space as SP
    optuna.logging.set_verbosity(optuna.logging.WARNING)
    sampler = optuna.samplers.TPESampler(seed=seed, n_startup_trials=max(10, n_trials // 20))
    storage = f"sqlite:///{storage_path}" if storage_path else None
    study = optuna.create_study(direction="maximize", sampler=sampler, storage=storage,
                                study_name=study_name, load_if_exists=bool(storage))
    trials_meta: dict[int, dict] = {}            # trial.number -> evaluate_fn's full payload (ağır: optuna'nın
                                                  # kendi user_attrs'ına değil, burada tutulur)

    def objective(trial):
        params = SP.suggest(trial, cls, fixed=fixed)
        res = evaluate_fn(params)
        trials_meta[trial.number] = res
        obj = res.get("objective")
        if obj is None or not math.isfinite(obj):
            raise optuna.TrialPruned()
        return obj

    cbs = [lambda st, tr: on_trial(len(trials_meta), n_trials)] if on_trial else None
    study.optimize(objective, n_trials=n_trials, n_jobs=1, gc_after_trial=True, timeout=timeout_s, callbacks=cbs)
    try:
        importances = optuna.importance.get_param_importances(study)
    except (ValueError, RuntimeError):               # örn. tamamlanmış deneme yok / tek parametreli uzay
        importances = {}
    completed = [t for t in study.trials if t.number in trials_meta and t.value is not None]
    ranked = sorted(completed, key=lambda t: t.value, reverse=True)
    best = ranked[0] if ranked else None
    return {"best_params": best.params if best else None, "best_value": best.value if best else None,
            "best_trial_number": best.number if best else None, "importances": dict(importances),
            "n_trials_total": len(study.trials), "n_trials_completed": len(completed),
            "ranked_trial_numbers": [t.number for t in ranked], "trials_meta": trials_meta}
