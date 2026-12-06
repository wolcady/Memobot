"""SQLite store of the execution ledger.

records    immutable audit log (order transitions, fills, position events, warnings, controls)
orders     current state of every simulated order (upsert by order_id)
positions  current state of every simulated position (upsert by position_id)
controls   operator controls (kill switch); written only by the admin CLI / API, never by the agent
A fill, the order it belongs to and the position it changes are written in ONE transaction.
"""
from __future__ import annotations

import json
import sqlite3
import threading

from data_agent import common as DC
from data_agent.storage import StorageError

SCHEMA = """
CREATE TABLE IF NOT EXISTS records(record_id TEXT PRIMARY KEY, kind TEXT, run_id TEXT, symbol TEXT,
  at_ms INTEGER, ref_id TEXT, body TEXT);
CREATE INDEX IF NOT EXISTS ix_xrec ON records(run_id, kind, at_ms);
CREATE TABLE IF NOT EXISTS orders(order_id TEXT PRIMARY KEY, run_id TEXT, symbol TEXT, state TEXT, body TEXT);
CREATE TABLE IF NOT EXISTS positions(position_id TEXT PRIMARY KEY, run_id TEXT, symbol TEXT, state TEXT, body TEXT);
CREATE TABLE IF NOT EXISTS controls(key TEXT PRIMARY KEY, value TEXT, at_ms INTEGER, by TEXT, note TEXT);
"""


class ExecutionStore:
    def __init__(self, path=":memory:"):
        self._lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        if path != ":memory:":
            self.db.execute("PRAGMA journal_mode=WAL")
            from data_agent.sqlite_tune import tune
            tune(self.db, durable=True)
        self.db.executescript(SCHEMA)
        self.fail_writes = False

    def commit(self, records=(), orders=(), positions=()) -> None:
        if self.fail_writes:
            raise StorageError("simulated write failure")
        try:
            with self._lock:
                self.db.execute("BEGIN")
                try:
                    for kind, r in records:
                        self.db.execute("INSERT OR IGNORE INTO records VALUES(?,?,?,?,?,?,?)",
                                        (r["record_id"], kind, r.get("run_id"), r.get("symbol"), r.get("at_ms"),
                                         r.get("ref_id"), DC.dumps(r)))
                    for o in orders:
                        self.db.execute("INSERT OR REPLACE INTO orders VALUES(?,?,?,?,?)",
                                        (o["order_id"], o["run_id"], o["symbol"], o["state"], DC.dumps(o)))
                    for p in positions:
                        self.db.execute("INSERT OR REPLACE INTO positions VALUES(?,?,?,?,?)",
                                        (p["position_id"], p["run_id"], p["symbol"], p["state"], DC.dumps(p)))
                    self.db.execute("COMMIT")
                except Exception:
                    self.db.execute("ROLLBACK")
                    raise
        except sqlite3.Error as e:
            raise StorageError(str(e)) from e

    def load(self, run_id):
        with self._lock:
            orders = [json.loads(r[0]) for r in self.db.execute("SELECT body FROM orders WHERE run_id=?", (run_id,))]
            pos = [json.loads(r[0]) for r in self.db.execute("SELECT body FROM positions WHERE run_id=?", (run_id,))]
            fills = [json.loads(r[0]) for r in self.db.execute(
                "SELECT body FROM records WHERE run_id=? AND kind='fill' ORDER BY at_ms, rowid", (run_id,))]
            ids = {r[0] for r in self.db.execute("SELECT record_id FROM records WHERE run_id=?", (run_id,))}
        return orders, pos, fills, ids

    def records(self, run_id, kind=None, limit=200):
        q, a = "SELECT body FROM records WHERE run_id=?", [run_id]
        if kind:
            q += " AND kind=?"
            a.append(kind)
        q += " ORDER BY at_ms DESC, rowid DESC LIMIT ?"
        a.append(limit)
        with self._lock:
            return [json.loads(r[0]) for r in self.db.execute(q, a).fetchall()]

    # ------------------------------------------------------------ controls
    def set_control(self, key, value, at_ms, by, note) -> None:
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO controls VALUES(?,?,?,?,?)",
                            (key, json.dumps(value), at_ms, by, note))

    def control(self, key):
        with self._lock:
            r = self.db.execute("SELECT value, at_ms, by, note FROM controls WHERE key=?", (key,)).fetchone()
        return None if r is None else {"value": json.loads(r[0]), "at_ms": r[1], "by": r[2], "note": r[3]}
