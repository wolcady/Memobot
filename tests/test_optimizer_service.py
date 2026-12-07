"""memobot.optimizer_service: ayar kalıcılığı, doğrulama, tek-uçuş kilidi (kendi işi + canlı backtest ile
çakışmama), zamanlama (günlük/haftalık dilim hesaplama) ve zamanlayıcı döngüsünün tetikleme mantığı.  Gerçek
Optuna / gerçek veri YOK: optimizer.runner.run_optimization burada her zaman sahte (stub) bir coroutine ile
değiştirilir - bu dosya yalnızca servis katmanının kendi mantığını (optuna'yı/backtest motorunu değil) test eder."""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timezone

import pytest

from memobot.optimizer_service import OptimizerService


class _FakeBacktestSvc:
    def __init__(self):
        self.job = None


def _svc(tmp_path, clock_ms=1_765_000_000_000):
    return OptimizerService(_FakeBacktestSvc(), str(tmp_path), clock=lambda: clock_ms), clock_ms


def _valid_cfg(**over):
    cfg = {"mode": "manual", "strategies": ["S01_ALPHATREND"], "symbols": ["BTCUSDT"],
           "start": "2026-01-01", "end": "2026-06-01", "n_trials": 50, "folds": 4}
    cfg.update(over)
    return cfg


# =============================================================== ayarlar
def test_save_and_reload_settings_round_trip(tmp_path):
    svc, _ = _svc(tmp_path)
    code, body = svc.save_settings(_valid_cfg(mode="scheduled", schedule={"frequency": "daily", "hour": 3, "minute": 0}))
    assert code == 200 and body["ok"]
    svc2 = OptimizerService(_FakeBacktestSvc(), str(tmp_path))
    assert svc2.settings["mode"] == "scheduled" and svc2.settings["strategies"] == ["S01_ALPHATREND"]


def test_save_settings_rejects_bad_strategy_and_bad_trial_count(tmp_path):
    svc, _ = _svc(tmp_path)
    code, body = svc.save_settings(_valid_cfg(strategies=["NOT_A_STRATEGY"]))
    assert code == 400 and "errors" in body
    code, body = svc.save_settings(_valid_cfg(n_trials=3))
    assert code == 400


def test_save_settings_validates_schedule_fields_only_when_scheduled(tmp_path):
    svc, _ = _svc(tmp_path)
    # manual mode: a nonsense schedule dict is irrelevant and must not block saving
    code, _ = svc.save_settings(_valid_cfg(mode="manual", schedule={"frequency": "bogus"}))
    assert code == 200
    code, body = svc.save_settings(_valid_cfg(mode="scheduled", schedule={"frequency": "bogus", "hour": 3}))
    assert code == 400


# =============================================================== tek uçuş kilidi
def test_start_refuses_second_concurrent_run(tmp_path, monkeypatch):
    svc, _ = _svc(tmp_path)

    async def never_finishes(*a, **k):
        await asyncio.sleep(10)
        return {}

    monkeypatch.setattr("optimizer.runner.run_optimization", never_finishes)

    async def go():
        code, _ = svc.start(_valid_cfg())
        assert code == 202
        code, body = svc.start(_valid_cfg())
        assert code == 409 and "zaten çalışıyor" in body["error"]
        svc.task.cancel()

    asyncio.new_event_loop().run_until_complete(go())


def test_start_defers_while_a_live_backtest_job_is_running(tmp_path):
    svc, _ = _svc(tmp_path)
    svc.svc.job = {"state": "RUNNING"}
    code, body = svc.start(_valid_cfg())
    assert code == 409 and "backtest" in body["error"]


def test_start_rejects_invalid_config_without_touching_job_state(tmp_path):
    svc, _ = _svc(tmp_path)
    code, body = svc.start(_valid_cfg(symbols=[]))
    assert code == 400 and svc.job is None


# =============================================================== koşu yaşam döngüsü (sahte run_optimization)
def test_run_completes_and_persists_a_result(tmp_path, monkeypatch):
    svc, now = _svc(tmp_path)
    calls = []

    async def fake_run(bt_svc, sid, symbols, start, end, n_trials, folds, storage_dir):
        calls.append(sid)
        return {"strategy_id": sid, "best": [{"rank": 1, "verdict": "ANLAMLI"}]}

    monkeypatch.setattr("optimizer.runner.run_optimization", fake_run)

    async def go():
        code, body = svc.start(_valid_cfg(strategies=["S01_ALPHATREND", "S20_SUPERTREND"]))
        assert code == 202
        await svc.task
        return body["job"]["id"]

    jid = asyncio.new_event_loop().run_until_complete(go())
    assert calls == ["S01_ALPHATREND", "S20_SUPERTREND"]
    assert svc.job["state"] == "DONE" and svc.job["progress"] == 1.0
    saved = svc.result(jid)
    assert saved is not None and set(saved["results"]) == {"S01_ALPHATREND", "S20_SUPERTREND"}
    assert any(r["id"] == jid for r in svc.list_results())


def test_run_error_is_visible_never_a_fake_success(tmp_path, monkeypatch):
    svc, _ = _svc(tmp_path)

    async def boom(*a, **k):
        raise RuntimeError("veri alınamadı (test)")

    monkeypatch.setattr("optimizer.runner.run_optimization", boom)

    async def go():
        svc.start(_valid_cfg())
        await svc.task

    asyncio.new_event_loop().run_until_complete(go())
    assert svc.job["state"] == "ERROR" and "veri alınamadı" in svc.job["error"]


def test_run_without_any_result_is_error_not_done(tmp_path, monkeypatch):
    """07.12: 'Başlat' -> anında 'tamamlandı' ama hiçbir sonuç yok.  Hiçbir strateji aday üretmediyse ERROR + neden."""
    svc, _ = _svc(tmp_path)

    async def empty(bt_svc, sid, *a, **k):
        if sid == "S01_ALPHATREND":
            return {"error": ["S01: kayıtlı sembolleri seçili sembollerle kesişmiyor"]}
        return {"strategy_id": sid, "best": [], "diagnostics": {"reason": "geçerli deneme yok: 10 denemede Sharpe hesaplanamadı"}}

    monkeypatch.setattr("optimizer.runner.run_optimization", empty)

    async def go():
        svc.start(_valid_cfg(strategies=["S01_ALPHATREND", "S20_SUPERTREND"]))
        await svc.task

    asyncio.new_event_loop().run_until_complete(go())
    assert svc.job["state"] == "ERROR" and "kesişmiyor" in svc.job["error"] and "Sharpe" in svc.job["error"]


def test_partial_result_is_done_with_note(tmp_path, monkeypatch):
    svc, _ = _svc(tmp_path)

    async def half(bt_svc, sid, *a, **k):
        return {"strategy_id": sid, "best": [{"rank": 1}]} if sid == "S20_SUPERTREND" else {"error": ["x"]}

    monkeypatch.setattr("optimizer.runner.run_optimization", half)

    async def go():
        svc.start(_valid_cfg(strategies=["S01_ALPHATREND", "S20_SUPERTREND"]))
        await svc.task

    asyncio.new_event_loop().run_until_complete(go())
    assert svc.job["state"] == "DONE" and "1 strateji sonuçsuz" in svc.job["message"]


def test_result_path_traversal_is_rejected(tmp_path):
    svc, _ = _svc(tmp_path)
    assert svc.result("../../etc/passwd") is None
    assert svc.result("") is None


# =============================================================== zamanlama hesaplamaları
UTC = timezone.utc


def _ms(y, mo, d, h=0, mi=0):
    return int(datetime(y, mo, d, h, mi, tzinfo=UTC).timestamp() * 1000)


def test_due_slot_daily_fires_once_the_time_of_day_has_passed():
    svc, _ = _svc(_tmp_path_stub())
    svc.save_settings(_valid_cfg(mode="scheduled", schedule={"frequency": "daily", "hour": 3, "minute": 0}))
    before = _ms(2026, 12, 7, 2, 59)          # 02:59 UTC: not due yet today
    assert svc._due_slot(before) is None
    after = _ms(2026, 12, 7, 3, 1)            # 03:01 UTC: due
    assert svc._due_slot(after) == "D20261207"


def test_due_slot_weekly_targets_the_configured_weekday():
    svc, _ = _svc(_tmp_path_stub())
    # 2026-12-06 is a Sunday; schedule for Sunday (6) 03:00
    svc.save_settings(_valid_cfg(mode="scheduled", schedule={"frequency": "weekly", "weekday": 6, "hour": 3, "minute": 0}))
    before_hour = _ms(2026, 12, 6, 2, 59)
    assert svc._due_slot(before_hour) is None           # today is the day, but the hour hasn't come yet
    just_after = _ms(2026, 12, 6, 3, 1)
    slot_this_week = svc._due_slot(just_after)
    assert slot_this_week is not None and slot_this_week.startswith("W")
    next_sunday = _ms(2026, 12, 13, 3, 30)
    slot_next_week = svc._due_slot(next_sunday)
    assert slot_next_week is not None and slot_next_week != slot_this_week


def test_tick_fires_start_once_per_slot_and_defers_for_live_backtest(tmp_path, monkeypatch):
    now = _ms(2026, 12, 7, 3, 1)
    svc, _ = _svc(tmp_path, clock_ms=now)
    svc.save_settings(_valid_cfg(mode="scheduled", schedule={"frequency": "daily", "hour": 3, "minute": 0}))
    started = []

    def fake_start(raw=None):
        started.append(1)
        svc.job = {"id": "x", "state": "RUNNING"}
        return 202, {}

    monkeypatch.setattr(svc, "start", fake_start)
    svc._tick()
    assert started == [1]
    svc.job = None                              # pretend it finished
    svc._tick()                                 # same slot (D20261207) -> must NOT fire again
    assert started == [1]

    svc2, _ = _svc(tmp_path, clock_ms=now)
    svc2.settings = svc.settings                # same last_scheduled_slot persisted
    svc2.svc.job = {"state": "RUNNING"}          # a live backtest is running
    monkeypatch.setattr(svc2, "start", fake_start)
    svc2._tick()
    assert started == [1]                       # still deferred, never called again


def _tmp_path_stub():
    import tempfile
    return tempfile.mkdtemp()
