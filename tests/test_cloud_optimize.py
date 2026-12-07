"""tools/cloud_optimize.py (GitHub Actions bulut backtesti): veri yükleme ve Optuna sahte (stub) - gerçek optuna ve
ağ bu kum havuzunda yok.  Mum serileri SENTETİK TEST FIXTURE'ıdır (tests/fixtures_market.py)."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from strategy_agent.suite.strategies import CLASSES

from .fixtures_market import FILTERS, IV, series
from .test_optimizer import _FakeTrial

T0 = 1_760_000_000_000 - 1_760_000_000_000 % IV
SID = "S01_ALPHATREND"


def _day(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def _fake_study(cls, evaluate, n_trials, **k):
    from optimizer.space import suggest
    meta = {}
    for i in range(n_trials):
        meta[i] = evaluate(suggest(_FakeTrial(i), cls))
    ok = [i for i, r in meta.items() if r.get("objective") is not None]
    ranked = sorted(ok, key=lambda i: meta[i]["objective"], reverse=True)
    return {"ranked_trial_numbers": ranked, "n_trials_total": n_trials, "n_trials_completed": len(ok),
            "importances": {}, "trials_meta": meta}


def test_cloud_run_writes_a_strategy_result_and_merge_is_readable_by_the_ui(tmp_path, monkeypatch):
    import tools.cloud_optimize as CO
    from memobot.optimizer_service import OptimizerService
    now_ms = T0 + 4000 * IV
    cand = {"BTCUSDT": series(3, 4000, 60000, T0)}
    monkeypatch.setattr(CO, "_load_filters", lambda syms: (FILTERS, [], 123))
    monkeypatch.setattr(CO, "load_candles_for", lambda cfg, v, now, fetch=None: (
        cand, {"BTCUSDT": {"test_bars": 3000, "missing_bars": 0}}))
    monkeypatch.setattr("optimizer.study.run_study", _fake_study)
    monkeypatch.setattr(CO, "CLOUD_DIR", str(tmp_path / "no_cloud_inputs"))       # varsayılan strateji ayarları
    out = tmp_path / "parts"
    res = CO.run(SID, ["BTCUSDT"], _day(T0 + 800 * IV), _day(now_ms), 3, 2, str(out), now_ms=now_ms)
    assert res["strategy_id"] == SID and res["n_trials_total"] == 3
    assert res["cloud"]["include_funding"] is False and res["cloud"]["exchange_info_exported_ms"] == 123
    assert json.loads((out / f"{SID}.json").read_text(encoding="utf-8"))["strategy_id"] == SID

    svc = OptimizerService(None, str(tmp_path / "data"))
    doc = CO.merge(str(out), svc.dir, {"symbols": ["BTCUSDT"], "start": "a", "end": "b"})
    listed = svc.list_results()
    assert [x["id"] for x in listed] == [doc["id"]] and listed[0]["mode"] == "cloud"
    assert svc.result(doc["id"])["results"][SID]["strategy_id"] == SID


def test_unknown_strategy_and_missing_exchange_info_fail_loudly(tmp_path, monkeypatch):
    import pytest

    import tools.cloud_optimize as CO
    with pytest.raises(SystemExit, match="bilinmeyen strateji"):
        CO.run("S99_NOPE", ["BTCUSDT"], "2026-01-01", "2026-02-01", 10, 2, str(tmp_path))
    monkeypatch.setattr(CO, "CLOUD_DIR", str(tmp_path))
    with pytest.raises(SystemExit, match="export_cloud_inputs"):
        CO._load_filters(["BTCUSDT"])
    assert SID in CLASSES


def test_candles_come_only_from_the_checksummed_archive():
    from datetime import date

    import tools.cloud_optimize as CO
    from data_agent.config import load_config
    from memobot.backtest_service import validate_params
    from optimizer.runner import make_raw
    from strategy_agent.suite.settings import SettingsStore

    from .test_archive import Server, ms, rows_for
    s = Server()
    from datetime import timedelta
    d = date(2026, 1, 25)                 # kısmi aylar (ısınma başı + bitiş) günlük dosyalardan gelir
    while d < date(2026, 3, 1):
        s.add("daily", d.isoformat(), rows_for(ms(d), ms(d + timedelta(days=1))))
        d += timedelta(days=1)
    cfg = load_config(CO.os.path.join(CO.ROOT, "config.yaml"))
    now = ms(date(2026, 3, 10))
    v, err = validate_params(make_raw(SID, ["BTCUSDT"], "2026-02-01", "2026-02-27", include_funding=False), cfg,
                             SettingsStore(None, ["BTCUSDT"]), now)
    assert not err, err
    cand, cov = CO.load_candles_for(cfg, v, now, s)
    c = cov["BTCUSDT"]
    assert c["test_bars"] == 27 * 96 and c["missing_bars"] == 0 and c["warmup_bars"] > 0
    assert all(u.startswith("https://data.binance.vision/") for u in s.calls)       # REST (fapi) hiç çağrılmaz
    ts = [x.open_time_ms for x in cand["BTCUSDT"]]
    assert ts == sorted(ts) and all(b - a == IV for a, b in zip(ts, ts[1:]))
