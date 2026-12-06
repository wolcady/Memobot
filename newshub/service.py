"""News hub: market-wide + per-coin news and large on-chain transfers for the bot's ACTIVE coin list.

* coverage follows the active list automatically (core symbols, strategy-selected coins, scanned top-100,
  open positions) - BTC/ETH are not hard-coded;
* providers come from the provider registry (+ official project sources of the asset registry); a provider
  that needs a key and has none is API_KEY_REQUIRED, never shown as active; a failing provider is an ERROR,
  never "no news";
* fetches run as independent asyncio tasks (blocking I/O in threads) with timeout, Retry-After and bounded
  back-off; feeds already fetched by the news agent are re-used (one request per URL);
* an event = a cluster of items about the same thing (same type, overlapping assets, similar headline, 24 h).
  Verification: official source -> VERIFIED_OFFICIAL; >= 2 independent publishers (syndicated copies count
  once) -> CORROBORATED; a denial among the reports -> CONFLICTING_REPORTS; else UNVERIFIED;
* a large transfer is information, never a buy / sell signal; an unlabelled address is never called an
  exchange, an institution or a "whale".
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import re
import time
from collections import defaultdict
from datetime import datetime

from . import classify as C
from .keys import ProviderKeys
from .providers import BY_ID, PROVIDERS
from .registry import AssetRegistry
from .store import HubStore

LOOKBACK_MS = 72 * 3600_000
CLUSTER_WINDOW_MS = 24 * 3600_000
SIGNAL_LOOKBACK_MS = 24 * 3600_000
MARKET = "*MARKET*"
WHALE_MIN_FLOOR = 100_000


def now_ms():
    return int(time.time() * 1000)


def sha(*a):
    return hashlib.sha256("|".join(str(x) for x in a).encode()).hexdigest()[:20]


def scrub(text, *secrets):
    t = str(text or "")
    for s in secrets:
        if s:
            t = t.replace(s, "***")
    return re.sub(r"(auth_token|api_key)=[^&\s]+", r"\1=***", t)


class NewsHub:
    def __init__(self, data_dir=None, clock=now_ms, http=None, ws_factory=None, environ=None, keys=None):
        self.clock = clock
        self.dir = data_dir
        self.store = HubStore(os.path.join(data_dir, "news_hub.db") if data_dir else ":memory:")
        self.registry = AssetRegistry(data_dir)
        self.keys = keys or ProviderKeys(os.path.join(data_dir, "secrets") if data_dir else None, environ=environ)
        self.http = http
        self.ws_factory = ws_factory
        self.settings_path = os.path.join(data_dir, "news_hub_settings.json") if data_dir else None
        self.settings = {"disabled": [], "cryptopanic_url": BY_ID["cryptopanic"].url, "whale_min_usd": 1_000_000,
                         "alerts": True, "validity_hours": dict(C.VALIDITY_HOURS)}
        if self.settings_path and os.path.exists(self.settings_path):
            try:
                with open(self.settings_path, encoding="utf-8") as fh:
                    self.settings.update(json.load(fh))
            except (OSError, ValueError):
                pass
        self.active: dict[str, str | None] = {}
        self.entries: dict[str, dict] = {}            # base -> registry entry (active coins)
        self.symbol_base: dict[str, str] = {}
        self.state = {p.id: self._blank(p.id) for p in PROVIDERS}
        self.state.update({k: {**self._blank(k), **v} for k, v in self.store.states().items() if k in self.state})
        self.whale_status = (self.state.get("whale_alert_status") or {}).get("status_data") or None
        self.listener = None                          # alerts -> Telegram (notify service)
        self.stop: asyncio.Event | None = None
        self.tasks: list = []
        self.etags: dict = {}
        self.official_extra: dict[str, dict] = {}     # official sources from the registry that the hub fetches itself
        self._dirty = False

    # ------------------------------------------------------------------ providers state
    def _blank(self, pid):
        p = BY_ID.get(pid)
        return {"provider": pid, "name": p.name if p else pid, "kind": p.kind if p else "rss", "tier": p.tier if p else "OFFICIAL",
                "state": "NOT_YET_CHECKED", "last_ok_ms": None, "last_error": None, "last_error_ms": None,
                "last_attempt_ms": None, "items_last": 0, "items_total": 0, "url": p.url if p else None,
                "terms": p.terms if p else "", "verified": p.verified if p else "", "shared": p.shared if p else None,
                "key_name": p.key_name if p else None}

    def _set(self, pid, **kw):
        st = self.state.setdefault(pid, self._blank(pid))
        st.update(kw)
        try:
            self.store.put_state(pid, {k: v for k, v in st.items() if k != "status_data"} |
                                 ({"status_data": st.get("status_data")} if st.get("status_data") else {}))
        except Exception:                                # noqa: BLE001
            pass

    def enabled(self, pid) -> bool:
        return pid not in set(self.settings.get("disabled") or [])

    def provider_status(self, pid) -> str:
        p = BY_ID.get(pid)
        if not self.enabled(pid):
            return "DISABLED"
        if p is not None and p.key_name and not self.keys.info(p.key_name)["stored"]:
            return "API_KEY_REQUIRED"
        return self.state.get(pid, {}).get("state") or "NOT_YET_CHECKED"

    # ------------------------------------------------------------------ active coins
    def set_active(self, symbols: dict):
        """{exchange_symbol: base_asset | None}.  Called whenever the active list changes."""
        if symbols == self.active:
            return
        self.active = dict(symbols)
        res = self.registry.resolve(self.active)
        self.symbol_base = {s: e["base_asset"] for s, e in res.items()}
        self.entries = {e["base_asset"]: e for e in res.values()}
        self.official_extra = {}
        for base, e in self.entries.items():
            for src in e.get("official_sources") or []:
                sid = src.get("id") or "off_" + sha(src.get("url"))[:10]
                if sid in BY_ID or sid in ("bitcoincore_announcements", "ef_blog"):
                    if sid not in self.state:
                        self.state[sid] = {**self._blank(sid), "name": src.get("label") or sid, "tier": "OFFICIAL",
                                           "kind": src.get("kind"), "url": src.get("url"), "shared": sid, "asset": base}
                    continue
                self.official_extra[sid] = {**src, "asset": base}
                if sid not in self.state:
                    self.state[sid] = {**self._blank(sid), "name": src.get("label") or f"{base} resmî kaynak", "tier": "OFFICIAL",
                                       "kind": src.get("kind"), "url": src.get("url"), "asset": base}
        self._dirty = True

    # ------------------------------------------------------------------ ingest
    def ingest(self, pid, raw_items, publisher=None, tier=None, official_asset=None) -> int:
        t = self.clock()
        p = BY_ID.get(pid)
        n = 0
        for x in raw_items:
            title = (x.get("title") or "").strip()
            if not title:
                continue
            tags = tuple(a for a in (x.get("tags") or []) if a in self.entries)
            assets = C.match_assets(title, x.get("body") or "", self.entries, tags)
            if official_asset:
                assets[official_asset] = "projenin resmî kaynağı"
            it = {"item_id": sha(pid, x.get("key") or x.get("url") or title), "provider": pid,
                  "publisher": x.get("publisher") or publisher or (p.publisher if p else pid),
                  "tier": tier or (p.tier if p else "OFFICIAL"), "url": x.get("url"), "title": title, "body": x.get("body"),
                  "published_ms": x.get("published_ms"), "received_ms": t, "title_key": C.title_key(title),
                  "tags": list(x.get("tags") or []), "raw": x.get("raw")}
            if self.store.add_item(it, assets):
                n += 1
        if n:
            self.recluster()
        return n

    def on_shared_fetch(self, source_id, payload):
        """Tap on the news agent's fetch (same request, re-used)."""
        targets = [pid for pid, st in self.state.items() if st.get("shared") == source_id]
        if not targets:
            return
        from news_agent.parse import parse_binance_page, parse_feed
        t = self.clock()
        fail = payload.get("failure") or (None if payload.get("http_status") in (200, 304) else
                                          {"stage": "http", "detail": f"HTTP {payload.get('http_status')}"})
        for pid in targets:
            if not self.enabled(pid):
                continue
            if fail:
                self._set(pid, state="ERROR", last_error=scrub(f"{fail.get('stage')}: {fail.get('detail')}")[:200],
                          last_error_ms=t, last_attempt_ms=t)
                continue
            body = payload.get("body")
            if body is None and payload.get("body_b64"):
                import base64
                body = base64.b64decode(payload["body_b64"]).decode("utf-8", "replace")
            if payload.get("http_status") == 304 or payload.get("unchanged") or body is None:
                self._set(pid, state="OK", last_ok_ms=t, last_attempt_ms=t, items_last=0)
                continue
            try:
                if self.state[pid].get("kind") == "page":
                    items = [_feed_item(i) for i in parse_binance_page(body.encode() if isinstance(body, str) else body)]
                else:
                    _, _, fi = parse_feed(body.encode() if isinstance(body, str) else body)
                    items = [_feed_item(i) for i in fi]
            except Exception as e:                       # noqa: BLE001
                self._set(pid, state="PARSER_ERROR", last_error=f"{type(e).__name__}: {str(e)[:150]}", last_error_ms=t,
                          last_attempt_ms=t)
                continue
            n = self.ingest(pid, items, official_asset=self.state[pid].get("asset"))
            st = self.state[pid]
            self._set(pid, state="OK", last_ok_ms=t, last_attempt_ms=t, items_last=n, items_total=st.get("items_total", 0) + n)

    # ------------------------------------------------------------------ events
    def recluster(self):
        t = self.clock()
        items = self.store.recent_items(t - LOOKBACK_MS)
        clusters: list[dict] = []
        for it in sorted(items, key=lambda x: (x.get("published_ms") or x["received_ms"], x["item_id"])):
            cl = C.classify(it["title"], it.get("body") or "")
            it["_c"] = cl
            when = it.get("published_ms") or it["received_ms"]
            best = None
            for c in clusters:
                if c["type"] != cl["type"] or when - c["last"] > CLUSTER_WINDOW_MS:
                    continue
                a, b = set(c["assets"]), set(it["assets"])
                if (a or b) and not (a & b):
                    continue
                if max(C.jaccard(it["title_key"], k) for k in c["keys"]) >= 0.45:
                    best = c
                    break
            if best is None:
                best = {"type": cl["type"], "items": [], "keys": [], "assets": {}, "first": when, "last": when}
                clusters.append(best)
            best["items"].append(it)
            best["keys"].append(it["title_key"])
            best["assets"].update(it["assets"])
            best["last"] = max(best["last"], when)
        for c in clusters:
            self.store.put_event(self._event(c, t))
        self._alerts(t)

    def _event(self, c, t) -> dict:
        its = c["items"]
        official = [i for i in its if i["tier"] == "OFFICIAL"]
        lead = official[0] if official else its[0]
        cl = lead["_c"]
        sev = max((i["_c"]["severity"] for i in its), key=C.SEVERITY_ORDER.index)
        dirs = {i["_c"]["direction"] for i in its if i["_c"]["direction"] in ("POSITIVE", "NEGATIVE")}
        direction = "MIXED" if len(dirs) > 1 else (next(iter(dirs)) if dirs else cl["direction"])
        denial = any(C.DENIAL.search(i["title"]) for i in its)
        # independent publishers: syndicated copies (near-identical headline) of one story count once
        groups: list[tuple[str, str]] = []
        for i in its:
            pub = (i["publisher"] or "").lower()
            if any(pub == g[0] for g in groups):
                continue
            if any(C.jaccard(i["title_key"], g[1]) >= 0.9 for g in groups):
                continue
            groups.append((pub, i["title_key"]))
        indep = len(groups)
        if denial and len(its) > 1:
            verification = "CONFLICTING_REPORTS"
        elif official:
            verification = "VERIFIED_OFFICIAL"
        elif indep >= 2:
            verification = "CORROBORATED"
        else:
            verification = "UNVERIFIED"
        assets = dict(c["assets"])
        market_wide = not assets and c["type"] in C.MARKET_WIDE and any(i["tier"] in ("OFFICIAL", "SECONDARY", "AGGREGATOR")
                                                                        for i in its)
        if market_wide:
            assets[MARKET] = f"piyasa geneli ({C.TYPES[c['type']]}): belirli coin adı geçmiyor"
        if direction == "MIXED" or verification == "CONFLICTING_REPORTS":
            impact = {"LONG": "UNCERTAIN", "SHORT": "UNCERTAIN"}
        else:
            impact = {"LONG": C.effect(direction, "LONG"), "SHORT": C.effect(direction, "SHORT")}
        pubs = sorted({i["publisher"] for i in its})
        named = [a for a in assets if a != MARKET]
        return {"event_id": "nh-" + sha(its[0]["item_id"]), "event_type": c["type"], "event_type_tr": C.TYPES[c["type"]],
                "severity": sev, "direction": direction, "impact": impact, "verification": verification,
                "verification_tr": C.VERIF_TR[verification], "independent_sources": indep, "reports": len(its),
                "publishers": pubs, "providers": sorted({i["provider"] for i in its}), "assets": assets,
                "market_wide": market_wide, "title": lead["title"], "url": lead.get("url"), "lead_publisher": lead["publisher"],
                "lead_tier": lead["tier"], "rule": cl["rule"],
                "summary_tr": C.summary_tr(lead["publisher"], c["type"], named, lead["title"], verification, market_wide),
                "first_ms": c["first"], "last_ms": c["last"], "published_ms": lead.get("published_ms"),
                "received_ms": min(i["received_ms"] for i in its),
                "items": [{k: i.get(k) for k in ("item_id", "provider", "publisher", "tier", "url", "title", "published_ms",
                                                 "received_ms")} for i in its[:12]],
                "source_status": {p: self.provider_status(p) for p in {i["provider"] for i in its}},
                "computed_ms": t}

    def _alerts(self, t):
        if not self.settings.get("alerts", True) or self.listener is None:
            return
        for ev in self.store.events(t - 6 * 3600_000, limit=100):
            if ev["severity"] not in ("HIGH", "CRITICAL") or ev["verification"] not in ("VERIFIED_OFFICIAL", "CORROBORATED"):
                continue
            rel = [a for a in ev["assets"] if a in self.entries] or (["piyasa geneli"] if ev.get("market_wide") else [])
            if not rel or not self.store.alert_once(ev["event_id"]):
                continue
            try:
                self.listener({"event_type": "news_hub_alert", "record_kind": "news_hub_alert", "at_ms": t,
                               "event": {k: ev.get(k) for k in ("event_id", "event_type_tr", "severity", "verification_tr",
                                                                "summary_tr", "url", "lead_publisher", "impact",
                                                                "independent_sources", "first_ms")},
                               "assets": rel})
            except Exception:                            # noqa: BLE001 - an alert never breaks the hub
                pass

    # ------------------------------------------------------------------ on-chain transfers
    def on_whale(self, msg: dict) -> bool:
        if not isinstance(msg, dict) or not msg.get("blockchain") or not (msg.get("transaction") or {}).get("hash"):
            return False
        t = self.clock()
        amounts = msg.get("amounts") or []
        syms = {str(a.get("symbol") or "").upper() for a in amounts}
        assets = sorted(s for s in syms if s in self.entries)
        frm, to = str(msg.get("from") or ""), str(msg.get("to") or "")

        def lab(x):
            unk = not x or "unknown" in x.lower()
            return {"label": None if unk else x, "verification": "UNLABELED" if unk else "PROVIDER_ATTRIBUTED",
                    "note": "etiketsiz adres: borsa / kurum / balina denmez" if unk else
                    "Whale Alert'in kendi atfı; Memobot doğrulamadı"}
        tx = msg.get("transaction") or {}
        internal = bool(frm) and frm == to and "unknown" not in frm.lower()
        rec = {"network": msg["blockchain"], "tx_hash": tx["hash"], "assets": assets,
               "amounts": [{"symbol": a.get("symbol"), "amount": a.get("amount"), "value_usd": a.get("value_usd")} for a in amounts],
               "value_usd": sum(float(a.get("value_usd") or 0) for a in amounts) or None,
               "from": lab(frm), "to": lab(to), "transaction_type": msg.get("transaction_type"),
               "classification": "INTERNAL_TRANSFER_SAME_OWNER" if internal else "TRANSFER",
               "block_height": tx.get("height"), "block_status": "IN_BLOCK" if tx.get("height") else "UNKNOWN",
               "confirmations": None, "confirmations_note": "onay sayısı sağlayıcıdan gelmiyor",
               "at_ms": int(msg["timestamp"]) * 1000 if msg.get("timestamp") else None, "received_ms": t,
               "provider": "whale_alert", "text": str(msg.get("text") or "")[:300],
               "note": "Büyük transfer tek başına AL/SAT sinyali değildir."}
        new = self.store.add_transfer(rec)
        st = self.state["whale_alert"]
        self._set("whale_alert", state="OK", last_ok_ms=t, items_total=st.get("items_total", 0) + (1 if new else 0))
        return new

    def whale_symbols(self):
        """(supported active bases, {base: reason}) from the provider's own /status list."""
        ws = self.whale_status
        out, why = [], {}
        if not ws:
            return [], {b: "NOT_YET_CHECKED" for b in self.entries}
        have = defaultdict(list)
        for ch in ws.get("chains") or []:
            for s in ch.get("symbols") or []:
                have[str(s).upper()].append(ch.get("name"))
        for b in self.entries:
            if b in have:
                out.append(b)
                why[b] = "SUPPORTED:" + ",".join(sorted(have[b])[:4])
            else:
                why[b] = "UNSUPPORTED_ASSET"
        return out, why

    # ------------------------------------------------------------------ views
    def coverage(self) -> list[dict]:
        sup, why = self.whale_symbols()
        whale_key = self.keys.info("WHALE_ALERT_API_KEY")["stored"]
        cp = self.provider_status("cryptopanic")
        general = [pid for pid in ("coindesk", "cointelegraph", "binance_announcements") if self.provider_status(pid) == "OK"]
        out = []
        for sym, base in sorted(self.symbol_base.items()):
            e = self.entries.get(base) or {}
            off = e.get("official_sources") or []
            off_state = [self.provider_status(s.get("id") or "off_" + sha(s.get("url"))[:10]) for s in off]
            w = why.get(base, "NOT_YET_CHECKED")
            out.append({"symbol": sym, "base_asset": base, "canonical_asset_id": e.get("canonical_asset_id"),
                        "mapping_status": e.get("mapping_status"), "ambiguous_ticker": e.get("ambiguous_ticker"),
                        "network": e.get("network"), "contract": e.get("contract") or None,
                        "official": "NO_OFFICIAL_SOURCE" if not off else ("OK" if "OK" in off_state else off_state[0]),
                        "general_feeds_ok": general, "cryptopanic": cp,
                        "onchain": "DISABLED" if not self.enabled("whale_alert") else
                        ("API_KEY_REQUIRED" if not whale_key and w.startswith("SUPPORTED") else w),
                        "onchain_supported_chains": w.split(":", 1)[1] if w.startswith("SUPPORTED") else None,
                        "last_news_ms": self.store.last_event_ms(base), "last_transfer_ms": self.store.last_transfer_ms(base),
                        "note": "UNMAPPED: varlık eşleşmesi bilinmiyor; bu coin'e haber atanmaz" if e.get("mapping_status") != "MAPPED"
                        else None})
        return out

    def sources(self) -> list[dict]:
        out = []
        for pid, st in self.state.items():
            p = BY_ID.get(pid)
            covered = (["tüm etkin coinler (metin eşleşmesi)"] if pid in ("coindesk", "cointelegraph", "binance_announcements",
                                                                          "binance_newsroom") else
                       ["etkin coinler (sağlayıcı etiketi)"] if pid == "cryptopanic" else
                       [st.get("asset")] if st.get("asset") else ["piyasa geneli"] if pid in ("sec_press", "fed_monetary") else
                       ["zincir listesi"] if pid == "whale_alert_status" else ["desteklenen zincirlerdeki etkin coinler"])
            key = self.keys.info(p.key_name) if p is not None and p.key_name else None
            out.append({**{k: v for k, v in st.items() if k != "status_data"}, "status": self.provider_status(pid),
                        "enabled": self.enabled(pid), "assets_covered": covered,
                        "key": None if key is None else {"stored": key["stored"], "masked": key["masked"],
                                                          "source": key["source"], "env_var": key["env_var"],
                                                          "persistent_available": key["persistent_available"]}})
        return out

    def validity_ms(self, etype) -> int:
        vh = {**C.VALIDITY_HOURS, **(self.settings.get("validity_hours") or {})}
        return int(float(vh.get(etype, vh["OTHER"])) * 3_600_000)

    def annotate(self, e: dict, now: int | None = None) -> dict:
        """Validity window of an event (category setting): from publication (else first report) for N hours."""
        start = e.get("published_ms") or e.get("first_ms") or e.get("received_ms")
        until = None if start is None else start + self.validity_ms(e.get("event_type"))
        t = self.clock() if now is None else now
        return {**e, "validity_hours": self.validity_ms(e.get("event_type")) / 3_600_000, "valid_until_ms": until,
                "expired": until is not None and t >= until}

    def feed(self, asset=None, provider=None, etype=None, limit=100, since_ms=None):
        return [self.annotate(e) for e in self._feed(asset, provider, etype, limit, since_ms)]

    def _feed(self, asset=None, provider=None, etype=None, limit=100, since_ms=None):
        since = since_ms if since_ms is not None else self.clock() - 7 * 86_400_000
        if asset:
            evs = self.store.events(since, asset=asset, provider=provider, etype=etype, limit=limit)
            evs += [e for e in self.store.events(since, asset=MARKET, provider=provider, etype=etype, limit=limit)
                    if e["event_id"] not in {x["event_id"] for x in evs}]
            evs.sort(key=lambda e: -e["last_ms"])
            return evs[:limit]
        return self.store.events(since, provider=provider, etype=etype, limit=limit)

    def signal_news(self, symbol, cutoff_ms):
        """News component input for the signal score: events known by the cutoff (never later ones)."""
        base = self.symbol_base.get(symbol)
        if base is None:
            return None
        ok = [pid for pid in ("coindesk", "cointelegraph", "binance_announcements", "cryptopanic")
              if self.provider_status(pid) == "OK"]
        miss = [pid for pid in ("coindesk", "cointelegraph", "binance_announcements") if self.provider_status(pid) != "OK"]
        if not ok:
            return {"items": [], "available": False, "missing_sources": miss}
        look = max(self.validity_ms(t) for t in C.TYPES)
        # known by the cutoff (received) and still valid at the cutoff (category validity); later news never counts
        evs = [a for a in (self.annotate(e, cutoff_ms) for e in self._feed(asset=base, since_ms=cutoff_ms - look, limit=50))
               if a["received_ms"] <= cutoff_ms and not a["expired"]]
        return {"items": [{"id": e["event_id"], "direction": e["direction"] if e["direction"] in ("POSITIVE", "NEGATIVE") else "UNKNOWN",
                           "verified": e["verification"] in ("VERIFIED_OFFICIAL", "CORROBORATED"),
                           "conflicting": e["verification"] == "CONFLICTING_REPORTS", "severity": e["severity"],
                           "title": e["summary_tr"], "url": e.get("url"), "publisher": e.get("lead_publisher"),
                           "published_ms": e.get("published_ms"), "received_ms": e.get("received_ms"),
                           "verification": e.get("verification"), "independent_sources": e.get("independent_sources"),
                           "event_type": e.get("event_type"), "assets": e.get("assets"),
                           "valid_until_ms": e.get("valid_until_ms")} for e in evs],
                "available": True, "missing_sources": miss, "source": "news_hub"}

    def view(self):
        return {"active_symbols": len(self.active), "mapped": sum(1 for e in self.entries.values() if e.get("mapping_status") == "MAPPED"),
                "unmapped": sorted(b for b, e in self.entries.items() if e.get("mapping_status") != "MAPPED"),
                "registry_error": self.registry.load_error, "settings": {k: v for k, v in self.settings.items()},
                "schema_version": self.store.version, "types": C.TYPES, "verification": C.VERIF_TR,
                "whale_status_at_ms": (self.whale_status or {}).get("at_ms")}

    def update_settings(self, body) -> tuple[int, dict]:
        s = dict(self.settings)
        err = []
        if "disabled" in body:
            d = body["disabled"]
            if not isinstance(d, list) or any(x not in self.state for x in d):
                err.append("disabled: bilinen sağlayıcı kimlikleri listesi olmalı")
            else:
                s["disabled"] = d
        if "whale_min_usd" in body:
            v = body["whale_min_usd"]
            if not isinstance(v, (int, float)) or isinstance(v, bool) or v < WHALE_MIN_FLOOR:
                err.append(f"whale_min_usd en az {WHALE_MIN_FLOOR:,} olmalı (sağlayıcı alt sınırı)")
            else:
                s["whale_min_usd"] = int(v)
        if "validity_hours" in body:
            v = body["validity_hours"]
            if not isinstance(v, dict) or any(k not in C.TYPES or isinstance(x, bool) or not isinstance(x, (int, float))
                                              or not 0 < x <= 24 * 30 for k, x in v.items()):
                err.append("validity_hours: {olay türü: saat (0 < saat ≤ 720)} olmalı")
            else:
                s["validity_hours"] = {**C.VALIDITY_HOURS, **(s.get("validity_hours") or {}), **v}
        if "alerts" in body:
            if not isinstance(body["alerts"], bool):
                err.append("alerts true/false olmalı")
            else:
                s["alerts"] = body["alerts"]
        if "cryptopanic_url" in body:
            u = str(body["cryptopanic_url"] or "")
            if not u.startswith("https://cryptopanic.com/"):
                err.append("cryptopanic_url https://cryptopanic.com/ ile başlamalı")
            else:
                s["cryptopanic_url"] = u
        if err:
            return 400, {"error": "; ".join(err)}
        self.settings = s
        if self.settings_path:
            tmp = self.settings_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(s, fh, ensure_ascii=False, indent=1)
            os.replace(tmp, self.settings_path)
        return 200, {"ok": True, "settings": s}

    # ------------------------------------------------------------------ live loops
    def start(self, stop: asyncio.Event):
        self.stop = stop
        self.tasks = [asyncio.create_task(self._loop("binance_newsroom", self._fetch_newsroom)),
                      asyncio.create_task(self._loop("cryptopanic", self._fetch_cryptopanic)),
                      asyncio.create_task(self._loop("whale_alert_status", self._fetch_whale_status)),
                      asyncio.create_task(self._official_loop()),
                      asyncio.create_task(self._whale_ws())]
        return self.tasks

    async def _sleep(self, s):
        try:
            await asyncio.wait_for(self.stop.wait(), timeout=max(1.0, s))
        except asyncio.TimeoutError:
            pass

    async def _loop(self, pid, fn):
        from data_agent.netdiag import backoff_s
        fails = 0
        await self._sleep(random.uniform(2, 8))
        while not self.stop.is_set():
            wait = BY_ID[pid].interval_s
            if self.provider_status(pid) in ("DISABLED", "API_KEY_REQUIRED"):
                self._set(pid, last_attempt_ms=None)
                await self._sleep(30)
                continue
            try:
                ra = await asyncio.to_thread(fn)
                fails = 0
                if ra:
                    wait = max(wait, ra)
            except Exception as e:                       # noqa: BLE001 - visible, retried with back-off
                fails += 1
                key = self.keys.load(BY_ID[pid].key_name) if BY_ID[pid].key_name else None
                self._set(pid, state=getattr(e, "state", "ERROR"), last_error=scrub(f"{type(e).__name__}: {e}", key)[:200],
                          last_error_ms=self.clock(), last_attempt_ms=self.clock())
                wait = max(wait if fails == 1 else 0, backoff_s(fails - 1, 30.0, 1800.0), getattr(e, "retry_after", 0) or 0)
            await self._sleep(wait)

    def _get(self, url, key=None):
        from news_agent.runner import http_get
        get = self.http or http_get
        p = get(url, "Memobot-NewsHub/1.0 (+info)", 15.0, self.etags.get(url, {}).get("etag"),
                self.etags.get(url, {}).get("lm"))
        if p.get("failure"):
            raise _Err(f"{p['failure'].get('stage')}: {scrub(p['failure'].get('detail'), key)}")
        st = p.get("http_status")
        ra = None
        try:
            ra = float((p.get("headers") or {}).get("retry-after") or 0) or None
        except ValueError:
            ra = None
        if st in (401, 403):
            raise _Err(f"HTTP {st} (anahtar / plan yetkisi?)", retry_after=ra)
        if st == 429 or st == 418:
            raise _Err(f"HTTP {st} hız sınırı", retry_after=ra or 300)
        if st not in (200, 304):
            raise _Err(f"HTTP {st}", retry_after=ra)
        h = p.get("headers") or {}
        self.etags[url] = {"etag": h.get("etag"), "lm": h.get("last-modified")}
        return p

    def _fetch_newsroom(self):
        from news_agent.parse import html_text_and_links
        t = self.clock()
        p = self._get(BY_ID["binance_newsroom"].url)
        if p.get("http_status") == 304:
            self._set("binance_newsroom", state="OK", last_ok_ms=t, last_attempt_ms=t, items_last=0)
            return None
        body = p.get("body") or ""
        _, links = html_text_and_links(body.encode())
        items, seen = [], set()
        for href, text in links:
            h = href if href.startswith("http") else "https://www.binance.com" + href
            if "/press/" not in h or h.rstrip("/").endswith("/press") or len((text or "").strip()) < 20 or h in seen:
                continue
            seen.add(h)
            items.append({"key": h, "url": h, "title": text.strip()[:300], "published_ms": None})
        if not items:
            raise _Err("sayfada haber bağlantısı bulunamadı (yapı değişmiş olabilir)", state="PARSER_ERROR")
        n = self.ingest("binance_newsroom", items)
        self._set("binance_newsroom", state="OK", last_ok_ms=t, last_attempt_ms=t, items_last=n,
                  items_total=self.state["binance_newsroom"].get("items_total", 0) + n, last_error=None)
        return None

    def _fetch_cryptopanic(self):
        key = self.keys.load("CRYPTOPANIC_API_KEY")
        if not key:
            raise _Err("API anahtarı yok", state="API_KEY_REQUIRED")
        t = self.clock()
        curr = ",".join(sorted(b for b, e in self.entries.items() if e.get("mapping_status") == "MAPPED")[:50])
        url = f"{self.settings['cryptopanic_url']}?auth_token={key}&public=true" + (f"&currencies={curr}" if curr else "")
        p = self._get(url, key)
        try:
            d = json.loads(p.get("body") or "{}")
        except ValueError:
            raise _Err("yanıt JSON değil", state="PARSER_ERROR") from None
        res = d.get("results")
        if not isinstance(res, list):
            raise _Err("beklenen 'results' alanı yok", state="PARSER_ERROR")
        items = []
        for r in res:
            src = r.get("source") or {}
            pub = src.get("title") or src.get("domain") or "CryptoPanic"
            url_ = r.get("original_url") or r.get("url") or (f"https://cryptopanic.com/news/{r.get('id')}/{r.get('slug')}"
                                                             if r.get("id") else None)
            items.append({"key": str(r.get("id") or url_ or r.get("title")), "url": url_, "title": r.get("title"),
                          "publisher": pub, "published_ms": _iso_ms(r.get("published_at")),
                          "tags": [str(c.get("code") or "").upper() for c in r.get("currencies") or [] if isinstance(c, dict)],
                          "raw": {"kind": r.get("kind"), "domain": src.get("domain")}})
        n = self.ingest("cryptopanic", items, tier="AGGREGATOR")
        self._set("cryptopanic", state="OK", last_ok_ms=t, last_attempt_ms=t, items_last=n,
                  items_total=self.state["cryptopanic"].get("items_total", 0) + n, last_error=None)
        return None

    def _fetch_whale_status(self):
        t = self.clock()
        p = self._get(BY_ID["whale_alert_status"].url)
        if p.get("http_status") == 304:
            self._set("whale_alert_status", state="OK", last_ok_ms=t, last_attempt_ms=t)
            return None
        try:
            d = json.loads(p.get("body") or "[]")
        except ValueError:
            raise _Err("yanıt JSON değil", state="PARSER_ERROR") from None
        if not isinstance(d, list):
            raise _Err("beklenen liste yok", state="PARSER_ERROR")
        self.whale_status = {"at_ms": t, "chains": [{"name": c.get("name"), "symbols": c.get("symbols") or []}
                                                    for c in d if isinstance(c, dict)]}
        self._set("whale_alert_status", state="OK", last_ok_ms=t, last_attempt_ms=t, items_last=len(d),
                  status_data=self.whale_status, last_error=None)
        return None

    async def _official_loop(self):
        await self._sleep(random.uniform(5, 15))
        from news_agent.parse import parse_feed
        while not self.stop.is_set():
            for sid, src in list(self.official_extra.items()):
                if not self.enabled(sid):
                    continue
                t = self.clock()
                try:
                    p = await asyncio.to_thread(self._get, src["url"])
                    if p.get("http_status") == 200:
                        _, _, fi = parse_feed((p.get("body") or "").encode())
                        n = self.ingest(sid, [_feed_item(i) for i in fi], publisher=src.get("label") or sid, tier="OFFICIAL",
                                        official_asset=src["asset"])
                    else:
                        n = 0
                    self._set(sid, state="OK", last_ok_ms=t, last_attempt_ms=t, items_last=n, last_error=None)
                except Exception as e:                   # noqa: BLE001
                    self._set(sid, state=getattr(e, "state", "ERROR"), last_error=str(e)[:200], last_error_ms=t,
                              last_attempt_ms=t)
            await self._sleep(900)

    async def _whale_ws(self):
        from data_agent.netdiag import backoff_s
        attempt = 0
        while not self.stop.is_set():
            key = self.keys.load("WHALE_ALERT_API_KEY")
            sup, _ = self.whale_symbols()
            if not self.enabled("whale_alert") or not key:
                await self._sleep(30)
                continue
            if not sup:
                self._set("whale_alert", state="UNSUPPORTED_ASSET" if self.whale_status else "NOT_YET_CHECKED",
                          last_error="etkin coinlerin hiçbiri sağlayıcının sembol listesinde yok" if self.whale_status else None)
                await self._sleep(60)
                continue
            if self.ws_factory is None:
                from data_agent.ws import WSClient
                factory = WSClient
            else:
                factory = self.ws_factory
            ws = factory(f"{BY_ID['whale_alert'].url}?api_key={key}", headers={})
            try:
                await ws.connect()
                sub = {"type": "subscribe_alerts", "id": "memobot-" + sha(",".join(sorted(sup)))[:8],
                       "symbols": [s.lower() for s in sup], "min_value_usd": max(WHALE_MIN_FLOOR, int(self.settings["whale_min_usd"]))}
                await ws.send_text(json.dumps(sub))
                self._set("whale_alert", state="OK", last_ok_ms=self.clock(), last_error=None, subscribed=sorted(sup))
                attempt = 0
                while not self.stop.is_set():
                    try:
                        text = await asyncio.wait_for(ws.recv(), timeout=30)
                    except asyncio.TimeoutError:
                        continue
                    try:
                        msg = json.loads(text)
                    except ValueError:
                        continue
                    if msg.get("type") in (None, "alert"):
                        self.on_whale(msg)
            except Exception as e:                       # noqa: BLE001
                self._set("whale_alert", state="ERROR", last_error=scrub(f"{type(e).__name__}: {e}", key)[:200],
                          last_error_ms=self.clock())
            finally:
                try:
                    await ws.close()
                except Exception:                        # noqa: BLE001
                    pass
            attempt += 1
            await self._sleep(backoff_s(attempt, 5.0, 600.0))


class _Err(Exception):
    def __init__(self, msg, state="ERROR", retry_after=None):
        super().__init__(msg)
        self.state, self.retry_after = state, retry_after


def _feed_item(i):
    pub = getattr(i, "published", None)
    ms = getattr(pub, "ms", None) if pub is not None else None
    return {"key": getattr(i, "guid", None) or getattr(i, "link", None) or getattr(i, "title", None),
            "url": getattr(i, "link", None), "title": getattr(i, "title", None) or "",
            "body": getattr(i, "summary", None) or "", "published_ms": ms}


def _iso_ms(s):
    if not s:
        return None
    try:
        return int(datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None
