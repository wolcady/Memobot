"""Optuna denemelerini backtest.engine.run_one'a bağlayan katman.  Aynı motor, aynı doğrulama: her deneme
memobot.backtest_service.validate_params() ÜZERİNDEN geçer (tıpkı normal bir backtest başlatması gibi) - yalnızca
denenen stratejinin `params`'ı bir "Backtest Ayarı" override'ı gibi (overrides={sid: {"params": ...}}) bellekte
geçici olarak değiştirilir; hiçbir dosya yazılmaz, canlı ayar / override dosyası ETKİLENMEZ.

İki katman:
  - make_evaluate_fn(...)   SENKRON, saf: candles/filters/funding BİR KEZ yüklenmiş olarak verilir, her çağrıda
                            run_one'ı tetikler.  BacktestService / asyncio bilmez -> gerçek sabit veriyle (synthetic
                            fixture) tam uçtan uca test edilebilir (tests/test_optimizer_runner.py).
  - run_optimization(...)   ASENKRON: BacktestService.load_for_optimizer ile veriyi yükler, sonra study.run_study'yi
                            (senkron) çağırır, sonunda validate.py ile DSR/PBO/dilim tutarlılığı ekler.  Bu katman
                            gerçek Binance verisi ve kurulu optuna gerektirir; bu kum havuzunda (ağ kapalı, optuna
                            kurulu değil) uçtan uca ÇALIŞTIRILAMADI - kullanıcının kendi makinesinde ilk denemede
                            birlikte doğrulanmalı.

MIN_TRADES altındaki denemeler cezalandırılır (objective küçültülür): aksi halde 1-2 şanslı işlemle "mükemmel"
görünen, istatistiksel olarak anlamsız parametre setleri Optuna tarafından "en iyi" seçilebilir."""
from __future__ import annotations

import json

import asyncio
import os
import time

from backtest.engine import run_one
from strategy_agent.suite.strategies import CLASSES

from . import perf
from . import validate as V
from .space import search_space_view
from .study import run_study

MIN_TRADES = 20
TOP_N_FOR_PBO = 10


def make_raw(sid: str, symbols: list[str], start: str, end: str, capital: float = 10_000.0, fee_bps: float = 5.0,
             slippage_bps: float = 2.0, include_funding: bool = True) -> dict:
    return {"symbols": list(symbols), "start": start, "end": end, "strategies": [sid], "capital": capital,
            "fee_bps": fee_bps, "slippage_bps": slippage_bps, "include_fees": True, "include_slippage": True,
            "include_funding": include_funding, "proof_desk": False, "opt004_report": False}


def _validate_params(*a, **k):
    """memobot.backtest_service.validate_params, fonksiyon içinde yüklenir: modül başında memobot'a bağlanınca
    memobot.tuner -> optimizer.gates ile paket düzeyi döngü oluşuyordu (AUD-005 T2, MQTP RES-001)."""
    from memobot.backtest_service import validate_params
    return validate_params(*a, **k)


def make_evaluate_fn(cfg, settings, clock_ms: int, sid: str, raw: dict, candles: dict, filters: dict,
                     funding: dict | None, trial_results: list, extra=None):
    """Döner: evaluate(params: dict) -> {"objective": float|None, "metrics": ..., "qs": ..., "trades": [...]}.
    trial_results: çağıran tarafın verdiği boş bir liste - her çağrının tam sonucu buraya da eklenir (en iyi N'in
    dilim tutarlılığı / PBO matrisi için sırayla erişilebilsin diye; Optuna'nın kendi user_attrs'ı ağır veri
    (işlem listesi, günlük getiri serisi) taşımak için uygun değildir)."""

    def evaluate(params: dict) -> dict:
        # extra = doğrulanmış ilk 100 evreni: run_optimization'daki ilk doğrulamayla AYNI olmalı (yoksa BTC/ETH
        # dışındaki her sembolde HER deneme "semboller ..." hatasıyla düşer ve koşu anında, sonuçsuz biterdi)
        v, err = _validate_params(raw, cfg, settings, clock_ms, extra, overrides={sid: {"params": params}})
        if err:
            trial_results.append({"error": err})
            return {"objective": None, "error": err}
        p = v["p"]
        res = run_one(cfg, p, candles, None, filters, funding, {sid}, v["entries"], label=f"opt-{len(trial_results)}")
        qs = perf.quantstats_like(res["curve"], p["capital"])
        m = res["metrics"]
        obj = qs.get("sharpe") if qs.get("status") == "OK" else None
        if obj is not None and m["trades"] < MIN_TRADES:
            obj *= m["trades"] / MIN_TRADES              # az işlemle "şanslı" sonuçları cezalandır (gürültü)
        out = {"params": params, "objective": obj, "metrics": m, "qs": qs, "trades": res["trades"],
               "start_ms": p["start_ms"], "end_ms": p["end_ms"]}
        trial_results.append(out)
        return out

    return evaluate


def summarize(sid: str, study_out: dict, trial_results: list, folds: int = 4) -> dict:
    """study.run_study() + evaluate()'in topladığı trial_results'tan UI/rapor şeklini üretir: parametre önemi,
    en iyi N aday (DSR + PBO + dilim tutarlılığı ile), arama uzayı özeti."""
    # Optuna deneme numarası -> sonuç (study.run_study'nin trials_meta'sı).  trial_results'ın sırası KULLANILMAZ:
    # aynı study adıyla ikinci koşuda (sqlite, load_if_exists) numaralar 0'dan başlamaz.
    meta = study_out.get("trials_meta") or dict(enumerate(trial_results))
    by_number = {n: r for n, r in meta.items() if "error" not in r}
    errs = [r["error"] for r in trial_results if "error" in r]
    no_obj = sum(1 for r in trial_results if "error" not in r and r.get("objective") is None)
    ranked, seen = [], set()
    for n in study_out["ranked_trial_numbers"]:
        if n not in by_number:
            continue
        key = json.dumps(by_number[n]["params"], sort_keys=True, default=str)
        if key in seen:            # aynı parametre birden çok denendi (TPE / paralel): tek aday sayılır - hem tablo
            continue               # tekrarsız olur hem de PBO aynı getiri serisini kopyalarla şişirmez
        seen.add(key)
        ranked.append(n)
    top = ranked[:TOP_N_FOR_PBO]
    top_results = [by_number[n] for n in top]
    pbo = V.pbo_of_top([r["qs"]["daily_returns"] for r in top_results if r["qs"].get("status") == "OK"]) \
        if len(top_results) >= 4 else {"status": "INSUFFICIENT"}
    rows = []
    for rank, n in enumerate(top, start=1):
        r = by_number[n]
        qs = r["qs"]
        dsr = V.dsr_of_best(qs["daily_returns"], study_out["n_trials_completed"]) if qs.get("status") == "OK" \
            else {"status": "INSUFFICIENT"}
        cons = V.fold_consistency(r["trades"], r["start_ms"], r["end_ms"], folds=folds)
        rows.append({"rank": rank, "trial": n, "params": r["params"], "metrics": r["metrics"], "quantstats": qs,
                     "dsr": dsr, "fold_consistency": cons,
                     "verdict": V.verdict(dsr, pbo if pbo.get("status") == "OK" else None, cons.get("consistency"))})
    diag = {"n_errors": len(errs), "n_no_objective": no_obj,
            "sample_errors": sorted({"; ".join(e) if isinstance(e, list) else str(e) for e in errs})[:3]}
    if not rows:
        diag["reason"] = (f"geçerli deneme yok: {len(errs)} deneme doğrulamada reddedildi" if errs and not no_obj else
                          f"geçerli deneme yok: {no_obj} denemede Sharpe hesaplanamadı (işlem yok / çok az gün)"
                          if no_obj and not errs else
                          f"geçerli deneme yok: {len(errs)} doğrulama hatası, {no_obj} denemede Sharpe yok")
    return {"strategy_id": sid, "strategy_name": CLASSES[sid].name, "search_space": search_space_view(CLASSES[sid]),
            "diagnostics": diag,
            "n_trials_total": study_out["n_trials_total"], "n_trials_completed": study_out["n_trials_completed"],
            "param_importances": study_out["importances"], "pbo": pbo, "best": rows,
            "generated_ms": int(time.time() * 1000)}


async def run_optimization(svc, sid: str, symbols: list[str], start: str, end: str, n_trials: int = 200,
                           folds: int = 4, storage_dir: str | None = None) -> dict:
    """Uçtan uca: veri yükle (BacktestService.load_for_optimizer) -> Optuna çalıştır -> özetle.  Yalnızca
    kullanıcının kendi makinesinde (gerçek veri + `pip install optuna` sonrası) çalıştırılabilir - bu sandbox'ta
    ne gerçek Binance verisine ne de optuna'ya erişim vardı, bu yüzden bu fonksiyon burada ÇALIŞTIRILAMADI."""
    raw = make_raw(sid, symbols, start, end)
    v, err = _validate_params(raw, svc.cfg, svc.settings, svc.clock(), svc.universe() if svc.universe else None)
    if err:
        return {"error": err}
    loaded = await svc.load_for_optimizer(v)
    trial_results: list = []
    extra = svc.universe() if svc.universe else None
    evaluate = make_evaluate_fn(svc.cfg, svc.settings, svc.clock(), sid, raw, loaded["candles"], loaded["filters"],
                               loaded["funding"], trial_results, extra)
    storage_path = os.path.join(storage_dir, f"{sid}.sqlite3") if storage_dir else None
    # run_study (Optuna'nın study.optimize'ı) SENKRON ve uzun sürebilir; olay döngüsünü bloklamamak için ayrı bir
    # iş parçacığında çalıştırılır - canlı WebSocket akışı / orchestrator / UI istekleri bu sırada da işler
    # (akışa zarar vermez, bkz. OPT-OTO).
    study_out = await asyncio.to_thread(run_study, CLASSES[sid], evaluate, n_trials, storage_path=storage_path,
                                        study_name=f"{sid}:{','.join(symbols)}:{start}:{end}")
    return summarize(sid, study_out, trial_results, folds=folds)
