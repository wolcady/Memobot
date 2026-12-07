"""Strategy Coordinator (Strateji Koordinatörü).

Flow: Data + News -> active strategies (Strategy Agent) -> **Coordinator** -> Risk -> Execution.
The Orchestrator calls it and tracks it.  It never sends an order, never overrides Risk and
never reads raw news text (it only uses the News Agent's structured policy that the Strategy
Agent already attached to the evaluation).  No LLM: every decision is deterministic code, and
the full input of each decision is recorded so it can be reproduced (`decide_pure`).

Paper execution keeps ONE position per symbol; each position has an owner strategy.  A virtual
allocation is that owner's position.  Opposing allocations and adding to a position are not
supported by the execution model and are therefore not offered.
"""
from __future__ import annotations

import copy
import glob
import hashlib
import json
import os
from collections import deque

from data_agent import common as DC
from strategy_agent.suite.strategies import CLASSES, ORDER
from strategy_agent.suite.tf import TF_MS

from . import scoring as SC
from .policy import PolicyStore, validate as validate_policy

DATA_OK = ("READY", "DEGRADED")
STATUSES = ("SELECTED", "REJECTED", "CONFLICT", "UNRATED", "STALE", "RISK_PENDING", "NO_TRADE")
INTENTS = ("OPEN", "ADD", "REDUCE", "CLOSE", "REVERSE", "HOLD")
VERSION = "coordinator-1.0"

TEXT = {
    "SIGNAL_STALE": "İşlem açılmadı: sinyal verisi güncel değil.",
    "CANDLE_NOT_CLOSED": "İşlem açılmadı: sinyal kapanmamış mumdan geliyor.",
    "SCORE_MARGIN_BELOW_THRESHOLD": "İşlem açılmadı: iki stratejinin puan farkı karar eşiğinin altında.",
    "UNRATED_IN_CONFLICT": "İşlem açılmadı: karşıt sinyallerden en az biri puansız (UNRATED); kazanan seçilmedi.",
    "OPPOSING_SIGNAL_HELD_EXISTING": "Karşıt sinyal kaydedildi; açık pozisyon mevcut politika gereği korunuyor.",
    "REPLACE_PENDING_CLOSE": "Pozisyon değişimi bekliyor: mevcut sanal pozisyonun kapanışı henüz doğrulanmadı.",
    "SAME_DIRECTION_NO_ADD": "Aynı yönde sinyal: pozisyona ekleme kapalı (yürütme modeli desteklemiyor).",
    "CHANGE_PENDING": "Bekleyen bir pozisyon değişimi var; yeni karar verilmedi.",
    "POSITION_TRANSITION": "Pozisyon açılış/kapanış sürecinde; yeni karar verilmedi.",
    "CONFIG_INVALID": "Otomatik karar verilmedi: koordinatör yapılandırması geçersiz.",
    "UNRATED_BLOCKED": "İşlem açılmadı: strateji puansız (UNRATED) ve politika puansız tek sinyale izin vermiyor.",
    "SCORE_BELOW_MIN": "İşlem açılmadı: strateji puanı asgari açılış puanının altında.",
    "OWNER_REVERSE_RULE": "Pozisyon sahibi stratejinin kendi ters çevirme kuralı: önce kendi pozisyonu kapanır.",
    "DATA_QUALITY": "İşlem açılmadı: veri kalitesi yetersiz.",
    "NEWS_BLOCKED": "İşlem açılmadı: haber politikası bu yöne izin vermiyor.",
    "NO_ELIGIBLE": "İşlem açılmadı: uygun sinyal yok.",
}


def sha(*a) -> str:
    return hashlib.sha256("|".join(str(x) for x in a).encode()).hexdigest()[:24]


def _d(ns):
    if hasattr(ns, "__dict__"):
        return {k: _d(v) for k, v in vars(ns).items()}
    if isinstance(ns, list):
        return [_d(x) for x in ns]
    return ns


# ======================================================================== pure decision
def decide_pure(inp: dict, policy: dict) -> dict:
    """Deterministic: the same inputs always give the same decision.  `inp` holds everything the
    decision depends on (normalised signals with eligibility and score, position, pending change,
    challenge state, time, mode)."""
    sym, t, pos = inp["symbol"], inp["t"], inp["position"]
    order = {sid: i for i, sid in enumerate(ORDER)}
    # canonical order: the result never depends on the order in which signals arrived
    sigs = sorted(inp["signals"], key=lambda s: (order[s["strategy_id"]], s["direction"]))
    elig = [s for s in sigs if not s["reason_codes"]]

    def rank(s):                     # rated first by score desc, then the fixed strategy order (no randomness)
        sc = s["score"]
        return (0 if sc["status"] == "RATED" else 1, -(sc["score"] or 0.0), order[s["strategy_id"]])

    base = {"decision_status": "NO_TRADE", "intent": "HOLD", "target_direction": (pos or {}).get("direction") or "FLAT",
            "strategy_id": None, "selected": None, "reason_codes": [], "rejected": [], "conflicting_strategy_ids": [],
            "proposed_position_change": {"kind": "NONE"}, "action": None, "challenge": inp.get("challenge")}

    def rej(s, why):
        base["rejected"].append({"strategy_id": s["strategy_id"], "direction": s["direction"], "reason": why,
                                 "score": s["score"].get("score"), "score_status": s["score"]["status"]})

    if inp.get("config_problems"):
        base.update(reason_codes=["CONFIG_INVALID"])
        return base
    for s in sigs:
        if s["reason_codes"]:
            rej(s, ",".join(s["reason_codes"]))
    if inp.get("pending"):
        base.update(reason_codes=["CHANGE_PENDING"])
        for s in elig:
            rej(s, "CHANGE_PENDING")
        return base
    if pos is not None and pos["state"] != "OPEN":
        base.update(reason_codes=["POSITION_TRANSITION"])
        for s in elig:
            rej(s, "POSITION_TRANSITION")
        return base
    if not elig:
        codes = sorted({c for s in sigs for c in s["reason_codes"]})
        stale = codes and all(c in ("SIGNAL_STALE", "CANDLE_NOT_CLOSED") for c in codes)
        base.update(decision_status="STALE" if stale else "REJECTED", reason_codes=codes or ["NO_ELIGIBLE"])
        return base

    def select(s, intent, extra=(), change=None):
        base.update(decision_status="SELECTED", intent=intent, target_direction=s["direction"],
                    strategy_id=s["strategy_id"], selected=s, reason_codes=list(extra),
                    proposed_position_change=change or {"kind": intent, "strategy_id": s["strategy_id"],
                                                        "direction": s["direction"]})
        for o in elig:
            if o is not s and o["direction"] == s["direction"]:
                rej(o, "LOWER_PRIORITY_SAME_DIRECTION")
            elif o is not s:
                rej(o, "OPPOSITE_DIRECTION_NOT_SELECTED")

    # ---------------------------------------------------------- open position
    if pos is not None:
        owner, pdir = pos["strategy_id"], pos["direction"]
        own_rev = [s for s in elig if s["strategy_id"] == owner and s["direction"] != pdir and s["reverse"]]
        if own_rev:
            s = own_rev[0]
            select(s, "REVERSE", ["OWNER_REVERSE_RULE"],
                   {"kind": "REVERSE", "close_strategy_id": owner, "close_position_id": pos["position_id"],
                    "then_open": s["direction"], "note": "kapanış doğrulanınca yeni yön için Risk yeniden onaylar"})
            return base
        for s in elig:
            if s["strategy_id"] == owner and s["direction"] != pdir:
                rej(s, "OWNER_OPPOSITE_SIGNAL_NO_REVERSE_RULE")    # its own exit rule handles the position
        opp = sorted([s for s in elig if s["direction"] != pdir and s["strategy_id"] != owner], key=rank)
        same = [s for s in elig if s["direction"] == pdir]
        if opp:
            ch = opp[0]
            base.update(decision_status="CONFLICT", intent="HOLD", target_direction=pdir,
                        conflicting_strategy_ids=[s["strategy_id"] for s in opp],
                        reason_codes=["OPPOSING_SIGNAL_HELD_EXISTING"])
            for s in opp:
                rej(s, "HOLD_EXISTING" if policy["position_policy"] == "HOLD_EXISTING" else "REPLACE_NOT_CONFIRMED")
            for s in same:
                rej(s, "SAME_DIRECTION_NO_ADD")
            if policy["position_policy"] == "SCORE_BASED_REPLACE":
                why = []
                if not inp.get("replace_mode_allowed"):
                    why.append("REPLACE_DISABLED_IN_LIVE")
                osc, csc = inp.get("owner_score") or {}, ch["score"]
                if osc.get("status") != "RATED" or csc["status"] != "RATED":
                    why.append("REPLACE_UNRATED")
                elif csc["score"] - osc["score"] < policy["replace_score_margin"]:
                    why.append("REPLACE_SCORE_MARGIN_NOT_MET")
                chs = inp.get("challenge") or {}
                if chs.get("strategy_id") != ch["strategy_id"] or chs.get("count", 0) < policy["replace_confirm_bars"]:
                    why.append(f"REPLACE_CONFIRMING:{chs.get('count', 0) if chs.get('strategy_id') == ch['strategy_id'] else 0}"
                               f"/{policy['replace_confirm_bars']}")
                cd = policy["replace_cooldown_minutes"] * 60_000
                if t - pos["opened_ms"] < cd or t - (inp.get("last_replace_ms") or -10**15) < cd:
                    why.append("REPLACE_COOLDOWN")
                if not why:
                    base["rejected"] = [r for r in base["rejected"] if r["strategy_id"] != ch["strategy_id"]]
                    base.update(decision_status="SELECTED", intent="CLOSE", target_direction=ch["direction"],
                                strategy_id=ch["strategy_id"], selected=ch,
                                reason_codes=["SCORE_BASED_REPLACE", "REPLACE_PENDING_CLOSE"],
                                proposed_position_change={"kind": "REPLACE", "close_strategy_id": owner,
                                                          "close_position_id": pos["position_id"],
                                                          "then_open": ch["direction"], "then_open_strategy_id":
                                                          ch["strategy_id"], "note": "yalnızca sahibin sanal pozisyonu "
                                                          "kapanır; kapanış doğrulanmadan ters yön açılmaz; yeni giriş "
                                                          "için Risk yeniden onaylar"},
                                action={"kind": "REPLACE", "close_strategy_id": owner,
                                        "close_position_id": pos["position_id"]})
                else:
                    base["reason_codes"] = base["reason_codes"] + why
            return base
        base.update(reason_codes=["SAME_DIRECTION_NO_ADD"] if same else ["NO_ELIGIBLE"])
        for s in same:
            rej(s, "SAME_DIRECTION_NO_ADD" if s["strategy_id"] != owner else "ALREADY_IN_POSITION")
        return base

    # ------------------------------------------------------------- flat
    dirs = sorted({s["direction"] for s in elig})
    if len(dirs) == 2:
        best = {d: sorted([s for s in elig if s["direction"] == d], key=rank)[0] for d in dirs}
        ids = [s["strategy_id"] for s in elig]
        base["conflicting_strategy_ids"] = ids
        if any(s["score"]["status"] != "RATED" for s in elig):
            base.update(decision_status="CONFLICT", reason_codes=["UNRATED_IN_CONFLICT"], target_direction="FLAT")
            for s in elig:
                rej(s, "UNRATED_IN_CONFLICT")
            return base
        a, b = sorted(best.values(), key=rank)
        margin = a["score"]["score"] - b["score"]["score"]
        base["score_margin"] = round(margin, 4)
        if margin < policy["min_score_margin"]:
            base.update(decision_status="CONFLICT", reason_codes=["SCORE_MARGIN_BELOW_THRESHOLD"], target_direction="FLAT")
            for s in elig:
                rej(s, "SCORE_MARGIN_BELOW_THRESHOLD")
            return base
        win, extra = a, ["HIGHER_SCORE_WINS_CONFLICT"]
    else:
        win = sorted(elig, key=rank)[0]
        extra = ["HIGHEST_SCORE"] if win["score"]["status"] == "RATED" else ["UNRATED_PRIORITY_ORDER"]
        if win["score"]["status"] != "RATED" and policy["unrated_single_signal"] == "BLOCK":
            base.update(decision_status="UNRATED", reason_codes=["UNRATED_BLOCKED"], target_direction="FLAT")
            for s in elig:
                rej(s, "UNRATED_BLOCKED")
            return base
    mn = policy.get("min_score_to_open")
    if mn is not None and (win["score"]["status"] != "RATED" or win["score"]["score"] < mn):
        base.update(decision_status="UNRATED" if win["score"]["status"] != "RATED" else "REJECTED",
                    reason_codes=["SCORE_BELOW_MIN"], target_direction="FLAT")
        for s in elig:
            rej(s, "SCORE_BELOW_MIN")
        return base
    select(win, "OPEN", extra)
    return base


# =============================================================================== agent
class StrategyCoordinator:
    record_sink = None                            # optional callable(kind, record), see backtest/ledger.py
    records_max = 5000                            # in-memory window for the UI (performance.agent_record_window)
    def __init__(self, cfg, mode, strategy, execution=None, risk=None, store=None, run_id=None, data_dir=None):
        self.cfg, self.mode = cfg, mode
        self.strategy, self.execution, self.risk, self.store = strategy, execution, risk, store
        self.run_id = run_id or f"{str(mode).lower()}-coordinator"
        cc = _d(getattr(cfg, "coordinator", None)) or {}
        self.cc = cc
        self.scoring = cc.get("scoring") or {}
        self.data_dir = data_dir
        self.policy = PolicyStore(cc.get("policy") or {}, os.path.join(data_dir, "coordinator_policy.json")
                                  if data_dir and mode not in ("BACKTEST", "TEST_FIXTURE") else None)
        self.records: list[dict] = []
        self.known: set[str] = set()
        self.decisions = deque(maxlen=400)
        self.signals_in = deque(maxlen=400)
        self.by_signal: dict[str, dict] = {}
        self.challenges: dict[str, dict] = {}
        self.conflicts: dict[str, list] = {}
        self.last_replace_ms: dict[str, int] = {}
        self.pos_state: dict[str, str] = {}
        self.scores: dict = {}
        self.score_meta = {"computed_at_ms": None, "source": self.scoring.get("source"), "problems": [], "files": 0}
        self.last_decision_ms = None
        self.storage_failed = False
        if store is not None:
            self._restore()

    # ------------------------------------------------------------- records
    def _emit(self, kind, rec) -> list[dict]:
        rec["record_kind"], rec["event_type"] = kind, f"coordinator_{kind}"
        rec.setdefault("run_id", self.run_id)
        rec["coordinator_version"], rec["simulated_only"] = VERSION, True
        if rec["record_id"] in self.known:
            return []
        self.known.add(rec["record_id"])
        self.records.append(rec)
        del self.records[:-self.records_max]
        if self.record_sink is not None:          # e.g. backtest run ledger: every record, not a window
            self.record_sink(kind, rec)
        if self.store is not None:
            try:
                self.store.put(kind, rec, run_id=self.run_id)
                self.storage_failed = False
            except Exception:                         # noqa: BLE001 - visible as DEGRADED
                self.storage_failed = True
        return [rec]

    def _restore(self):
        for k in ("decision", "signal_in", "decision_outcome", "virtual_position", "score", "policy"):
            self.known |= self.store.ids(self.run_id, k)
        for d in reversed(self.store.get(self.run_id, "decision", limit=400)):
            self.decisions.append(d)
            sel = d.get("selected") or {}
            if d.get("signal_id"):
                self.by_signal[d["signal_id"]] = {"decision_id": d["decision_id"],
                                                  "strategy_config_version": sel.get("strategy_config_version"),
                                                  "strategy_id": sel.get("strategy_id")}
            self.last_decision_ms = max(self.last_decision_ms or 0, d.get("decision_timestamp") or 0)
        for o in reversed(self.store.get(self.run_id, "decision_outcome", limit=400)):
            for d in self.decisions:
                if d["decision_id"] == o.get("decision_id"):
                    d["outcome"] = o

    # ------------------------------------------------------------ config
    def config_problems(self) -> list[str]:
        p = list(self.policy.problems())
        p += SC.validate_scoring(self.scoring)
        if not hasattr(self.strategy, "settings"):
            p.append("Strateji Ajanı 10 strateji paketi (SUITE10) değil")
        return p

    def replace_mode_allowed(self):
        live = self.mode == "LIVE"            # no LIVE execution exists; kept for the explicit gate
        return (not live) or bool(self.policy.get().get("replace_allowed_in_live"))

    # ------------------------------------------------------------ scores
    def refresh_scores(self, t) -> list[dict]:
        """Rebuild the score book for the CURRENT config version of every strategy."""
        if self.mode == "BACKTEST":
            self.scores, self.score_meta = {}, {"computed_at_ms": t, "source": "NONE", "files": 0,
                                                "problems": ["BACKTEST_RUN_NO_SCORES"]}
            return []
        probs = SC.validate_scoring(self.scoring)
        if probs:
            self.score_meta = {"computed_at_ms": t, "source": self.scoring.get("source"), "files": 0, "problems": probs}
            self.scores = {}
            return []
        src = self.scoring["source"]
        settings = self.strategy.settings.all()
        book, problems, nfiles = {}, [], 0
        bt_index = self._bt_index() if src == "BACKTEST" else None      # one directory scan per refresh
        for sid in ORDER:
            cv = SC.config_version(settings[sid])
            for sym in self._pairs(sid, settings):
                key = f"{sid}|{sym}"
                meta = {"strategy_id": sid, "symbol": sym, "strategy_config_version": cv,
                        "timeframe": settings[sid]["timeframe"], "source": src}
                if src == "BACKTEST":
                    trades, period, extra, nf = self._bt_trades(sid, sym, cv, bt_index)
                    nfiles = max(nfiles, nf)
                else:
                    trades, period, extra = self._paper_trades(sid, sym, cv, t)
                meta.update(extra)
                if not trades and not extra.get("result_id"):
                    r = {**meta, "status": "UNRATED", "score": None, "confidence": "UNRATED",
                         "reasons": ["NO_RESULTS_FOR_THIS_CONFIG_VERSION"], "metrics": {}, "components": {},
                         "period": {"start_ms": None, "end_ms": None}, "scoring_version": SC.scoring_version(self.scoring),
                         "label": "kalite puanı (olasılık değildir)"}
                else:
                    r = SC.compute(trades, self.scoring, period, meta)
                    if extra.get("costs_missing"):
                        r.update(status="UNRATED", score=None, confidence="UNRATED")
                        r["reasons"] = ["COSTS_NOT_INCLUDED:" + extra["costs_missing"]] + r["reasons"]
                r["computed_at_ms"] = t
                book[key] = r
        self.scores = book
        self.score_meta = {"computed_at_ms": t, "source": src, "files": nfiles, "problems": problems,
                           "scoring_version": SC.scoring_version(self.scoring)}
        out = []
        for key, r in sorted(book.items()):
            fp = json.dumps({k: r[k] for k in ("status", "score", "confidence", "reasons", "metrics", "period",
                                               "strategy_config_version", "source", "scoring_version",
                                               "result_id")
                             if k in r}, sort_keys=True, default=str)
            out += self._emit("score", {"record_id": sha("cscore", self.run_id, key, fp), "symbol": r["symbol"],
                                        "at_ms": t, "key": key, **copy.deepcopy(r)})
        return out

    def preload_backtests(self):
        """Parse new / changed backtest result files (call from a worker thread: big JSON files).  Unchanged files
        are never parsed again; refresh_scores then only reads the in-memory index."""
        return self._bt_index()

    def _bt_index(self):
        d = os.path.join(self.data_dir, "backtests") if self.data_dir else None
        if not d or not os.path.isdir(d):
            return [], 0
        cache = self.__dict__.setdefault("_bt_cache", {})
        paths = sorted(glob.glob(os.path.join(d, "*.json")))
        for f in paths:
            try:
                st = os.stat(f)
            except OSError:
                continue
            sig = (st.st_mtime_ns, st.st_size)
            if f in cache and cache[f][0] == sig:
                continue
            try:
                with open(f, encoding="utf-8") as fh:
                    res = json.load(fh)
            except (OSError, ValueError):
                cache[f] = (sig, None)
                continue
            strats = {}
            for sid_, ps in (res.get("per_strategy") or {}).items():
                single = (res.get("singles") or {}).get(sid_)
                if not ps or not single:
                    continue
                strats[sid_] = {"cv": SC.config_version(ps), "symbols": list(ps.get("symbols") or []),
                                "trades": list(single.get("trades") or [])}
            cache[f] = (sig, {"id": res.get("id"), "finished_ms": res.get("finished_ms"), "params": res.get("params"),
                              "costs": res.get("costs"), "strats": strats})
        for f in [k for k in cache if k not in set(paths)]:
            del cache[f]
        return [cache[f][1] for f in paths if f in cache], len(paths)

    def _bt_trades(self, sid, sym, cv, index=None):
        """Single-strategy backtest runs whose saved per-strategy settings have the same config version.  Uses the
        parsed-file index (each file parsed once until it changes; previously every file was parsed again for
        every strategy x symbol pair on the event loop: 1.5-3 s stall every refresh)."""
        idx, files = index if index is not None else self._bt_index()
        best = None
        for res in idx:
            if res is None:
                continue
            s_ = res["strats"].get(sid)
            if not s_ or sym not in s_["symbols"] or s_["cv"] != cv:
                continue
            tr = [x for x in s_["trades"] if x.get("symbol") == sym]
            key = (sum(1 for x in tr if x.get("status") == "CLOSED" and x.get("risk_usdt")), res.get("finished_ms") or 0)
            if best is None or key > best[0]:
                best = (key, res, tr)
        if best is None:
            return [], (None, None), {}, files
        _, res, tr = best
        p, costs = res["params"], res.get("costs") or {}
        missing = [k for k in ("fees", "slippage") if not costs.get(k)]
        return tr, (p["start_ms"], p["end_ms"]), {"result_id": res["id"], "result_finished_ms": res.get("finished_ms"),
                                                   "costs_missing": ",".join(missing) or None,
                                                   "sample_type": "UNOPTIMIZED_BACKTEST_WINDOWS"}, files

    def _paper_trades(self, sid, sym, cv, t):
        ex = self.execution
        if ex is None:
            return [], (None, None), {}
        out, first = [], None
        for p in ex.positions.values():
            if p.get("strategy_id") != sid or p["symbol"] != sym or p["state"] != "CLOSED":
                continue
            m = self.by_signal.get(p.get("candidate_id")) or {}
            if m.get("strategy_config_version") != cv:
                continue
            o = ex.orders.get(p.get("entry_order_id")) or {}
            stop0 = o.get("stop_price")
            pn = ex.pnl(p, t)
            risk = abs(p["avg_entry"] - stop0) * p["entry_qty"] if stop0 is not None and p["avg_entry"] else None
            net = pn["realized_after_funding_usdt"] if pn["funding_status"] == "COMPLETE" else pn["realized_after_fees_usdt"]
            out.append({"status": "CLOSED", "net_usdt": net, "risk_usdt": risk, "notional_usdt": p["avg_entry"] * p["entry_qty"],
                        "exit_ms": p["closed_ms"], "funding_status": pn["funding_status"]})
            first = p["opened_ms"] if first is None else min(first, p["opened_ms"])
        return out, (first, t), {"sample_type": "PAPER_FORWARD"} if out else {}

    def score_for(self, sid, sym, cv):
        r = self.scores.get(f"{sid}|{sym}")
        if r is None or r.get("strategy_config_version") != cv:
            return {"status": "UNRATED", "score": None, "confidence": "UNRATED", "source": self.score_meta.get("source"),
                    "reasons": ["NO_SCORE_FOR_THIS_CONFIG_VERSION" if r else "NOT_COMPUTED"]}
        return {"status": r["status"], "score": r["score"], "confidence": r["confidence"], "source": r["source"],
                "reasons": r["reasons"], "result_id": r.get("result_id")}

    # ---------------------------------------------------------- decision
    def _normalise(self, sym, sid, d, ev, settings, t, pol_ms, pos):
        e = settings[sid]
        tf = d.get("timeframe")
        close = (d.get("tf_bar_open_ms") or 0) + TF_MS.get(tf, 60_000 if tf == "1m" else 0)   # S11: 1m data bar
        cv = SC.config_version(e)
        plan = d.get("plan") or {}
        s = {"strategy_id": sid, "strategy_name": CLASSES[sid].name, "symbol": sym, "direction": d["result"],
             "timeframe": tf, "tf_bar_open_ms": d.get("tf_bar_open_ms"), "candle_close_ms": close,
             "settings_version": ev.get("settings_version"), "strategy_config_version": cv,
             "valid_until_ms": close + pol_ms, "received_ms": t, "reverse": bool(d.get("reverse")),
             "plan": {k: plan.get(k) for k in ("entry_ref", "stop", "target_r", "target_price", "stop_rule", "setup_id")},
             "signal_strength": None, "signal_strength_note": "strateji modelinde tanımlı değil; uydurulmaz",
             "reason_codes": [], "checks": {}}
        c = s["checks"]
        c["active_strategy"] = bool(e["active"])
        c["symbol_in_settings"] = sym in e["symbols"]
        c["timeframe_matches_settings"] = tf == e["timeframe"]
        c["candle_closed"] = close <= (ev.get("decision_cutoff_at_ms") or t)
        c["fresh"] = t <= s["valid_until_ms"]
        c["data_quality_ok"] = ev.get("data_quality_state") in DATA_OK
        side_ok = plan.get("stop") is not None and plan.get("entry_ref") is not None and (
            plan["stop"] < plan["entry_ref"] if s["direction"] == "LONG" else plan["stop"] > plan["entry_ref"])
        c["strategy_rules_ok"] = bool(plan) and plan.get("direction", s["direction"]) == s["direction"] and side_ok
        c["news_allows_direction"] = s["direction"] in (ev.get("allowed_directions") or [])
        own = pos is not None and pos.get("strategy_id") == sid
        c["reverse_rule_applicable"] = (not s["reverse"]) or own
        codes = {"active_strategy": "NOT_ACTIVE", "symbol_in_settings": "SYMBOL_NOT_IN_SETTINGS",
                 "timeframe_matches_settings": "TIMEFRAME_MISMATCH", "candle_closed": "CANDLE_NOT_CLOSED",
                 "fresh": "SIGNAL_STALE", "data_quality_ok": f"DATA_QUALITY_{ev.get('data_quality_state')}",
                 "strategy_rules_ok": "RULES_NOT_SATISFIED",
                 "news_allows_direction": f"NEWS_{ev.get('news_policy_mode') or 'BLOCKED'}",
                 "reverse_rule_applicable": "REVERSE_ONLY_FOR_OWN_POSITION"}
        s["reason_codes"] = [codes[k] for k, ok in c.items() if not ok]
        s["score"] = self.score_for(sid, sym, cv)
        return s

    def _track_challenge(self, sym, raw, pos, t):
        ch = self.challenges.get(sym)
        if ch and (pos is None or pos["position_id"] != ch["position_id"] or pos["state"] != "OPEN"):
            self.challenges.pop(sym, None)
            ch = None
        if ch:
            d = raw.get(ch["strategy_id"]) or {}
            if d.get("status") == "EVALUATED" and d.get("tf_bar_open_ms") != ch["last_tf_bar_open_ms"]:
                if d.get("result") == ch["direction"]:
                    ch["count"] += 1
                    ch["last_tf_bar_open_ms"] = d.get("tf_bar_open_ms")
                else:
                    self.challenges.pop(sym, None)
            elif d.get("status") not in ("EVALUATED", "NOT_DUE", None):
                self.challenges.pop(sym, None)          # paused / outside hours / disabled: no longer a challenge

    def decide(self, sym, ev, t, pending=None):
        """-> (records, candidate | None, action | None).  Called by the Orchestrator."""
        raw = ev.get("raw_technical_results") or {}
        did = sha("cdec", self.run_id, sym, ev.get("bar_open_ms"))
        if did in self.known:
            return [], None, None                        # same candle already decided: no duplicate
        settings = None             # ayar kopyası yalnızca bu mumda gerçekten sinyal varsa alınır (çoğu mumda yok;
        pos = self.strategy.position(sym)   # her mumda tüm strateji ayarlarının derin kopyası backtest süresinin ~%20'siydi)
        pol = self.policy.get()
        problems = self.config_problems()
        self._track_challenge(sym, raw, pos, t)
        sigs = []
        for sid in ORDER:
            d = raw.get(sid) or {}
            if d.get("status") == "EVALUATED" and d.get("result") in ("LONG", "SHORT"):
                if settings is None:
                    settings = self.strategy.settings.all()
                sigs.append(self._normalise(sym, sid, d, ev, settings, t, pol.get("signal_max_age_ms") or 0, pos))
        if not sigs:
            if pos is None:
                self.conflicts.pop(sym, None)
            return [], None, None
        out = []
        for s in sigs:
            out += self._emit("signal_in", {"record_id": sha("csig", self.run_id, sym, s["strategy_id"], s["tf_bar_open_ms"],
                                                             s["direction"]),
                                            "symbol": sym, "at_ms": t, "strategy_id": s["strategy_id"],
                                            "raw": raw.get(s["strategy_id"]), "normalised": s,
                                            "evaluation_id": ev.get("evaluation_id")})
        # SCORE_BASED_REPLACE challenge: started by the first opposing signal against another owner
        if pos is not None and pos["state"] == "OPEN" and pol.get("position_policy") == "SCORE_BASED_REPLACE":
            opp = [s for s in sigs if not s["reason_codes"] and s["strategy_id"] != pos["strategy_id"]
                   and s["direction"] != pos["direction"]]
            ch = self.challenges.get(sym)
            if opp and not ch:
                best = sorted(opp, key=lambda s: (0 if s["score"]["status"] == "RATED" else 1,
                                                  -(s["score"]["score"] or 0), ORDER.index(s["strategy_id"])))[0]
                self.challenges[sym] = {"strategy_id": best["strategy_id"], "direction": best["direction"], "count": 1,
                                        "last_tf_bar_open_ms": best["tf_bar_open_ms"], "started_ms": t,
                                        "position_id": pos["position_id"], "owner": pos["strategy_id"]}
        owner_score = None
        if pos is not None and pos.get("strategy_id") in settings:
            owner_score = self.score_for(pos["strategy_id"], sym, SC.config_version(settings[pos["strategy_id"]]))
        inp = {"symbol": sym, "t": t, "bar_open_ms": ev.get("bar_open_ms"), "signals": sigs,
               "position": None if pos is None else {k: pos.get(k) for k in ("position_id", "strategy_id", "direction",
                                                                              "state", "opened_ms", "avg_entry", "stop")},
               "pending": pending, "challenge": copy.deepcopy(self.challenges.get(sym)), "owner_score": owner_score,
               "last_replace_ms": self.last_replace_ms.get(sym), "replace_mode_allowed": self.replace_mode_allowed(),
               "config_problems": problems, "mode": self.mode}
        dec = decide_pure(inp, pol)
        sel = dec["selected"]
        rec = {"record_id": did, "decision_id": did, "symbol": sym, "at_ms": t, "decision_timestamp": t,
               "decision_timestamp_utc": DC.iso(t), "decision_candle_timestamp": ev.get("bar_open_ms"),
               "decision_candle_close_ms": ev.get("bar_close_ms") or ((ev.get("bar_open_ms") or 0) + DC.INTERVAL_MS),
               "strategy_id": dec["strategy_id"], "strategy_config_version": sel["strategy_config_version"] if sel else None,
               "strategy_timeframe": sel["timeframe"] if sel else None, "target_direction": dec["target_direction"],
               "intent": dec["intent"], "strategy_quality_score": sel["score"]["score"] if sel else None,
               "score_confidence": sel["score"]["confidence"] if sel else None,
               "score_source": sel["score"].get("source") if sel else None,
               "conflicting_strategy_ids": dec["conflicting_strategy_ids"],
               "current_virtual_positions": self.virtual_positions(sym, t),
               "proposed_position_change": dec["proposed_position_change"], "reason_codes": dec["reason_codes"],
               "decision_status": dec["decision_status"], "rejected": dec["rejected"], "selected": sel,
               "candidates": sigs, "score_margin": dec.get("score_margin"), "challenge": dec.get("challenge"),
               "policy": pol, "policy_version": self.policy.version,
               "scoring_version": SC.scoring_version(self.scoring) if self.scoring else None,
               "explanation": self.explain(dec), "inputs": inp,
               "inputs_hash": sha(json.dumps(inp, sort_keys=True, default=str), json.dumps(pol, sort_keys=True)),
               "evaluation_id": ev.get("evaluation_id"), "signal_id": None, "outcome": None,
               "llm": "kullanılmıyor; deterministik kod"}
        cand, action = None, None
        if dec["decision_status"] == "SELECTED":
            reverse_of = dec["proposed_position_change"].get("close_position_id") if dec["intent"] == "REVERSE" else None
            replace_of = dec["proposed_position_change"].get("close_position_id") if dec["action"] else None
            supporters = [s["strategy_id"] for s in sigs if not s["reason_codes"] and s["direction"] == sel["direction"]]
            supporters = [sel["strategy_id"]] + [x for x in supporters if x != sel["strategy_id"]]
            crecs, cand = self.strategy.build_candidate(sym, ev.get("bar_open_ms"), sel["strategy_id"], supporters,
                                                        reverse_of=reverse_of, replace_of=replace_of,
                                                        extra={"coordinator_decision_id": did,
                                                               "strategy_config_version": sel["strategy_config_version"],
                                                               "coordinator_score": sel["score"],
                                                               "portfolio_context": self.portfolio(t)})
            out += crecs
            if cand is None:
                rec.update(decision_status="REJECTED", reason_codes=rec["reason_codes"] + ["CANDIDATE_BUILD_FAILED"])
            else:
                rec["signal_id"] = cand["signal_id"]
                self.by_signal[cand["signal_id"]] = {"decision_id": did, "strategy_id": sel["strategy_id"],
                                                     "strategy_config_version": sel["strategy_config_version"]}
                action = dec["action"]
                if action:
                    self.last_replace_ms[sym] = t
                    self.challenges.pop(sym, None)
        for r in dec["rejected"]:
            if hasattr(self.strategy, "_summ_block") and r["reason"] not in ("CHANGE_PENDING",):
                self.strategy._summ_block(r["strategy_id"], sym, t, "COORD:" + r["reason"].split(",")[0])
        if dec["decision_status"] == "CONFLICT" and pos is not None:
            lst = self.conflicts.setdefault(sym, [])
            lst.append({"decision_id": did, "at_ms": t, "owner": pos["strategy_id"], "position_id": pos["position_id"],
                        "challengers": dec["conflicting_strategy_ids"], "policy": pol["position_policy"]})
            del lst[:-20]
        elif pos is None:
            self.conflicts.pop(sym, None)
        self.last_decision_ms = t
        self.decisions.append(rec)
        out += self._emit("decision", rec)
        return out, cand, action

    def explain(self, dec):
        codes = dec["reason_codes"]
        sel = dec.get("selected")
        if dec["decision_status"] == "SELECTED":
            sc = sel["score"]
            s = (f"{sel['strategy_name']} seçildi ({sel['direction']}, {sel['timeframe']}); puan "
                 f"{sc['score'] if sc['status'] == 'RATED' else 'UNRATED'}")
            if "UNRATED_PRIORITY_ORDER" in codes:
                s += "; puan yok, sabit strateji sırası kullanıldı (çakışma yok)"
            if dec["intent"] == "REVERSE":
                s += ". " + TEXT["OWNER_REVERSE_RULE"]
            if dec["intent"] == "CLOSE":
                s += ". " + TEXT["REPLACE_PENDING_CLOSE"]
            return s + ". Risk Yöneticisi onayı bekleniyor."
        for c in codes:
            k = c.split(":")[0]
            if k in TEXT:
                return TEXT[k]
            if k.startswith("DATA_QUALITY"):
                return TEXT["DATA_QUALITY"]
            if k.startswith("NEWS_"):
                return TEXT["NEWS_BLOCKED"]
        return TEXT["NO_ELIGIBLE"] + (" (" + ", ".join(codes) + ")" if codes else "")

    # ------------------------------------------------------------ outcome
    RISK_TEXT = {"TOTAL_RISK_LIMIT": "toplam risk sınırı", "GROSS_NOTIONAL_LIMIT": "toplam maruziyet sınırı",
                 "MAX_POSITIONS": "pozisyon sayısı sınırı", "DAILY_LOSS_LIMIT": "günlük zarar sınırı",
                 "DRAWDOWN_LOCK": "düşüş kilidi", "LEVERAGE_LIMIT": "kaldıraç sınırı", "MARGIN_PER_TRADE_LIMIT": "işlem başı azami teminat", "KILL_SWITCH": "kill-switch"}

    def outcome(self, cand, run, t) -> list[dict]:
        if not cand or not cand.get("coordinator_decision_id"):
            return []
        did = cand["coordinator_decision_id"]
        o = run.get("outcome")
        risk = run.get("risk") or {}
        txt = {"SIMULATED_ORDER_SUBMITTED": "Risk onayladı; simülasyon emri oluşturuldu (backtest/test).",
               "BINANCE_DEMO_ORDER_SUBMITTED": "Risk onayladı; emir Binance Demo'ya gönderildi.",
               "REVERSE_PENDING": TEXT["REPLACE_PENDING_CLOSE"], "REPLACE_PENDING": TEXT["REPLACE_PENDING_CLOSE"],
               "EXECUTION_REJECTED": "Risk onayladı; paper yürütme emri reddetti.",
               "BLOCKED": "Risk'e gönderilmedi: orkestratör engeli (" + ", ".join(run.get("outcome_reasons") or []) + ")."
               }.get(o)
        if o in ("RISK_REJECTED", "RISK_HALT"):
            why = [self.RISK_TEXT.get(c, c) for c in (risk.get("reason_codes") or run.get("outcome_reasons") or [])]
            txt = "Risk Yöneticisi " + ", ".join(why) + " nedeniyle işlemi reddetti."
        if o == "REVERSE_DROPPED":
            txt = "Pozisyon değişimi iptal: kapanış aday süresi içinde doğrulanmadı; yeni yön açılmadı, uzlaştırma kaydı."
        rec = {"record_id": sha("cout", did, o, run.get("run_id")), "decision_id": did, "symbol": cand["symbol"],
               "at_ms": t, "signal_id": cand["signal_id"], "orchestrator_run_id": run.get("run_id"), "run_outcome": o,
               "run_reasons": run.get("outcome_reasons"), "risk": risk or None, "execution": run.get("execution"),
               "status_after": "RISK_PENDING" if o in ("REVERSE_PENDING", "REPLACE_PENDING") else
               ("EXECUTED_PAPER" if o == "SIMULATED_ORDER_SUBMITTED" else
                "EXECUTED_BINANCE_DEMO" if o == "BINANCE_DEMO_ORDER_SUBMITTED" else o), "text": txt or o}
        for d in self.decisions:
            if d["decision_id"] == did:
                d["outcome"] = rec
        return self._emit("decision_outcome", rec)

    # --------------------------------------------------- virtual positions
    def _price(self, sym, t, p):
        if self.risk is not None:
            try:
                px = self.risk.price(sym, t, self.risk.r.valuation_price)
                if px:
                    return px, "risk değerleme fiyatı"
            except Exception:                         # noqa: BLE001
                pass
        return p.get("avg_entry"), "giriş fiyatı (güncel fiyat yok)"

    def virtual_positions(self, sym, t):
        ex = self.execution
        out = []
        for p in (ex.positions.values() if ex else []):
            if p["symbol"] != sym or p["state"] == "CLOSED":
                continue
            m = self.by_signal.get(p.get("candidate_id")) or {}
            out.append({"position_id": p["position_id"], "strategy_id": p.get("strategy_id"), "direction": p["direction"],
                        "qty": p["qty"], "entry_ms": p["opened_ms"], "avg_entry": p["avg_entry"], "stop": p["stop"],
                        "target": p.get("target"), "state": p["state"],
                        "strategy_config_version": m.get("strategy_config_version"),
                        "exit_rules": p.get("target_formula")})
        return out

    def observe(self, t) -> list[dict]:
        """Virtual-position state changes (persisted)."""
        out = []
        ex = self.execution
        for p in (ex.positions.values() if ex else []):
            st = p["state"]
            if self.pos_state.get(p["position_id"]) == st:
                continue
            self.pos_state[p["position_id"]] = st
            m = self.by_signal.get(p.get("candidate_id")) or {}
            out += self._emit("virtual_position", {
                "record_id": sha("cvpos", p["position_id"], st), "symbol": p["symbol"], "at_ms": t,
                "position_id": p["position_id"], "strategy_id": p.get("strategy_id"), "direction": p["direction"],
                "qty": p["qty"], "entry_qty": p["entry_qty"], "entry_ms": p["opened_ms"], "avg_entry": p["avg_entry"],
                "stop": p["stop"], "target": p.get("target"), "state": st, "exit_reason": p.get("exit_reason"),
                "closed_ms": p.get("closed_ms"), "strategy_config_version": m.get("strategy_config_version"),
                "decision_id": m.get("decision_id"), "candidate_id": p.get("candidate_id")})
            if st == "CLOSED":
                self.conflicts.pop(p["symbol"], None)
        return out

    def _pairs(self, sid, settings):
        """Core symbols always; a scanned coin only where this strategy selected it."""
        core = list(getattr(self.cfg, "symbols", []))
        known = set(getattr(self.strategy, "ss", {}) or {})
        extra = sorted(s for s in (settings.get(sid) or {}).get("symbols", []) if s not in core and s in known)
        return core + extra

    def portfolio(self, t):
        syms = list(getattr(self.cfg, "symbols", []))
        if self.execution is not None:
            syms += sorted({p["symbol"] for p in self.execution.positions.values()
                            if p["state"] != "CLOSED" and p["symbol"] not in syms})
        lev = getattr(getattr(self.risk, "r", None), "leverage", None) if self.risk else None
        out = {}
        for sym in syms:
            vp = self.virtual_positions(sym, t)
            alloc = {sid: {"direction": "FLAT", "qty": 0.0} for sid in ORDER}
            net = gross = 0.0
            px_note = None
            for p in vp:
                px, px_note = self._price(sym, t, p)
                n = (p["qty"] or 0) * (px or 0)
                side = 1 if p["direction"] == "LONG" else -1
                net += side * n
                gross += abs(n)
                if p["strategy_id"] in alloc:
                    alloc[p["strategy_id"]] = {"direction": p["direction"], "qty": p["qty"], "notional_usdt": n,
                                               "state": p["state"], "position_id": p["position_id"]}
            out[sym] = {"allocations": alloc, "net_notional_usdt": net, "gross_notional_usdt": gross,
                        "margin_estimate_usdt": (gross / lev) if lev else None, "price_source": px_note,
                        "leverage_assumed": lev}
        tot_g = sum(v["gross_notional_usdt"] for v in out.values())
        return {"symbols": out, "total_gross_notional_usdt": tot_g,
                "total_net_notional_usdt": sum(v["net_notional_usdt"] for v in out.values()),
                "total_margin_estimate_usdt": (tot_g / lev) if lev else None,
                "note": "Strateji tahsisleri yürütme kaydındaki paper pozisyonlarıdır (sembol başına tek pozisyon). "
                        "Netleşme tahsis veya risk bilgisini silmez; brüt ayrıca gösterilir."}

    # --------------------------------------------------------------- views
    def status(self, t):
        probs = self.config_problems()
        pending = sum(len(v) for v in self.conflicts.values())
        if probs:
            return "BLOCKED", probs
        reasons = []
        if self.storage_failed:
            reasons.append("STORAGE_FAILURE")
        if self.score_meta.get("problems"):
            reasons += self.score_meta["problems"]
        if self.execution is not None and getattr(self.execution, "inconsistent", False):
            reasons.append("EXECUTION_LEDGER_INCONSISTENT")
        if reasons and not set(reasons) <= {"BACKTEST_RUN_NO_SCORES"}:
            return "DEGRADED", reasons
        if pending:
            return "CONFLICT", [f"PENDING_CONFLICTS:{pending}"]
        last = self.decisions[-1] if self.decisions else None
        if last and (last.get("outcome") or {}).get("status_after") == "RISK_PENDING":
            return "ACTIVE", ["CHANGE_PENDING"]
        if last and t - (last.get("decision_timestamp") or 0) < 15 * 60_000 and last["decision_status"] == "SELECTED":
            return "ACTIVE", ["RECENT_DECISION"]
        return "READY", []

    def card(self, t):
        st, why = self.status(t)
        last = self.decisions[-1] if self.decisions else None
        lastsel = next((d for d in reversed(self.decisions) if d["decision_status"] == "SELECTED"), None)
        return {"status": st, "reasons": why, "last_decision_ms": self.last_decision_ms,
                "pending_conflicts": sum(len(v) for v in self.conflicts.values()),
                "last_selected": None if lastsel is None else {"strategy_id": lastsel["strategy_id"],
                                                               "symbol": lastsel["symbol"],
                                                               "direction": lastsel["target_direction"],
                                                               "at_ms": lastsel["decision_timestamp"],
                                                               "explanation": lastsel["explanation"]},
                "last_risk_status": None if last is None else ((last.get("outcome") or {}).get("text")
                                                               or last["decision_status"]),
                "last_decision_status": last["decision_status"] if last else None}

    def view(self, t, limit=150):
        pol = self.policy.get()
        settings = self.strategy.settings.all() if hasattr(self.strategy, "settings") else {}
        scores = []
        for sid in ORDER:
            for sym in self._pairs(sid, settings) if settings else getattr(self.cfg, "symbols", []):
                r = self.scores.get(f"{sid}|{sym}")
                cv = SC.config_version(settings[sid]) if sid in settings else None
                scores.append({"strategy_id": sid, "name": CLASSES[sid].name, "symbol": sym,
                               "timeframe": (settings.get(sid) or {}).get("timeframe"), "strategy_config_version": cv,
                               "settings_version": getattr(self.strategy.settings, "version", None),
                               **({k: r.get(k) for k in ("status", "score", "confidence", "reasons", "metrics",
                                                          "components", "period", "source", "result_id",
                                                          "computed_at_ms", "sample_type")} if r else
                                  {"status": "UNRATED", "score": None, "confidence": "UNRATED",
                                   "reasons": ["NOT_COMPUTED"]})})
        pend = {}
        orch = getattr(self, "orchestrator", None)
        if orch is not None:
            for sym, p in orch.reverse_pending.items():
                c = p["cand"]
                pend[sym] = {"kind": "REPLACE" if c.get("replace_of") else "REVERSE", "signal_id": c["signal_id"],
                             "owner_strategy": c.get("owner_strategy"), "direction": c.get("direction"),
                             "since_ms": p.get("since"), "valid_until_ms": c.get("valid_until_ms")}
        return {"now_ms": t, "card": self.card(t), "mode": self.mode, "config_problems": self.config_problems(),
                "policy": pol, "policy_version": self.policy.version, "policy_updated_at_ms": self.policy.updated_at_ms,
                "policy_options": {"position_policy": ["HOLD_EXISTING", "SCORE_BASED_REPLACE"],
                                   "unrated_single_signal": ["ALLOW", "BLOCK"],
                                   "not_offered": {"ALLOW_OPPOSING_ALLOCATIONS": "yürütme modeli sembol başına tek "
                                                   "pozisyon tutar; karşıt tahsisler güvenilir biçimde muhasebeleşemez"},
                                   "same_direction_add": "desteklenmiyor (yürütme modeli sembol başına tek pozisyon)"},
                "risk_link": "Koordinatör kararları Risk Yöneticisine gider; Risk vetosu, pozisyon/günlük zarar "
                             "limitleri ve kill-switch puandan üstündür.",
                "scoring": SC.explain(self.scoring) if not SC.validate_scoring(self.scoring) else None,
                "scoring_problems": SC.validate_scoring(self.scoring), "score_meta": self.score_meta, "scores": scores,
                "portfolio": self.portfolio(t), "pending_changes": pend,
                "conflicts": {k: v[-5:] for k, v in self.conflicts.items()},
                "challenges": copy.deepcopy(self.challenges),
                "exchange_reconciliation": {"state": "NOT_APPLICABLE_PAPER",
                                            "note": "PAPER: borsada gerçek pozisyon yok (Memobot gerçek emir göndermez); "
                                                    "sanal tahsisler yürütme kaydıyla birebir aynıdır."},
                "decisions": [_slim_dec(d) for d in list(self.decisions)[-limit:]][::-1]}

    def update_policy(self, patch, t):
        ok, err, new = self.policy.update(patch)
        if not ok:
            return False, err, None
        self._emit("policy", {"record_id": sha("cpol", self.run_id, self.policy.version, json.dumps(new, sort_keys=True)),
                              "symbol": None, "at_ms": t, "policy_version": self.policy.version, "policy": new})
        return True, [], new


def _slim_dec(d):
    keep = ("decision_id", "symbol", "decision_timestamp", "decision_candle_timestamp", "strategy_id",
            "strategy_config_version", "strategy_timeframe", "target_direction", "intent", "strategy_quality_score",
            "score_confidence", "score_source", "conflicting_strategy_ids", "proposed_position_change", "reason_codes",
            "decision_status", "rejected", "explanation", "outcome", "score_margin", "policy_version", "signal_id",
            "current_virtual_positions", "inputs_hash")
    out = {k: d.get(k) for k in keep}
    out["candidates"] = [{"strategy_id": s["strategy_id"], "strategy_name": s["strategy_name"],
                          "direction": s["direction"], "timeframe": s["timeframe"], "reason_codes": s["reason_codes"],
                          "score": s["score"], "candle_close_ms": s["candle_close_ms"],
                          "strategy_config_version": s["strategy_config_version"]} for s in d.get("candidates") or []]
    return out


__all__ = ["StrategyCoordinator", "decide_pure", "validate_policy", "STATUSES", "INTENTS"]
