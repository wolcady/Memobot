"""SQLite persistence for the news agent (same pattern as data_agent.storage: WAL,
INSERT OR IGNORE for idempotence, StorageError surfaced, never swallowed)."""
from __future__ import annotations

import json
import sqlite3
import threading

from data_agent import common as DC
from data_agent.storage import StorageError

SCHEMA = """
CREATE TABLE IF NOT EXISTS fetches(seq INTEGER PRIMARY KEY, source_id TEXT, recv_ms INTEGER, status TEXT,
  http_status INTEGER, body_sha256 TEXT, size INTEGER, detail TEXT);
CREATE TABLE IF NOT EXISTS items(item_id TEXT PRIMARY KEY, source_id TEXT, guid TEXT, url_norm TEXT,
  first_seen_ms INTEGER, ingest_seq INTEGER, history_load INTEGER, event_id TEXT, claim_id TEXT);
CREATE INDEX IF NOT EXISTS ix_items_guid ON items(source_id, guid);
CREATE INDEX IF NOT EXISTS ix_items_url ON items(url_norm);
CREATE TABLE IF NOT EXISTS item_versions(item_id TEXT, version INTEGER, content_hash TEXT, available_ms INTEGER,
  body TEXT, PRIMARY KEY(item_id, version));
CREATE TABLE IF NOT EXISTS event_versions(event_id TEXT, version INTEGER, available_ms INTEGER, body TEXT,
  PRIMARY KEY(event_id, version));
CREATE TABLE IF NOT EXISTS analyses(input_hash TEXT PRIMARY KEY, item_id TEXT, version INTEGER, recv_ms INTEGER,
  model TEXT, prompt_version TEXT, valid INTEGER, body TEXT);
CREATE TABLE IF NOT EXISTS source_checks(id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT, ms INTEGER,
  status TEXT, http_status INTEGER, latency_ms INTEGER, new_items INTEGER, detail TEXT);
CREATE TABLE IF NOT EXISTS source_state(source_id TEXT PRIMARY KEY, body TEXT);
CREATE TABLE IF NOT EXISTS contexts(news_snapshot_id TEXT PRIMARY KEY, data_snapshot_id TEXT, symbol TEXT,
  cutoff_ms INTEGER, body TEXT);
CREATE INDEX IF NOT EXISTS ix_ctx ON contexts(symbol, cutoff_ms);
"""


class NewsStore:
    def __init__(self, path: str = ":memory:"):
        self.path = path
        self._lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        if path != ":memory:":
            self.db.execute("PRAGMA journal_mode=WAL")
            from data_agent.sqlite_tune import tune
            tune(self.db)
        self.db.executescript(SCHEMA)
        self.fail_writes = False

    def _w(self, sql, args=()):
        if self.fail_writes:
            raise StorageError("simulated write failure")
        try:
            with self._lock:
                return self.db.execute(sql, args)
        except sqlite3.Error as e:
            raise StorageError(str(e)) from e

    def _r(self, sql, args=()):
        with self._lock:
            return self.db.execute(sql, args).fetchall()

    # writes ------------------------------------------------------------
    def fetch(self, seq, source_id, recv_ms, status, http_status, sha, size, detail):
        self._w("INSERT OR IGNORE INTO fetches VALUES(?,?,?,?,?,?,?,?)",
                (seq, source_id, recv_ms, status, http_status, sha, size, detail))

    def item(self, it: dict):
        self._w("INSERT OR IGNORE INTO items VALUES(?,?,?,?,?,?,?,?,?)",
                (it["item_id"], it["source_id"], it.get("guid"), it.get("url_norm"), it["first_seen_ms"],
                 it["ingest_seq"], int(it["history_load"]), it.get("event_id"), it.get("claim_id")))

    def item_version(self, item_id, v: dict):
        self._w("INSERT OR IGNORE INTO item_versions VALUES(?,?,?,?,?)",
                (item_id, v["version"], v["content_hash"], v["available_ms"], DC.dumps(v)))

    def event_version(self, ev: dict):
        self._w("INSERT OR IGNORE INTO event_versions VALUES(?,?,?,?)",
                (ev["event_id"], ev["event_version"], ev["available_at_ms"], DC.dumps(ev)))

    def analysis(self, a: dict):
        self._w("INSERT OR IGNORE INTO analyses VALUES(?,?,?,?,?,?,?,?)",
                (a["input_hash"], a["item_id"], a["version"], a["recv_ms"], a.get("model"), a.get("prompt_version"),
                 int(bool(a.get("valid"))), DC.dumps(a)))

    def check(self, source_id, c: dict):
        self._w("INSERT INTO source_checks(source_id,ms,status,http_status,latency_ms,new_items,detail) "
                "VALUES(?,?,?,?,?,?,?)", (source_id, c["ms"], c["status"], c.get("http_status"),
                                          c.get("latency_ms"), c.get("new_items", 0), c.get("detail")))

    def source_state(self, source_id, st: dict):
        self._w("INSERT OR REPLACE INTO source_state VALUES(?,?)", (source_id, DC.dumps(st)))

    def context(self, ctx: dict) -> bool:
        cur = self._w("INSERT OR IGNORE INTO contexts VALUES(?,?,?,?,?)",
                      (ctx["news_snapshot_id"], ctx.get("data_snapshot_id"), ctx["symbol"],
                       ctx["decision_cutoff_at_ms"], DC.dumps(ctx)))
        return cur.rowcount > 0

    # reads -------------------------------------------------------------
    def items(self):
        return self._r("SELECT item_id, source_id, guid, url_norm, first_seen_ms, ingest_seq, history_load, "
                       "event_id, claim_id FROM items ORDER BY ingest_seq")

    def item_versions(self, since_ms=0):
        return [(r[0], json.loads(r[1])) for r in self._r(
            "SELECT item_id, body FROM item_versions WHERE available_ms>=? ORDER BY available_ms, version", (since_ms,))]

    def event_versions(self, since_ms=0):
        return [json.loads(r[0]) for r in self._r(
            "SELECT body FROM event_versions WHERE available_ms>=? ORDER BY available_ms, version", (since_ms,))]

    def analyses(self):
        return {r[0]: json.loads(r[1]) for r in self._r("SELECT input_hash, body FROM analyses")}

    def source_states(self):
        return {r[0]: json.loads(r[1]) for r in self._r("SELECT source_id, body FROM source_state")}

    def recent_checks(self, source_id, limit=200):
        rows = self._r("SELECT ms,status,http_status,latency_ms,new_items,detail FROM source_checks WHERE "
                       "source_id=? ORDER BY id DESC LIMIT ?", (source_id, limit))
        return [{"ms": r[0], "status": r[1], "http_status": r[2], "latency_ms": r[3], "new_items": r[4],
                 "detail": r[5]} for r in reversed(rows)]

    def contexts(self, symbol, limit=20):
        return [json.loads(r[0]) for r in self._r(
            "SELECT body FROM contexts WHERE symbol=? ORDER BY cutoff_ms DESC LIMIT ?", (symbol, limit))]

    def count(self, table):
        return self._r(f"SELECT COUNT(*) FROM {table}")[0][0]
