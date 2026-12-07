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


def run(strategy, symbols, start, end, trials, folds, out_dir, now_ms=None, fetch=None):
    from data_agent.config import load_config
    from memobot.backtest_service import validate_params
    from optimizer.runner import make_evaluate_fn, make_raw, summarize
    from optimizer.study import run_study
    from strategy_agent.suite.strategies import CLASSES

    if strategy not in CLASSES:
        raise SystemExit(f"bilinmeyen strateji: {strategy}")
    cfg = load_config(os.path.join(ROOT, "config.yaml"))
    now_ms = now_ms or int(time.time() * 1000)
    settings, from_file = _settings(symbols)
    ok, err, _ = settings.update(strategy, {"symbols": list(symbols)})
    if not ok:
        raise SystemExit(f"{strategy}: semboller ayarlanamadı: {err}")
    raw = make_raw(strategy, symbols, start, end, include_funding=False)
    v, err = validate_params(raw, cfg, settings, now_ms, list(symbols))
    if err:
        raise SystemExit("geçersiz ayar: " + "; ".join(err))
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
    study_out = run_study(CLASSES[strategy], evaluate, trials)
    res = summarize(strategy, study_out, trial_results, folds=folds)
    res["cloud"] = {"data_coverage": coverage, "include_funding": False, "settings_source":
                    "cloud/strategy_settings.json" if from_file else "varsayılan strateji ayarları",
                    "exchange_info_exported_ms": filt_ms, "seconds": round(time.time() - t0, 1)}
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, f"{strategy}.json"), "w", encoding="utf-8") as fh:
        json.dump(res, fh, ensure_ascii=False, default=str)
    best = (res.get("best") or [{}])[0]
    print(f"{strategy}: {res['n_trials_completed']}/{res['n_trials_total']} deneme tamam; "
          f"en iyi karar: {best.get('verdict', 'YOK')}; {res.get('diagnostics', {}).get('reason') or ''}")
    return res


def merge(src_dir, out_dir, cfg_meta):
    results = {}
    for f in sorted(glob.glob(os.path.join(src_dir, "**", "*.json"), recursive=True)):
        with open(f, encoding="utf-8") as fh:
            d = json.load(fh)
        if isinstance(d, dict) and d.get("strategy_id"):
            results[d["strategy_id"]] = d
    jid = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-cloud"
    doc = {"id": jid, "cfg": {**cfg_meta, "mode": "cloud"}, "finished_ms": int(time.time() * 1000), "results": results}
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, jid + ".json")      # dosya adı = id (OptimizerService.result(id) böyle okur)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, default=str)
    print(f"{len(results)} strateji birleştirildi -> {out_path}")
    return doc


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
    a = ap.parse_args(argv)
    syms = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
    if a.merge:
        merge(a.merge, a.out, {"symbols": syms, "start": a.start, "end": a.end, "n_trials": a.trials,
                               "folds": a.folds})
        return 0
    if not (a.strategy and a.start and a.end):
        ap.error("--strategy, --start, --end gerekli")
    run(a.strategy, syms, a.start, a.end, a.trials, a.folds, a.out)
    return 0


if __name__ == "__main__":
    sys.path.insert(0, ROOT)
    sys.exit(main())
