"""SQLite store for strategy records (append-only, idempotent by record id)."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading

from data_agent import common as DC
from data_agent.storage import StorageError

SCHEMA = """
CREATE TABLE IF NOT EXISTS records(record_id TEXT PRIMARY KEY, kind TEXT, run_id TEXT, symbol TEXT,
  at_ms INTEGER, ref_id TEXT, body TEXT);
CREATE INDEX IF NOT EXISTS ix_rec ON records(run_id, kind, symbol, at_ms);
CREATE INDEX IF NOT EXISTS ix_ref ON records(ref_id);
CREATE INDEX IF NOT EXISTS ix_kind_at ON records(kind, at_ms);
"""


def row_at_ms(kind, rec):
    """Index column only (the record body is unchanged).  Orchestrator `run` records carry no at_ms field: the
    column gets the decision time (started_at_ms), else the bar close, so a period can be read by index."""
    at = rec.get("at_ms")
    if at is None and kind == "run":
        at = rec.get("started_at_ms")
        if at is None and rec.get("bar_open_ms") is not None:
            at = rec["bar_open_ms"] + 900_000
    return at


_VOLATILE = ("record_kind", "event_type", "orchestrator_run_id", "mode", "simulated_only", "run_id")


def body_fingerprint(rec: dict) -> str:
    """OPT-004 T07: hash of a record's OWN content, without the per-process fields the orchestrator stamps on
    every emit (run id, mode).  Canonicalised through one JSON round-trip, so a body read back from SQLite (where
    non-string dict keys became strings) fingerprints the same as the record in memory.  Used only to tell an
    identical re-put apart from a re-write; it is never stored and nothing is derived from it."""
    body = {k: v for k, v in rec.items() if k not in _VOLATILE}
    return hashlib.sha256(DC.dumps(json.loads(DC.dumps(body))).encode()).hexdigest()


def backfill_run_at_ms(store, batch=2000, stop=None) -> int:
    """One-time fill of the index column for run records written before row_at_ms existed.  Small batches under
    the store lock so the orchestrator (event loop) never waits more than one batch."""
    done = 0
    while stop is None or not stop():
        with store._lock:
            ids = [r[0] for r in store.db.execute(
                "SELECT rowid FROM records WHERE kind='run' AND at_ms IS NULL LIMIT ?", (batch,))]
            if not ids:
                break
            store.db.execute(
                "UPDATE records SET at_ms=COALESCE(json_extract(body,'$.started_at_ms'), "
                "json_extract(body,'$.bar_open_ms')+900000, 0) WHERE rowid IN (%s)" % ",".join("?" * len(ids)), ids)
        done += len(ids)
    return done


class StrategyStore:
    def __init__(self, path=":memory:"):
        self._lock = threading.Lock()
        self.path = path
        self._readers = threading.local()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        if path != ":memory:":
            self.db.execute("PRAGMA journal_mode=WAL")
            from data_agent.sqlite_tune import tune
            tune(self.db)
        self.db.executescript(SCHEMA)
        self.fail_writes = False
        self.immutable_conflicts = []       # T07: attempts to write a DIFFERENT body over an existing record_id

    def read_query(self, sql, args=()):
        """Long read-only queries (reports) on their own read-only connection: WAL readers never block the
        writer, and the store lock (taken by the orchestrator on the event loop) is not held.  In-memory stores
        (tests) fall back to the shared connection under the lock."""
        if self.path in (None, ":memory:") or not str(self.path):
            with self._lock:
                return self.db.execute(sql, args).fetchall()
        c = getattr(self._readers, "c", None)
        if c is None:
            import pathlib
            uri = pathlib.Path(self.path).resolve().as_uri() + "?mode=ro"
            c = sqlite3.connect(uri, uri=True, check_same_thread=False)
            self._readers.c = c
        return c.execute(sql, args).fetchall()

    CONFLICTS_MAX = 50

    def put(self, kind, rec: dict, run_id=None) -> bool:
        """Append-only: an existing record_id is never overwritten (INSERT OR IGNORE).  T07: when the insert is
        ignored, the stored body is compared with the new one; if the content differs the write stays refused and
        the attempt is noted in `immutable_conflicts` (display only - the flow is unchanged either way).  The
        comparison runs only on that collision path, so the normal write is untouched."""
        if self.fail_writes:
            raise StorageError("simulated write failure")
        try:
            with self._lock:
                cur = self.db.execute("INSERT OR IGNORE INTO records VALUES(?,?,?,?,?,?,?)",
                                      (rec["record_id"], kind, run_id or rec.get("run_id"), rec.get("symbol"),
                                       row_at_ms(kind, rec), rec.get("ref_id"), DC.dumps(rec)))
                if cur.rowcount > 0:
                    return True
                row = self.db.execute("SELECT body FROM records WHERE record_id=?", (rec["record_id"],)).fetchone()
                if row is not None:
                    stored = body_fingerprint(json.loads(row[0]))
                    if stored != body_fingerprint(rec):
                        self.immutable_conflicts.append(
                            {"record_id": rec["record_id"], "kind": kind, "ref_id": rec.get("ref_id"),
                             "symbol": rec.get("symbol"), "at_ms": row_at_ms(kind, rec),
                             "stored_fingerprint": stored[:16], "rejected_fingerprint": body_fingerprint(rec)[:16]})
                        del self.immutable_conflicts[:-self.CONFLICTS_MAX]
                return False
        except sqlite3.Error as e:
            raise StorageError(str(e)) from e

    def get(self, run_id, kind=None, symbol=None, limit=200, ref_id=None):
        q, a = "SELECT body FROM records WHERE run_id=?", [run_id]
        if kind:
            q += " AND kind=?"
            a.append(kind)
        if symbol:
            q += " AND symbol=?"
            a.append(symbol)
        if ref_id:
            q += " AND ref_id=?"
            a.append(ref_id)
        q += " ORDER BY at_ms DESC, rowid DESC LIMIT ?"
        a.append(limit)
        with self._lock:
            return [json.loads(r[0]) for r in self.db.execute(q, a).fetchall()]

    def by_ref(self, kind, ref_id, limit=5):
        """Records of one kind linked to an id (any run), oldest first - e.g. the decision snapshot of a signal."""
        with self._lock:
            return [json.loads(r[0]) for r in self.db.execute(
                "SELECT body FROM records WHERE ref_id=? AND kind=? ORDER BY at_ms ASC, rowid ASC LIMIT ?",
                (ref_id, kind, int(limit))).fetchall()]

    def ids(self, run_id, kind):
        with self._lock:
            return {r[0] for r in self.db.execute("SELECT record_id FROM records WHERE run_id=? AND kind=?",
                                                  (run_id, kind)).fetchall()}

    def count(self, run_id, kind):
        with self._lock:
            return self.db.execute("SELECT COUNT(*) FROM records WHERE run_id=? AND kind=?", (run_id, kind)).fetchone()[0]
