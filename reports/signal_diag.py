"""OPT-004 T26 - inactive-signal diagnostics ("why did strategy X not trade?").

READ PATH ONLY.  Nothing here is used by the bar loop, the strategies, the coordinator, risk or execution.  One
read-only SQL query over the persisted orchestrator ``run`` records; every number below is a count of records that
were already written.  No scan, no API call, no new evaluation.

Per strategy an 8-stage funnel (each stage ``{in, passed, rejected, reasons, rate, status, unrated_reason}``).  A
(run, strategy) row enters the stages in order and stops at the first stage that rejects it:

  enabled       in: every status except NOT_DUE / UNAVAILABLE.  rejects: PAUSED, SYMBOL_DISABLED, OUTSIDE_HOURS.
  data          rejects: status DATA_INVALID, a data-class reason code (``*_DATA_MISSING``, ``*_HISTORY_INSUFFICIENT``,
                ``TICK_SIZE_UNKNOWN`` ...), or a non-empty ``run.data.validation_reasons``.
                SEMANTICS (verified in orchestrator._run_bar_inner / _forward): the strategy agent is called with the
                bar regardless of ``validation_reasons`` - the strategies DO evaluate (their conditions are still
                counted below); the validation reasons are added to the entry blockers in ``_forward`` and so make the
                entry impossible.  The data stage therefore means "the entry could not have gone ahead on this bar",
                not "the strategy did not run".
  warmup        rejects: status WARMUP or reason WARMUP / HTF_WARMUP.
  raw_signal    passed: the strategy produced LONG / SHORT BEFORE the optional filters (a result later turned into NONE
                by OPT_FILTER_BLOCKED / OPT_CONFIRM_PENDING still counts as a raw signal).  rejected: no signal.
  opt_filter    OPT_FILTER_BLOCKED:<id>, OPT_CONFIRM_*.  UNRATED FILTERS_OFF when no optional filter / confirm was
                ever seen for the strategy (counts are then a plain pass-through).  A confirm RELEASE bar
                (OPT_CONFIRM_CONFIRMED / _STOP_WRONG_SIDE) enters here directly (``followups``): its raw signal was
                counted on the earlier PENDING bar.  So opt_filter.in = raw_signal.passed + followups.
  orchestrator  passed: the coordinator selected the strategy.  rejected: NOT_SELECTED:<winner>, NEWS_* (strategy
                ``blocked_by_news``) or the coordinator's own reason codes (NO_ELIGIBLE, SCORE_BELOW_MIN ...).  The run
                record keeps only the WINNER and the decision-level codes, not the per-strategy rejection list; a run
                without a coordinator record is not counted (``unrated_n``, COORDINATOR_DETAIL_NOT_RECORDED).
  risk          the selected strategy's ``run.risk`` decision (APPROVE / APPROVE_REDUCED pass).  No risk record ->
                rejected as NOT_REACHED:<outcome reason> (entry gate / data blocker / error before Risk).
  execution     reuses the ``cycle_funnel`` rows of the daily report (strategy_id / stopped_at).  UNRATED without them.

A zero denominator or a missing source is never 0: ``rate`` is None and ``status`` is UNRATED with a reason
(NO_INPUT, RUN_RECORDS_UNAVAILABLE, COORDINATOR_DETAIL_NOT_RECORDED, ...).  Reason codes this module does not know land
in the UNCLASSIFIED bucket and are listed in ``unclassified_codes``.
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict

SCHEMA = "T26.v1"
IV15 = 900_000
STAGES = ("enabled", "data", "warmup", "raw_signal", "opt_filter", "orchestrator", "risk", "execution")

EXCLUDED_STATUS = frozenset({"NOT_DUE", "UNAVAILABLE"})
ENABLED_REJECT = frozenset({"PAUSED", "SYMBOL_DISABLED", "OUTSIDE_HOURS"})
KNOWN_STATUS = frozenset({"EVALUATED", "WARMUP", "DATA_INVALID"}) | ENABLED_REJECT | EXCLUDED_STATUS
NOT_BAR_DRIVEN = frozenset({"S11_CROSS_CRYPTO_LEAD_LAG"})
GROUP_STRATEGIES = frozenset({"S17_COINTEGRATION_PAIRS", "S19_CROSS_SECTIONAL_MOMENTUM"})

DATA_RE = re.compile(r"(_DATA_MISSING|_HISTORY_INSUFFICIENT|_HISTORY_MISSING|_UNKNOWN|_STALE|_INCOMPLETE)$|"
                     r"^(DATA_|STALE_OR_MISSING|NOT_CONNECTED$|INSUFFICIENT_DATA$)")
INTERNAL_RE = re.compile(r"^(NO_|HTF_NO_)|_AGAINST_|_INVALIDATED|_EXPIRED|_CANCELLED|_BROKEN_|_WEAK_|_NOT_IN_DIRECTION$|_MISMATCH$")
WARMUP_CODES = frozenset({"WARMUP", "HTF_WARMUP"})
# strategy-internal "no signal" explanations (they accompany a HOLD / NONE result)
INTERNAL_CODES = frozenset({
    "STOP_WRONG_SIDE", "TARGET_INVALID", "SETUP_EXPIRED", "TREND_FILTER_MISMATCH", "STRONG_TREND_ADX",
    "TARGET_NOT_BEYOND_ENTRY", "TREND_FILTER_FLIPPED", "EMA200_FILTER_FLIPPED", "NOT_COINTEGRATED", "ZERO_VARIANCE",
    "Z_UNAVAILABLE", "Z_BEYOND_STOP", "TARGET_WRONG_SIDE_AT_FILL", "INSUFFICIENT_SAMPLE", "NO_SIGNAL"})
# recorded next to a normal result; never a stage verdict on their own
MODIFIER_CODES = frozenset({"OPT_STOP_MULT_APPLIED", "OPT_CONFIRM_EXPIRED", "OPT_CONFIRM_CANCELLED_OPPOSITE",
                            "OPT_CONFIRM_SUPERSEDED"})
COORDINATOR_CODES = frozenset({
    "NO_ELIGIBLE", "NO_CANDIDATE", "CONFIG_INVALID", "CHANGE_PENDING", "POSITION_TRANSITION", "SAME_DIRECTION_NO_ADD",
    "OPPOSING_SIGNAL_HELD_EXISTING", "UNRATED_IN_CONFLICT", "UNRATED_BLOCKED", "SCORE_MARGIN_BELOW_THRESHOLD",
    "SCORE_BELOW_MIN", "SCORE_BASED_REPLACE", "REPLACE_PENDING_CLOSE", "REPLACE_SCORE_MARGIN_NOT_MET",
    "HIGHER_SCORE_WINS_CONFLICT", "CANDIDATE_BUILD_FAILED", "NOT_ACTIVE", "SYMBOL_NOT_IN_SETTINGS",
    "TIMEFRAME_MISMATCH", "CANDLE_NOT_CLOSED", "SIGNAL_STALE", "RULES_NOT_SATISFIED", "REVERSE_ONLY_FOR_OWN_POSITION",
    "HOLD_EXISTING", "REPLACE_NOT_CONFIRMED", "ALREADY_IN_POSITION", "OWNER_OPPOSITE_SIGNAL_NO_REVERSE_RULE",
    "LOWER_PRIORITY_SAME_DIRECTION", "OPPOSITE_DIRECTION_NOT_SELECTED", "DEFERRED_TO_COORDINATOR",
    "NO_TECHNICAL_SIGNAL", "STRATEGY_CONFLICT", "POSITION_OPEN_NO_PYRAMIDING", "PRIORITY_OTHER_STRATEGY"})
COORDINATOR_PREFIXES = ("NEWS_", "DATA_QUALITY_")
RISK_OK = frozenset({"APPROVE", "APPROVE_REDUCED"})

_COLS = ("SELECT r.record_id, json_extract(r.body,'$.outcome'), json_extract(r.body,'$.outcome_reasons'), "
         "json_extract(r.body,'$.data.validation_reasons'), json_extract(r.body,'$.coordinator'), "
         "json_extract(r.body,'$.risk.decision'), json_extract(r.body,'$.risk.reason_codes'), "
         "json_extract(r.body,'$.strategy.blocked_by_news'), je.key, json_extract(je.value,'$.status'), "
         "json_extract(je.value,'$.result'), json_extract(je.value,'$.reason_codes'), "
         "CASE WHEN COALESCE(json_extract(je.value,'$.status'),'EVALUATED')='EVALUATED' "
         "THEN json_extract(je.value,'$.conditions') END "
         "FROM records r LEFT JOIN json_each(r.body,'$.strategy.raw_technical_results') je ON (? IS NULL OR je.key=?) ")


def _query(from_ms, to_ms, sid):
    """Run records of the window (decision time = bar close, same window as daily.orchestrator_records); rows written
    before the at_ms index column existed are read through bar_open_ms.  Every json_each row = one strategy result."""
    q = (_COLS + "WHERE r.kind='run' AND r.at_ms>=? AND r.at_ms<? UNION ALL " + _COLS +
         "WHERE r.kind='run' AND r.at_ms IS NULL AND json_extract(r.body,'$.bar_open_ms')>=? "
         "AND json_extract(r.body,'$.bar_open_ms')<?")
    a = (sid, sid, from_ms, to_ms, sid, sid, from_ms - IV15, to_ms - IV15)
    return q, a


def _rows(store, q, a):
    rq = getattr(store, "read_query", None)
    if rq is not None:
        return rq(q, a)
    with store._lock:
        return store.db.execute(q, a).fetchall()


def _j(x):
    if x is None or isinstance(x, (list, dict)):
        return x
    try:
        return json.loads(x)
    except (TypeError, ValueError):
        return None


def _strs(x):
    x = _j(x)
    return [c for c in x if isinstance(c, str)] if isinstance(x, list) else []


def _conds(raw):
    raw = _j(raw)
    if isinstance(raw, dict):
        raw = [{"name": k, "passed": v} for k, v in raw.items()]
    for c in raw if isinstance(raw, list) else []:
        if isinstance(c, dict) and c.get("name") and isinstance(c.get("passed"), bool):
            yield str(c["name"]), c["passed"]


def code_kind(c: str):
    if c in WARMUP_CODES:
        return "warmup"
    if c.startswith("OPT_FILTER_BLOCKED") or c.startswith("OPT_CONFIRM"):
        return "modifier" if c in MODIFIER_CODES else "opt"
    if c in MODIFIER_CODES:
        return "modifier"
    if DATA_RE.search(c):
        return "data"
    if c in INTERNAL_CODES or INTERNAL_RE.search(c):
        return "internal"
    return None


def _coord_code_known(c: str) -> bool:
    return c in COORDINATOR_CODES or c.startswith(COORDINATOR_PREFIXES)


class _Stage:
    __slots__ = ("n_in", "passed", "rejected", "reasons", "unrated_n", "followups", "forced")

    def __init__(self):
        self.n_in = self.passed = self.rejected = self.unrated_n = self.followups = 0
        self.reasons = Counter()
        self.forced = None                 # forced UNRATED reason

    def add(self, ok, reasons=()):
        self.n_in += 1
        if ok:
            self.passed += 1
        else:
            self.rejected += 1
            for r in reasons:
                self.reasons[r] += 1

    def out(self, default_reason="NO_INPUT"):
        d = {"in": self.n_in, "passed": self.passed, "rejected": self.rejected,
             "reasons": dict(self.reasons.most_common(15)), "rate": None, "status": "UNRATED", "unrated_reason": None}
        if self.followups:
            d["followups"] = self.followups
        if self.unrated_n:
            d["unrated_n"] = self.unrated_n
        if self.forced:
            d["unrated_reason"] = self.forced
        elif self.n_in == 0:
            d["unrated_reason"] = default_reason
        else:
            d["status"], d["rate"] = "OK", round(self.passed / self.n_in, 4)
        return d


class _Strat:
    def __init__(self):
        self.st = {k: _Stage() for k in STAGES}
        self.cond = defaultdict(lambda: [0, 0])          # name -> [true, false]
        self.filters_seen = False
        self.rows = 0


def _classify_row(status, result, codes, vreasons, unclassified):
    """-> (path, followup).  path = [(stage, passed, reasons)] up to and including the first rejecting stage."""
    if status in ENABLED_REJECT:
        return [("enabled", False, [status])], False
    path = [("enabled", True, [])]
    kinds = [(c, code_kind(c)) for c in codes]
    for c, k in kinds:
        if k is None:
            unclassified[c] += 1
    dcodes = [c for c, k in kinds if k == "data"]
    if status == "DATA_INVALID" or vreasons or dcodes:
        path.append(("data", False, (["DATA_INVALID"] if status == "DATA_INVALID" else []) +
                     ["VALIDATION:" + v for v in vreasons] + dcodes))
        return path, False
    path.append(("data", True, []))
    if status == "WARMUP" or any(k == "warmup" for _, k in kinds):
        path.append(("warmup", False, [c for c, k in kinds if k == "warmup"] or ["WARMUP"]))
        return path, False
    path.append(("warmup", True, []))
    cs = set(codes)
    blocked = [c for c in codes if c.startswith("OPT_FILTER_BLOCKED")]
    if "OPT_CONFIRM_CONFIRMED" in cs:                      # release bar of an earlier held signal
        return path + [("opt_filter", True, [])], True
    if "OPT_CONFIRM_STOP_WRONG_SIDE" in cs:
        return path + [("opt_filter", False, ["OPT_CONFIRM_STOP_WRONG_SIDE"])], True
    if blocked:
        ids = [x for c in blocked for x in c.partition(":")[2].split(",") if x] or ["?"]
        return path + [("raw_signal", True, []), ("opt_filter", False, ["OPT_FILTER_BLOCKED:" + i for i in ids])], False
    if "OPT_CONFIRM_PENDING" in cs:
        return path + [("raw_signal", True, []), ("opt_filter", False, ["OPT_CONFIRM_PENDING"])], False
    if result in ("LONG", "SHORT"):
        return path + [("raw_signal", True, []), ("opt_filter", True, [])], False
    why = [c if k == "internal" else "UNCLASSIFIED" for c, k in kinds if k not in ("modifier",)]
    return path + [("raw_signal", False, why or ["NO_SIGNAL"])], False


def _run_info(row):
    (_, outcome, oreasons, vreasons, coord, rdec, rcodes, bnews) = row[:8]
    co = _j(coord)
    return {"outcome": outcome, "outcome_reasons": _strs(oreasons), "vreasons": _strs(vreasons),
            "coord": co if isinstance(co, dict) else None, "risk_decision": rdec, "risk_codes": _strs(rcodes),
            "news": [x for x in (_j(bnews) or []) if isinstance(x, dict)] if isinstance(_j(bnews), list) else []}


def _after_filter(sid, ri, S, unclassified):
    """Orchestrator + risk stages of one signal that passed the optional filters."""
    for x in ri["news"]:
        if sid in (x.get("strategies") or []):
            S.st["orchestrator"].add(False, [str(x.get("reason") or "NEWS_BLOCKED")])
            return
    co = ri["coord"]
    if co is None:
        S.st["orchestrator"].unrated_n += 1
        return
    win = co.get("strategy_id")
    if win == sid:
        S.st["orchestrator"].add(True)
    elif win:
        S.st["orchestrator"].add(False, ["NOT_SELECTED:" + str(win)])
        return
    else:
        rs = []
        for c in _strs(co.get("reason_codes")) or ["NO_ELIGIBLE"]:
            if _coord_code_known(c):
                rs.append(c)
            else:
                unclassified[c] += 1
                rs.append("UNCLASSIFIED")
        S.st["orchestrator"].add(False, rs)
        return
    if ri["risk_decision"] in RISK_OK:
        S.st["risk"].add(True)
    elif ri["risk_decision"]:
        S.st["risk"].add(False, ri["risk_codes"] or [str(ri["risk_decision"])])
    else:
        S.st["risk"].add(False, ["NOT_REACHED:" + c for c in ri["outcome_reasons"]] or
                         ["NOT_REACHED:" + str(ri["outcome"] or "UNKNOWN")])


def _execution(S, funnel, sid):
    st = S.st["execution"]
    if not isinstance(funnel, dict) or funnel.get("error") or not isinstance(funnel.get("rows"), list):
        st.forced = "EXECUTION_FUNNEL_UNAVAILABLE"
        return
    for r in funnel["rows"]:
        if r.get("strategy_id") != sid:
            continue
        at = r.get("stopped_at")
        st.add(at in (None, "OPEN"), [str(at)])
    if funnel.get("rows_truncated"):
        st.forced = "FUNNEL_ROWS_TRUNCATED"


def _unrated(window, reason, note, detail=None):
    d = {"schema": SCHEMA, "window": window, "source": "run_records", "status": "UNRATED", "unrated_reason": reason,
         "runs_read": None, "strategies": {}, "unclassified_codes": {}, "note": note}
    if detail:
        d["detail"] = detail
    return d


def diagnostics(store, from_ms, to_ms, sid=None, funnel=None) -> dict:
    """T26 signal diagnostics for [from_ms, to_ms), optionally one strategy.  Never raises; see module docstring."""
    window = {"from_ms": from_ms, "to_ms": to_ms}
    note = ("Aşama sayıları kayıtlı orkestratör koşularından sayılır; eksik kaynak 0 sayılmaz (UNRATED + neden). "
            "Veri aşaması: strateji doğrulama nedenleri olsa da değerlendirilir (koşullar sayılır), fakat giriş engellenir. "
            "Koordinatör kaydı yalnız kazananı ve karar kodlarını tutar.")
    if store is None or (getattr(store, "db", None) is None and not hasattr(store, "read_query")):
        return _unrated(window, "RUN_RECORDS_UNAVAILABLE", note)
    q, a = _query(from_ms, to_ms, sid)
    try:
        rows = _rows(store, q, a)
    except Exception as e:                                           # noqa: BLE001 - a read path never raises
        return _unrated(window, "RUN_RECORDS_UNAVAILABLE", note, detail=f"ERROR:{type(e).__name__}")
    S = defaultdict(_Strat)
    unclassified = Counter()
    runs, with_strategy, cur, ri = set(), set(), None, None
    for row in rows:
        rid = row[0]
        runs.add(rid)
        if rid != cur:
            cur, ri = rid, _run_info(row)
        key = row[8]
        if key is None:
            continue
        with_strategy.add(rid)
        if sid is not None and key != sid:
            continue
        status = row[9] or "EVALUATED"
        s = S[key]
        s.rows += 1
        if status not in KNOWN_STATUS:
            unclassified["STATUS:" + str(status)] += 1
            continue
        if status in EXCLUDED_STATUS:
            continue
        codes = _strs(row[11])
        if status == "EVALUATED":
            for n, ok in _conds(row[12]):
                s.cond[n][0 if ok else 1] += 1
        if any(c.startswith("OPT_") and c not in ("OPT_STOP_MULT_APPLIED",) for c in codes) or \
                any(n.startswith("opt:") and n != "opt:stop_mult" for n, _ in _conds(row[12])):
            s.filters_seen = True
        path, follow = _classify_row(status, row[10], codes, ri["vreasons"], unclassified)
        for stage, ok, why in path:
            if stage == "opt_filter" and follow:
                s.st["opt_filter"].followups += 1
            s.st[stage].add(ok, why)
        if path[-1][0] == "opt_filter" and path[-1][1]:
            _after_filter(key, ri, s, unclassified)
    if sid is not None:
        S[sid]                                                       # the asked strategy always has an entry
    out_s = {}
    for k in sorted(S):
        s = S[k]
        if k not in NOT_BAR_DRIVEN and k not in GROUP_STRATEGIES:
            _execution(s, funnel, k)
        stages = {n: s.st[n].out() for n in STAGES}
        if not s.filters_seen:
            stages["opt_filter"]["status"], stages["opt_filter"]["rate"] = "UNRATED", None
            stages["opt_filter"]["unrated_reason"] = "FILTERS_OFF"
        if stages["orchestrator"]["in"] == 0 and s.st["orchestrator"].unrated_n:
            stages["orchestrator"]["unrated_reason"] = "COORDINATOR_DETAIL_NOT_RECORDED"
        status, why = ("OK", None) if any(v["in"] > 0 for v in stages.values()) else ("UNRATED", "NO_INPUT")
        if k in NOT_BAR_DRIVEN or k in GROUP_STRATEGIES:
            reason = "NOT_BAR_DRIVEN" if k in NOT_BAR_DRIVEN else "GROUP_PATH_NOT_IN_RUN_RECORDS"
            for n in (STAGES if k in NOT_BAR_DRIVEN else ("orchestrator", "risk", "execution")):
                stages[n] = {"in": 0, "passed": 0, "rejected": 0, "reasons": {}, "rate": None, "status": "UNRATED",
                             "unrated_reason": reason}
            status, why = "UNRATED", reason if k in NOT_BAR_DRIVEN else "GROUP_STRATEGY"
        tops = sorted(((v, n, r) for n, st in stages.items() for r, v in st["reasons"].items()), reverse=True)[:10]
        conds = {n: {"true": t, "false": f, "rate": round(t / (t + f), 4) if t + f else None}
                 for n, (t, f) in sorted(s.cond.items())}
        out_s[k] = {"stages": stages, "conditions": conds, "status": status, "unrated_reason": why,
                    "reasons_top": [{"stage": n, "reason": r, "n": v} for v, n, r in tops]}
    res = {"schema": SCHEMA, "window": window, "source": "run_records", "status": "OK" if out_s else "UNRATED",
           "unrated_reason": None if out_s else ("NO_RUNS_IN_WINDOW" if not runs else "NO_STRATEGY_RESULTS"),
           "runs_read": len(runs), "runs_with_strategy_results": len(with_strategy), "strategies": out_s,
           "unclassified_codes": dict(unclassified.most_common(50)), "note": note}
    return res
