"""Coordinator conflict policy.  Defaults come from config.yaml (`coordinator.policy`); the UI can
change them, persisted with a version in data/coordinator_policy.json (atomic write).  An invalid
policy never produces automatic decisions (fail closed)."""
from __future__ import annotations

import copy
import json
import os
import threading
import time

POSITION_POLICIES = ("HOLD_EXISTING", "SCORE_BASED_REPLACE")
# ALLOW_OPPOSING_ALLOCATIONS is intentionally absent: the paper execution model holds one position
# per symbol, so opposing allocations cannot be accounted for reliably (spec: do not offer it).
FIELDS = {
    "position_policy": "Açık pozisyonda karşıt sinyal politikası",
    "min_score_margin": "Pozisyon yokken karşıt sinyallerde asgari puan farkı",
    "replace_score_margin": "SCORE_BASED_REPLACE: challenger puan üstünlüğü",
    "replace_confirm_bars": "SCORE_BASED_REPLACE: ardışık kapanmış mum onayı (challenger'ın mum aralığında)",
    "replace_cooldown_minutes": "SCORE_BASED_REPLACE: bekleme süresi (dakika)",
    "replace_allowed_in_live": "SCORE_BASED_REPLACE LIVE modda da uygulansın",
    "allow_same_direction_add": "Aynı yöne pozisyon ekleme",
    "max_adds_per_position": "Pozisyon başına en fazla ekleme",
    "unrated_single_signal": "Çakışmasız tek sinyal UNRATED stratejiden geldiğinde",
    "min_score_to_open": "Yeni pozisyon için asgari puan (boş = kullanılmaz)",
    "signal_max_age_ms": "Sinyalin mum kapanışından sonra en fazla yaşı (ms)",
}


def validate(p: dict) -> list[str]:
    e = []
    if p.get("position_policy") not in POSITION_POLICIES:
        e.append(f"position_policy {list(POSITION_POLICIES)} içinden olmalı")
    for k, lo, hi in (("min_score_margin", 0, 100), ("replace_score_margin", 0, 100)):
        v = p.get(k)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            e.append(f"{k}: {lo}–{hi} aralığında sayı olmalı")
    for k, lo, hi in (("replace_confirm_bars", 1, 20), ("replace_cooldown_minutes", 0, 10080),
                      ("max_adds_per_position", 0, 5), ("signal_max_age_ms", 1000, 900_000)):
        v = p.get(k)
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            e.append(f"{k}: {lo}–{hi} aralığında tam sayı olmalı")
    for k in ("replace_allowed_in_live", "allow_same_direction_add"):
        if not isinstance(p.get(k), bool):
            e.append(f"{k}: true/false olmalı")
    if p.get("allow_same_direction_add") is True:
        e.append("allow_same_direction_add: yürütme modeli sembol başına tek pozisyon tutar; pozisyona ekleme "
                 "desteklenmiyor, açılamaz")
    if p.get("unrated_single_signal") not in ("ALLOW", "BLOCK"):
        e.append("unrated_single_signal ALLOW veya BLOCK olmalı")
    v = p.get("min_score_to_open")
    if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 <= v <= 100):
        e.append("min_score_to_open boş veya 0–100 olmalı")
    extra = set(p) - set(FIELDS)
    if extra:
        e.append(f"bilinmeyen alan: {sorted(extra)}")
    return e


class PolicyStore:
    def __init__(self, defaults: dict, path: str | None):
        self.path = path
        self._lock = threading.Lock()
        self.defaults = {k: defaults.get(k) for k in FIELDS}
        self.data = copy.deepcopy(self.defaults)
        self.version, self.updated_at_ms, self.load_error = 1, None, None
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as fh:
                    raw = json.load(fh)
                cand = {**self.data, **{k: v for k, v in (raw.get("policy") or {}).items() if k in FIELDS}}
                err = validate(cand)
                if err:
                    self.load_error = "kayıtlı politika geçersiz: " + "; ".join(err)
                else:
                    self.data = cand
                    self.version = int(raw.get("version", 1))
                    self.updated_at_ms = raw.get("updated_at_ms")
            except (OSError, ValueError) as ex:
                self.load_error = f"politika dosyası okunamadı: {ex}"

    def problems(self):
        return validate(self.data) + ([self.load_error] if self.load_error else [])

    def get(self):
        with self._lock:
            return copy.deepcopy(self.data)

    def update(self, patch: dict):
        if not isinstance(patch, dict):
            return False, ["JSON nesnesi bekleniyor"], None
        with self._lock:
            new = {**self.data, **patch}
            err = validate(new)
            if err:
                return False, err, None
            self.data = new
            self.version += 1
            self.updated_at_ms = int(time.time() * 1000)
            self.load_error = None
            if self.path:
                tmp = self.path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump({"version": self.version, "updated_at_ms": self.updated_at_ms, "policy": self.data}, fh,
                              ensure_ascii=False, indent=1)
                os.replace(tmp, self.path)
            return True, [], copy.deepcopy(self.data)
