"""News entry policy EVENT_GATED_V1 (deterministic).

Modes and priority:  HALTED > WAIT > LONG_ONLY / SHORT_ONLY > NORMAL.
News never opens a trade: a technical candidate from S1/S2/S4 is always required.  The
policy only gates NEW entries; protective stops, exits and closes are never blocked, and
news never resizes, reverses, widens stops or force-closes positions.

Components (scenarios for comparisons switch them on step by step):
  TECHNICAL_ONLY        nothing (explicit comparison / fallback setting only)
  CALENDAR_ONLY         scheduled-release WAIT windows
  CALENDAR_DIRECTIONAL  + temporary direction restrictions (allow-listed, price-confirmed)
  EVENT_GATED_V1        + operational / critical HALTs + news coverage requirement (default)

Everything is evaluated "as of" t: only news versions with available_at <= t, only bars
closed by t, and only price references recorded when the analysis became available.
All durations and thresholds are configurable research assumptions, not proven values.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone

from data_agent import common as DC
from news_agent import constants as NK

IV = DC.INTERVAL_MS
MIN = 60_000
SCENARIOS = ("TECHNICAL_ONLY", "CALENDAR_ONLY", "CALENDAR_DIRECTIONAL", "EVENT_GATED_V1")
PRIORITY = {"HALTED": 4, "WAIT": 3, "LONG_ONLY": 2, "SHORT_ONLY": 2, "NORMAL": 1}
FINAL_RE = re.compile(r"\b(approv(?:e|es|ed)|grant(?:s|ed)?|reject(?:s|ed)?|disapprov(?:e|es|ed)|denies|denied|"
                      r"adopt(?:s|ed)|final rule|order(?:s|ed)? approving)\b", re.I)
NOT_FINAL_RE = re.compile(r"\b(fil(?:e|es|ed|ing)|propos(?:al|ed|es|e)|application|appl(?:y|ies)|consider(?:s|ing)?|"
                          r"delay(?:s|ed)?|extend(?:s|ed)?|comment(?:s)?|seek(?:s)?|may|might|could|rumou?r|"
                          r"report(?:edly)?|expected|plans?)\b", re.I)


def ceil_bar(ms: int) -> int:
    return -(-ms // IV) * IV


def first_full_bar_close_after(ms: int) -> int:
    """Close time of the first 15m bar that starts at/after ms (fully formed after ms)."""
    return ceil_bar(ms) + IV


def iso_ms(s: str) -> int:
    return int(datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp() * 1000)


def _topic(v):
    return (v.get("calendar") or {}).get("topic") or (v.get("linked_calendar") or {}).get("topic")


def _latest(e, t):
    vs = [v for v in e["versions"] if v["available_at_ms"] <= t]
    return vs[-1] if vs else None


def _first(e, t, pred):
    for v in e["versions"]:
        if v["available_at_ms"] > t:
            return None
        if pred(v):
            return v
    return None


class NewsPolicy:
    def __init__(self, cfg, scenario: str | None = None):
        self.cfg = cfg
        self.p = cfg.strategy.policy
        self.scenario = scenario or cfg.strategy.news_policy
        assert self.scenario in SCENARIOS, self.scenario
        self.refs: dict[str, dict] = {}          # event_id -> price reference recorded at availability

    # components
    @property
    def use_calendar(self):
        return self.scenario != "TECHNICAL_ONLY"

    @property
    def use_direction(self):
        return self.scenario in ("CALENDAR_DIRECTIONAL", "EVENT_GATED_V1")

    @property
    def use_halt(self):
        return self.scenario == "EVENT_GATED_V1"

    @property
    def use_coverage(self):
        return self.scenario == "EVENT_GATED_V1" and self.p.coverage_required

    # ---------------------------------------------------------- scheduled windows
    def scheduled(self, news, symbol, t) -> tuple[list, list]:
        """(windows, unknown_time) for the configured important releases known at t."""
        wins, unknown = [], []
        topics = set(self.p.scheduled_topics)
        pre = self.p.pre_event_wait_min * MIN
        if news is not None:
            for eid, e in news.events.items():
                v = _latest(e, t)
                if v is None or _topic(v) not in topics or not NK.affects(v, symbol):
                    continue
                et = v.get("event_time") or {}
                if v["lifecycle"] == "CANCELLED":
                    continue
                if et.get("ms") is None or et.get("precision") not in ("minute", "second"):
                    if et.get("ms") is not None and et["ms"] + 2 * 86_400_000 > t:
                        unknown.append({"event_id": eid, "event_version": v["event_version"], "topic": _topic(v),
                                        "date_ms": et.get("ms"), "precision": et.get("precision"),
                                        "reason": "SCHEDULE_TIME_UNKNOWN: no WAIT window, no time invented"})
                    continue
                wins.append(self._window(_topic(v), et["ms"], None, eid, v["event_version"],
                                         v.get("summary_tr"), v["first_seen_at_ms"], "news_calendar"))
        for o in self.p.scheduled_overrides or []:
            o = o if isinstance(o, dict) else vars(o)
            if o.get("topic") not in topics:
                continue
            known = iso_ms(o["known_from_utc"]) if o.get("known_from_utc") else None
            if known is not None and known > t:
                continue
            start = iso_ms(o["start_utc"])
            end = iso_ms(o["end_utc"]) if o.get("end_utc") else None
            wins.append(self._window(o["topic"], start, end, f"override:{o['topic']}:{start}", 1,
                                     o.get("note"), known, o.get("source_url") or "config override"))
        out = []
        for w in wins:
            if w["wait_start_ms"] <= t < w["release_at_ms"]:
                w["active"] = True
            else:
                w["active"] = False
            out.append(w)
        return sorted(out, key=lambda w: w["event_time_ms"]), unknown

    def _window(self, topic, start, end, eid, ver, title, known_ms, source):
        pre = self.p.pre_event_wait_min * MIN
        assumed = False
        if topic == "fomc_press" and end is None:
            end, assumed = start + self.p.press_conference_assumed_min * MIN, True
        end_ref = end if end is not None else start
        return {"kind": "SCHEDULED_WAIT", "topic": topic, "event_id": eid, "event_version": ver,
                "title": title, "event_time_ms": start, "end_ms": end_ref, "end_is_assumed": assumed,
                "end_note": (f"assumed {self.p.press_conference_assumed_min} min duration; not a source-confirmed end"
                             if assumed else None),
                "wait_start_ms": start - pre, "release_at_ms": first_full_bar_close_after(end_ref),
                "known_since_ms": known_ms, "source": source}

    # -------------------------------------------------------- direction restrictions
    def direction_candidate(self, v, symbol=None) -> tuple[bool, str]:
        if v["news_event_type"] not in self.p.direction_allow:
            return False, "event type not in allow list"
        if v["direction"] not in ("POSSIBLY_POSITIVE", "POSSIBLY_NEGATIVE"):
            return False, "no rule-based direction"
        if v["verification"] != "PRIMARY_SUPPORTED":
            return False, "main claim not supported by a primary source"
        if v.get("history_load"):
            return False, "history load, not new information"
        if symbol is not None and symbol not in v["symbols"]:
            return False, "symbol not affected"
        prim = [it for it in v["items"] if it["tier"] == "primary"]
        if not prim:
            return False, "no primary item"
        title = prim[0]["title"] or ""
        if not FINAL_RE.search(title) or NOT_FINAL_RE.search(title):
            return False, "not a final decision (filing / proposal / rumour / comment)"
        if any("SPONSORED" in it.get("content_labels", []) for it in v["items"]):
            return False, "sponsored content"
        rel = [it for it in prim if it["published_at_ms"] is not None and it["published_precision"] in
               ("second", "minute") and not (it.get("published_note") or "").startswith("time is exactly")]
        if not rel:
            return False, "publication time not reliable"
        return True, "allow-listed final decision with primary support and a reliable time"

    def anchor_ms(self, v) -> int:
        prim = [it["published_at_ms"] for it in v["items"] if it["tier"] == "primary" and it["published_at_ms"]]
        return min(prim)

    def record_reference(self, v, quote, atr_snap, t) -> dict | None:
        """Called when a qualifying version becomes available.  The first qualifying version of
        an event fixes the reference; repeats and copies never restart it."""
        if v["event_id"] in self.refs:
            return None
        mid = None
        if quote is not None and t - quote["recv_ms"] <= self.p.quote_max_age_ms and quote["recv_ms"] <= t:
            mid = (float(quote["bid"]) + float(quote["ask"])) / 2
        ref = {"event_id": v["event_id"], "event_version": v["event_version"], "available_ms": v["available_at_ms"],
               "anchor_ms": self.anchor_ms(v), "direction": v["direction"],
               "expires_ms": self.anchor_ms(v) + self.p.direction_effect_min * MIN,
               "reference_mid": mid, "reference_quote_recv_ms": quote["recv_ms"] if quote else None,
               "reference_atr": atr_snap.get("atr14") if atr_snap else None,
               "reference_atr_bar_open_ms": atr_snap.get("bar_open_ms") if atr_snap else None,
               "claim_ids": [c["claim_id"] for c in v["claims"]], "symbols": sorted(v["symbols"]),
               "recorded_at_ms": t,
               "status": "NO_REFERENCE_PRICE" if mid is None or not (atr_snap or {}).get("atr14") else "REFERENCED"}
        self.refs[v["event_id"]] = ref
        return ref

    def directions(self, symbol, t, bars) -> tuple[list, list, list]:
        """(active restrictions, active hints for conflict, notes)."""
        active, hints, notes = [], [], []
        k = self.p.direction_confirm_atr
        for ref in self.refs.values():
            if symbol not in ref["symbols"] or ref["available_ms"] > t:
                continue
            live = t < ref["expires_ms"]
            if not live:
                notes.append({**ref, "state": "EXPIRED"})
                continue
            hints.append(ref)
            if ref["status"] != "REFERENCED":
                notes.append({**ref, "state": "NO_REFERENCE_PRICE"})
                continue
            elig = [b for b in bars if b.close_ms >= ref["available_ms"] + self.p.direction_min_wait_min * MIN
                    and b.close_ms <= t and b.close_ms < ref["expires_ms"]]
            if not elig:
                notes.append({**ref, "state": "AWAITING_PRICE_CONFIRMATION"})
                continue
            b = elig[-1]                                      # re-checked at every eligible close
            up = b.c >= ref["reference_mid"] + k * ref["reference_atr"]
            dn = b.c <= ref["reference_mid"] - k * ref["reference_atr"]
            pos = ref["direction"] == "POSSIBLY_POSITIVE"
            if (pos and up) or (not pos and dn):
                active.append({"kind": "DIRECTION", "mode": "LONG_ONLY" if pos else "SHORT_ONLY",
                               "event_id": ref["event_id"], "event_version": ref["event_version"],
                               "claim_ids": ref["claim_ids"], "start_ms": b.close_ms, "end_ms": ref["expires_ms"],
                               "reason": f"{ref['direction']} confirmed: close {b.c:.2f} vs reference mid "
                                         f"{ref['reference_mid']:.2f} ± {k}×ATR {ref['reference_atr']:.2f}",
                               "confirm_bar_open_ms": b.open_ms, "reference": ref})
            elif (pos and dn) or (not pos and up):
                notes.append({**ref, "state": "CONTRARY_REACTION", "bar_open_ms": b.open_ms, "close": b.c,
                              "note": "reaction against the hint; no permission in the opposite direction"})
            else:
                notes.append({**ref, "state": "UNCONFIRMED", "bar_open_ms": b.open_ms, "close": b.c})
        return active, hints, notes

    # ------------------------------------------------------------------- halts
    def halt_qualifies(self, v) -> bool:
        ok_ver = v["verification"] == "PRIMARY_SUPPORTED" or (
            self.p.halt_accept_secondary_reported and v["verification"] == "SECONDARY_REPORTED")
        if not ok_ver or "SPONSORED" in v.get("content_labels", []) or v.get("history_load"):
            return False
        t, lc, imp = v["news_event_type"], v["lifecycle"], v["impact"]
        if t == "EXCHANGE_MAINTENANCE":
            return lc == "ONGOING" and imp in ("HIGH", "CRITICAL")
        if t in ("NETWORK_DISRUPTION", "SECURITY_INCIDENT"):
            return lc == "ONGOING" and imp in ("HIGH", "CRITICAL")
        if t == "STABLECOIN_EVENT":
            return imp == "CRITICAL" and lc != "RESOLVED"
        return False

    def halts(self, news, data_engine, symbol, t) -> list:
        out = []
        if news is not None:
            for eid, e in news.events.items():
                v = _latest(e, t)
                if v is None or not NK.affects(v, symbol) or v.get("calendar"):
                    continue
                first = _first(e, t, self.halt_qualifies)
                if first is None:
                    continue
                pubs = [it["published_at_ms"] or it["first_seen_at_ms"] for it in first["items"]]
                origin = min(pubs) if pubs else first["first_seen_at_ms"]
                if first["available_at_ms"] - origin > self.p.halt_max_age_h * 3600_000:
                    continue                                 # old item: not a current incident
                if v["lifecycle"] in ("RESOLVED", "CANCELLED") or v["verification"] == "RETRACTED":
                    continue                                 # explicit resolution / cancel / retraction
                out.append({"kind": "HALT", "mode": "HALTED", "event_id": eid, "event_version": v["event_version"],
                            "activated_by_version": first["event_version"], "start_ms": first["available_at_ms"],
                            "end_ms": None, "claim_ids": [c["claim_id"] for c in v["claims"]],
                            "reason": f"{v['news_event_type']} {v['lifecycle']} {v['impact']} "
                                      f"({v['verification']}); stays until a resolution/cancel/retraction is published",
                            "title": (v["items"][0]["title"] if v["items"] else v.get("summary_tr"))})
        if data_engine is not None:
            info = data_engine.syms[symbol].info if symbol in data_engine.syms else None
            if info and info.get("status") not in (None, "TRADING"):
                out.append({"kind": "HALT", "mode": "HALTED", "event_id": None, "start_ms": None, "end_ms": None,
                            "reason": f"exchangeInfo status {info.get('status')} (contract not trading)"})
        return out

    # ---------------------------------------------------------------- evaluate
    def evaluate(self, symbol, t, news=None, data_engine=None, bars=()) -> dict:
        cons, notes, reasons = [], {}, []
        upcoming = None
        coverage = {"status": "NOT_USED"}
        if self.use_calendar:
            wins, unknown = self.scheduled(news, symbol, t)
            cons += [dict(w, mode="WAIT", start_ms=w["wait_start_ms"], reason=f"scheduled {w['topic']} at "
                          f"{DC.iso(w['event_time_ms'])}; re-evaluate at {DC.iso(w['release_at_ms'])}")
                     for w in wins if w["active"]]
            nxt = [w for w in wins if w["event_time_ms"] >= t or w["active"]]
            upcoming = nxt[0] if nxt else None
            notes["scheduled_time_unknown"] = unknown
        if self.use_direction:
            act, hints, dnotes = self.directions(symbol, t, bars)
            dirs = {h["direction"] for h in hints}
            if len(dirs) > 1:
                cons.append({"kind": "CONFLICT", "mode": "WAIT", "start_ms": max(h["available_ms"] for h in hints),
                             "end_ms": max(h["expires_ms"] for h in hints), "event_ids": [h["event_id"] for h in hints],
                             "reason": "opposite-direction valid news events; wait until they expire or resolve"})
            else:
                cons += act
            notes["direction"] = dnotes
        if self.use_halt:
            cons += self.halts(news, data_engine, symbol, t)
        if self.use_coverage:
            if news is None:
                coverage = {"status": "UNKNOWN", "detail": "news agent not running"}
            else:
                cov = news.coverage(symbol, t)
                req = [x for x in cov.values() if x["required"]]
                healthy = [x for x in req if x["health"] == "HEALTHY"]
                if req and not healthy:
                    coverage = {"status": "UNAVAILABLE", "missing": [x["source_id"] for x in req]}
                elif len(healthy) < len(req):
                    coverage = {"status": "PARTIAL", "missing": [x["source_id"] for x in req if x["health"] != "HEALTHY"]}
                    reasons.append("PARTIAL_NEWS_COVERAGE")
                else:
                    coverage = {"status": "COMPLETE", "missing": []}
            if coverage["status"] in ("UNAVAILABLE", "UNKNOWN"):
                cons.append({"kind": "COVERAGE", "mode": "WAIT", "start_ms": None, "end_ms": None,
                             "reason": "NEWS_COVERAGE_UNAVAILABLE: required news coverage lost; 'no news' is unknown"})
        if symbol not in NK.SYMBOLS:
            # scanned coin: coverage = macro / market-wide sources only (stated, not hidden)
            coverage = dict(coverage, scope="MACRO_AND_MARKET_WIDE_ONLY",
                            scope_note="coin'e özel haber kaynağı yok; yön ipucu üretilmez")
            reasons.append(NK.SCOPE_MACRO_ONLY)
        mode = "NORMAL"
        for c in cons:
            if PRIORITY[c["mode"]] > PRIORITY[mode]:
                mode = c["mode"]
        if mode in ("LONG_ONLY", "SHORT_ONLY") and {c["mode"] for c in cons if c["kind"] == "DIRECTION"} >= \
                {"LONG_ONLY", "SHORT_ONLY"}:
            mode = "WAIT"
        allowed = {"NORMAL": ["LONG", "SHORT"], "LONG_ONLY": ["LONG"], "SHORT_ONLY": ["SHORT"]}.get(mode, [])
        reasons += sorted({{"SCHEDULED_WAIT": "NEWS_SCHEDULED_WAIT", "DIRECTION": "NEWS_DIRECTION_RESTRICTION",
                            "HALT": "NEWS_HALT", "COVERAGE": "NEWS_COVERAGE_UNAVAILABLE",
                            "CONFLICT": "NEWS_CONFLICT_WAIT"}[c["kind"]] for c in cons})
        body = {"news_policy": self.scenario, "symbol": symbol, "evaluated_at_ms": t, "mode": mode,
                "allowed_directions": allowed, "constraints": cons, "coverage": coverage, "notes": notes,
                "upcoming": upcoming, "reason_codes": reasons}
        body["news_policy_snapshot_id"] = hashlib.sha256(json.dumps(
            {k: v for k, v in body.items() if k != "evaluated_at_ms"}, sort_keys=True, default=str).encode()
        ).hexdigest()[:24]
        body["evaluated_at_utc"] = DC.iso(t)
        return body

    def fingerprint(self, snap) -> tuple:
        return (snap["mode"], tuple(sorted((c["kind"], str(c.get("event_id"))) for c in snap["constraints"])),
                snap["coverage"].get("status"))
