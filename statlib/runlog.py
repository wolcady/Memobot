"""MQTP RES-002: model çalıştırma kaydı (girdi / çıktı / parametre / sürüm).  Varsayılan KAPALI.

Her StatEngine.run hesaplaması (önbellekten dönen değil) bir JSONL satırı olur:
  kimlik     model_id, model_version, code_hash, config_hash, contract, mode, strategy, source (run | test)
  parametre  params (o çağrıda etkin olanlar)
  girdi      input_ref (çağıranın cache_key'i: sembol, zaman dilimi, mum kesimi, veri sürümü), inputs (her argümanın
             şekli + türü), input_hash (ham verinin sha256'sı; ham veri YAZILMAZ)
  çıktı      status, reason, headline_field, headline, sample_size, minimum_sample_size, output_hash; store_output
             "full" ise sonucun tamamı (satır başına üst sınırlı)
  süre       at_ms, latency_ms

Disk: C: NVMe'nin yazma ömrü izleniyor (MQTP_DONANIM) -> kayıt küçük tutulur: ham girdi yok, günlük dosya
(UTC), gün başına boyut tavanı, keep_days'ten eski dosyalar silinir.  Yazma hatası çağıranı asla bozmaz.
Okuma: `read(day)` ya da DuckDB `read_json_auto('.../stat_runs_*.jsonl')`.
"""
from __future__ import annotations

import calendar
import hashlib
import json
import os
import re
import threading
import time

SCHEMA = "stat_run-1"
STORE_OUTPUT = ("headline", "full")
DEFAULTS = {"enabled": False, "keep_days": 30, "max_mb_per_day": 50, "store_output": "headline",
            "max_full_output_kb": 64}
_FILE = re.compile(r"^stat_runs_(\d{8})\.jsonl$")


def validate(cfg) -> list[str]:
    err = []
    if not isinstance(cfg, dict):
        return ["run_log biçim hatalı"]
    for k in cfg:
        if k not in DEFAULTS:
            err.append(f"run_log.{k}: bilinmeyen ayar")
    if not isinstance(cfg.get("enabled", False), bool):
        err.append("run_log.enabled true/false olmalı")
    for k, lo, hi in (("keep_days", 1, 365), ("max_mb_per_day", 1, 1000), ("max_full_output_kb", 1, 4096)):
        v = cfg.get(k, DEFAULTS[k])
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            err.append(f"run_log.{k}: {lo}–{hi} arası tam sayı olmalı")
    if cfg.get("store_output", "headline") not in STORE_OUTPUT:
        err.append(f"run_log.store_output {STORE_OUTPUT} olmalı")
    return err


def _jsonable(o):
    import numpy as np
    if isinstance(o, dict):
        return {str(k): _jsonable(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_jsonable(v) for v in o]
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, (np.floating, np.integer, np.bool_)):
        return o.item()
    if isinstance(o, float) and o != o:
        return None
    return o


def describe_inputs(args) -> tuple[list, str]:
    """(her argüman için {type, shape|len|value}, tüm girdilerin sha256'sı).  Diziler baytlarıyla özetlenir."""
    import numpy as np
    h = hashlib.sha256()
    desc = []
    for a in args:
        if isinstance(a, (bool, int, float, str)) or a is None:
            desc.append({"type": type(a).__name__, "value": a})
            h.update(repr(a).encode())
        elif isinstance(a, dict):
            desc.append({"type": "dict", "len": len(a)})
            h.update(json.dumps(_jsonable(a), sort_keys=True, default=str).encode())
        else:
            try:
                arr = np.ascontiguousarray(np.asarray(a))
                desc.append({"type": "array", "shape": list(arr.shape), "dtype": str(arr.dtype)})
                if arr.dtype == object:
                    h.update(json.dumps(_jsonable(arr.tolist()), default=str).encode())
                else:
                    h.update(str(arr.dtype).encode() + str(arr.shape).encode() + arr.tobytes())
            except Exception:                                    # noqa: BLE001 - describe, never fail
                desc.append({"type": type(a).__name__})
                h.update(repr(type(a)).encode())
        h.update(b"|")
    return desc, h.hexdigest()[:16]


def output_hash(out: dict) -> str:
    body = {k: v for k, v in out.items() if k != "latency_ms"}
    return hashlib.sha256(json.dumps(_jsonable(body), sort_keys=True, default=str).encode()).hexdigest()[:16]


class RunLog:
    def __init__(self, directory: str | None, clock=lambda: int(time.time() * 1000)):
        self.dir = directory
        self.clock = clock
        self.lock = threading.Lock()
        self.written = self.dropped = self.errors = 0
        self._pruned_day = None
        self._capped_day = None

    def _day(self, at_ms) -> str:
        return time.strftime("%Y%m%d", time.gmtime(at_ms / 1000))

    def path(self, day: str) -> str | None:
        return os.path.join(self.dir, f"stat_runs_{day}.jsonl") if self.dir else None

    def record(self, cfg: dict, rec: dict) -> bool:
        """rec'i yaz (cfg = engine run_log ayarı).  Kapalıysa / dizin yoksa / tavan dolduysa False."""
        c = {**DEFAULTS, **(cfg or {})}
        if not c["enabled"] or not self.dir:
            return False
        at = rec.get("at_ms") or self.clock()
        day = self._day(at)
        try:
            line = json.dumps(_jsonable(rec), ensure_ascii=False, default=str, separators=(",", ":"))
            with self.lock:
                os.makedirs(self.dir, exist_ok=True)
                if self._pruned_day != day:
                    self._prune(day, c["keep_days"])
                p = self.path(day)
                size = os.path.getsize(p) if os.path.exists(p) else 0
                if size + len(line) + 1 > c["max_mb_per_day"] * 1024 * 1024:
                    self.dropped += 1
                    self._capped_day = day
                    return False
                with open(p, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
                self.written += 1
            return True
        except (OSError, TypeError, ValueError):
            self.errors += 1
            return False

    def _prune(self, today: str, keep_days: int):
        self._pruned_day = today
        cutoff = time.strftime("%Y%m%d", time.gmtime(calendar.timegm(time.strptime(today, "%Y%m%d")) - keep_days * 86400))
        try:
            for name in os.listdir(self.dir):
                m = _FILE.match(name)
                if m and m.group(1) < cutoff:
                    os.remove(os.path.join(self.dir, name))
        except OSError:
            self.errors += 1

    def read(self, day: str, limit: int | None = None) -> list:
        p = self.path(day)
        if not p or not os.path.exists(p):
            return []
        out = []
        with open(p, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    out.append(json.loads(line))
        return out[-limit:] if limit else out

    def status(self, cfg: dict) -> dict:
        c = {**DEFAULTS, **(cfg or {})}
        files = []
        if self.dir and os.path.isdir(self.dir):
            files = sorted(n for n in os.listdir(self.dir) if _FILE.match(n))
        today = self._day(self.clock())
        p = self.path(today)
        return {**c, "schema": SCHEMA, "dir": self.dir, "files": len(files),
                "today_bytes": os.path.getsize(p) if p and os.path.exists(p) else 0,
                "written": self.written, "dropped_cap": self.dropped, "errors": self.errors,
                "cap_reached_today": self._capped_day == today}
