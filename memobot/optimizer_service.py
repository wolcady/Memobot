"""Otomatik Backtest / Parametre Optimizasyonu servisi (OPT-OTO): manuel başlatma, zamanlama (günlük/haftalık,
tek bir saate sabit), tek uçuşlu iş durumu (optimizer.runner.run_optimization'ı tetikler), geçmiş koşuların
diskte saklanması.

Akışı korumak için iki kural:
  1. Kendi tek-uçuş kilidi: aynı anda yalnızca bir optimizasyon koşusu olabilir (self.job).
  2. Kullanıcı önceliği: bir optimizasyon adımı (manuel VEYA zamanlanmış), BacktestService'in kendi işi
     (normal bir Backtest Laboratuvarı çalıştırması) meşgulken ASLA başlamaz - kullanıcının kendi başlattığı
     backtest her zaman önce gelir; optimizer o sırada yalnızca bekler, yeniden dener.
Optuna'nın potansiyel olarak uzun süren arama döngüsü her zaman asyncio.to_thread ile ayrı bir iş parçacığında
çalıştırılır (optimizer.study.run_study senkron bir fonksiyondur) - ana olay döngüsü asla bloklanmaz; canlı
WebSocket akışı, orchestrator kararları ve UI istekleri optimizasyon sırasında da normal çalışmaya devam eder."""
from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from datetime import datetime, timedelta, timezone

from strategy_agent.suite.strategies import CLASSES

DEFAULT_SETTINGS = {
    "mode": "manual",                 # "manual" | "scheduled"
    "schedule": {"frequency": "weekly", "weekday": 6, "hour": 3, "minute": 0},     # Pazar 03:00 UTC (vars.)
    "strategies": [], "symbols": [], "start": None, "end": None,
    "n_trials": 200, "folds": 4,
    "last_scheduled_slot": None,      # bir sonraki tetiklemenin aynı dilimi iki kez çalıştırmaması için
}
KEEP_RESULTS = 50


def _now_ms() -> int:
    return int(time.time() * 1000)


class OptimizerService:
    def __init__(self, backtest_svc, data_dir, clock=_now_ms):
        self.svc = backtest_svc
        self.dir = os.path.join(data_dir, "optimizer")
        os.makedirs(self.dir, exist_ok=True)
        self.path = os.path.join(self.dir, "settings.json")
        self.clock = clock
        self.settings = self._load_settings()
        self.job: dict | None = None
        self.task = None

    # --------------------------------------------------------------- ayarlar
    def _load_settings(self) -> dict:
        if os.path.exists(self.path):
            try:
                with open(self.path, encoding="utf-8") as fh:
                    d = json.load(fh)
                return {**DEFAULT_SETTINGS, **d}
            except (OSError, ValueError):
                pass
        return dict(DEFAULT_SETTINGS)

    def _write_settings(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.settings, fh, ensure_ascii=False)
        os.replace(tmp, self.path)

    def _validate(self, cfg: dict) -> list[str]:
        err = []
        if cfg.get("mode") not in ("manual", "scheduled"):
            err.append("mode: manual veya scheduled olmalı")
        strs = cfg.get("strategies")
        if not isinstance(strs, list) or not strs or any(s not in CLASSES for s in strs):
            err.append("strategies: en az bir geçerli strateji kimliği")
        syms = cfg.get("symbols")
        if not isinstance(syms, list) or not syms:
            err.append("symbols: en az bir sembol")
        if not cfg.get("start") or not cfg.get("end"):
            err.append("start / end: YYYY-AA-GG tarihleri gerekli")
        nt = cfg.get("n_trials")
        if not isinstance(nt, int) or isinstance(nt, bool) or not (10 <= nt <= 2000):
            err.append("n_trials: 10 – 2000 arası tam sayı olmalı")
        fo = cfg.get("folds")
        if not isinstance(fo, int) or isinstance(fo, bool) or not (2 <= fo <= 12):
            err.append("folds: 2 – 12 arası tam sayı olmalı")
        sch = cfg.get("schedule") or {}
        if cfg.get("mode") == "scheduled":
            if sch.get("frequency") not in ("daily", "weekly"):
                err.append("schedule.frequency: daily veya weekly olmalı")
            if not isinstance(sch.get("hour"), int) or not (0 <= sch.get("hour", -1) <= 23):
                err.append("schedule.hour: 0 – 23 olmalı")
            if sch.get("frequency") == "weekly" and not (0 <= sch.get("weekday", -1) <= 6):
                err.append("schedule.weekday: 0 (Pazartesi) – 6 (Pazar) olmalı")
        return err

    def save_settings(self, raw: dict):
        if not isinstance(raw, dict):
            return 400, {"error": "JSON nesnesi bekleniyor"}
        cfg = {**self.settings, **raw}
        err = self._validate(cfg)
        if err:
            return 400, {"error": "geçersiz ayar", "errors": err}
        self.settings = cfg
        self._write_settings()
        return 200, {"ok": True, "settings": self.settings}

    # --------------------------------------------------------------- zamanlama
    @staticmethod
    def _schedule_anchor(now, hour: int, minute: int, frequency: str, weekday: int):
        """Şu anki dönemin (günlük: bugün, haftalık: bu hafta) hedef saatini verir - geçmişte (zaten
        tetiklenmesi gerekiyor) ya da gelecekte (henüz gelmedi) olabilir."""
        if frequency == "daily":
            return now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        days_since = (now.weekday() - weekday) % 7
        return (now - timedelta(days=days_since)).replace(hour=hour, minute=minute, second=0, microsecond=0)

    @staticmethod
    def _slot_id(cand, frequency: str) -> str:
        return cand.strftime("D%Y%m%d") if frequency == "daily" else cand.strftime("W%G-%V")

    def _anchor_now(self, now_ms: int | None = None):
        sch = self.settings.get("schedule") or {}
        now = datetime.fromtimestamp((now_ms if now_ms is not None else self.clock()) / 1000, tz=timezone.utc)
        freq = sch.get("frequency", "weekly")
        cand = self._schedule_anchor(now, int(sch.get("hour", 3)), int(sch.get("minute", 0)), freq,
                                     int(sch.get("weekday", 6)))
        return now, freq, cand

    def _next_scheduled(self, now_ms: int | None = None):
        """(slot_id, sonraki_tetiklenme_ms) - UI'da gösterilecek, HER ZAMAN gelecekteki ilk tetiklenme."""
        if self.settings.get("mode") != "scheduled":
            return None, None
        now, freq, cand = self._anchor_now(now_ms)
        if cand <= now:
            cand += timedelta(days=1 if freq == "daily" else 7)
        return self._slot_id(cand, freq), int(cand.timestamp() * 1000)

    def _due_slot(self, now_ms: int | None = None) -> str | None:
        """Şu an tetiklenmesi gereken dilim (zamanı çoktan geldiyse), yoksa None.  _tick() bunu kullanır."""
        if self.settings.get("mode") != "scheduled":
            return None
        now, freq, cand = self._anchor_now(now_ms)
        return self._slot_id(cand, freq) if cand <= now else None

    def status_view(self) -> dict:
        slot, nxt = self._next_scheduled()
        base = {"settings": self.settings, "next_scheduled_ms": nxt, "next_scheduled_slot": slot}
        if self.job is None:
            return {"state": "IDLE", **base}
        return {k: self.job.get(k) for k in ("id", "state", "progress", "message", "started_ms", "error")} | base

    # --------------------------------------------------------------- çalıştırma
    def _busy_with_live_backtest(self) -> bool:
        j = getattr(self.svc, "job", None)
        return bool(j and j.get("state") in ("QUEUED", "LOADING_DATA", "RUNNING"))

    def start(self, raw: dict | None = None):
        if self.job and self.job["state"] in ("QUEUED", "RUNNING"):
            return 409, {"error": "bir optimizasyon zaten çalışıyor", "job": self.status_view()}
        if self._busy_with_live_backtest():
            return 409, {"error": "normal bir backtest çalışıyor; optimizasyon onunla aynı anda başlamaz, "
                                  "bitince tekrar deneyin"}
        cfg = {**self.settings, **(raw or {})}
        err = self._validate(cfg)
        if err:
            return 400, {"error": "geçersiz ayar", "errors": err}
        jid = time.strftime("%Y%m%d-%H%M%S", time.gmtime(self.clock() / 1000)) + "-" + uuid.uuid4().hex[:6]
        self.job = {"id": jid, "state": "QUEUED", "progress": 0.0, "message": "sırada", "started_ms": self.clock(),
                   "cfg": cfg, "error": None}
        self.task = asyncio.ensure_future(self._run(cfg, jid))
        return 202, {"ok": True, "job": self.status_view()}

    async def _run(self, cfg: dict, jid: str):
        from optimizer.runner import run_optimization
        self.job["state"] = "RUNNING"
        out = {}
        try:
            strs = cfg["strategies"]
            for i, sid in enumerate(strs):
                self.job["message"] = f"{CLASSES[sid].name} optimize ediliyor ({i + 1}/{len(strs)})"
                self.job["progress"] = i / len(strs)
                out[sid] = await run_optimization(self.svc, sid, cfg["symbols"], cfg["start"], cfg["end"],
                                                  n_trials=cfg["n_trials"], folds=cfg["folds"], storage_dir=self.dir)
            self._save_result(jid, cfg, out)
            # "tamamlandı" yalnızca en az bir strateji gerçek bir sonuç (en iyi aday) ürettiyse: aksi halde neden
            # görünür kalır (doğrulama hatası / hiç geçerli deneme yok) - sahte "bitti" yok
            bad = {sid: self._why_empty(r) for sid, r in out.items() if self._why_empty(r)}
            if bad and len(bad) == len(out):
                self.job["state"], self.job["progress"], self.job["message"] = "ERROR", 1.0, "sonuç yok"
                self.job["error"] = " | ".join(f"{CLASSES[s].name}: {w}" for s, w in bad.items())[:1500]
            else:
                self.job["state"], self.job["progress"] = "DONE", 1.0
                self.job["message"] = "tamamlandı" + (f" ({len(bad)} strateji sonuçsuz, ayrıntı sonuçta)" if bad else "")
        except Exception as e:                                   # noqa: BLE001 - görünür kalsın, sahte sonuç yok
            self.job["state"], self.job["message"], self.job["error"] = "ERROR", "hata", str(e)[:500]

    @staticmethod
    def _why_empty(r) -> str | None:
        """Neden bu stratejinin sonucu boş (None: sonuç var)."""
        if not isinstance(r, dict):
            return "sonuç okunamadı"
        if r.get("error"):
            e = r["error"]
            return "; ".join(map(str, e)) if isinstance(e, list) else str(e)
        if not r.get("best"):
            return (r.get("diagnostics") or {}).get("reason") or "geçerli deneme yok"
        return None

    def _save_result(self, jid: str, cfg: dict, out: dict):
        path = os.path.join(self.dir, jid + ".json")
        with open(path + ".tmp", "w", encoding="utf-8") as fh:
            json.dump({"id": jid, "cfg": cfg, "finished_ms": self.clock(), "results": out}, fh,
                      ensure_ascii=False, default=str)
        os.replace(path + ".tmp", path)
        self._prune()

    def _prune(self):
        files = sorted(f for f in os.listdir(self.dir) if f.endswith(".json") and f != "settings.json")
        for f in files[:-KEEP_RESULTS]:
            try:
                os.remove(os.path.join(self.dir, f))
            except OSError:
                pass

    def list_results(self) -> list[dict]:
        out = []
        for f in sorted(os.listdir(self.dir), reverse=True):
            if not f.endswith(".json") or f == "settings.json":
                continue
            try:
                with open(os.path.join(self.dir, f), encoding="utf-8") as fh:
                    d = json.load(fh)
            except (OSError, ValueError):
                continue
            out.append({"id": d["id"], "finished_ms": d["finished_ms"], "strategies": list(d["results"]),
                        "symbols": d["cfg"]["symbols"], "mode": d["cfg"].get("mode", "manual")})
        return out

    def result(self, jid: str):
        if not jid or "/" in jid or "\\" in jid or ".." in jid:
            return None
        path = os.path.join(self.dir, jid + ".json")
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def stop_requested(self):
        """Devam eden bir koşuya 'durdur' isteği: iş durumu ERROR olarak işaretlenir; o an süren Optuna denemesi
        kendi başına biter (optuna içindeyken kesilmez), bir SONRAKİ deneme / strateji başlamaz."""
        if self.job and self.job["state"] in ("QUEUED", "RUNNING"):
            self.job["state"], self.job["message"] = "STOPPING", "durduruluyor (süren deneme bitince)"
            return 200, {"ok": True, "job": self.status_view()}
        return 409, {"error": "çalışan bir optimizasyon yok"}

    # --------------------------------------------------------------- zamanlayıcı döngüsü
    async def loop(self, stop: asyncio.Event):
        while not stop.is_set():
            try:
                self._tick()
            except Exception:                                    # noqa: BLE001 - zamanlayıcı asla çökmemeli
                pass
            try:
                await asyncio.wait_for(stop.wait(), timeout=60)
            except asyncio.TimeoutError:
                pass

    def _tick(self):
        if (self.job and self.job["state"] in ("QUEUED", "RUNNING")) or self._busy_with_live_backtest():
            return
        slot = self._due_slot()
        if slot is None or self.settings.get("last_scheduled_slot") == slot:
            return                                                 # henüz zamanı gelmedi / bu dilim zaten tetiklendi
        self.settings["last_scheduled_slot"] = slot
        self._write_settings()
        self.start()
