"""Deterministic news engine.

Consumes raw records (``Rec`` with channel news.fetch / news.ws / news.ws_state /
news.analysis) in ingest order.  It never reads the wall clock: every time value comes
from the record (recv_ms = first_seen / analysis_available).  LIVE and REPLAY run the same
code; REPLAY uses recorded LLM analyses and never calls a model.

State is versioned: item versions, event versions and calendar versions are appended,
never overwritten, each with ``available_ms``.  ``context`` answers "what was known at
decision_cutoff_at" by taking, per event, the newest version available at that time.
"""
from __future__ import annotations

import base64
import hashlib
import re
from collections import OrderedDict
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from data_agent import common as DC
from data_agent.storage import StorageError

from . import constants as K
from .parse import (ParseError, TimeValue, parse_binance_page, parse_binance_ws_message, parse_feed, parse_fomc,
                    parse_ics, parse_tether_page)
from .rules import analyse
from .sources import BY_ID, interval_s

DAY = 86_400_000
STOP = set("a an the of to in on for and or is are be by with at from as its it this that will has have new "
           "after over into about says say amid vs".split())
BLS_RELEASES = {"consumer price index": "cpi", "employment situation": "empsit", "producer price index": "ppi",
                "job openings and labor turnover": "jolts", "employment cost index": "eci",
                "fomc press conference": "fomc_press", "fomc rate decision": "fomc_decision",
                "fomc statement": "fomc_decision"}
EVENT_TR = {"MACRO_RELEASE": "Makro veri açıklaması", "MONETARY_POLICY": "Para politikası",
            "REGULATORY_DECISION": "Düzenleyici karar", "ETF_EVENT": "ETF gelişmesi",
            "PROTOCOL_UPGRADE": "Protokol / sürüm", "SECURITY_INCIDENT": "Güvenlik",
            "NETWORK_DISRUPTION": "Ağ kesintisi", "EXCHANGE_MAINTENANCE": "Borsa bakımı",
            "CONTRACT_CHANGE": "Sözleşme değişikliği", "STABLECOIN_EVENT": "Stablecoin (USDT)",
            "MARKET_COMMENTARY": "Piyasa yorumu", "OTHER": "Diğer"}


def sha(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:24]


def norm_url(u: str | None) -> str | None:
    if not u:
        return None
    s = urlsplit(u.strip())
    q = [(k, v) for k, v in parse_qsl(s.query) if not k.lower().startswith(("utm_", "ref", "output"))]
    path = re.sub(r"/+$", "", s.path) or "/"
    path = re.sub(r"^/[a-z]{2}(-[A-Z]{2})?/support/", "/support/", path)      # binance locale prefixes
    return urlunsplit(("https", s.netloc.lower().removeprefix("www."), path, urlencode(q), ""))


def tokens(t: str) -> set:
    return {w for w in re.findall(r"[a-z0-9][a-z0-9.\-]+", (t or "").lower()) if w not in STOP and len(w) > 2}


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def title_dates(t: str) -> set:
    return set(re.findall(r"\b(20\d\d-\d\d-\d\d)\b", t or ""))


def ms_iso(ms):
    return DC.iso(ms) if ms is not None else None


class NewsEngine:
    def __init__(self, cfg, data_mode: str = "LIVE", store=None, llm_enabled: bool = False):
        self.cfg, self.mode, self.store = cfg, data_mode, store
        self.llm_enabled = llm_enabled
        self.items: dict[str, dict] = {}
        self.by_guid: dict[tuple, str] = {}
        self.by_url: dict[str, str] = {}
        self.by_hash: dict[str, str] = {}
        self.events: OrderedDict[str, dict] = OrderedDict()      # event_id -> {"versions": [...], "meta": {...}}
        self.sources: dict[str, dict] = {}
        self.analyses: dict[str, dict] = {}
        self.on_new_item = None          # callable(item, version, source_id): gölge duygu analizi (karar yolu DEĞİL)
        self.storage_failed = False
        self.now_ms = 0
        self.pending_llm: list[dict] = []                        # LIVE: work for the LLM worker

    # -------------------------------------------------------------- restore
    def restore(self) -> dict:
        """Reload persisted state so a restart does not republish known items as new."""
        if self.store is None:
            return {}
        for sid, st in self.store.source_states().items():
            self.sources[sid] = st
            st["checks"] = self.store.recent_checks(sid, 200)
        versions: dict[str, list] = {}
        for item_id, v in self.store.item_versions():
            versions.setdefault(item_id, []).append(v)
        for r in self.store.items():
            it = {"item_id": r[0], "source_id": r[1], "guid": r[2], "url_norm": r[3], "first_seen_ms": r[4],
                  "ingest_seq": r[5], "history_load": bool(r[6]), "event_id": r[7], "claim_id": r[8],
                  "versions": versions.get(r[0], [])}
            self._index(it)
        for ev in self.store.event_versions():
            e = self.events.setdefault(ev["event_id"], {"versions": [], "meta": ev.get("_meta") or {}})
            e["versions"].append(ev)
            e["meta"] = ev.get("_meta") or e["meta"]
        self.analyses = self.store.analyses()
        return {"items": len(self.items), "events": len(self.events), "sources": len(self.sources)}

    def _index(self, it):
        self.items[it["item_id"]] = it
        if it.get("guid"):
            self.by_guid[(it["source_id"], it["guid"])] = it["item_id"]
        if it.get("url_norm"):
            self.by_url.setdefault(it["url_norm"], it["item_id"])
        for v in it.get("versions", []):
            self.by_hash.setdefault(v["content_hash"], it["item_id"])

    # ------------------------------------------------------------- dispatch
    def process(self, rec) -> list[dict]:
        self.now_ms = max(self.now_ms, rec.recv_ms)
        h = {"news.fetch": self._h_fetch, "news.ws": self._h_ws, "news.ws_state": self._h_ws_state,
             "news.analysis": self._h_analysis}.get(rec.channel)
        return h(rec) if h else []

    def _persist(self, fn, *a):
        if self.store is None:
            return
        try:
            fn(*a)
            self.storage_failed = False
        except StorageError:
            self.storage_failed = True

    # ----------------------------------------------------------- source health
    def _src(self, sid) -> dict:
        return self.sources.setdefault(sid, {"source_id": sid, "checks": [], "ever_parsed": False,
                                             "last_attempt_ms": None, "last_success_ms": None,
                                             "last_status": "NOT_YET_CHECKED", "last_http_status": None,
                                             "last_error": None, "last_latency_ms": None,
                                             "newest_item_ms": None, "etag": None, "last_modified": None,
                                             "body_sha256": None, "items_seen": 0, "consecutive_failures": 0})

    def _check(self, rec, sid, status, http_status=None, detail=None, new_items=0, latency=None, stage=None):
        st = self._src(sid)
        prev = st["last_status"]
        c = {"ms": rec.recv_ms, "status": status, "http_status": http_status, "latency_ms": latency,
             "new_items": new_items, "detail": detail, "stage": stage}
        st["checks"].append(c)
        del st["checks"][:-200]
        st["last_attempt_ms"] = rec.recv_ms
        st["last_status"], st["last_http_status"], st["last_latency_ms"] = status, http_status, latency
        if status in ("OK_NEW_ITEMS", "OK_NO_NEW_ITEMS", "NOT_MODIFIED"):
            st["last_success_ms"], st["last_error"], st["consecutive_failures"] = rec.recv_ms, None, 0
        else:
            st["last_error"] = {"status": status, "stage": stage, "http_status": http_status, "detail": detail,
                                "ms": rec.recv_ms}
            st["consecutive_failures"] += 1
        self._persist(self.store and self.store.check, sid, c)
        self._persist(self.store and self.store.source_state, sid, {k: v for k, v in st.items() if k != "checks"})
        if prev != status:
            return [self._health_packet(sid, rec.recv_ms)]
        return []

    def _health_packet(self, sid, ms):
        st = self.sources[sid]
        return {"schema_version": K.NEWS_SCHEMA_VERSION, "event_type": "news_source_health", "data_mode": self.mode,
                "symbol": None, "snapshot_id": sha("health", sid, ms, st["last_status"]), "source_id": sid,
                "status": st["last_status"], "available_at_ms": ms, "available_at_utc": ms_iso(ms),
                "last_success_ms": st["last_success_ms"], "error": st["last_error"]}

    # ---------------------------------------------------------------- fetch
    def _h_fetch(self, rec):
        p = rec.payload or {}
        sid = p.get("source_id")
        src = BY_ID.get(sid)
        if src is None:
            return []
        st = self._src(sid)
        lat = p.get("latency_ms")
        self._persist(self.store and self.store.fetch, rec.seq, sid, rec.recv_ms, p.get("result"),
                      p.get("http_status"), p.get("body_sha256"), p.get("size"),
                      (p.get("failure") or {}).get("detail"))
        if p.get("failure"):
            f = p["failure"]
            return self._check(rec, sid, "CHECK_FAILED", f.get("http_status"), f.get("detail"), latency=lat,
                               stage=f.get("stage"))
        hs = p.get("http_status")
        hdr = p.get("headers") or {}
        if hs == 304:
            return self._check(rec, sid, "NOT_MODIFIED", 304, latency=lat)
        if hs != 200:
            return self._check(rec, sid, "CHECK_FAILED", hs, f"HTTP {hs} from source", latency=lat,
                               stage="source_http")
        st["etag"], st["last_modified"] = hdr.get("etag"), hdr.get("last-modified")
        if p.get("unchanged"):
            return self._check(rec, sid, "OK_NO_NEW_ITEMS", 200, "body identical to previous fetch", latency=lat)
        body = base64.b64decode(p["body_b64"]) if p.get("body_b64") is not None else (p.get("body") or "").encode()
        st["body_sha256"] = hashlib.sha256(body).hexdigest()
        try:
            if src.kind == "feed":
                _, _, items = parse_feed(body)
            elif src.kind == "binance_page":
                items = parse_binance_page(body)
            elif src.kind == "tether_page":
                items = parse_tether_page(body)
            elif src.kind in ("ics", "fomc_html"):
                entries = parse_ics(body) if src.kind == "ics" else parse_fomc(body)
                out = self._calendar(rec, src, entries)
                st["ever_parsed"] = True
                return out + self._check(rec, sid, "OK_NEW_ITEMS" if out else "OK_NO_NEW_ITEMS", 200,
                                         new_items=len(out), latency=lat)
            else:
                return []
        except ParseError as e:
            return self._check(rec, sid, "PARSE_FAILED", 200, f"{e.kind}: {e.detail}", latency=lat, stage="parse")
        first_load = not st["ever_parsed"]
        out = []
        new = 0
        for it in items:
            res = self._item(rec, src, it, first_load)
            if res is not None:
                new += 1
                out += res
        st["ever_parsed"] = True
        st["items_seen"] += new
        return out + self._check(rec, sid, "OK_NEW_ITEMS" if new else "OK_NO_NEW_ITEMS", 200,
                                 new_items=new, latency=lat)

    def _h_ws(self, rec):
        try:
            it = parse_binance_ws_message(rec.payload_text if not isinstance(rec.payload, dict) or
                                          "raw" not in rec.payload else rec.payload["raw"])
        except (ValueError, KeyError, TypeError) as e:
            return self._check(rec, "binance_announcements_ws", "PARSE_FAILED", None, repr(e), stage="parse")
        if it is None:
            return []
        out = self._item(rec, BY_ID["binance_announcements_ws"], it, False) or []
        return out + self._check(rec, "binance_announcements_ws", "OK_NEW_ITEMS" if out else "OK_NO_NEW_ITEMS")

    def _h_ws_state(self, rec):
        p = rec.payload or {}
        if p.get("state") == "down":
            return self._check(rec, "binance_announcements_ws", "CHECK_FAILED", (p.get("diag") or {}).get("http_status"),
                               p.get("detail"), stage=(p.get("diag") or {}).get("stage"))
        return self._check(rec, "binance_announcements_ws", "OK_NO_NEW_ITEMS")

    # ---------------------------------------------------------------- items
    def _item(self, rec, src, fi, first_load) -> list | None:
        """Returns packets if the item is new or a new version, None if already known."""
        url_n = norm_url(fi.link)
        content = f"{fi.title}\n{fi.summary}".strip().lower()
        chash = sha("content", re.sub(r"\s+", " ", content))
        guid = fi.guid or url_n or chash
        iid = self.by_guid.get((src.id, guid)) or (self.by_url.get(url_n) if url_n and
                                                    self.items.get(self.by_url.get(url_n), {}).get("source_id") == src.id
                                                    else None)
        pub, upd = fi.published, fi.updated
        version = {"title": fi.title, "summary": fi.summary[:1500], "link": fi.link, "categories": fi.categories,
                   "published": pub.to_dict(), "updated": upd.to_dict(), "content_hash": chash,
                   "available_ms": rec.recv_ms, "ingest_seq": rec.seq, "extra": fi.extra}
        if iid is not None:
            it = self.items[iid]
            last = it["versions"][-1]
            if last["content_hash"] == chash:
                return None                                     # duplicate delivery / restart
            version["version"] = last["version"] + 1
            version["change"] = "source_updated"
            it["versions"].append(version)
            self._persist(self.store and self.store.item_version, iid, version)
            return self._attach(rec, src, it, version, updated=True)
        iid = sha("item", src.id, guid)
        copy_of = self.by_hash.get(chash)
        stale = pub.ms is not None and rec.recv_ms - pub.ms > self.cfg.news.history_load_age_s * 1000
        it = {"item_id": iid, "source_id": src.id, "guid": guid, "url_norm": url_n, "first_seen_ms": rec.recv_ms,
              "ingest_seq": rec.seq, "history_load": bool(first_load or stale), "event_id": None, "claim_id": None,
              "copy_of": copy_of if copy_of and self.items[copy_of]["source_id"] != src.id else None,
              "versions": []}
        version["version"] = 1
        it["versions"].append(version)
        self._index(it)
        out = self._attach(rec, src, it, version, updated=False)
        self._persist(self.store and self.store.item, it)
        if self.on_new_item is not None:
            try:
                self.on_new_item(it, version, src.id)
            except Exception:                                   # noqa: BLE001 - gölge mod haber akışını bozamaz
                pass
        self._persist(self.store and self.store.item_version, iid, version)
        return out

    def _attach(self, rec, src, it, version, updated) -> list:
        a = analyse(src, {"title": version["title"], "summary": version["summary"],
                          "categories": version["categories"], "link": version["link"], "guid": it["guid"]})
        version["analysis"] = a
        if not a["symbols"]:
            version["relevant"] = False
            return []
        version["relevant"] = True
        return self._group(rec, src, it, version, a)

    # --------------------------------------------------------------- events
    def _origin(self, it) -> str:
        """Copies of the same text from different outlets are one origin, not independent reports."""
        base = it.get("copy_of") or it["item_id"]
        while self.items.get(base, {}).get("copy_of"):
            base = self.items[base]["copy_of"]
        return BY_ID[self.items[base]["source_id"]].publisher if base in self.items else base

    def _find_event(self, it, version, a):
        ttl, tdates = tokens(version["title"]), title_dates(version["title"])
        t_ms = version["published"]["ms"] or it["first_seen_ms"]
        best, best_s = None, 0.0
        cal_topic = calendar_topic(BY_ID[it["source_id"]], version["title"])
        for eid, e in reversed(self.events.items()):
            m = e["meta"]
            if m.get("calendar"):
                # a published release joins its scheduled calendar entry (same indicator, same day ±1)
                if cal_topic and m.get("topic") == cal_topic and m.get("anchor_ms") is not None \
                        and abs(m["anchor_ms"] - t_ms) <= 36 * 3600_000:
                    return eid
                continue
            if not m["claims"]:
                continue
            if m["event_type"] != a["event_type"] or not set(m["symbols"]) & set(a["symbols"]):
                continue
            if abs(m["anchor_ms"] - t_ms) > 36 * 3600_000:
                continue
            if tdates and m.get("title_dates") and not (tdates & set(m["title_dates"])):
                continue                                   # different explicit dates: never merge
            s = max(jaccard(ttl, set(c["tokens"])) for c in m["claims"].values())
            if it["url_norm"] and it["url_norm"] in m.get("urls", []):
                s = 1.0
            if version["content_hash"] in m.get("hashes", []):
                s = 1.0
            if a["stance"] in ("denies", "retracts") and s > 0.15:
                s = max(s, 0.4)
            if s >= 0.4 and s > best_s:
                best, best_s = eid, s
        return best

    def _group(self, rec, src, it, version, a) -> list:
        eid = it.get("event_id")
        if eid is None:
            eid = self._find_event(it, version, a)
        new_event = eid is None
        if new_event:
            eid = sha("event", it["item_id"])
            self.events[eid] = {"versions": [], "meta": {
                "event_id": eid, "event_type": a["event_type"], "symbols": dict(a["symbols"]),
                "anchor_ms": version["published"]["ms"] or it["first_seen_ms"],
                "title_dates": sorted(title_dates(version["title"])), "claims": {}, "urls": [], "hashes": [],
                "items": [], "calendar": False}}
        e = self.events[eid]
        m = e["meta"]
        it["event_id"] = eid
        for s, why in a["symbols"].items():
            m["symbols"].setdefault(s, why)
        if it["url_norm"]:
            m["urls"].append(it["url_norm"])
        m["hashes"].append(version["content_hash"])
        if it["item_id"] not in m["items"]:
            m["items"].append(it["item_id"])
        # ---- claims: similar wording = same claim; different statements stay separate
        ttl = tokens(version["title"])
        cid = it.get("claim_id")
        if cid is None:
            best, bs = None, 0.0
            for k, c in m["claims"].items():
                s = jaccard(ttl, set(c["tokens"]))
                if version["content_hash"] in c["hashes"]:
                    s = 1.0
                if s > bs:
                    best, bs = k, s
            if a["stance"] in ("denies", "retracts") and best is not None:
                cid = best                                 # a denial targets the closest claim
            elif best is not None and bs >= 0.6:
                cid = best
            else:
                cid = sha("claim", eid, it["item_id"])
                m["claims"][cid] = {"claim_id": cid, "text": version["title"], "tokens": sorted(ttl), "hashes": [],
                                    "support": [], "deny": [], "retract": [], "corrections": []}
            it["claim_id"] = cid
        c = m["claims"][cid]
        c["hashes"].append(version["content_hash"])
        entry = {"item_id": it["item_id"], "version": version["version"], "origin": self._origin(it),
                 "tier": src.tier, "publisher": src.publisher, "source_id": src.id, "ms": rec.recv_ms}
        if a["stance"] == "retracts":
            c["retract"].append(entry)
        elif a["stance"] == "denies" and c["support"] and c["support"][0]["item_id"] != it["item_id"]:
            c["deny"].append(entry)
        else:
            if a["stance"] == "corrects" or version["version"] > 1:
                c["corrections"].append(entry)
            c["support"].append(entry)
        m.setdefault("analysis", {})[it["item_id"]] = a
        ev = self._event_version(eid, rec.recv_ms, it, version, a)
        self._persist(self.store and self.store.event_version, ev)
        if self.llm_enabled and self.mode == "LIVE" and not it["history_load"]:
            self.pending_llm.append({"item_id": it["item_id"], "version": version["version"], "event_id": eid,
                                     "title": version["title"], "summary": version["summary"],
                                     "source_id": it["source_id"]})
        return [ev]

    def _verification(self, c) -> tuple[str, str]:
        primary = [x for x in c["support"] if x["tier"] == "primary"]
        origins = {x["origin"] for x in c["support"]}
        if c["retract"] and {x["origin"] for x in c["retract"]} >= origins - {None}:
            return "RETRACTED", "retracted by its own publisher(s); earlier versions are kept"
        if c["deny"]:
            who = ", ".join(sorted({x["publisher"] for x in c["deny"]}))
            return "DISPUTED", (f"denied by {who}. The denial itself is verified as published; this does not "
                                "establish that the original claim is false")
        if primary:
            return "PRIMARY_SUPPORTED", (f"published by the primary source {primary[0]['publisher']}; scope: what that "
                                         "source states, not independent confirmation of every detail")
        if len(origins) >= 2:
            return "SECONDARY_REPORTED", f"reported by {len(origins)} independent outlets: {', '.join(sorted(origins))}"
        return "UNVERIFIED", "single secondary report (copies of the same text are not independent)"

    def _event_version(self, eid, ms, it, version, a) -> dict:
        e = self.events[eid]
        m = e["meta"]
        prev = e["versions"][-1] if e["versions"] else None
        claims = []
        for c in m["claims"].values():
            v, why = self._verification(c)
            claims.append({"claim_id": c["claim_id"], "text": c["text"], "verification": v, "verification_scope": why,
                           "supporting_items": [x["item_id"] for x in c["support"]],
                           "independent_origins": sorted({x["origin"] for x in c["support"]}),
                           "denied_by": [x["item_id"] for x in c["deny"]],
                           "retracted_by": [x["item_id"] for x in c["retract"]],
                           "corrections": [x["item_id"] for x in c["corrections"]]})
        main = claims[0]
        lifecycle = a["lifecycle"]
        if prev and prev["lifecycle"] in ("ONGOING",) and lifecycle == "REPORTED":
            lifecycle = "ONGOING"                       # age or a new report never resolves an event
        if prev and prev["lifecycle"] == "SCHEDULED" and lifecycle == "REPORTED" and m["event_type"] != "MACRO_RELEASE":
            lifecycle = "SCHEDULED"
        items = []
        for iid in m["items"]:
            x = self.items[iid]
            xv = x["versions"][-1]
            s = BY_ID[x["source_id"]]
            items.append({"item_id": iid, "version": xv["version"], "source_id": s.id, "publisher": s.publisher,
                          "tier": s.tier, "url": xv["link"], "title": xv["title"],
                          "published_at_ms": xv["published"]["ms"], "published_precision": xv["published"]["precision"],
                          "published_note": xv["published"].get("note"),
                          "source_updated_at_ms": xv["updated"]["ms"], "first_seen_at_ms": x["first_seen_ms"],
                          "analysis_available_at_ms": xv["available_ms"], "ingest_sequence": x["ingest_seq"],
                          "content_labels": (m["analysis"].get(iid) or {}).get("content_labels", []),
                          "history_load": x["history_load"], "copy_of": x.get("copy_of"),
                          "title_date_hint": (xv.get("extra") or {}).get("title_date")})
        event_time = None
        extra = version.get("extra") or {}
        if prev and prev.get("calendar"):
            event_time = prev["event_time"]                 # keep the scheduled time of the calendar entry
        elif extra.get("title_date"):
            from .parse import parse_time
            event_time = parse_time(extra["title_date"]).to_dict()
            event_time["note"] = "date stated in the announcement title"
        elif version["published"]["ms"] is not None:
            event_time = dict(version["published"], note="publication time used as report time")
        summ, method = self._summary(eid, it, version, a)
        ev = {
            "schema_version": K.NEWS_SCHEMA_VERSION, "analysis_version": K.ANALYSIS_VERSION,
            "event_type": "news_event", "data_mode": self.mode,
            "event_id": eid, "event_version": (prev["event_version"] + 1) if prev else 1,
            "snapshot_id": sha("evv", eid, (prev["event_version"] + 1) if prev else 1),
            "symbol": None, "symbols": dict(m["symbols"]),
            "news_event_type": m["event_type"], "verification": main["verification"], "claims": claims,
            "lifecycle": lifecycle, "impact": a["impact"] if not prev else _max_impact(prev["impact"], a["impact"]),
            "direction": a["direction"] if a["direction"] != "UNKNOWN" or not prev else prev["direction"],
            "content_labels": sorted({lb for x in items for lb in x["content_labels"]}),
            "rationale": a["rationale"], "uncertainties": a["uncertainties"], "unknown_fields": a["unknown_fields"],
            "macro": a.get("macro") or (prev or {}).get("macro"),
            "event_time": event_time or (prev or {}).get("event_time"),
            "linked_calendar": (prev or {}).get("calendar") or (prev or {}).get("linked_calendar"),
            "items": items, "history_load": all(x["history_load"] for x in items),
            "summary_tr": summ, "summary_method": method,
            "analysis": {"method": "rules", "analysis_version": K.ANALYSIS_VERSION,
                         "llm": self._llm_ref(it, version)},
            "first_seen_at_ms": min(x["first_seen_at_ms"] for x in items),
            "available_at_ms": ms, "available_at_utc": ms_iso(ms),
            "change": ("new_event" if not prev else
                       "source_updated" if version["version"] > 1 else "new_report"),
            "_meta": {k: v for k, v in m.items() if k != "analysis"},
        }
        e["versions"].append(ev)
        return ev

    def _summary(self, eid, it, version, a):
        llm = self._llm_ref(it, version)
        if llm and llm.get("valid") and llm.get("summary_tr"):
            return llm["summary_tr"], "llm"
        pub = BY_ID[it["source_id"]].publisher
        return (f"{pub} · {EVENT_TR.get(a['event_type'], a['event_type'])} · özgün başlık: “{version['title']}”",
                "template_no_semantic_analysis")

    def _llm_ref(self, it, version):
        h = llm_input_hash(it["item_id"], version["version"], version["title"], version["summary"])
        return self.analyses.get(h)

    # ------------------------------------------------------------- analysis
    def _h_analysis(self, rec):
        """Recorded LLM result (validated before it was recorded; validated again here)."""
        from .llm import validate
        a = dict(rec.payload or {})
        ok, errs = validate(a.get("output"), a.get("input_text", ""))
        a["valid"], a["errors"] = ok, errs
        a["recv_ms"] = rec.recv_ms
        if ok:
            a["summary_tr"] = a["output"].get("summary_tr")
        self.analyses[a["input_hash"]] = a
        self._persist(self.store and self.store.analysis, a)
        it = self.items.get(a.get("item_id"))
        if not it or not it.get("event_id"):
            return []
        v = next((x for x in it["versions"] if x["version"] == a.get("version")), None)
        if v is None or "analysis" not in v:
            return []
        ev = self._event_version(it["event_id"], rec.recv_ms, it, v, v["analysis"])
        ev["change"] = "analysis_added" if ok else "analysis_failed"
        if not ok:
            ev["unknown_fields"] = dict(ev["unknown_fields"], summary_tr=K.ANALYSIS_UNAVAILABLE)
        self._persist(self.store and self.store.event_version, ev)
        return [ev]

    # -------------------------------------------------------------- calendar
    def _calendar(self, rec, src, entries) -> list:
        out = []
        expanded = []
        for ce in entries:
            if src.kind == "ics":
                name = ce.title.lower()
                topic = next((v for k, v in BLS_RELEASES.items() if k in name), None)
                if topic is None:
                    continue
                if topic in ("fomc_decision", "fomc_press"):
                    expanded.append((ce, topic, "MONETARY_POLICY", "HIGH", ce.key, ce.title))
                else:
                    expanded.append((ce, topic, "MACRO_RELEASE", "HIGH" if topic in ("cpi", "empsit") else "MEDIUM",
                                     ce.key, ce.title))
            else:
                # one meeting -> two separately handled events: the rate decision and the press
                # conference (the calendar page publishes dates only; no time is invented)
                expanded.append((ce, "fomc_decision", "MONETARY_POLICY", "HIGH", ce.key + ":decision",
                                 ce.title.replace("FOMC meeting", "FOMC rate decision")))
                expanded.append((ce, "fomc_press", "MONETARY_POLICY", "HIGH", ce.key + ":press",
                                 ce.title.replace("FOMC meeting", "FOMC press conference")))
        for ce, topic, etype, impact, key, title in expanded:
            eid = sha("cal", src.id, key)
            cancelled = ce.attrs.get("status") == "CANCELLED" or "cancel" in ce.attrs.get("kind", "")
            body = {"title": ce.title, "start": ce.start.to_dict(), "end": ce.end.to_dict(),
                    "local_time": ce.local_time, "attrs": ce.attrs, "cancelled": cancelled}
            e = self.events.get(eid)
            if e and e["meta"].get("cal_body") == body:
                continue
            if e is None:
                e = self.events[eid] = {"versions": [], "meta": {
                    "event_id": eid, "event_type": etype, "calendar": True, "topic": topic,
                    "symbols": {s: "US macro calendar: affects both contracts" for s in K.SYMBOLS},
                    "claims": {}, "items": [], "urls": [], "hashes": [], "title_dates": [],
                    "anchor_ms": (ce.end if src.kind == "fomc_html" else ce.start).ms}}
            prev = e["versions"][-1] if e["versions"] else None
            if prev is not None and not prev.get("calendar"):
                continue                                  # release already linked; keep its history
            e["meta"]["cal_body"] = body
            when = ce.end if src.kind == "fomc_html" else ce.start
            ev = {
                "schema_version": K.NEWS_SCHEMA_VERSION, "analysis_version": K.ANALYSIS_VERSION,
                "event_type": "news_event", "data_mode": self.mode, "event_id": eid,
                "event_version": (prev["event_version"] + 1) if prev else 1,
                "snapshot_id": sha("evv", eid, (prev["event_version"] + 1) if prev else 1),
                "symbol": None, "symbols": dict(e["meta"]["symbols"]), "news_event_type": etype,
                "verification": "PRIMARY_SUPPORTED",
                "claims": [{"claim_id": sha("claim", eid), "text": f"{title} scheduled",
                            "verification": "PRIMARY_SUPPORTED",
                            "verification_scope": f"listed in the official {src.publisher} calendar; the outcome is not known",
                            "supporting_items": [], "independent_origins": [src.publisher], "denied_by": [],
                            "retracted_by": [], "corrections": []}],
                "lifecycle": "CANCELLED" if cancelled else "SCHEDULED", "impact": impact, "direction": "UNKNOWN",
                "content_labels": [], "rationale": [{"field": "event_type", "value": etype,
                                                     "rationale": f"official {src.publisher} calendar entry",
                                                     "source_ref": {"source_id": src.id, "url": src.url, "guid": ce.key}}],
                "uncertainties": ((["only the meeting dates are published; statement time is not stated"]
                                   + (["a press conference after each scheduled meeting is Fed practice since 2019; "
                                       "this page entry does not state its time"] if topic == "fomc_press" else []))
                                  if src.kind == "fomc_html" else []),
                "unknown_fields": {"direction": K.ANALYSIS_UNAVAILABLE},
                "macro": {"indicator": topic, "actual": None, "previous": None, "previous_revised": None,
                          "expectation": None, "surprise": None,
                          "surprise_note": "scheduled; no result yet and no expectation source"},
                "event_time": {"ms": when.ms, "precision": when.precision, "raw": when.raw, "note": when.note,
                               "local_time": ce.local_time, "range": ce.attrs.get("date_range")},
                "items": [], "history_load": False, "calendar": {"source_id": src.id, "key": key, "topic": topic},
                "summary_tr": f"{src.publisher} takvimi · {title} · {ce.local_time or ce.attrs.get('date_range')}",
                "summary_method": "template_no_semantic_analysis",
                "analysis": {"method": "rules", "analysis_version": K.ANALYSIS_VERSION, "llm": None},
                "first_seen_at_ms": (prev or {}).get("first_seen_at_ms", rec.recv_ms),
                "available_at_ms": rec.recv_ms, "available_at_utc": ms_iso(rec.recv_ms),
                "change": "calendar_new" if not prev else "calendar_changed", "_meta": {k: v for k, v in
                                                                                       e["meta"].items()},
            }
            e["versions"].append(ev)
            self._persist(self.store and self.store.event_version, ev)
            out.append(ev)
        return out

    # --------------------------------------------------------------- context
    def coverage(self, symbol, cutoff_ms) -> dict:
        req = list(getattr(self.cfg.news.required_sources, symbol, []) or [])
        if not req and symbol not in K.SYMBOLS:          # scanned coin: macro / market-wide profile
            req = list(getattr(getattr(self.cfg, "scanner", None), "news_required_sources", []) or [])
        per = {}
        for sid in sorted(set(req) | set(self.sources)):
            src = BY_ID.get(sid)
            if src is None:
                continue
            checks = [c for c in self.sources.get(sid, {}).get("checks", []) if c["ms"] <= cutoff_ms]
            ok = [c for c in checks if c["status"] in ("OK_NEW_ITEMS", "OK_NO_NEW_ITEMS", "NOT_MODIFIED")]
            last = checks[-1] if checks else None
            max_age = max(3 * interval_s(self.cfg, src), 300) * 1000
            if not checks:
                health = "NOT_YET_CHECKED"
            elif last["status"] == "PARSE_FAILED":
                health = "PARSE_FAILED"
            elif last["status"] == "CHECK_FAILED":
                health = "CHECK_FAILED"
            elif ok and cutoff_ms - ok[-1]["ms"] > max_age:
                health = "STALE"
            else:
                health = "HEALTHY"
            per[sid] = {"source_id": sid, "publisher": src.publisher, "tier": src.tier, "required": sid in req,
                        "health": health, "last_status": last["status"] if last else "NOT_YET_CHECKED",
                        "last_attempt_ms": last["ms"] if last else None,
                        "last_success_ms": ok[-1]["ms"] if ok else None,
                        "last_error": (None if not last or last["status"] not in ("CHECK_FAILED", "PARSE_FAILED")
                                       else {"status": last["status"], "detail": last.get("detail"),
                                             "http_status": last.get("http_status"), "stage": last.get("stage")}),
                        "max_age_ms": max_age}
        return per

    def quality(self, cov: dict, analysis_failures: int) -> dict:
        req = [v for v in cov.values() if v["required"]]
        reasons = set()
        bad = [v for v in req if v["health"] != "HEALTHY"]
        for v in bad:
            reasons.add({"PARSE_FAILED": K.PARSER_ERROR, "CHECK_FAILED": K.SOURCE_UNAVAILABLE,
                         "STALE": K.SOURCE_STALE, "NOT_YET_CHECKED": K.NOT_YET_CHECKED}[v["health"]])
        if bad and len(bad) < len(req):
            reasons.add(K.PARTIAL_COVERAGE)
        if analysis_failures:
            reasons.add(K.ANALYSIS_UNAVAILABLE)
        if self.storage_failed:
            reasons.add(K.STORAGE_FAILURE)
        if self.storage_failed:
            state = "INVALID"
        elif req and all(v["health"] == "NOT_YET_CHECKED" for v in req):
            state = "WARMING_UP"
        elif req and all(v["health"] != "HEALTHY" for v in req):
            state = "STALE"
        elif any(v["health"] in ("CHECK_FAILED", "PARSE_FAILED", "STALE") for v in req):
            state = "DEGRADED"
        elif any(v["health"] == "NOT_YET_CHECKED" for v in req):
            state = "WARMING_UP"
        elif reasons:
            state = "DEGRADED"
        else:
            state = "READY"
        return {"state": state, "reason_codes": sorted(reasons),
                "scope_note": "READY = every source in the configured profile was checked successfully and "
                              "recently; it does not mean all news in the world was scanned"}

    def events_asof(self, symbol, cutoff_ms, lookback_ms=72 * 3600_000):
        current, upcoming = [], []
        for eid, e in self.events.items():
            vs = [v for v in e["versions"] if v["available_at_ms"] <= cutoff_ms]
            if not vs:
                continue
            v = vs[-1]
            if not K.affects(v, symbol):
                continue
            if v.get("calendar"):
                t = (v.get("event_time") or {}).get("ms")
                if t is not None and cutoff_ms - DAY <= t <= cutoff_ms + 14 * DAY:
                    upcoming.append(v)
                continue
            last_seen = max(x["first_seen_at_ms"] for x in v["items"])
            if cutoff_ms - last_seen <= lookback_ms or v["lifecycle"] in ("ONGOING", "SCHEDULED"):
                current.append(v)
        upcoming.sort(key=lambda v: v["event_time"]["ms"])
        current.sort(key=lambda v: -v["available_at_ms"])
        return current, upcoming

    def context(self, symbol, cutoff_ms, data_snapshot_id=None, available_at_ms=None) -> dict:
        """get_news_context: only versions with analysis_available_at <= decision_cutoff_at."""
        current, upcoming = self.events_asof(symbol, cutoff_ms)
        cov = self.coverage(symbol, cutoff_ms)
        failures = sum(1 for v in current if (v["analysis"].get("llm") or {}).get("valid") is False)
        q = self.quality(cov, failures)
        strip = lambda v: {k: x for k, x in v.items() if k != "_meta"}   # noqa: E731
        ev = [strip(v) for v in current]
        up = [strip(v) for v in upcoming]
        sid = sha("ctx", symbol, cutoff_ms, data_snapshot_id, K.ANALYSIS_VERSION,
                  ",".join(f"{v['event_id']}:{v['event_version']}" for v in ev + up),
                  ",".join(f"{k}:{v['health']}" for k, v in sorted(cov.items())))
        missing = [k for k, v in cov.items() if v["required"] and v["health"] != "HEALTHY"]
        if symbol not in K.SYMBOLS:
            q = dict(q, reason_codes=sorted(set(q["reason_codes"]) | {K.SCOPE_MACRO_ONLY}),
                     scope_note="taranan coin: yalnızca makro / piyasa geneli kaynaklar; coin'e özel haber taranmaz")
        return {
            "schema_version": K.NEWS_SCHEMA_VERSION, "analysis_version": K.ANALYSIS_VERSION,
            "event_type": "news_context", "news_snapshot_id": sid, "snapshot_id": sid,
            "data_snapshot_id": data_snapshot_id, "symbol": symbol, "interval": DC.INTERVAL,
            "decision_cutoff_at_ms": cutoff_ms, "decision_cutoff_at_utc": ms_iso(cutoff_ms),
            "cutoff_semantics": "includes versions with analysis_available_at <= decision_cutoff_at",
            "available_at_ms": available_at_ms if available_at_ms is not None else cutoff_ms,
            "available_at_utc": ms_iso(available_at_ms if available_at_ms is not None else cutoff_ms),
            "data_mode": self.mode, "events": ev, "upcoming": up,
            "coverage": {"sources": cov, "required_missing": missing,
                         "no_news_is_known": not missing,
                         "note": ("an empty event list means 'no relevant item found' only for sources that "
                                  "were checked successfully; failed sources are listed in required_missing")},
            "quality": q,
            "counts": {"events": len(ev), "upcoming": len(up),
                       "sources_checked": sum(1 for v in cov.values() if v["last_attempt_ms"] is not None),
                       "sources_healthy": sum(1 for v in cov.values() if v["health"] == "HEALTHY")},
        }

    def context_for_bar(self, pkt: dict) -> dict:
        ctx = self.context(pkt["symbol"], pkt["decision_cutoff_at_ms"], pkt["snapshot_id"], pkt["available_at_ms"])
        self._persist(self.store and self.store.context, ctx)
        return ctx


def calendar_topic(src, title: str):
    if src.topic in ("cpi", "empsit", "ppi"):
        return src.topic
    if src.topic in ("monetary_policy", "fed_all") and re.search(r"\bFOMC statement\b|\bissues FOMC\b", title, re.I):
        return "fomc_decision"
    return None


def _max_impact(a, b):
    order = ["UNKNOWN", "LOW", "MEDIUM", "HIGH", "CRITICAL"]
    return a if order.index(a) >= order.index(b) else b


def llm_input_hash(item_id, version, title, summary) -> str:
    return hashlib.sha256(f"{K.PROMPT_VERSION}|{item_id}|{version}|{title}|{summary}".encode()).hexdigest()
