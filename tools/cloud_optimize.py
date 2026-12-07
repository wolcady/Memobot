"""Otomatik Backtest'i GitHub Actions'ta (bulutta) çalıştırır - canlı bot ve ev bilgisayarı hiç etkilenmez.

Kullanım (GitHub Actions iş akışı bunu çağırır, yerelde de çalışır):
    python -m tools.cloud_optimize --strategy S01_ALPHATREND --symbols BTCUSDT,ETHUSDT \
        --start 2026-01-07 --end 2026-12-06 --trials 100 --folds 4 --out cloud_out

Veri kaynakları (GitHub sunucuları ABD'de; Binance fapi.binance.com oradan HTTP 451 döndürür, bu yüzden):
  * 15m mumlar   : Binance Public Data arşivi (data.binance.vision) - data_agent/archive.py ile, SHA-256 doğrulamalı.
                   Arşive henüz girmemiş son gün(ler) bulutta doldurulamaz; eksik kalır ve sonuçta raporlanır.
  * kademe/adım  : cloud/exchange_info.json - senin bilgisayarında `python -m tools.export_cloud_inputs` ile alınır.
  * strateji     : cloud/strategy_settings.json varsa onun zaman dilimi/parametreleri, yoksa varsayılanlar.
  * funding      : KULLANILMAZ (arşivde mark price yok; uydurulmaz) - sonuçta include_funding=false yazar.

Çıktı: <out>/<strateji>.json  (OptimizerService sonuç biçiminin "results[sid]" parçası + veri kapsamı).
Birleştirme: `python -m tools.cloud_optimize --merge <klasör> --out <çıktı klasörü>` -> data/optimizer/ içine konabilen tek
sonuç dosyası, adı <id>.json (Otomatik Backtest sekmesindeki "kayıtlı koşu" listesinde görünür)."""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLOUD_DIR = os.path.join(ROOT, "cloud")


def _load_filters(symbols):
    from data_agent.normalize import parse_exchange_info
    path = os.path.join(CLOUD_DIR, "exchange_info.json")
    if not os.path.exists(path):
        raise SystemExit("cloud/exchange_info.json yok: kendi bilgisayarında `python -m tools.export_cloud_inputs` "
                         "çalıştırıp dosyayı commit + push et")
    with open(path, encoding="utf-8") as fh:
        snap = json.load(fh)
    parsed = parse_exchange_info(snap, symbols)
    out, probs = {}, []
    for s in symbols:
        if parsed.get(s, {}).get("ok"):
            out[s] = parsed[s]
        else:
            probs.append(f"{s}: exchange_info.json içinde geçerli filtre yok ({parsed.get(s, {}).get('problems')})")
    return out, probs, snap.get("_exported_ms")


def _settings(symbols):
    from strategy_agent.suite.settings import SettingsStore
    path = os.path.join(CLOUD_DIR, "strategy_settings.json")
    st = SettingsStore(path if os.path.exists(path) else None, symbols)
    st.path = None                                   # bulutta hiçbir şey geri yazılmaz
    st.history_path = None
    return st, os.path.exists(path)


def load_candles_for(cfg, v, now_ms, fetch=None):
    """15m mumlar yalnızca Binance Public Data arşivinden (REST yok: bulut IP'si fapi'de 451 alır)."""
    from data_agent import archive as A
    from memobot.backtest_service import IV, BacktestService
    p = v["p"]
    warm = BacktestService._warm_need(types.SimpleNamespace(cfg=cfg), v)
    lo = p["start_ms"] - warm * IV
    lo -= lo % A.DAY_MS          # gün başına hizalı: arşiv dosyası tüm günü içerir, yarım gün aralığı dosyayı reddettirir
    candles, cov = {}, {}
    for s in p["symbols"]:
        kw = {"fetch": fetch} if fetch is not None else {}
        r = A.load_range(cfg, s, lo, p["end_ms"], now_ms, **kw)
        cs = [c for c in r["candles"] if lo <= c.open_time_ms < p["end_ms"]]
        want = (p["end_ms"] - lo) // IV
        candles[s] = cs
        cov[s] = {"requested_bars": want, "available_bars": len(cs), "missing_bars": want - len(cs),
                  "test_bars": sum(1 for c in cs if c.open_time_ms >= p["start_ms"]),
                  "first_ms": cs[0].open_time_ms if cs else None, "last_ms": cs[-1].open_time_ms if cs else None,
                  "not_in_archive_ranges": [list(x) for x in r["rest_ranges"]][:10],
                  "unreachable": r.get("unreachable"), "warmup_bars": warm,
                  "source": "data.binance.vision (Binance Public Data, SHA-256 doğrulamalı)"}
    return candles, cov


def _write(out_dir, name, doc, key):
    """key varsa yalnızca şifreli <name>.enc yazılır (düz metin hiç diske/artifact'a çıkmaz)."""
    from tools import cloud_crypto as K
    os.makedirs(out_dir, exist_ok=True)
    raw = json.dumps(doc, ensure_ascii=False, default=str).encode()
    path = os.path.join(out_dir, name + (".enc" if key else ""))
    with open(path, "wb") as fh:
        fh.write(K.encrypt(key, raw) if key else raw)
    return path


def _read(path, key):
    from tools import cloud_crypto as K
    with open(path, "rb") as fh:
        b = fh.read()
    if path.endswith(".enc"):
        if not key:
            raise K.CloudCryptoError(f"{os.path.basename(path)} şifreli ama anahtar yok")
        b = K.decrypt(key, b)
    return json.loads(b.decode())


def _plan_env() -> dict:
    """Bottan gönderilen plan (Actions değişkeni MEMOBOT_PLAN, iş akışında MEMOBOT_PLAN_JSON ortam değişkeni):
    baseline (strateji başına mevcut parametreler) + holdout_days."""
    try:
        return json.loads(os.environ.get("MEMOBOT_PLAN_JSON") or "{}") or {}
    except ValueError:
        return {}


def _compact(r) -> dict:
    qs = r.get("qs") or {}
    return {"error": r.get("error"), "objective": r.get("objective"), "metrics": r.get("metrics"),
            "sharpe": qs.get("sharpe") if qs.get("status") == "OK" else None}


def run(strategy, symbols, start, end, trials, folds, out_dir, now_ms=None, fetch=None, key=None,
        time_budget_min=300, workers=1, holdout_days=None, baseline=None):
    from data_agent.config import load_config
    from memobot.backtest_service import validate_params
    from optimizer.runner import make_evaluate_fn, make_raw, summarize
    from optimizer.study import run_study, run_study_parallel
    from strategy_agent.suite.strategies import CLASSES

    if strategy not in CLASSES:
        raise SystemExit(f"bilinmeyen strateji: {strategy}")
    cfg = load_config(os.path.join(ROOT, "config.yaml"))
    now_ms = now_ms or int(time.time() * 1000)
    settings, from_file = _settings(symbols)
    ok, err, _ = settings.update(strategy, {"symbols": list(symbols)})
    if not ok:
        raise SystemExit(f"{strategy}: semboller ayarlanamadı: {err}")
    from datetime import date, timedelta
    plan = _plan_env()
    hd = int(holdout_days if holdout_days is not None else plan.get("holdout_days", 30))
    d0, d1 = date.fromisoformat(start), date.fromisoformat(end)
    # görülmemiş son dönem (out-of-sample): optimizasyon bu günleri GÖRMEZ; en iyi adaylar ve mevcut ayar sonra
    # yalnızca bu dönemde karşılaştırılır.  Pencere çok kısaysa (< 30 gün optimizasyon) ayrılmaz.
    opt_end = d1 - timedelta(days=hd) if hd > 0 and (d1 - d0).days - hd >= 30 else d1
    hold = (opt_end + timedelta(days=1), d1) if opt_end < d1 else None
    raw_full = make_raw(strategy, symbols, start, end, include_funding=False)
    v, err = validate_params(raw_full, cfg, settings, now_ms, list(symbols))
    if err:
        raise SystemExit("geçersiz ayar: " + "; ".join(err))
    raw = make_raw(strategy, symbols, start, opt_end.isoformat(), include_funding=False)
    base = (baseline if baseline is not None else (plan.get("baseline") or {}).get(strategy)) \
        or settings.get(strategy)["params"]
    base_src = "bot (Backtest ayarı / canlı)" if (baseline or (plan.get("baseline") or {}).get(strategy)) else \
        "cloud/strategy_settings.json" if from_file else "varsayılan"
    filters, fprob, filt_ms = _load_filters(symbols)
    if fprob:
        raise SystemExit("; ".join(fprob))
    candles, coverage = load_candles_for(cfg, v, now_ms, fetch)
    if not any(c["test_bars"] for c in coverage.values()):
        raise SystemExit("arşivden hiç test mumu yüklenemedi: " + json.dumps(coverage, ensure_ascii=False)[:800])
    trial_results: list = []
    evaluate = make_evaluate_fn(cfg, settings, now_ms, strategy, raw, candles, filters, None, trial_results,
                                list(symbols))
    t0 = time.time()
    budget = time_budget_min * 60 if time_budget_min else None

    workers = workers if workers is not None else (os.cpu_count() or 1)

    def progress(i, n):
        if i == 1 or i % 5 == 0 or i == n:
            print(f"{strategy}: deneme {i}/{n} · {int(time.time() - t0)} sn", flush=True)   # sonuç / parametre YOK
    print(f"{strategy}: {workers} çekirdek", flush=True)
    if workers > 1:
        study_out = run_study_parallel(CLASSES[strategy], evaluate, trials, workers, timeout_s=budget, label=strategy,
                                       enqueue=[base])
    else:
        study_out = run_study(CLASSES[strategy], evaluate, trials, timeout_s=budget, on_trial=progress,
                              enqueue=[base])
    if study_out.get("n_trials_total", trials) < trials:
        print(f"{strategy}: süre bütçesi ({time_budget_min} dk) doldu, {study_out.get('n_trials_total')} denemeyle "
              f"sonuç kaydediliyor", flush=True)
    res = summarize(strategy, study_out, trial_results, folds=folds)
    # mevcut ayar: optimizasyon döneminde aynı ölçütle + görülmemiş dönemde; en iyi 3 aday da görülmemiş dönemde
    extra: list = []
    ev_in = make_evaluate_fn(cfg, settings, now_ms, strategy, raw, candles, filters, None, extra, list(symbols))
    res["baseline"] = {"params": base, "source": base_src, "in_sample": _compact(ev_in(dict(base)))}
    res["optimization_window"] = {"start": start, "end": opt_end.isoformat()}
    if hold:
        hraw = make_raw(strategy, symbols, hold[0].isoformat(), hold[1].isoformat(), include_funding=False)
        ev_h = make_evaluate_fn(cfg, settings, now_ms, strategy, hraw, candles, filters, None, extra, list(symbols))
        res["baseline"]["holdout"] = _compact(ev_h(dict(base)))
        res["holdout"] = {"start": hold[0].isoformat(), "end": hold[1].isoformat(), "days": (hold[1] - hold[0]).days + 1,
                          "candidates": [{"rank": b["rank"], "params": b["params"], **_compact(ev_h(dict(b["params"])))}
                                         for b in (res.get("best") or [])[:3]]}
    else:
        res["holdout"] = None
    res["cloud"] = {"data_coverage": coverage, "include_funding": False, "settings_source":
                    "cloud/strategy_settings.json" if from_file else "varsayılan strateji ayarları",
                    "exchange_info_exported_ms": filt_ms, "seconds": round(time.time() - t0, 1)}
    _write(out_dir, f"{strategy}.json", res, key)
    # log açık repoda herkese görünür: yalnızca sayılar, parametre / sonuç / karar YOK
    print(f"{strategy}: {res['n_trials_completed']}/{res['n_trials_total']} deneme tamamlandı"
          + (" (şifreli)" if key else ""))
    return res


def merge(src_dir, out_dir, cfg_meta, key=None):
    results = {}
    files = sorted(glob.glob(os.path.join(src_dir, "**", "*.json"), recursive=True) +
                   glob.glob(os.path.join(src_dir, "**", "*.json.enc"), recursive=True))
    for f in files:
        d = _read(f, key)
        if isinstance(d, dict) and d.get("strategy_id"):
            results[d["strategy_id"]] = d
    jid = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-cloud"
    doc = {"id": jid, "cfg": {**cfg_meta, "mode": "cloud"}, "finished_ms": int(time.time() * 1000), "results": results}
    out_path = _write(out_dir, jid + ".json", doc, key)   # dosya adı = id (OptimizerService.result(id) böyle okur)
    print(f"{len(results)} strateji birleştirildi -> {os.path.basename(out_path)}")
    return doc


def plan_from_file(path, now_ms=None):
    """Zamanlanmış (günlük) koşu: cloud/auto_plan.json -> kayan pencere.  Bitiş = dün (arşiv bir gün geriden gelir)."""
    from datetime import datetime, timedelta, timezone

    from strategy_agent.suite.strategies import CLASSES, ORDER
    with open(path, encoding="utf-8") as fh:
        p = json.load(fh)
    now = datetime.fromtimestamp((now_ms or int(time.time() * 1000)) / 1000, tz=timezone.utc)
    end = (now - timedelta(days=1)).date()
    days = int(p.get("window_days", 180))
    if not 7 <= days <= 400:
        raise SystemExit("auto_plan.json: window_days 7-400 olmalı")
    sids = p.get("strategies") or []
    if sids == "ALL" or sids == ["ALL"]:
        sids = [s for s in ORDER if CLASSES[s].available and s != "S11_CROSS_CRYPTO_LEAD_LAG"]
    bad = [s for s in sids if s not in CLASSES]
    if not sids or bad:
        raise SystemExit(f"auto_plan.json: geçersiz strateji listesi {bad or sids}")
    syms = [str(x).upper() for x in p.get("symbols") or []]
    if not syms:
        raise SystemExit("auto_plan.json: symbols boş")
    return {"strategies": sids, "symbols": syms, "start": (end - timedelta(days=days - 1)).isoformat(),
            "end": end.isoformat(), "trials": int(p.get("n_trials", 100)), "folds": int(p.get("folds", 4))}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--strategy")
    ap.add_argument("--symbols", default="BTCUSDT,ETHUSDT")
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--trials", type=int, default=100)
    ap.add_argument("--folds", type=int, default=4)
    ap.add_argument("--out", default="cloud_out")
    ap.add_argument("--merge")
    ap.add_argument("--plan", help="cloud/auto_plan.json -> GitHub çıktı satırları (zamanlanmış koşu)")
    ap.add_argument("--require-key", action="store_true", help="MEMOBOT_RESULT_KEY yoksa dur (bulutta zorunlu)")
    ap.add_argument("--mode", default="manual")
    ap.add_argument("--workers", type=int, default=0, help="paralel süreç sayısı (0 = tüm çekirdekler)")
    ap.add_argument("--time-budget-min", type=int, default=300,
                    help="bu süreden sonra yeni deneme başlatılmaz (iş 350 dk'da öldürülür; sonuç kaybolmasın)")
    a = ap.parse_args(argv)
    from tools import cloud_crypto as K
    if a.plan:
        p = plan_from_file(a.plan)
        print("matrix=" + json.dumps({"strategy": p["strategies"]}))
        for k in ("symbols",):
            print(f"{k}=" + ",".join(p[k]))
        for k in ("start", "end", "trials", "folds"):
            print(f"{k}={p[k]}")
        return 0
    key = K.env_key(a.require_key)
    syms = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
    if a.merge:
        merge(a.merge, a.out, {"symbols": syms, "start": a.start, "end": a.end, "n_trials": a.trials,
                               "folds": a.folds, "trigger": a.mode}, key)
        return 0
    if not (a.strategy and a.start and a.end):
        ap.error("--strategy, --start, --end gerekli")
    run(a.strategy, syms, a.start, a.end, a.trials, a.folds, a.out, key=key, time_budget_min=a.time_budget_min,
        workers=a.workers or None)
    return 0


if __name__ == "__main__":
    sys.path.insert(0, ROOT)
    sys.exit(main())
