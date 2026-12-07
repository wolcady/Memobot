"""Otomatik ayar döngüsü (adım 2): bulut optimizasyon sonucu -> kabul kapıları -> Backtest ayarı -> canlı için onay.

  * Her içe aktarılan sonuçta her strateji için kapılar (optimizer/gates.py) değerlendirilir; karar kaydedilir.
  * GEÇEN aday Backtest ayarına (yalnız backtest katmanı, canlı DEĞİL) yazılır, yeni bir "sürüm" olur, bir sonraki
    bulut koşusu bu ayardan başlar (plan GitHub'a yeniden gönderilir) ve Telegram'a onay bildirimi gider.
  * CANLI ayar yalnızca kullanıcı onaylayınca değişir (approve).  Reddedilen sürümün Backtest ayarı geri alınır.
Kayıtlar: data/tuning/{gates,versions,decisions}.json (atomik yazım)."""
from __future__ import annotations

import json
import os
import threading
import time

from optimizer import gates as G


def _now_ms() -> int:
    return int(time.time() * 1000)


class Tuner:
    KEEP_DECISIONS = 300

    def __init__(self, data_dir, backtest=None, settings=None, cloud=None, clock=_now_ms):
        self.dir = os.path.join(data_dir, "tuning")
        self.backtest, self.settings, self.cloud, self.clock = backtest, settings, cloud, clock
        self._lock = threading.RLock()
        self.outbox: list[tuple[str, list[str], str]] = []          # Telegram: ana döngüde gönderilir
        self.gates = self._load("gates.json", {}) or {}
        self.versions = self._load("versions.json", {}) or {}       # {sid: [version, ...]}
        self.decisions = self._load("decisions.json", []) or []

    # ------------------------------------------------------------------ dosyalar
    def _path(self, name):
        return os.path.join(self.dir, name)

    def _load(self, name, default):
        try:
            with open(self._path(name), encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return default

    def _save(self, name, obj):
        os.makedirs(self.dir, exist_ok=True)
        tmp = self._path(name) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(obj, fh, ensure_ascii=False, default=str)
        os.replace(tmp, self._path(name))

    def effective_gates(self) -> dict:
        return {**G.DEFAULTS, **(self.gates or {})}

    def save_gates(self, raw):
        g, err = G.validate_gates(raw)
        if err:
            return 400, {"error": "geçersiz eşik", "errors": err}
        with self._lock:
            self.gates = g
            self._save("gates.json", g)
        return 200, self.status_view()

    # ------------------------------------------------------------------ sonuç işle
    def baseline_params(self, sid) -> dict | None:
        """Bir sonraki koşunun başlangıç noktası: Backtest ayarı (yoksa canlı) etkin parametreler."""
        try:
            if self.backtest is not None:
                return (self.backtest.strategy_override_view(sid).get("effective") or {}).get("params")
            if self.settings is not None:
                return self.settings.get(sid)["params"]
        except Exception:                                    # noqa: BLE001
            return None
        return None

    def process(self, doc) -> list[dict]:
        """Bir optimizasyon sonucu (bulut ya da yerel) -> strateji başına karar.  Aynı koşu ikinci kez işlenmez."""
        run_id = str((doc or {}).get("id") or "")
        if not run_id or not isinstance(doc.get("results"), dict):
            return []
        with self._lock:
            if any(d.get("run_id") == run_id for d in self.decisions):
                return []
            gates, out, applied = self.effective_gates(), [], False
            cfg = doc.get("cfg") or {}
            for sid, res in doc["results"].items():
                dec = G.evaluate(res, gates)
                rec = {"run_id": run_id, "at_ms": self.clock(), "strategy_id": sid,
                       "strategy_name": (res or {}).get("strategy_name") or sid, "status": dec["status"],
                       "reasons": dec["reasons"], "checks": dec["checks"], "candidate": dec["candidate"],
                       "run": {"symbols": cfg.get("symbols"), "start": cfg.get("start"), "end": cfg.get("end"),
                               "n_trials": cfg.get("n_trials"), "mode": cfg.get("mode"),
                               "trigger": cfg.get("trigger"), "finished_ms": doc.get("finished_ms"),
                               "trials_done": (res or {}).get("n_trials_completed"),
                               "trials_total": (res or {}).get("n_trials_total")},
                       "gates": gates, "applied": None}
                if dec["status"] == "PASSED":
                    rec["applied"] = self._apply_backtest(sid, dec["candidate"], run_id, rec)
                    applied = applied or bool((rec["applied"] or {}).get("ok"))
                out.append(rec)
            self.decisions = (self.decisions + out)[-self.KEEP_DECISIONS:]
            self._save("decisions.json", self.decisions)
            self._save("versions.json", self.versions)
        if applied and self.cloud is not None:
            try:
                plan = self.cloud.read_plan()
                if plan and plan.get("source") == "bot":
                    self.cloud.save_plan(plan)            # yeni başlangıç noktaları (baseline) GitHub'a gider
            except Exception:                              # noqa: BLE001 - plan gönderimi kararı geri almaz
                pass
        return out

    def _apply_backtest(self, sid, cand, run_id, rec) -> dict:
        if self.backtest is None:
            return {"ok": False, "error": "backtest servisi yok"}
        try:
            rev = self.backtest.strategy_override_view(sid).get("revision")
            code, r = self.backtest.save_strategy_override(sid, {"params": cand["params"]}, rev)
        except Exception as e:                             # noqa: BLE001
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}
        if code != 200:
            return {"ok": False, "error": r.get("error"), "errors": r.get("errors")}
        vs = self.versions.setdefault(sid, [])
        for v in vs:
            if v.get("live") == "PENDING":
                v["live"], v["decided_ms"] = "SUPERSEDED", self.clock()
        ver = {"version": (vs[-1]["version"] + 1) if vs else 1, "strategy_id": sid, "run_id": run_id,
               "at_ms": self.clock(), "params": cand["params"], "prev_params": cand.get("baseline_params"),
               "diff": cand.get("diff"), "in_sample": {"metrics": cand.get("metrics"), "sharpe": cand.get("sharpe"),
                                                        "dsr": cand.get("dsr"), "pbo": cand.get("pbo"),
                                                        "consistency": cand.get("consistency")},
               "baseline_in_sample": cand.get("baseline_in_sample"), "holdout": cand.get("holdout"),
               "baseline_holdout": cand.get("baseline_holdout"), "holdout_window": cand.get("holdout_window"),
               "stage": "BACKTEST", "live": "PENDING", "decided_ms": None}
        vs.append(ver)
        diff = ", ".join(f"{k} {a}→{b}" for k, (a, b) in (cand.get("diff") or {}).items())
        hm = (cand.get("holdout") or {}).get("metrics") or {}
        self.outbox.append((f"Yeni strateji sürümü onay bekliyor — {rec['strategy_name']} v{ver['version']}", [
            f"Değişen: {diff}",
            f"Optimizasyon dönemi: Sharpe {cand.get('sharpe'):.2f} · DSR {cand.get('dsr'):.2f} · PBO "
            f"{cand.get('pbo'):.0%}" if cand.get("sharpe") is not None and cand.get("dsr") is not None and
            cand.get("pbo") is not None else "Optimizasyon dönemi: ölçümler kayıtta",
            f"Görülmemiş son dönem: net {hm.get('net_return_pct')}% · {hm.get('trades')} işlem",
            "Backtest ayarına yazıldı; CANLI ayar değişmedi.",
            "Onay: Pano → Araştırma → Backtest → Otomatik Backtest → Onay bekleyenler"], f"tune:{sid}:{ver['version']}"))
        return {"ok": True, "version": ver["version"]}

    # ------------------------------------------------------------------ onay / ret
    def _find(self, sid, version):
        return next((v for v in self.versions.get(sid) or [] if v.get("version") == version), None)

    def approve(self, sid, version, confirm=False):
        if confirm is not True:
            return 400, {"error": "confirm: true gerekli"}
        with self._lock:
            v = self._find(sid, version)
            if v is None:
                return 404, {"error": "sürüm yok"}
            if v.get("live") != "PENDING":
                return 409, {"error": f"bu sürüm onay beklemiyor ({v.get('live')})"}
            if self.settings is None:
                return 503, {"error": "canlı strateji ayarları yok"}
            ok, err, _ = self.settings.update(sid, {"params": v["params"]})
            if not ok:
                return 400, {"error": "canlı ayar yazılamadı", "errors": err}
            v["live"], v["decided_ms"], v["stage"] = "APPROVED", self.clock(), "LIVE"
            self._reset_override(sid)                     # canlı artık bu sürüm: Backtest katmanında fark kalmaz
            self._save("versions.json", self.versions)
            self.outbox.append((f"Canlıya alındı — {sid} v{version}", [
                ", ".join(f"{k} {a}→{b}" for k, (a, b) in (v.get("diff") or {}).items())], f"tune-ok:{sid}:{version}"))
        return 200, self.status_view()

    def reject(self, sid, version, confirm=False):
        if confirm is not True:
            return 400, {"error": "confirm: true gerekli"}
        with self._lock:
            v = self._find(sid, version)
            if v is None:
                return 404, {"error": "sürüm yok"}
            if v.get("live") != "PENDING":
                return 409, {"error": f"bu sürüm onay beklemiyor ({v.get('live')})"}
            v["live"], v["decided_ms"] = "REJECTED", self.clock()
            self._reset_override(sid)                     # Backtest ayarı canlıya döner
            self._save("versions.json", self.versions)
        return 200, self.status_view()

    def _reset_override(self, sid):
        if self.backtest is None:
            return
        try:
            rev = self.backtest.strategy_override_view(sid).get("revision")
            self.backtest.reset_strategy_override(sid, rev)
        except Exception:                                  # noqa: BLE001 - görünür: override görünümü farkı gösterir
            pass

    # ------------------------------------------------------------------ görünüm
    def pending(self) -> list[dict]:
        return [v for vs in self.versions.values() for v in vs if v.get("live") == "PENDING"]

    def status_view(self) -> dict:
        return {"gates": self.effective_gates(), "gate_limits": G.LIMITS, "pending": self.pending(),
                "versions": {sid: vs[-10:] for sid, vs in self.versions.items()},
                "decisions": self.decisions[-40:]}

    def history_view(self, sid=None) -> dict:
        """Sürüm Geçmişi (adım 3): tüm sürümler + tüm koşu kararları (kapıdan kalanlar dahil), yeniden eskiye.
        "En başarılı" = görülmemiş dönemde en yüksek net getiri; dönemler farklı olabileceği için yalnız yön gösterir."""
        vs = [v for k, lst in self.versions.items() if sid in (None, k) for v in lst]
        ds = [d for d in self.decisions if sid in (None, d.get("strategy_id"))]
        best = {}
        for v in vs:
            r = ((v.get("holdout") or {}).get("metrics") or {}).get("net_return_pct")
            if r is None or v.get("live") == "REJECTED":
                continue
            b = best.get(v["strategy_id"])
            if b is None or r > b["holdout_net_pct"]:
                best[v["strategy_id"]] = {"version": v["version"], "holdout_net_pct": r, "live": v.get("live")}
        live = {}
        for k, lst in self.versions.items():
            ap = [v for v in lst if v.get("live") == "APPROVED"]
            live[k] = ap[-1]["version"] if ap else 0
        return {"versions": sorted(vs, key=lambda v: v.get("at_ms") or 0, reverse=True),
                "decisions": sorted(ds, key=lambda d: d.get("at_ms") or 0, reverse=True),
                "best": best, "live_version": live, "strategies": sorted({d.get("strategy_id") for d in self.decisions}
                                                                        | set(self.versions))}

    def report_view(self, from_ms, to_ms) -> dict:
        """Günlük rapor bölümü: o gün işlenen koşular + onay bekleyenler."""
        ds = [d for d in self.decisions if from_ms <= (d.get("at_ms") or 0) < to_ms]
        runs = {}
        for d in ds:
            runs.setdefault(d["run_id"], []).append(d)
        return {"runs": [{"run_id": rid, "run": items[0]["run"], "strategies": items} for rid, items in runs.items()],
                "pending": self.pending(), "gates": self.effective_gates()}

    async def loop(self, stop, notify=None):
        import asyncio
        while not stop.is_set():
            while self.outbox and notify is not None:
                title, lines, eid = self.outbox.pop(0)
                try:
                    notify(title, lines, eid)
                except Exception:                          # noqa: BLE001
                    pass
            try:
                await asyncio.wait_for(stop.wait(), 15)
            except asyncio.TimeoutError:
                pass
