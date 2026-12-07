"""Per-strategy settings, persisted as JSON (atomic write).  The Strategy Agent reads them at
every closed bar: changes take effect from the NEXT closed bar of that strategy and never
touch an open position (stops / targets stay with Risk and Execution)."""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import threading
import time
from zoneinfo import ZoneInfo

from .strategies import CLASSES, ORDER, VERSION
from .tf import TF_LABEL

log = logging.getLogger("memobot.settings")
HISTORY_FILE = "strategy_settings_history.jsonl"
HISTORY_SCHEMA = "settings_history-1"
_KIND_OF = {"params": "PARAMS", "timeframe": "TIMEFRAME", "hours": "HOURS", "opt_filters": "FILTERS",
            "symbols": "SYMBOLS", "active": "ACTIVE"}


def _flat(prefix, v, out):
    if isinstance(v, dict) and v:
        for k in sorted(v):
            _flat(f"{prefix}.{k}" if prefix else str(k), v[k], out)
    else:
        out[prefix] = v


def diff_entries(old: dict, new: dict) -> list[dict]:
    """[{field, old, new}] between two strategy entries (dotted paths for params / hours / opt_filters)."""
    out = []
    for top in ("active", "symbols", "timeframe", "hours", "params", "opt_filters"):
        a, b = {}, {}
        _flat(top, (old or {}).get(top), a)
        _flat(top, (new or {}).get(top), b)
        for f in sorted(set(a) | set(b)):
            if a.get(f, "<yok>") != b.get(f, "<yok>"):
                out.append({"field": f, "old": a.get(f), "new": b.get(f)})
    return out


def record_hash(rec: dict) -> str:
    body = {k: v for k, v in rec.items() if k != "record_hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def verify_chain(records: list[dict]) -> dict:
    """Read-only integrity check of a (possibly filtered-out) full history: every record_hash recomputes and every
    prev_record_hash equals the previous record's hash.  Nothing is corrected."""
    prev, bad = None, []
    for i, r in enumerate(records):
        if record_hash(r) != r.get("record_hash") or r.get("prev_record_hash") != prev:
            bad.append(i)
        prev = r.get("record_hash")
    return {"ok": not bad, "n": len(records), "broken_at": bad}

TRADING_SYMBOLS = ("BTCUSDT", "ETHUSDT")        # core (always available)
SYMBOL_RE = re.compile(r"^[A-Z0-9]{2,20}USDT$")
HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def default_entry(sid, symbols):
    c = CLASSES[sid]
    # strategies 11-15 are research candidates: OFF until the user enables each one
    return {"active": not c.research, "symbols": list(symbols), "timeframe": c.default_tf,
            "hours": {"mode": "24_7", "timezone": "Europe/Istanbul", "days": [0, 1, 2, 3, 4, 5, 6],
                      "start": "00:00", "end": "23:59"},
            "params": {k: v["default"] for k, v in c.PARAMS.items()}}


def validate(sid, e, symbols, extra=None, keep=()) -> list[str]:
    """symbols: core symbols; extra: verified top-100 symbols (None = list not available);
    keep: symbols already saved (a coin that left the top-100 may stay selected - flagged)."""
    c = CLASSES[sid]
    err = []
    if not isinstance(e.get("active"), bool):
        err.append("active true/false olmalı")
    elif e["active"] and not c.available:
        err.append(f"{c.name} etkinleştirilemez: {c.unavailable_reason}")
    syms = e.get("symbols")
    allowed = set(symbols) | set(extra or ()) | set(keep)
    if not isinstance(syms, list) or len(set(syms)) != len(syms) or \
            any(not isinstance(s, str) or not SYMBOL_RE.match(s) for s in syms):
        err.append("semboller benzersiz ve ...USDT biçiminde olmalı")
    elif any(s not in allowed for s in syms):
        bad = [s for s in syms if s not in allowed]
        if extra is None:
            err.append(f"ilk 100 listesi doğrulanamadı; şimdilik yalnızca {list(symbols)} seçilebilir (geçersiz: {bad})")
        else:
            err.append(f"yalnızca BTC/ETH ve doğrulanmış ilk 100 vadeli coin seçilebilir (geçersiz: {bad})")
    if e.get("timeframe") not in c.tfs:
        err.append(f"mum aralığı {list(c.tfs)} içinden olmalı")
    h = e.get("hours") or {}
    if h.get("mode") not in ("24_7", "CUSTOM"):
        err.append("çalışma saati modu 24_7 veya CUSTOM olmalı")
    try:
        ZoneInfo(str(h.get("timezone")))
    except Exception:
        err.append("geçersiz zaman dilimi")
    if h.get("mode") == "CUSTOM":
        d = h.get("days")
        if not isinstance(d, list) or not d or any(x not in range(7) for x in d):
            err.append("en az bir gün seçilmeli (0=Pzt … 6=Paz)")
        if not HHMM.match(str(h.get("start", ""))) or not HHMM.match(str(h.get("end", ""))):
            err.append("saat SS:DD biçiminde olmalı")
        elif h.get("start") == h.get("end"):
            err.append("başlangıç ve bitiş saati aynı olamaz")
    p = e.get("params") or {}
    for k, m in c.PARAMS.items():
        v = p.get(k)
        if m["type"] == "bool":
            if not isinstance(v, bool):
                err.append(f"{m['label']}: true/false olmalı")
        elif m["type"] == "choice":
            if v not in m["choices"]:
                err.append(f"{m['label']}: {m['choices']} içinden olmalı")
        else:
            if isinstance(v, bool) or not isinstance(v, (int, float)):
                err.append(f"{m['label']}: sayı olmalı")
                continue
            if m["type"] == "int" and int(v) != v:
                err.append(f"{m['label']}: tam sayı olmalı")
            if (m["min"] is not None and v < m["min"]) or (m["max"] is not None and v > m["max"]):
                err.append(f"{m['label']}: {m['min']} – {m['max']} aralığında olmalı")
    extra = set(p) - set(c.PARAMS)
    if extra:
        err.append(f"bilinmeyen parametre: {sorted(extra)}")
    from . import optfilters as OF                 # OPT-003 D: optional entry filters (default OFF)
    err += OF.validate(e.get("opt_filters"), bar_driven=getattr(c, "bar_driven", True))
    return err


def in_hours(hours, t_ms) -> bool:
    """Evaluation time (bar close) inside the configured working hours, in the given time zone."""
    if (hours or {}).get("mode", "24_7") == "24_7":
        return True
    from datetime import datetime, timezone
    dt = datetime.fromtimestamp(t_ms / 1000, tz=timezone.utc).astimezone(ZoneInfo(hours["timezone"]))
    hm = dt.strftime("%H:%M")
    s, e = hours["start"], hours["end"]
    if s < e:
        return dt.weekday() in hours["days"] and s <= hm <= e
    # overnight window (e.g. 22:00-06:00): the part after midnight belongs to the previous day
    if hm >= s:
        return dt.weekday() in hours["days"]
    return hm <= e and (dt.weekday() - 1) % 7 in hours["days"]


class SettingsStore:
    def __init__(self, path=None, symbols=TRADING_SYMBOLS, universe=None, extra_symbols=None):
        """universe: callable -> set of verified top-100 symbols (or None when not verified);
        extra_symbols: fixed extra list (backtests)."""
        core = tuple(s for s in symbols if s in TRADING_SYMBOLS)
        self.path, self.symbols = path, core or tuple(s for s in symbols if SYMBOL_RE.match(str(s)))
        self.universe = universe
        self.extra_symbols = set(extra_symbols or ()) | {s for s in symbols if s not in self.symbols}
        self.listeners = []
        self._lock = threading.Lock()
        self.version = 0
        self.updated_at_ms = None
        self.data = {sid: default_entry(sid, self.symbols) for sid in ORDER}
        self.load_error = None
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as fh:
                    raw = json.load(fh)
                for sid, e in (raw.get("strategies") or {}).items():
                    if sid not in CLASSES:
                        continue
                    m = copy.deepcopy(self.data[sid])
                    m.update({k: v for k, v in e.items() if k in ("active", "symbols", "timeframe", "hours", "opt_filters")})
                    m["params"].update({k: v for k, v in (e.get("params") or {}).items() if k in CLASSES[sid].PARAMS})
                    # saved coins are kept even if the top-100 list is not loaded yet / changed
                    if not validate(sid, m, self.symbols, keep=[x for x in m.get("symbols") or []
                                                                 if isinstance(x, str)]):
                        self.data[sid] = m
                    else:
                        self.load_error = f"{sid}: kayıtlı ayar geçersiz, varsayılan kullanıldı"
                self.version = int(raw.get("version", 0))
                self.updated_at_ms = raw.get("updated_at_ms")
            except (OSError, ValueError) as ex:
                self.load_error = f"ayar dosyası okunamadı: {ex}"
        # OPT-004 T27: append-only, hash-chained change history next to the settings file (never blocks a save)
        self.history_path = os.path.join(os.path.dirname(os.path.abspath(path)), HISTORY_FILE) if path else None
        self._last_hash = None
        self._baseline_missing()

    # ------------------------------------------------------------------ change history (T27)
    def _read_history(self) -> list[dict]:
        if not self.history_path or not os.path.exists(self.history_path):
            return []
        out = []
        try:
            with open(self.history_path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        r = json.loads(line)
                    except ValueError:
                        log.warning("strateji ayar geçmişi: okunamayan satır atlandı")
                        continue
                    if isinstance(r, dict):
                        out.append(r)
        except OSError as ex:
            log.warning("strateji ayar geçmişi okunamadı: %s", ex)
        return out

    def history(self, sid=None, limit=None) -> list[dict]:
        """Records in file order (oldest first); optional strategy filter and `limit` = the last N."""
        recs = [r for r in self._read_history() if sid is None or r.get("sid") == sid]
        return recs[-limit:] if limit else recs

    def verify_history(self) -> dict:
        return verify_chain(self._read_history())

    def _cfg_hash(self, entry) -> str | None:
        try:
            from coordinator.scoring import config_version
            return config_version(entry) if entry else None
        except Exception:                                    # noqa: BLE001
            return None

    def _append_history(self, recs: list[dict]):
        """Chain + append.  A write error is logged only: the settings save has already succeeded."""
        if not self.history_path or not recs:
            return
        try:
            if self._last_hash is None:
                rs = self._read_history()
                self._last_hash = rs[-1].get("record_hash") if rs else None
            lines = []
            for r in recs:
                r = {**r, "prev_record_hash": self._last_hash}
                r["record_hash"] = record_hash(r)
                self._last_hash = r["record_hash"]
                lines.append(json.dumps(r, ensure_ascii=False, sort_keys=True, default=str))
            with open(self.history_path, "a", encoding="utf-8") as fh:
                fh.write("\n".join(lines) + "\n")
        except Exception as ex:                              # noqa: BLE001 - history never breaks a settings save
            self._last_hash = None
            log.warning("strateji ayar geçmişi yazılamadı: %s", ex)

    def _rec(self, sid, kind, old, new, changes=None, **extra) -> dict:
        return {"schema": HISTORY_SCHEMA, "at_ms": int(time.time() * 1000), "sid": sid, "settings_version": self.version,
                "kind": kind, "old_config_hash": self._cfg_hash(old), "new_config_hash": self._cfg_hash(new),
                "code_version": VERSION.get(sid), "changes": changes or [], **extra}

    def _baseline_missing(self):
        try:
            if not self.history_path:
                return
            have = {r.get("sid") for r in self._read_history()}
            recs = [self._rec(sid, "BASELINE", None, e, [], prior_history="UNKNOWN", config=copy.deepcopy(e))
                    for sid, e in self.data.items() if sid not in have]
            self._append_history(recs)
        except Exception as ex:                              # noqa: BLE001
            log.warning("strateji ayar geçmişi başlangıç kaydı yazılamadı: %s", ex)

    @staticmethod
    def _kind(changes) -> str:
        ks = {_KIND_OF.get(c["field"].split(".", 1)[0]) for c in changes}
        return ks.pop() if len(ks) == 1 else "MULTI"

    def extra(self):
        """Verified symbols beyond the core (None when the top-100 list is not verified)."""
        u = self.universe() if self.universe is not None else None
        if u is None and not self.extra_symbols:
            return None
        return set(u or ()) | self.extra_symbols

    def selected(self, active_only=True) -> set:
        """Union of the symbols selected by (active) strategies."""
        with self._lock:
            return {s for e in self.data.values() if e["active"] or not active_only for s in e["symbols"]}

    def _changed(self):
        for fn in list(self.listeners):
            try:
                fn()
            except Exception:                       # noqa: BLE001 - a listener never breaks a save
                pass

    def get(self, sid):
        with self._lock:
            return copy.deepcopy(self.data[sid])

    def all(self):
        with self._lock:
            return copy.deepcopy(self.data)

    def timeframe(self, sid) -> str:
        """Yalnızca zaman dilimi (değişmez str): her mumda tüm girdiyi derin kopyalamadan."""
        with self._lock:
            return self.data[sid]["timeframe"]

    def _save(self):
        if not self.path:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"version": self.version, "updated_at_ms": self.updated_at_ms, "strategies": self.data}, fh,
                      ensure_ascii=False, indent=1)
        os.replace(tmp, self.path)

    def update(self, sid, patch: dict):
        """Returns (ok, errors, entry).  Nothing is written when validation fails."""
        if sid not in CLASSES:
            return False, ["bilinmeyen strateji"], None
        with self._lock:
            m = copy.deepcopy(self.data[sid])
            for k in ("active", "symbols", "timeframe", "hours"):
                if k in patch:
                    m[k] = patch[k]
            if "params" in patch:
                if not isinstance(patch["params"], dict):
                    return False, ["params bir nesne olmalı"], None
                m["params"].update(patch["params"])
            if "opt_filters" in patch:                # OPT-003 D: merged per filter, never replaces the others
                if not isinstance(patch["opt_filters"], dict):
                    return False, ["opt_filters bir nesne olmalı"], None
                of = copy.deepcopy(m.get("opt_filters") or {})
                for fid, v in patch["opt_filters"].items():
                    of[fid] = {**(of.get(fid) or {}), **v} if isinstance(v, dict) else v
                m["opt_filters"] = of
            err = validate(sid, m, self.symbols, self.extra(), keep=self.data[sid]["symbols"])
            if err:
                return False, err, None
            old = self.data[sid]
            self.data[sid] = m
            self.version += 1
            self.updated_at_ms = int(time.time() * 1000)
            self._save()
            out = copy.deepcopy(m)
            ch = diff_entries(old, m)
            if ch:
                self._append_history([self._rec(sid, self._kind(ch), old, m, ch)])
        self._changed()
        return True, [], out

    def set_active_all(self, active: bool):
        """'Hepsini aktif et' never turns on a research strategy (11-15): each is enabled on its own.
        'Hepsini durdur' stops all."""
        with self._lock:
            before = {}
            for sid in self.data:
                if active and CLASSES[sid].research:
                    continue
                before[sid] = copy.deepcopy(self.data[sid])
                self.data[sid]["active"] = bool(active)
            self.version += 1
            self.updated_at_ms = int(time.time() * 1000)
            self._save()
            recs = []
            for sid, old in before.items():
                ch = diff_entries(old, self.data[sid])
                if ch:
                    recs.append(self._rec(sid, "BULK", old, self.data[sid], ch))
            self._append_history(recs)
        self._changed()


def describe(sid):
    c = CLASSES[sid]
    meth = c.methodology or ([{"timeframe": c.default_tf, "role": "strateji mum aralığı (seçilebilir)"}] +
                             ([{"timeframe": c.htf, "role": "üst zaman dilimi filtresi (sabit)"}] if c.htf else []))
    return {"strategy_id": sid, "number": ORDER.index(sid) + 1, "name": c.name, "description": c.desc,
            "rules": c.rules, "default_timeframe": c.default_tf, "timeframes": [{"value": t, "label": TF_LABEL[t]} for t in c.tfs],
            "higher_timeframe_filter": c.htf, "params": c.PARAMS, "data_needs": c.data_needs,
            "research": c.research, "available": c.available, "unavailable_reason": c.unavailable_reason,
            "methodology_timeframes": meth, "timeframe_fixed": len(c.tfs) == 1,
            "version": getattr(c, "version", None) or "1.0.0", "opt_filters": _optf(sid)}


def _optf(sid):
    from . import optfilters as OF
    d = OF.describe()
    return {"version": d["version"], "catalog": d["catalog"], "suggested": d["suggested"].get(sid, []), "note": d["note"],
            "available": bool(getattr(CLASSES[sid], "bar_driven", True)), "defaults": OF.defaults(),
            "modifiers": list(OF.MODIFIERS), "ui_presets": {"htf_trend.htf_minutes": sorted(OF.HTF_TF_LABEL)}}
