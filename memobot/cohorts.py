"""OPT-004 T27 - strategy config cohorts (READ ONLY, pure functions).

A cohort is the set of closed / open ledger cycles of ONE strategy that ran under the same
(strategy_id, code_version, config_hash, market).  Trailing is NOT part of the key (K2): it is an attribute of the
cohort and a MIXED_TRAILING / MIXED_MODELS warning is raised when it differs inside one cohort.

Nothing here writes or corrects a record.  Missing data is never invented:
    provenance  FROZEN     config frozen on the trade at entry (entry_snapshot.strategy_config)
                RECOVERED  no frozen config, but a version key "<code>+<hash>" exists (ledger / own decision snapshot)
                LEGACY     some version text exists but no config hash -> cannot be attributed to one config
                UNKNOWN    nothing recorded
    hash_check  VERIFIED     the stored config_hash was recomputed from the frozen fields and matches
                UNVERIFIABLE the fields needed to recompute are not recorded (reason given)
                MISMATCH     recompute / version key disagree; the record is NOT corrected
Metrics reuse reports.daily.perf_metrics (net-complete cycles only) - incomplete cost data is counted, never zeroed.
"""
from __future__ import annotations

import json
import re
from collections import Counter

SCHEMA = "T27.v1"
MIN_SAMPLE = 20
DEFAULT_MARKET = "BINANCE_USDM_PERP"
HASH_RE = re.compile(r"^[0-9a-f]{12}$")
PROV_ORDER = ("FROZEN", "RECOVERED", "LEGACY", "UNKNOWN")
RELIABLE = ("FROZEN", "RECOVERED")
NOT_RECORDED = "NOT_RECORDED"
MIXED_TITLE = "Tüm config'ler (karışık)"
MIXED_NOTE = "karışık config, aktif config performansı değildir"


# ------------------------------------------------------------------------------------------------ provenance
def parse_version_key(v):
    """'<code>+<hash12>' -> (code, hash) ; anything else -> (None, None)."""
    if not isinstance(v, str) or "+" not in v:
        return None, None
    code, h = v.rsplit("+", 1)
    return (code or None, h) if HASH_RE.match(h) else (None, None)


def _attr(*vals):
    for v in vals:
        if v not in (None, "", {}, []):
            return v if isinstance(v, str) else json.dumps(v, sort_keys=True, default=str)
    return NOT_RECORDED


def _verify(c, cfg) -> tuple[str, str | None]:
    """(hash_check, reason).  Recompute coordinator.scoring.config_version from the frozen fields."""
    stored = cfg.get("config_hash")
    _, vh = parse_version_key(c.get("strategy_version"))
    if vh and vh != stored:
        return "MISMATCH", "VERSION_KEY_DIFFERS_FROM_FROZEN_CONFIG_HASH"
    tf, params, hours = cfg.get("timeframe"), cfg.get("params"), cfg.get("hours")
    if tf is None or not isinstance(params, dict) or not isinstance(hours, dict):
        return "UNVERIFIABLE", "CONFIG_FIELDS_NOT_RECORDED"
    try:
        from coordinator.scoring import config_version
        h = config_version({"timeframe": tf, "params": params, "hours": hours})
    except Exception:                                            # noqa: BLE001
        return "UNVERIFIABLE", "HASH_FUNCTION_UNAVAILABLE"
    if cfg.get("snapshot_schema") == "cfg-2":
        if cfg.get("opt_filters_enabled"):
            return "UNVERIFIABLE", "OPT_FILTER_PARAMS_NOT_RECORDED"
        return ("VERIFIED", None) if h == stored else ("MISMATCH", "HASH_RECOMPUTE_DIFFERS")
    # cfg-1 snapshots did not record which optional filters were ON: a match proves the hash, a difference proves nothing
    return ("VERIFIED", None) if h == stored else ("UNVERIFIABLE", "OPT_FILTERS_NOT_RECORDED_IN_CFG1")


def cohort_of(c: dict, recovered: dict | None = None) -> dict:
    """Cohort identity of ONE ledger cycle.  `recovered` = strategy_perf.recover_from_decision(...) result (optional)."""
    snap = c.get("entry_snapshot") or {}
    cfg = snap.get("strategy_config") or {}
    rec = recovered if recovered is not None else c.get("_recovered")
    sid = c.get("strategy_id")
    market = cfg.get("market") or DEFAULT_MARKET
    base = {"strategy_id": sid, "market": market, "timeframe": cfg.get("timeframe"), "params": cfg.get("params"),
            "hours": cfg.get("hours"), "opt_filters_enabled": cfg.get("opt_filters_enabled"),
            "trailing": _attr(snap.get("trailing"), cfg.get("trailing"), c.get("trailing_method")),
            "models": _attr(snap.get("model_versions"), cfg.get("model_versions"))}
    ver = c.get("strategy_version") or (rec or {}).get("strategy_version")
    vcode, vhash = parse_version_key(ver)
    if cfg.get("config_hash"):
        chk, why = _verify(c, cfg)
        code = cfg.get("code_version") or vcode or "UNKNOWN"
        prov, h, src = "FROZEN", cfg["config_hash"], "entry_snapshot.strategy_config"
    elif vhash:
        prov, h, code, chk, why = "RECOVERED", vhash, vcode, "UNVERIFIABLE", "NO_FROZEN_CONFIG_FIELDS"
        src = "karar kaydı" if (rec and not c.get("strategy_version")) else "strategy_version"
        base["timeframe"] = base["timeframe"] or (rec or {}).get("timeframe")
    elif ver or (rec or {}).get("timeframe"):
        prov, h, code, chk, why = "LEGACY", "LEGACY", (ver if isinstance(ver, str) and ver else "UNKNOWN"), \
            "UNVERIFIABLE", "NO_CONFIG_HASH_RECORDED"
        src = "yalnız sürüm metni / mum aralığı"
        base["timeframe"] = base["timeframe"] or (rec or {}).get("timeframe")
    else:
        prov, h, code, chk, why, src = "UNKNOWN", "UNKNOWN", "UNKNOWN", "UNVERIFIABLE", "NOTHING_RECORDED", None
    return {**base, "code_version": code, "config_hash": h, "provenance": prov, "provenance_source": src,
            "hash_check": chk, "hash_check_reason": why, "key": f"{sid}|{code}|{h}|{market}"}


def _worst(vals, order):
    got = [v for v in vals if v in order]
    return max(got, key=order.index) if got else None


def summarize_checks(cos: list[dict]) -> dict:
    """Group-level provenance (weakest wins) and hash check (MISMATCH > UNVERIFIABLE > VERIFIED)."""
    return {"provenance": _worst([x["provenance"] for x in cos], PROV_ORDER),
            "hash_check": _worst([x["hash_check"] for x in cos], ("VERIFIED", "UNVERIFIABLE", "MISMATCH"))}


def active_label(is_current: bool, provenance, hash_check) -> bool:
    """'Aktif config' label: only for the current config with a trustworthy provenance and no hash mismatch."""
    return bool(is_current and provenance in RELIABLE and hash_check != "MISMATCH")


# ------------------------------------------------------------------------------------------------ metrics
def _avg(xs):
    return (sum(xs) / len(xs)) if xs else None


def _mfe_mae(rows, excursions):
    closed = [c for c in rows if c.get("status") == "CLOSED"]
    if excursions is None:
        return {"status": "UNRATED", "reason": "MFE_REQUIRES_CANDLES", "mfe_r": None, "mae_r": None, "n": 0}
    got = [excursions[c.get("cycle_id")] for c in closed if isinstance(excursions.get(c.get("cycle_id")), dict)
           and excursions[c.get("cycle_id")].get("mfe_r") is not None and excursions[c.get("cycle_id")].get("mae_r") is not None]
    if not got:
        return {"status": "UNRATED", "reason": "NO_EXCURSION_FOR_CYCLES", "mfe_r": None, "mae_r": None, "n": 0}
    return {"status": "OK" if len(got) == len(closed) else "PARTIAL", "reason": None if len(got) == len(closed)
            else "EXCURSION_MISSING_FOR_SOME_CYCLES", "n": len(got), "missing_n": len(closed) - len(got),
            "mfe_r": _avg([g["mfe_r"] for g in got]), "mae_r": _avg([g["mae_r"] for g in got])}


def cohort_metrics(rows: list[dict], excursions: dict | None = None, min_sample: int = MIN_SAMPLE) -> dict:
    """Metrics of one set of cycles.  excursions: {cycle_id: {mfe_r, mae_r}} - when None MFE/MAE are UNRATED."""
    from reports.daily import perf_metrics
    pm = perf_metrics(rows)
    closed = [c for c in rows if c.get("status") == "CLOSED"]
    ok = [c for c in closed if c.get("reconciliation") == "COMPLETE" and c.get("net_pnl_usdt") is not None]

    def cost(k):
        v = [c[k] for c in ok if c.get(k) is not None]
        return (sum(v) if v else None), len(v)
    com, com_n = cost("signed_commission_usdt")
    fun, fun_n = cost("funding_net_usdt")
    durs = [(c["closed_ms"] - c["opened_ms"]) / 60000 for c in closed if c.get("closed_ms") and c.get("opened_ms")]
    n = len(closed)
    decided = pm["wins"] + pm["losses"] + pm["breakeven"]
    return {"n": n, "open_n": sum(1 for c in rows if c.get("status") == "OPEN"), "net_complete_n": pm["net_complete_n"],
            "net_incomplete_n": pm["net_incomplete_n"], "scoreable": pm["scoreable"],
            "net_pnl_usdt": pm["net_pnl_usdt"], "win_rate": (pm["wins"] / decided) if decided else None,
            "wins": pm["wins"], "losses": pm["losses"], "breakeven": pm["breakeven"],
            "profit_factor": pm["profit_factor"], "expectancy_usdt": pm["expectancy_usdt"], "expectancy_r": pm["expectancy_r"],
            "max_drawdown_usdt": pm["max_drawdown_usdt"], "commission_usdt": com, "commission_missing_n": n - com_n,
            "funding_usdt": fun, "funding_missing_n": n - fun_n, "avg_duration_min": _avg(durs),
            "duration_missing_n": n - len(durs), "mfe_mae": _mfe_mae(rows, excursions),
            "status": "INSUFFICIENT_SAMPLE" if n < min_sample else "OK",
            "sample": {"n": n, "required": min_sample, "remaining": max(0, min_sample - n)},
            "notes": ["eksik maliyet sıfır sayılmadı: net PnL yalnız maliyeti tam (COMPLETE) işlemlerden"]
            if pm["net_incomplete_n"] else []}


# ------------------------------------------------------------------------------------------------ cohorts
def _in_range(c, from_ms, to_ms) -> bool:
    t = c.get("closed_ms") if c.get("status") == "CLOSED" else c.get("opened_ms")
    return not ((from_ms and (t or 0) < from_ms) or (to_ms and (t or 0) > to_ms))


def build_cohorts(cycles: list[dict], sid: str, current: dict | None = None, recover=None, from_ms=None, to_ms=None,
                  configs=None, excursions: dict | None = None, min_sample: int = MIN_SAMPLE) -> dict:
    """Cohorts of ONE strategy.  current = {"strategy_version": "<code>+<hash>"} (or code_version + config_hash) of the
    live settings.  recover(cycle) -> decision snapshot (optional, only for cycles without a frozen config).
    configs: iterable of config hashes to keep (the mixed total is then over the selected cohorts only)."""
    from . import strategy_perf as SP
    cur = dict(current or {})
    if cur.get("strategy_version") and not cur.get("config_hash"):
        cur["code_version"], cur["config_hash"] = parse_version_key(cur["strategy_version"])
    want = set(configs or ())
    groups: dict[str, list] = {}
    meta: dict[str, list] = {}
    for c in cycles:
        if c.get("origin") != "BOT" or c.get("strategy_id") != sid or not _in_range(c, from_ms, to_ms):
            continue
        rec = None
        if recover is not None and not (c.get("entry_snapshot") or {}).get("strategy_config"):
            try:
                rec = SP.recover_from_decision(c, recover(c))
            except Exception:                                    # noqa: BLE001 - a read error leaves it unknown
                rec = None
        co = cohort_of(c, rec)
        if want and co["config_hash"] not in want:
            continue
        groups.setdefault(co["key"], []).append(c)
        meta.setdefault(co["key"], []).append(co)
    out = []
    for key, rows in groups.items():
        cos = meta[key]
        first = cos[0]
        sm = summarize_checks(cos)
        is_cur = bool(cur.get("config_hash") and first["config_hash"] == cur["config_hash"]
                      and (not cur.get("code_version") or first["code_version"] == cur["code_version"]))
        act = active_label(is_cur, sm["provenance"], sm["hash_check"])
        badge = "ACTIVE" if act else ("HASH_MISMATCH" if sm["hash_check"] == "MISMATCH" else
                                      sm["provenance"] if sm["provenance"] in ("LEGACY", "UNKNOWN") else "OLD")
        trail, models = sorted({x["trailing"] for x in cos}), sorted({x["models"] for x in cos})
        warn = (["MIXED_TRAILING"] if len(trail) > 1 else []) + (["MIXED_MODELS"] if len(models) > 1 else [])
        tf = next((x["timeframe"] for x in cos if x.get("timeframe")), None)
        prm = next((x["params"] for x in cos if x.get("params") is not None), None)
        m = cohort_metrics(rows, excursions, min_sample)
        out.append({"key": key, "strategy_id": sid, "code_version": first["code_version"], "config_hash": first["config_hash"],
                    "market": first["market"], "provenance": sm["provenance"], "hash_check": sm["hash_check"],
                    "provenance_counts": dict(Counter(x["provenance"] for x in cos)),
                    "hash_check_counts": dict(Counter(x["hash_check"] for x in cos)),
                    "hash_check_reasons": sorted({x["hash_check_reason"] for x in cos if x.get("hash_check_reason")}),
                    "is_current": is_cur, "active_config": act, "badge": badge,
                    "timeframe": tf, "params": prm,
                    "symbols": sorted({c.get("symbol") for c in rows if c.get("symbol")}),
                    "trailing": trail, "models": models, "warnings": warn,
                    "first_opened_ms": min((c.get("opened_ms") for c in rows if c.get("opened_ms")), default=None),
                    "last_closed_ms": max((c.get("closed_ms") for c in rows if c.get("closed_ms")), default=None),
                    "metrics": m})
    out.sort(key=lambda x: (not x["active_config"], -(x["metrics"]["n"]), -(x["last_closed_ms"] or 0)))
    allrows = [c for rs in groups.values() for c in rs]
    mixed = {"title": MIXED_TITLE, "note": MIXED_NOTE, "cohort_count": len(out), "is_current": False, "active_config": False,
             "badge": "MIXED", "metrics": cohort_metrics(allrows, excursions, min_sample)}
    return {"schema": SCHEMA, "strategy_id": sid, "min_sample": min_sample,
            "current": {"code_version": cur.get("code_version"), "config_hash": cur.get("config_hash")},
            "filters": {"from_ms": from_ms, "to_ms": to_ms, "configs": sorted(want)},
            "cohorts": out, "mixed_total": mixed}


def config_timeline(records: list[dict], from_ms=None, to_ms=None) -> list[dict]:
    """Flat, newest-first list of config changes from the settings history (strategy_settings_history.jsonl).
    One row per changed field; BASELINE rows carry prior_history UNKNOWN (what happened before is not known)."""
    rows = []
    for r in records or []:
        t = r.get("at_ms")
        if (from_ms and (t or 0) < from_ms) or (to_ms and (t or 0) > to_ms):
            continue
        base = {"at_ms": t, "sid": r.get("sid"), "kind": r.get("kind"), "settings_version": r.get("settings_version"),
                "old_config_hash": r.get("old_config_hash"), "new_config_hash": r.get("new_config_hash"),
                "hash_changed": r.get("old_config_hash") != r.get("new_config_hash"), "code_version": r.get("code_version"),
                "record_hash": r.get("record_hash")}
        if r.get("kind") == "BASELINE":
            rows.append({**base, "field": None, "old": None, "new": None, "prior_history": r.get("prior_history", "UNKNOWN")})
        for ch in r.get("changes") or []:
            rows.append({**base, "field": ch.get("field"), "old": ch.get("old"), "new": ch.get("new")})
    rows.sort(key=lambda x: -(x["at_ms"] or 0))
    return rows
