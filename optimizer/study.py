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
              on_trial=None, enqueue: list | None = None):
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

    _enqueue(study, enqueue)
    cbs = [lambda st, tr: on_trial(len(trials_meta), n_trials)] if on_trial else None
    study.optimize(objective, n_trials=n_trials, n_jobs=1, gc_after_trial=True, timeout=timeout_s, callbacks=cbs)
    return _finish(optuna, study, trials_meta)


def _finish(optuna, study, trials_meta):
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


# ------------------------------------------------------------------ çok çekirdek (bulut)
def _worker(cls, evaluate_fn, storage_file, study_name, n_trials, fixed, seed, timeout_s, meta_file, counter, total,
            label):
    """Ayrı süreç: aynı Optuna çalışmasına (journal dosyası, süreçler arası güvenli) kendi payını ekler.  Her
    denemenin tam sonucu meta_file'a (pickle satırları) yazılır; ana süreç birleştirir."""
    import pickle
    import time as _t

    import optuna

    from . import space as SP
    optuna.logging.set_verbosity(optuna.logging.WARNING)
    storage = _journal(optuna, storage_file)
    sampler = optuna.samplers.TPESampler(seed=seed, n_startup_trials=max(10, total // 20), constant_liar=True)
    study = optuna.load_study(study_name=study_name, storage=storage, sampler=sampler)
    t0 = _t.time()

    def objective(trial):
        params = SP.suggest(trial, cls, fixed=fixed)
        res = evaluate_fn(params)
        with open(meta_file, "ab") as fh:
            pickle.dump((trial.number, res), fh)
        with counter.get_lock():
            counter.value += 1
            i = counter.value
        if label and (i == 1 or i % 5 == 0 or i == total):
            print(f"{label}: deneme {i}/{total} · {int(_t.time() - t0)} sn", flush=True)
        obj = res.get("objective")
        if obj is None or not math.isfinite(obj):
            raise optuna.TrialPruned()
        return obj
    study.optimize(objective, n_trials=n_trials, n_jobs=1, gc_after_trial=True, timeout=timeout_s)


def _journal(optuna, path):
    """Süreçler arası güvenli dosya deposu: optuna >= 4 JournalFileBackend, 3.x JournalFileStorage."""
    try:
        from optuna.storages.journal import JournalFileBackend
        return optuna.storages.JournalStorage(JournalFileBackend(path))
    except ImportError:
        return optuna.storages.JournalStorage(optuna.storages.JournalFileStorage(path))


def _enqueue(study, enqueue):
    """Mevcut (canlı / Backtest ayarı) parametreler ilk deneme olarak: arama mevcut noktadan başlar, mevcut ayar da
    aynı ölçütle puanlanmış olur.  Arama aralığı dışında kalan bir değer varsa Optuna uyarır ama yine dener."""
    for p in enqueue or []:
        try:
            study.enqueue_trial(dict(p), skip_if_exists=True)
        except Exception:                                   # noqa: BLE001 - eski optuna / uyumsuz değer: atla
            pass


def run_study_parallel(cls, evaluate_fn, n_trials: int, workers: int, fixed: dict | None = None,
                       seed: int | None = None, timeout_s: float | None = None, label: str | None = None,
                       enqueue: list | None = None):
    """run_study ile aynı çıktı, `workers` süreçte paralel (Linux 'fork': mumlar kopyalanmadan paylaşılır).
    Paralel TPE için constant_liar=True (Optuna'nın önerdiği yöntem: süren denemeler kötü sayılır, aynı noktaya
    yığılma olmaz).  workers <= 1 ya da fork yoksa (Windows) -> run_study."""
    import multiprocessing as mp
    import os
    import pickle
    import tempfile
    if workers <= 1 or "fork" not in mp.get_all_start_methods():
        return run_study(cls, evaluate_fn, n_trials, fixed=fixed, seed=seed, timeout_s=timeout_s, enqueue=enqueue)
    import optuna
    optuna.logging.set_verbosity(optuna.logging.WARNING)
    ctx = mp.get_context("fork")
    with tempfile.TemporaryDirectory() as d:
        sf, name = os.path.join(d, "study.journal"), "memobot"
        _enqueue(optuna.create_study(direction="maximize", storage=_journal(optuna, sf), study_name=name), enqueue)
        counter = ctx.Value("i", 0)
        shares = [n_trials // workers + (1 if i < n_trials % workers else 0) for i in range(workers)]
        procs = []
        for i, n in enumerate(shares):
            if n <= 0:
                continue
            p = ctx.Process(target=_worker, args=(cls, evaluate_fn, sf, name, n, fixed,
                                                  None if seed is None else seed + i, timeout_s,
                                                  os.path.join(d, f"meta{i}.pkl"), counter, n_trials, label))
            p.start()
            procs.append(p)
        for p in procs:
            p.join()
        bad = [p.exitcode for p in procs if p.exitcode]
        if bad:
            raise RuntimeError(f"optimizasyon süreci hata ile bitti (çıkış kodları {bad})")
        trials_meta = {}
        for i in range(len(shares)):
            f = os.path.join(d, f"meta{i}.pkl")
            if os.path.exists(f):
                with open(f, "rb") as fh:
                    while True:
                        try:
                            n, res = pickle.load(fh)
                        except EOFError:
                            break
                        trials_meta[n] = res
        study = optuna.load_study(study_name=name, storage=_journal(optuna, sf))
        return _finish(optuna, study, trials_meta)
