"""Model Configuration Manager + Inference Service + Statistical Cache + Health Monitor + Dependency Manager
(MEMOBOT-OPT-003 M1, P5-P17, S1-S2).

Persistence: data/stat_models.json (atomic write), every change appended to data/stat_models_audit.jsonl.
Modes: OFF | OBSERVE (computed and shown, never used) | SHADOW (computed and recorded next to the decision, never
used).  ACTIVE is refused for every model: none is validated (W7).  Everything starts OFF; the global switch is OFF.
Strategy links: per strategy {model_id: {"mode": ..., "params": {...}}} - a strategy-specific override of the
model's params, validated against the same bounds.  Profiles: named snapshots of the whole configuration.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import threading
import time
from collections import OrderedDict

from . import registry as R
from . import runlog as RL

MODES = ("OFF", "OBSERVE", "SHADOW")
# OPT-003.1 G5: strategy-link connection modes.  Legacy OBSERVE / SHADOW are accepted as OBSERVE_ONLY / SHADOW_SCORE.
# Decision-affecting modes are REFUSED until (a) the decision path is wired in code and (b) economic validation is
# OOS_VALIDATED - neither is true today, so no statistical model can change a trade (hard rule).
LINK_MODES = ("DISABLED", "REQUIRED", "OBSERVE_ONLY", "SHADOW_SCORE", "SCORE_MODIFIER", "ENTRY_FILTER", "EXIT_ASSIST",
              "RISK_ASSIST", "OFF", "OBSERVE", "SHADOW")
DECISION_MODES = ("SCORE_MODIFIER", "ENTRY_FILTER", "EXIT_ASSIST", "RISK_ASSIST")
WIRED_DECISION_MODES: tuple = ()                    # none wired into the trading path (OPT-003.1)
_LEGACY = {"OFF": "DISABLED", "OBSERVE": "OBSERVE_ONLY", "SHADOW": "SHADOW_SCORE"}
SCHEMA = "stat_models-1"

# MQTP RES-001: one output contract for all 35 models (every StatEngine.run result, whatever the outcome)
OUTPUT_CONTRACT = "statlib-output-1"
STATUSES = ("OK", "INSUFFICIENT_SAMPLE", "INVALID_INPUT", "FIT_FAILED", "ERROR", "MODEL_OFF", "NOT_IMPLEMENTED",
            "UNKNOWN_MODEL", "RESOURCE_POLICY_BLOCKED")
IDENTITY_FIELDS = ("model_id", "model_version", "code_hash", "config_hash", "mode", "latency_ms")   # code_hash: RES-002
# a non-OK result carries only these (no estimate numbers): identity + diagnostics
_NON_OK_KEYS = ("status", "reason", "error", "note")
# MQTP RES-007: model lifecycle + config versions / rollback
VERSIONED_KEYS = ("global_enabled", "models", "links", "run_log", "model_status")
LIFECYCLE_STATES = ("RETIRED",)              # absent = normal; RETIRED = research decision, cannot be enabled


def _first_len(a):
    if isinstance(a, (str, bytes, dict)) or a is None or isinstance(a, (bool, int, float)):
        return None
    try:
        import numpy as np
        arr = np.asarray(a, dtype=object)
    except Exception:                                         # noqa: BLE001 - unmeasurable input
        return None
    return int(arr.shape[0]) if arr.ndim >= 1 else None


def sample_size(m, args):
    """n of a call according to the model's sample_basis (registry); None = not measured / not measurable."""
    b = m["sample_basis"]
    if b == "none":
        return None
    try:
        if b == "arg1_value":
            return int(args[1])
        if b == "arg1_rows":
            return _first_len(args[1])
        if b == "dict_len":
            return len(args[0]) if isinstance(args[0], dict) else None
    except (IndexError, TypeError, ValueError):
        return None
    lens = [n for n in (_first_len(a) for a in args) if n is not None]
    return min(lens) if lens else None


def _headline(res, path):
    v = res
    for part in path.split("."):
        if isinstance(v, dict):
            v = v.get(part)
        elif isinstance(v, list) and part.isdigit():
            v = v[int(part)] if int(part) < len(v) else None
        else:
            return None
    return v


def _now_ms():
    return int(time.time() * 1000)


def _hash(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()[:16]


def _versioned(cfg) -> dict:
    return {k: copy.deepcopy(cfg.get(k)) for k in VERSIONED_KEYS}


def config_version(cfg) -> str:
    """RES-007: hash of the versioned part of the configuration (not profiles / resource)."""
    return _hash(_versioned(cfg))


def default_config() -> dict:
    return {"schema": SCHEMA, "library_version": R.VERSION, "global_enabled": False,
            "models": {m["model_id"]: {"enabled": False, "mode": "OFF",
                                       "params": {k: d for k, (d, _lo, _hi) in m["params"].items()}}
                       for m in R.MODELS},
            "links": {}, "profiles": {}, "resource": {"max_cache_entries": 2000, "allow_high_cost": False},
            "run_log": dict(RL.DEFAULTS),                            # RES-002: run records, OFF by default
            "model_status": {}}                                      # RES-007: {mid: {state: RETIRED, reason, ...}}


class StatEngine:
    def __init__(self, data_dir: str | None = None, clock=_now_ms):
        self.dir = data_dir
        self.path = os.path.join(data_dir, "stat_models.json") if data_dir else None
        self.audit_path = os.path.join(data_dir, "stat_models_audit.jsonl") if data_dir else None
        self.versions_path = os.path.join(data_dir, "stat_models_versions.jsonl") if data_dir else None
        self._versions_mem: list = []                                # RES-007 (no data_dir: kept in memory)
        self.clock = clock
        self.lock = threading.RLock()
        self.cfg = default_config()
        self.load_error = None
        self.cache: OrderedDict = OrderedDict()
        self.cache_hits = self.cache_misses = 0
        self.health = {m["model_id"]: {"calls": 0, "errors": 0, "last_success_ms": None, "last_error": None,
                                       "last_inference_ms": None, "avg_latency_ms": None}
                       for m in R.MODELS}
        self.runlog = RL.RunLog(os.path.join(data_dir, "stat_runs") if data_dir else None, clock)
        self._load()

    # ------------------------------------------------------------------ persistence
    def _load(self):
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, encoding="utf-8") as fh:
                d = json.load(fh)
            errs = self._validate_full(d)
            if errs:
                self.load_error = "; ".join(errs)[:300]
                return
            base = default_config()
            for mid, mc in (d.get("models") or {}).items():
                if mid in base["models"]:
                    base["models"][mid].update(mc)
            for k in ("global_enabled", "links", "profiles", "resource"):
                if k in d:
                    base[k] = d[k]
            if isinstance(d.get("run_log"), dict):
                base["run_log"] = {**RL.DEFAULTS, **d["run_log"]}
            if isinstance(d.get("model_status"), dict):
                base["model_status"] = d["model_status"]
            self.cfg = base
        except (OSError, ValueError) as e:
            self.load_error = f"{type(e).__name__}: {e}"[:300]

    def _save(self):
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.cfg, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)

    def _audit(self, rec):
        if not self.audit_path:
            return
        try:
            with open(self.audit_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        except OSError:
            pass

    def audit_tail(self, n=50) -> list:
        if not self.audit_path or not os.path.exists(self.audit_path):
            return []
        try:
            with open(self.audit_path, encoding="utf-8") as fh:
                lines = fh.readlines()[-n:]
            return [json.loads(x) for x in lines if x.strip()]
        except (OSError, ValueError):
            return []

    # ------------------------------------------------------------------ validation
    @staticmethod
    def _check_params(mid, params) -> list[str]:
        spec = R.BY_ID[mid]["params"]
        err = []
        for k, v in (params or {}).items():
            if k not in spec:
                err.append(f"{mid}.{k}: bilinmeyen parametre")
                continue
            d, lo, hi = spec[k]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
                err.append(f"{mid}.{k}: {lo}–{hi} arası sayı olmalı")
            elif isinstance(d, int) and not isinstance(d, bool) and float(v) != int(v):
                err.append(f"{mid}.{k}: tam sayı olmalı")
        return err

    def _validate_full(self, d) -> list[str]:
        err = []
        if not isinstance(d, dict):
            return ["biçim hatalı"]
        if not isinstance(d.get("global_enabled", False), bool):
            err.append("global_enabled true/false olmalı")
        if "run_log" in d:
            err += RL.validate(d["run_log"])
        for mid, st in (d.get("model_status") or {}).items():
            if mid not in R.BY_ID:
                err.append(f"model_status: bilinmeyen model {mid}")
            elif not isinstance(st, dict) or st.get("state") not in LIFECYCLE_STATES or not str(st.get("reason") or "").strip():
                err.append(f"model_status.{mid}: state {LIFECYCLE_STATES} ve gerekçe (reason) gerekli")
            elif ((d.get("models") or {}).get(mid) or {}).get("enabled"):
                err.append(f"{mid}: emekli (RETIRED) model açılamaz - önce emeklilik kaldırılmalı")
        for mid, mc in (d.get("models") or {}).items():
            if mid not in R.BY_ID:
                err.append(f"bilinmeyen model {mid}")
                continue
            if mc.get("mode", "OFF") not in MODES:
                err.append(f"{mid}: mod {MODES} olmalı")
            if mc.get("enabled") and R.BY_ID[mid]["implementation_status"] == R.NI:
                err.append(f"{mid}: NOT_IMPLEMENTED model açılamaz")
            err += self._check_params(mid, mc.get("params"))
        for sid, links in (d.get("links") or {}).items():
            for mid, lk in (links or {}).items():
                if mid not in R.BY_ID:
                    err.append(f"{sid}: bilinmeyen model {mid}")
                    continue
                lm = (lk or {}).get("mode", "OFF")
                if lm not in LINK_MODES:
                    err.append(f"{sid}/{mid}: bağlantı modu {LINK_MODES[:8]} olmalı")
                    continue
                lm = _LEGACY.get(lm, lm)
                caps = R.BY_ID[mid]["capabilities"]
                if lm not in ("DISABLED",) and lm not in caps:
                    err.append(f"{sid}/{mid}: model {lm} modunu desteklemiyor (yetenekler: {caps})")
                if lm in DECISION_MODES and lm not in WIRED_DECISION_MODES:
                    err.append(f"{sid}/{mid}: {lm} NOT_CONNECTED - karar yoluna bağlanmadı ve ekonomik doğrulama "
                               f"{R.BY_ID[mid]['economic_validation']}; kullanılamaz")
                if lm == "REQUIRED" and not ((d.get("models") or {}).get(mid) or {}).get("enabled"):
                    err.append(f"{sid}/{mid}: REQUIRED bağlantı için model açık olmalı")
                err += self._check_params(mid, (lk or {}).get("params"))
        return err

    # ------------------------------------------------------------------ queries
    def model_config_hash(self, mid, strategy=None) -> str:
        return _hash({"v": R.BY_ID[mid]["version"], "params": self.effective_params(mid, strategy)})

    def effective_params(self, mid, strategy=None) -> dict:
        p = dict(self.cfg["models"][mid]["params"])
        if strategy:
            p.update(((self.cfg["links"].get(strategy) or {}).get(mid) or {}).get("params") or {})
        return p

    def is_running(self, mid, strategy=None) -> bool:
        mc = self.cfg["models"][mid]
        if not (self.cfg["global_enabled"] and mc["enabled"] and mc["mode"] != "OFF"):
            return False
        if strategy:
            lk = (self.cfg["links"].get(strategy) or {}).get(mid)
            return bool(lk) and _LEGACY.get(lk.get("mode", "OFF"), lk.get("mode")) != "DISABLED"
        return True

    def view(self) -> dict:
        with self.lock:
            models = []
            for m in R.MODELS:
                mid = m["model_id"]
                mc = self.cfg["models"][mid]
                conns = sorted(s for s, lk in self.cfg["links"].items() if mid in (lk or {}))
                models.append({**R.public(m), "enabled": mc["enabled"], "execution_mode": mc["mode"],
                               "current_params": mc["params"], "configuration_hash": self.model_config_hash(mid),
                               "lifecycle": copy.deepcopy((self.cfg.get("model_status") or {}).get(mid)),
                               "active_strategy_connections": conns,
                               "health_status": self._health_status(mid), **{
                                   k: self.health[mid][k] for k in ("calls", "errors", "last_success_ms",
                                                                    "last_error", "avg_latency_ms")},
                               "last_inference_time": self.health[mid]["last_inference_ms"],
                               "last_training_time": None, "refit_interval": None, "maximum_model_age": None})
            st = [x["implementation_status"] for x in models]
            return {"library_version": R.VERSION, "global_enabled": self.cfg["global_enabled"],
                    "load_error": self.load_error, "categories": list(R.CATEGORIES), "models": models,
                    "links": self.cfg["links"], "profiles": sorted(self.cfg["profiles"]),
                    "resource": {**self.cfg["resource"], "cache_entries": len(self.cache),
                                 "cache_hits": self.cache_hits, "cache_misses": self.cache_misses},
                    "counts": R.counts(), "link_modes": list(LINK_MODES[:8]),
                    "run_log": self.runlog.status(self.cfg.get("run_log")),
                    "config_version": config_version(self.cfg),
                    "retired": sorted((self.cfg.get("model_status") or {})),
                    "decision_modes_wired": list(WIRED_DECISION_MODES),
                    "summary": {"total": len(models), "implemented": len(models) - st.count(R.NI),
                                "not_implemented": st.count(R.NI),
                                "validated": sum(1 for x in models if x["economic_validation"] == "OOS_VALIDATED"),
                                "mathematically_validated": st.count("MATHEMATICALLY_VALIDATED"),
                                "enabled": sum(1 for x in models if x["enabled"]),
                                "running": sum(1 for x in models if self.is_running(x["model_id"]))},
                    "policy": "Hiçbir model işlem kararını değiştirmez: yalnızca OBSERVE / SHADOW. Ekonomik katkısı "
                              "kanıtlanmadan ACTIVE kullanılamaz. Varsayılan: hepsi KAPALI."}

    def _health_status(self, mid) -> str:
        m = R.BY_ID[mid]
        if m["implementation_status"] == R.NI:
            return "NOT_IMPLEMENTED"
        h = self.health[mid]
        if not self.cfg["models"][mid]["enabled"]:
            return "DISABLED"
        if h["last_error"] and (h["last_success_ms"] or 0) < (h.get("last_error_ms") or 0):
            return "ERROR"
        if h.get("last_status") == "INSUFFICIENT_SAMPLE":
            return "INSUFFICIENT_SAMPLE"
        if h.get("last_status") in ("FIT_FAILED", "INVALID", "UNSTABLE"):
            return "DEGRADED"
        return "READY"                                    # runtime health only - not a claim of profitability

    # ------------------------------------------------------------------ changes
    def apply(self, body: dict, by: str | None = None) -> tuple[int, dict]:
        """One validated change set.  Keys: global_enabled, models {id: {enabled, mode, params}}, links {strategy:
        {id: {mode, params} | null}}, cascade (disable dependents too).  All-or-nothing; written before applied."""
        if not isinstance(body, dict) or body.get("confirm") is not True:
            return 400, {"error": "confirm: true gerekli"}
        with self.lock:
            new = copy.deepcopy(self.cfg)
            if "global_enabled" in body:
                if not isinstance(body["global_enabled"], bool):
                    return 400, {"error": "global_enabled true/false olmalı"}
                new["global_enabled"] = body["global_enabled"]
            if "run_log" in body:
                if not isinstance(body["run_log"], dict):
                    return 400, {"error": "run_log biçim hatalı"}
                new["run_log"] = {**RL.DEFAULTS, **new.get("run_log", {}), **body["run_log"]}
            for mid, rt in (body.get("retire") or {}).items():          # RES-007: research decision, user confirm
                if mid not in R.BY_ID or not isinstance(rt, dict):
                    return 400, {"error": f"retire: bilinmeyen model {mid}"}
                new["model_status"][mid] = {"state": "RETIRED", "reason": str(rt.get("reason") or "").strip()[:300],
                                            "evidence": rt.get("evidence"), "by": by, "at_ms": self.clock()}
                new["models"][mid]["enabled"], new["models"][mid]["mode"] = False, "OFF"
            for mid in body.get("unretire") or []:
                if mid not in (new.get("model_status") or {}):
                    return 400, {"error": f"unretire: {mid} emekli değil"}
                new["model_status"].pop(mid)
            for mid, ch in (body.get("models") or {}).items():
                if mid not in R.BY_ID or not isinstance(ch, dict):
                    return 400, {"error": f"bilinmeyen model {mid}"}
                if ch.get("mode") == "ACTIVE":
                    return 400, {"error": f"{mid}: ACTIVE kullanılamaz - model doğrulanmadı (yalnızca OBSERVE / SHADOW)"}
                mc = new["models"][mid]
                if "params" in ch:
                    mc["params"] = {**mc["params"], **(ch["params"] or {})}
                if "mode" in ch:
                    mc["mode"] = ch["mode"]
                if "enabled" in ch:
                    mc["enabled"] = ch["enabled"]
                    if ch["enabled"] and mc["mode"] == "OFF" and "mode" not in ch:
                        mc["mode"] = "OBSERVE"
                    if not ch["enabled"]:
                        mc["mode"] = "OFF"
            for sid, links in (body.get("links") or {}).items():
                cur = new["links"].setdefault(str(sid), {})
                for mid, lk in (links or {}).items():
                    if lk is None:
                        cur.pop(mid, None)
                    else:
                        if (lk or {}).get("mode") == "ACTIVE":
                            return 400, {"error": f"{sid}/{mid}: ACTIVE kullanılamaz"}
                        cur[mid] = {"mode": lk.get("mode", "OBSERVE"), "params": lk.get("params") or {}}
                if not cur:
                    new["links"].pop(str(sid), None)
            errs = self._validate_full(new) + self._dependency_errors(new, cascade=bool(body.get("cascade")))
            if errs:
                return 400, {"error": "; ".join(errs[:6]), "errors": errs}
            old = self.cfg
            self.cfg = new
            try:
                self._save()
            except OSError as e:
                self.cfg = old
                return 500, {"error": f"ayar dosyası yazılamadı, hiçbir şey değişmedi: {type(e).__name__}"}
            self.cache.clear()
            rec = {"kind": "STAT_MODELS_CHANGED", "at_ms": self.clock(), "by": by,
                   "change": {k: body[k] for k in ("global_enabled", "models", "links", "cascade", "run_log",
                                                   "retire", "unretire") if k in body},
                   "before_hash": _hash(old), "after_hash": _hash(new),
                   "before_version": config_version(old), "after_version": config_version(new)}
            self._audit(rec)
            self._add_version(old, new, by, "apply")
            return 200, {"ok": True, "record": rec, "library": self.view()}

    # ------------------------------------------------------------------ RES-007 versions / rollback
    def _read_versions(self) -> list:
        if not self.versions_path:
            return list(self._versions_mem)
        if not os.path.exists(self.versions_path):
            return []
        try:
            with open(self.versions_path, encoding="utf-8") as fh:
                return [json.loads(x) for x in fh if x.strip()]
        except (OSError, ValueError):
            return []

    def _write_version(self, rec):
        if not self.versions_path:
            self._versions_mem.append(rec)
            return
        try:
            with open(self.versions_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        except OSError:
            pass                                                     # visible: versions() lacks the entry

    def _add_version(self, old, new, by, kind, **extra):
        if not self._read_versions():                                # first change: the state before it is kept
            self._write_version({"kind": "baseline", "at_ms": self.clock(), "by": None,
                                 "version": config_version(old), "config": _versioned(old)})
        self._write_version({"kind": kind, "at_ms": self.clock(), "by": by, "version": config_version(new),
                             "previous": config_version(old), "config": _versioned(new), **extra})

    def versions(self, limit=50) -> list:
        """Newest first, without the config body (that is in the file)."""
        return [{k: v for k, v in r.items() if k != "config"} for r in reversed(self._read_versions()[-limit:])]

    def rollback(self, version, by=None, confirm=False) -> tuple[int, dict]:
        """Restore an earlier configuration (global switch, models, links, run_log, model_status) exactly as it was.
        Validated like any change (dependencies, RETIRED, REQUIRED links); profiles are kept.  Audited."""
        if confirm is not True:
            return 400, {"error": "confirm: true gerekli"}
        with self.lock:
            target = next((r for r in reversed(self._read_versions()) if r.get("version") == version), None)
            if target is None:
                return 404, {"error": "sürüm yok"}
            new = copy.deepcopy(self.cfg)
            base = default_config()
            for k in VERSIONED_KEYS:
                new[k] = copy.deepcopy(target["config"].get(k, base[k]))
            errs = self._validate_full(new) + self._dependency_errors(new)
            if errs:
                return 400, {"error": "; ".join(errs[:6]), "errors": errs}
            old = self.cfg
            if config_version(old) == version:
                return 409, {"error": "zaten bu sürümde"}
            self.cfg = new
            try:
                self._save()
            except OSError as e:
                self.cfg = old
                return 500, {"error": f"ayar dosyası yazılamadı, hiçbir şey değişmedi: {type(e).__name__}"}
            self.cache.clear()
            rec = {"kind": "STAT_MODELS_ROLLBACK", "at_ms": self.clock(), "by": by, "to_version": version,
                   "before_version": config_version(old), "after_version": config_version(new)}
            self._audit(rec)
            self._add_version(old, new, by, "rollback", rolled_back_to=version)
            return 200, {"ok": True, "record": rec, "library": self.view()}

    def _dependency_errors(self, cfg, cascade=False) -> list[str]:
        err = []
        # G7 required-model protection: a model that a strategy REQUIRES cannot be switched off (cascade does not
        # override this - the link must be removed first, explicitly).
        for sid, links in (cfg.get("links") or {}).items():
            for mid, lk in (links or {}).items():
                if (lk or {}).get("mode") == "REQUIRED" and not cfg["models"][mid]["enabled"]:
                    err.append(f"{mid} kapatılamaz: {sid} bu modeli REQUIRED kullanıyor (önce bağlantıyı kaldırın)")
        on = {mid for mid, mc in cfg["models"].items() if mc["enabled"]}
        for mid in sorted(on):
            miss = [d for d in R.BY_ID[mid]["dependencies"] if d not in on]
            if miss:
                if cascade:
                    for d in miss:
                        cfg["models"][d]["enabled"] = False        # cascade only ever switches OFF
                    cfg["models"][mid]["enabled"] = False
                    cfg["models"][mid]["mode"] = "OFF"
                else:
                    err.append(f"{mid} için önce {', '.join(miss)} açılmalı (bağımlılık)")
        return err

    # ------------------------------------------------------------------ profiles
    def save_profile(self, name, by=None) -> tuple[int, dict]:
        if not isinstance(name, str) or not name.strip() or len(name) > 60:
            return 400, {"error": "profil adı 1–60 karakter"}
        with self.lock:
            snap = {k: copy.deepcopy(self.cfg[k]) for k in ("global_enabled", "models", "links")}
            self.cfg["profiles"][name.strip()] = {"saved_ms": self.clock(), "by": by, "config": snap}
            self._save()
            self._audit({"kind": "STAT_PROFILE_SAVED", "at_ms": self.clock(), "by": by, "name": name.strip()})
            return 200, {"ok": True, "profiles": sorted(self.cfg["profiles"])}

    def load_profile(self, name, by=None) -> tuple[int, dict]:
        p = self.cfg["profiles"].get(name)
        if p is None:
            return 404, {"error": "profil yok"}
        c = p["config"]
        return self.apply({"confirm": True, "global_enabled": c["global_enabled"], "models": c["models"],
                           "links": {s: {**{mid: None for mid in (self.cfg["links"].get(s) or {})},
                                         **(c["links"].get(s) or {})}
                                     for s in set(c["links"]) | set(self.cfg["links"])}}, by=by)

    # ------------------------------------------------------------------ inference
    def run(self, mid, *args, strategy=None, cache_key=None, force=False, source="run", **kw) -> dict:
        """Run a model.  When it is not running (global / model / strategy link off) the result is
        {"status": "MODEL_OFF"} unless force=True (the model test screen).  Results are cached by
        (model, config hash, strategy, cache_key) - cache_key = (symbol, timeframe, candle cutoff, data version).

        RES-001 output contract (OUTPUT_CONTRACT): every result has `status` in STATUSES, the IDENTITY_FIELDS,
        `contract`, `headline_field` / `headline` (one compact output per model, registry HEADLINE), `sample_size`
        and `minimum_sample_size`.  The registry minimum (or the model's `min_samples` setting) is enforced HERE,
        before the model function runs.  A non-OK result carries no estimate numbers - only status / reason.
        RES-002: when run_log is enabled every computed (not cached) result is recorded with its inputs' shape +
        hash, params, versions and output (statlib/runlog.py); source = "run" | "test"."""
        m = R.BY_ID.get(mid)
        if m is None:
            return self._envelope(mid, None, {"status": "UNKNOWN_MODEL"})
        if m["implementation_status"] == R.NI:
            return self._envelope(mid, m, {"status": "NOT_IMPLEMENTED"})
        if not force and not self.is_running(mid, strategy):
            return self._envelope(mid, m, {"status": "MODEL_OFF"}, strategy=strategy)
        if m["resource_cost_class"] == "HIGH" and not self.cfg["resource"].get("allow_high_cost") and not force:
            return self._envelope(mid, m, {"status": "RESOURCE_POLICY_BLOCKED"}, strategy=strategy)
        params = self.effective_params(mid, strategy)
        chash = self.model_config_hash(mid, strategy)
        key = (mid, chash, strategy, cache_key) if cache_key is not None else None
        if key is not None and key in self.cache:
            self.cache.move_to_end(key)
            self.cache_hits += 1
            return self.cache[key]
        self.cache_misses += 1
        h = self.health[mid]
        min_n = params.get("min_samples", m["minimum_sample_size"])
        n = sample_size(m, args)
        t0 = time.perf_counter()
        if m["sample_basis"] != "none" and n is None:
            res = {"status": "INVALID_INPUT", "reason": "SAMPLE_UNMEASURABLE"}
        elif min_n and n is not None and n < min_n:
            res = {"status": "INSUFFICIENT_SAMPLE", "reason": "BELOW_MINIMUM_SAMPLE"}
        else:
            try:
                res = m["fn"](*args, **{**_call_params(mid, params), **kw})
                res = {k: v for k, v in res.items() if k != "residuals"}
                h["last_success_ms"] = self.clock()
            except Exception as e:                               # noqa: BLE001 - a model error never breaks the caller
                h["errors"] += 1
                h["last_error"] = f"{type(e).__name__}: {e}"[:200]
                h["last_error_ms"] = self.clock()
                res = {"status": "ERROR", "error": h["last_error"]}
        if res.get("status") not in STATUSES:
            res = {"status": "ERROR", "reason": f"UNKNOWN_STATUS:{res.get('status')}"[:80]}
        h["last_status"] = res["status"]
        dt = (time.perf_counter() - t0) * 1000
        h["calls"] += 1
        h["last_inference_ms"] = self.clock()
        h["avg_latency_ms"] = dt if h["avg_latency_ms"] is None else 0.9 * h["avg_latency_ms"] + 0.1 * dt
        out = self._envelope(mid, m, res, chash=chash, latency_ms=round(dt, 3), n=n, min_n=min_n)
        rl = self.cfg.get("run_log") or {}
        if rl.get("enabled"):
            self._record_run(rl, out, params, args, strategy, cache_key, source)
        if key is not None:
            self.cache[key] = out
            while len(self.cache) > int(self.cfg["resource"].get("max_cache_entries") or 2000):
                self.cache.popitem(last=False)
        return out

    def _record_run(self, rl, out, params, args, strategy, cache_key, source):
        inputs, ihash = RL.describe_inputs(args)
        keep = ("status", "reason", "headline_field", "headline", "sample_size", "minimum_sample_size")
        rec = {"schema": RL.SCHEMA, "at_ms": self.clock(), "source": source,
               **{k: out[k] for k in IDENTITY_FIELDS}, "contract": out["contract"], "strategy": strategy,
               "params": params, "input_ref": list(cache_key) if isinstance(cache_key, tuple) else cache_key,
               "inputs": inputs, "input_hash": ihash, **{k: out.get(k) for k in keep},
               "output_hash": RL.output_hash(out)}
        if rl.get("store_output") == "full":
            body = json.dumps(_jsonable(out), default=str)
            cap = int(rl.get("max_full_output_kb") or RL.DEFAULTS["max_full_output_kb"]) * 1024
            rec["output"] = _jsonable(out) if len(body) <= cap else None
            rec["output_truncated"] = len(body) > cap
        self.runlog.record(rl, rec)

    def _envelope(self, mid, m, res, strategy=None, chash=None, latency_ms=None, n=None, min_n=None) -> dict:
        """RES-001: one shape for every outcome.  Non-OK -> only status / reason / error / note (no numbers)."""
        ok = res.get("status") == "OK"
        body = res if ok else {k: res[k] for k in _NON_OK_KEYS if k in res}
        if m is not None and chash is None:
            chash = self.model_config_hash(mid, strategy)
        hf = m["headline_field"] if m else None
        return {**body, "contract": OUTPUT_CONTRACT, "model_id": mid,
                "model_version": m["version"] if m else None, "code_hash": R.code_hash(mid) if m else None,
                "config_hash": chash,
                "mode": self.cfg["models"][mid]["mode"] if m else None, "latency_ms": latency_ms,
                "headline_field": hf, "headline": _headline(res, hf) if (ok and hf) else None,
                "sample_size": n, "minimum_sample_size": min_n if min_n is not None else (
                    m["minimum_sample_size"] if m else None)}

    def test(self, mid, seed: int = 11) -> dict:
        """Model test screen: run on deterministic synthetic data (documented generator), never on live orders."""
        import numpy as np
        rng = np.random.default_rng(seed)
        n = 800
        x = np.cumsum(rng.normal(0, 1, n)) + 100
        y = 0.5 * x + rng.normal(0, 1, n) + 10
        rets = rng.normal(0, 0.01, n)
        prices = 100 * np.exp(np.cumsum(rets))
        inputs = {"SM05": (y, x), "SM07": (x[1:] - x[:-1], y[1:] - y[:-1]), "SM08": (x, y), "SM09": (rets[:-1], rets[1:]),
                  "SM10": (y, x), "SM14": (rets,), "SM15": (rng.normal(0, 1, (200, 4)),),
                  "SM16": (rng.normal(0, 1, (200, 4)),), "SM17": (rets[1:], rets[:-1] * 0.5 + rng.normal(0, .01, n - 1)),
                  "SM18": (prices,), "SM19": (rets > 0, np.roll(rets, 1) > 0), "SM20": (12, 20, 0.5),
                  "SM21": (12, 20), "SM24": ({f"C{i}": float(v) for i, v in enumerate(rets[:30])},),
                  "SM26": (rets[:200],), "SM31": (rets,), "SM33": (np.r_[rng.normal(0, 1, 100), rng.normal(3, 1, 50)],),
                  "SM34": (np.zeros(3), rng.normal(0, 1, (100, 3))), "SM35": ([0.5, 0.5], [[0.04, 0.01], [0.01, 0.09]]),
                  "SM12": (_ar1(rng, n, 0.9),), "SM11": (_ar1(rng, n, 0.5),),
                  "SM22": (rng.uniform(0, 100, n), (rng.random(n) < np.linspace(0.2, 0.8, n)[np.argsort(np.argsort(
                      rng.uniform(0, 100, n)))]).astype(float)),
                  "SM25": (rng.normal(0.5, 5, 200),), "SM27": (_garch_sim(rng, 1000),),
                  "SM28": (np.abs(np.r_[rng.normal(0, .5, 200), rng.normal(0, 3, 200)]),),
                  "SM29": (rng.normal(0, 1, (400, 2)),), "SM30": (rets[1:], rets[:-1]),
                  "SM32": (rng.normal(0, 1, (200, 10)),)}
        inputs["SM23"] = inputs["SM22"]
        args = inputs.get(mid, (x,))
        return {"model_id": mid, "data": "sentetik (seed %d, n=%d) - canlı emir yok" % (seed, n),
                "result": _jsonable(self.run(mid, *args, force=True, source="test"))}


def _garch_sim(rng, n, w=1e-5, a=0.1, b=0.85):
    import numpy as np
    r, s2 = np.empty(n), w / (1 - a - b)
    for t in range(n):
        r[t] = rng.normal() * s2 ** 0.5
        s2 = w + a * r[t] ** 2 + b * s2
    return r


def _ar1(rng, n, phi):
    out = [0.0]
    for _ in range(n - 1):
        out.append(phi * out[-1] + rng.normal())
    import numpy as np
    return np.array(out)


def _call_params(mid, params) -> dict:
    """Map registry params to the core function's keyword names."""
    p = dict(params)
    if mid == "SM14":
        p = {"lam": p.get("lambda", 0.94)}
    if mid in ("SM05", "SM07", "SM08", "SM15", "SM16", "SM17", "SM10"):
        p.pop("window", None)                     # the caller passes the windowed data
    if mid == "SM18":
        p = {"window": int(p.get("window", 96)), "trend_r2": p.get("trend_r2", 0.3)}
    if mid == "SM20":
        p = {"prior_strength": p.get("prior_strength", 20)}
    if mid == "SM26":
        p = {"n_boot": int(p.get("n_boot", 2000)), "block": int(p.get("block", 5))}
    if mid == "SM31":
        p = {"n_trials": int(p.get("n_trials", 10))}
    if mid in ("SM01", "SM02", "SM03", "SM04", "SM06", "SM13"):
        p = {"window": int(p.get("window", 96))}
    if mid in ("SM09",):
        p = {"max_lag": int(p.get("max_lag", 10))}
    if mid in ("SM10", "SM11"):
        p = {"lags": int(p.get("lags", 1))}
    if mid in ("SM22", "SM23", "SM25", "SM27", "SM28", "SM29", "SM30", "SM32"):
        dflt = {k: v[0] for k, v in R.BY_ID[mid]["params"].items()}
        p = {k: (int(p[k]) if isinstance(dflt.get(k), int) else p[k]) for k in p if k in dflt}
    return p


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
    return o
