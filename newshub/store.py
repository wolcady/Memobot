"""SQLite store of the news hub (data/news_hub.db).  Forward-only migrations; nothing is cleared at start-up.
Items are keyed by (provider, item key); transfers by (network, tx hash) - re-delivery never duplicates."""
from __future__ import annotations

import json
import sqlite3
import threading
import time

MIGRATIONS = [
    (1, """
CREATE TABLE IF NOT EXISTS items (item_id TEXT PRIMARY KEY, provider TEXT, publisher TEXT, source_tier TEXT, url TEXT,
  title TEXT, body TEXT, published_ms INTEGER, received_ms INTEGER, title_key TEXT, tags TEXT, raw TEXT);
CREATE INDEX IF NOT EXISTS items_recv ON items(received_ms);
CREATE TABLE IF NOT EXISTS item_assets (item_id TEXT, base_asset TEXT, reason TEXT, PRIMARY KEY (item_id, base_asset));
CREATE INDEX IF NOT EXISTS item_assets_asset ON item_assets(base_asset);
CREATE TABLE IF NOT EXISTS events (event_id TEXT PRIMARY KEY, body TEXT NOT NULL, first_ms INTEGER, last_ms INTEGER,
  severity TEXT, verification TEXT, event_type TEXT, updated_ms INTEGER);
CREATE INDEX IF NOT EXISTS events_last ON events(last_ms);
CREATE TABLE IF NOT EXISTS event_assets (event_id TEXT, base_asset TEXT, reason TEXT, PRIMARY KEY (event_id, base_asset));
CREATE TABLE IF NOT EXISTS transfers (network TEXT NOT NULL, tx_hash TEXT NOT NULL, body TEXT NOT NULL, at_ms INTEGER,
  received_ms INTEGER, PRIMARY KEY (network, tx_hash));
CREATE INDEX IF NOT EXISTS transfers_at ON transfers(at_ms);
CREATE TABLE IF NOT EXISTS transfer_assets (network TEXT, tx_hash TEXT, base_asset TEXT, PRIMARY KEY (network, tx_hash, base_asset));
CREATE TABLE IF NOT EXISTS provider_state (provider TEXT PRIMARY KEY, body TEXT);
CREATE TABLE IF NOT EXISTS alerts (event_id TEXT PRIMARY KEY, sent_ms INTEGER);
"""),
]


def now_ms():
    return int(time.time() * 1000)


class HubStore:
    def __init__(self, path=":memory:"):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        if path != ":memory:":
            self.db.execute("PRAGMA journal_mode=WAL")
        with self.lock:
            self.db.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY, applied_ms INTEGER)")
            have = {r[0] for r in self.db.execute("SELECT version FROM schema_version")}
            for v, sql in MIGRATIONS:
                if v not in have:
                    self.db.executescript(sql)
                    self.db.execute("INSERT INTO schema_version VALUES(?,?)", (v, now_ms()))

    @property
    def version(self):
        return max([r[0] for r in self.q("SELECT version FROM schema_version")] or [0])

    def q(self, sql, a=()):
        with self.lock:
            return self.db.execute(sql, a).fetchall()

    def x(self, sql, a=()):
        with self.lock:
            return self.db.execute(sql, a)

    def add_item(self, it: dict, assets: dict) -> bool:
        cur = self.x("INSERT OR IGNORE INTO items VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                     (it["item_id"], it["provider"], it["publisher"], it["tier"], it.get("url"), it["title"],
                      (it.get("body") or "")[:2000], it.get("published_ms"), it["received_ms"], it["title_key"],
                      json.dumps(it.get("tags") or []), json.dumps(it.get("raw"), default=str)[:4000]))
        new = cur.rowcount > 0
        for a, why in assets.items():
            self.x("INSERT OR IGNORE INTO item_assets VALUES(?,?,?)", (it["item_id"], a, why))
        return new

    def recent_items(self, since_ms):
        rows = self.q("SELECT item_id, provider, publisher, source_tier, url, title, body, published_ms, received_ms, title_key, "
                      "tags FROM items WHERE received_ms>=? ORDER BY received_ms", (since_ms,))
        k = ("item_id", "provider", "publisher", "tier", "url", "title", "body", "published_ms", "received_ms", "title_key", "tags")
        out = [dict(zip(k, r)) for r in rows]
        am = {}
        for iid, a, why in self.q("SELECT item_id, base_asset, reason FROM item_assets WHERE item_id IN "
                                  "(SELECT item_id FROM items WHERE received_ms>=?)", (since_ms,)):
            am.setdefault(iid, {})[a] = why
        for it in out:
            it["assets"] = am.get(it["item_id"], {})
            it["tags"] = json.loads(it["tags"] or "[]")
        return out

    def put_event(self, ev: dict):
        self.x("INSERT OR REPLACE INTO events VALUES(?,?,?,?,?,?,?,?)",
               (ev["event_id"], json.dumps(ev, default=str), ev["first_ms"], ev["last_ms"], ev["severity"],
                ev["verification"], ev["event_type"], now_ms()))
        self.x("DELETE FROM event_assets WHERE event_id=?", (ev["event_id"],))
        for a, why in (ev.get("assets") or {}).items():
            self.x("INSERT OR IGNORE INTO event_assets VALUES(?,?,?)", (ev["event_id"], a, why))

    def events(self, since_ms=0, asset=None, provider=None, etype=None, limit=200):
        sql, a = "SELECT body FROM events WHERE last_ms>=?", [since_ms]
        if asset:
            sql += " AND event_id IN (SELECT event_id FROM event_assets WHERE base_asset=?)"
            a.append(asset)
        if etype:
            sql += " AND event_type=?"
            a.append(etype)
        rows = [json.loads(r[0]) for r in self.q(sql + " ORDER BY last_ms DESC LIMIT ?", a + [limit * 3])]
        if provider:
            rows = [e for e in rows if provider in (e.get("providers") or [])]
        return rows[:limit]

    def last_event_ms(self, asset):
        r = self.q("SELECT MAX(e.last_ms) FROM events e JOIN event_assets a ON a.event_id=e.event_id WHERE a.base_asset=?",
                   (asset,))
        return r[0][0] if r else None

    def add_transfer(self, tr: dict) -> bool:
        cur = self.x("INSERT OR IGNORE INTO transfers VALUES(?,?,?,?,?)",
                     (tr["network"], tr["tx_hash"], json.dumps(tr, default=str), tr.get("at_ms"), tr["received_ms"]))
        for a in tr.get("assets") or []:
            self.x("INSERT OR IGNORE INTO transfer_assets VALUES(?,?,?)", (tr["network"], tr["tx_hash"], a))
        return cur.rowcount > 0

    def transfers(self, since_ms=0, asset=None, limit=100):
        if asset:
            rows = self.q("SELECT t.body FROM transfers t JOIN transfer_assets a ON a.network=t.network AND a.tx_hash=t.tx_hash "
                          "WHERE a.base_asset=? AND t.at_ms>=? ORDER BY t.at_ms DESC LIMIT ?", (asset, since_ms, limit))
        else:
            rows = self.q("SELECT body FROM transfers WHERE at_ms>=? ORDER BY at_ms DESC LIMIT ?", (since_ms, limit))
        return [json.loads(r[0]) for r in rows]

    def last_transfer_ms(self, asset):
        r = self.q("SELECT MAX(t.at_ms) FROM transfers t JOIN transfer_assets a ON a.network=t.network AND "
                   "a.tx_hash=t.tx_hash WHERE a.base_asset=?", (asset,))
        return r[0][0] if r else None

    def put_state(self, provider, body):
        self.x("INSERT OR REPLACE INTO provider_state VALUES(?,?)", (provider, json.dumps(body, default=str)))

    def states(self):
        return {p: json.loads(b) for p, b in self.q("SELECT provider, body FROM provider_state")}

    def alert_once(self, event_id) -> bool:
        return self.x("INSERT OR IGNORE INTO alerts VALUES(?,?)", (event_id, now_ms())).rowcount > 0
