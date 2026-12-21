"""Kalıcı rapor deposu (data/reports.db).  Sürümlü, ileri yönlü migration'lar; hiçbir şey silinmez.

reports    : her rapor sürümü (günlük / tanılama), Markdown + JSON + kullanılan anonim veri anlık görüntüsü
sends      : e-posta gönderim denemeleri (aynı günlük rapor yalnızca bir kez SENT olur)
telemetry  : veri hattı telemetrisinin periyodik özetleri (süreç yeniden başlasa da dönem raporu için)
accept_snapshots : DATA-001 kabul ölçümleri (gecikme, mutabakat, bellek, işçiler, saat) 5 dk'da bir; bot kapalıyken
             rapor aracı buradan okur (7 gün tutulur)
kv         : küçük ayarlar (gizli bilgi YOK; uygulama şifresi şifreli depoda)
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time

MIGRATIONS = [
    (1, """
CREATE TABLE IF NOT EXISTS reports(report_id TEXT PRIMARY KEY, kind TEXT NOT NULL, period_key TEXT NOT NULL,
  version INTEGER NOT NULL, created_ms INTEGER NOT NULL, from_ms INTEGER, to_ms INTEGER, title TEXT, filters TEXT,
  trigger TEXT, markdown TEXT, json TEXT, snapshot TEXT, strategy_versions TEXT, UNIQUE(kind, period_key, version));
CREATE INDEX IF NOT EXISTS ix_rep ON reports(kind, period_key, version);
CREATE TABLE IF NOT EXISTS sends(send_id TEXT PRIMARY KEY, report_id TEXT NOT NULL, kind TEXT, period_key TEXT,
  recipient_masked TEXT, subject TEXT, status TEXT, attempts INTEGER DEFAULT 0, created_ms INTEGER, updated_ms INTEGER,
  sent_ms INTEGER, error TEXT, trigger TEXT);
CREATE INDEX IF NOT EXISTS ix_send ON sends(kind, period_key, status);
CREATE TABLE IF NOT EXISTS telemetry(at_ms INTEGER PRIMARY KEY, body TEXT);
CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
"""),
    (2, """
CREATE TABLE IF NOT EXISTS counters(at_ms INTEGER PRIMARY KEY, process_started_ms INTEGER, final INTEGER DEFAULT 0, body TEXT);
CREATE TABLE IF NOT EXISTS incidents(symbol TEXT NOT NULL, start_ms INTEGER NOT NULL, end_ms INTEGER, status TEXT,
  updated_ms INTEGER, process_started_ms INTEGER, body TEXT, PRIMARY KEY(symbol, start_ms));
CREATE INDEX IF NOT EXISTS ix_inc_start ON incidents(start_ms);
CREATE TABLE IF NOT EXISTS rate_events(at_ms INTEGER NOT NULL, client TEXT, path TEXT, status INTEGER, body TEXT,
  PRIMARY KEY(at_ms, client, path, status));
CREATE TABLE IF NOT EXISTS eod_positions(day TEXT PRIMARY KEY, taken_ms INTEGER, positions_ms INTEGER, body TEXT);
"""),
    (3, """
CREATE TABLE IF NOT EXISTS loop_stalls(at_ms INTEGER PRIMARY KEY, ms INTEGER, body TEXT);
"""),
    (4, """
CREATE TABLE IF NOT EXISTS eod_snapshots(day TEXT PRIMARY KEY, created_ms INTEGER, content_hash TEXT, body TEXT);
"""),
    (5, """
CREATE TABLE IF NOT EXISTS accept_snapshots(at_ms INTEGER PRIMARY KEY, process_started_ms INTEGER, body TEXT);
"""),
]


def now_ms() -> int:
    return int(time.time() * 1000)


class ReportStore:
    def __init__(self, path=":memory:"):
        self._lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        if path != ":memory:":
            self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("CREATE TABLE IF NOT EXISTS schema_version(version INTEGER PRIMARY KEY, applied_ms INTEGER)")
        have = {r[0] for r in self.db.execute("SELECT version FROM schema_version")}
        for v, sql in MIGRATIONS:
            if v not in have:
                self.db.executescript(sql)
                self.db.execute("INSERT INTO schema_version VALUES(?,?)", (v, now_ms()))
        self.schema_version = max(v for v, _ in MIGRATIONS)

    # ------------------------------------------------------------------ reports
    def add(self, kind, period_key, *, from_ms, to_ms, title, markdown, body, snapshot=None, filters=None,
            trigger="MANUAL", strategy_versions=None) -> dict:
        with self._lock:
            v = (self.db.execute("SELECT MAX(version) FROM reports WHERE kind=? AND period_key=?",
                                 (kind, period_key)).fetchone()[0] or 0) + 1
            rid = f"{kind.lower()}-{period_key}-v{v}"
            self.db.execute("INSERT INTO reports VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (rid, kind, period_key, v, now_ms(), from_ms, to_ms, title, json.dumps(filters or {}),
                             trigger, markdown, json.dumps(body, ensure_ascii=False, default=str),
                             json.dumps(snapshot, ensure_ascii=False, default=str) if snapshot is not None else None,
                             json.dumps(strategy_versions or {}, default=str)))
        return self.get(rid)

    def _row(self, r, full=True) -> dict:
        d = {"report_id": r[0], "kind": r[1], "period_key": r[2], "version": r[3], "created_ms": r[4], "from_ms": r[5],
             "to_ms": r[6], "title": r[7], "filters": json.loads(r[8] or "{}"), "trigger": r[9]}
        if full:
            d.update(markdown=r[10], json=json.loads(r[11]) if r[11] else None,
                     strategy_versions=json.loads(r[13] or "{}"), has_snapshot=r[12] is not None)
        return d

    def get(self, rid, full=True):
        with self._lock:
            r = self.db.execute("SELECT * FROM reports WHERE report_id=?", (rid,)).fetchone()
        return None if r is None else self._row(r, full)

    def latest(self, kind, period_key):
        with self._lock:
            r = self.db.execute("SELECT * FROM reports WHERE kind=? AND period_key=? ORDER BY version DESC LIMIT 1",
                                (kind, period_key)).fetchone()
        return None if r is None else self._row(r)

    def list(self, kind=None, limit=60):
        q, a = "SELECT * FROM reports", []
        if kind:
            q += " WHERE kind=?"
            a.append(kind)
        q += " ORDER BY created_ms DESC LIMIT ?"
        a.append(int(limit))
        with self._lock:
            rows = self.db.execute(q, a).fetchall()
        return [self._row(r, full=False) for r in rows]

    def has(self, kind, period_key) -> bool:
        with self._lock:
            return self.db.execute("SELECT 1 FROM reports WHERE kind=? AND period_key=? LIMIT 1",
                                   (kind, period_key)).fetchone() is not None

    # ------------------------------------------------------------------ sends
    def sent(self, kind, period_key):
        with self._lock:
            r = self.db.execute("SELECT * FROM sends WHERE kind=? AND period_key=? AND status='SENT' ORDER BY sent_ms LIMIT 1",
                                (kind, period_key)).fetchone()
        return None if r is None else self._send(r)

    def _send(self, r):
        return {"send_id": r[0], "report_id": r[1], "kind": r[2], "period_key": r[3], "recipient": r[4], "subject": r[5],
                "status": r[6], "attempts": r[7], "created_ms": r[8], "updated_ms": r[9], "sent_ms": r[10], "error": r[11],
                "trigger": r[12]}

    def put_send(self, s: dict):
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO sends VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (s["send_id"], s["report_id"], s.get("kind"), s.get("period_key"), s.get("recipient"),
                             s.get("subject"), s.get("status"), s.get("attempts", 0), s.get("created_ms"),
                             s.get("updated_ms"), s.get("sent_ms"), s.get("error"), s.get("trigger")))

    def sends(self, period_key=None, limit=30):
        q, a = "SELECT * FROM sends", []
        if period_key:
            q += " WHERE period_key=?"
            a.append(period_key)
        q += " ORDER BY updated_ms DESC LIMIT ?"
        a.append(int(limit))
        with self._lock:
            return [self._send(r) for r in self.db.execute(q, a).fetchall()]

    # ------------------------------------------------------------------ telemetry / kv
    def put_telemetry(self, at_ms, body):
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO telemetry VALUES(?,?)", (int(at_ms), json.dumps(body, default=str)))

    def telemetry(self, from_ms, to_ms, limit=2000):
        with self._lock:
            rows = self.db.execute("SELECT at_ms, body FROM telemetry WHERE at_ms>=? AND at_ms<? ORDER BY at_ms LIMIT ?",
                                   (int(from_ms), int(to_ms), int(limit))).fetchall()
        return [{"at_ms": a, **json.loads(b)} for a, b in rows]

    # ------------------------------------------------------------------ v2: durable telemetry
    def put_counters(self, at_ms, process_started_ms, body, final=False):
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO counters VALUES(?,?,?,?)",
                            (int(at_ms), process_started_ms, 1 if final else 0, json.dumps(body, default=str)))

    def counters(self, from_ms, to_ms):
        """Rows in the window plus the last row before it (the baseline for the first increment)."""
        with self._lock:
            prev = self.db.execute("SELECT at_ms, process_started_ms, final, body FROM counters WHERE at_ms<? "
                                   "ORDER BY at_ms DESC LIMIT 1", (int(from_ms),)).fetchall()
            rows = self.db.execute("SELECT at_ms, process_started_ms, final, body FROM counters WHERE at_ms>=? AND at_ms<? "
                                   "ORDER BY at_ms", (int(from_ms), int(to_ms))).fetchall()
        return [{"at_ms": a, "process_started_ms": p, "final": bool(f), "baseline": i == 0 and bool(prev), **json.loads(b)}
                for i, (a, p, f, b) in enumerate(prev + rows)]

    def upsert_incidents(self, rows, process_started_ms, t):
        with self._lock:
            for x in rows:
                if x.get("symbol") is None or x.get("start_ms") is None:
                    continue
                self.db.execute("INSERT OR REPLACE INTO incidents VALUES(?,?,?,?,?,?,?)",
                                (x["symbol"], int(x["start_ms"]), x.get("end_ms"), x.get("status"), int(t),
                                 process_started_ms, json.dumps(x, default=str)))

    def close_orphan_incidents(self, process_started_ms, t):
        """Incidents left OPEN by a previous process: the process ended before they recovered."""
        with self._lock:
            rows = self.db.execute("SELECT symbol, start_ms, body FROM incidents WHERE status='OPEN' AND "
                                   "(process_started_ms IS NULL OR process_started_ms<>?)", (process_started_ms,)).fetchall()
            for sym, st, b in rows:
                d = json.loads(b)
                d.update(status="PROCESS_ENDED", end_note="süreç bu olay kapanmadan sona erdi; bitiş zamanı bilinmiyor")
                self.db.execute("UPDATE incidents SET status='PROCESS_ENDED', body=? WHERE symbol=? AND start_ms=?",
                                (json.dumps(d, default=str), sym, st))
        return len(rows)

    def incidents(self, from_ms, to_ms, symbol=None):
        q = ("SELECT body FROM incidents WHERE start_ms<? AND (end_ms IS NULL OR end_ms>=?)" +
             (" AND symbol=?" if symbol else "") + " ORDER BY start_ms LIMIT 2000")
        a = [int(to_ms), int(from_ms)] + ([symbol] if symbol else [])
        with self._lock:
            return [json.loads(b) for (b,) in self.db.execute(q, a)]

    def put_rate_events(self, rows):
        with self._lock:
            for x in rows:
                self.db.execute("INSERT OR IGNORE INTO rate_events VALUES(?,?,?,?,?)",
                                (int(x["at_ms"]), x.get("client"), x.get("path"), x.get("status"), json.dumps(x, default=str)))

    def rate_events(self, from_ms, to_ms):
        with self._lock:
            return [json.loads(b) for (b,) in self.db.execute(
                "SELECT body FROM rate_events WHERE at_ms>=? AND at_ms<? ORDER BY at_ms LIMIT 5000", (int(from_ms), int(to_ms)))]

    def put_stalls(self, rows):
        with self._lock:
            for x in rows:
                self.db.execute("INSERT OR IGNORE INTO loop_stalls VALUES(?,?,?)", (int(x["at_ms"]), int(x["ms"]), json.dumps(x)))

    def stalls(self, from_ms, to_ms):
        with self._lock:
            return [json.loads(b) for (b,) in self.db.execute(
                "SELECT body FROM loop_stalls WHERE at_ms>=? AND at_ms<? ORDER BY at_ms LIMIT 5000", (int(from_ms), int(to_ms)))]

    def put_eod(self, day, taken_ms, positions_ms, body):
        with self._lock:
            self.db.execute("INSERT OR IGNORE INTO eod_positions VALUES(?,?,?,?)",
                            (day, int(taken_ms), positions_ms, json.dumps(body, default=str)))

    def eod(self, day):
        with self._lock:
            r = self.db.execute("SELECT taken_ms, positions_ms, body FROM eod_positions WHERE day=?", (day,)).fetchone()
        return None if r is None else {"taken_ms": r[0], "positions_ms": r[1], **json.loads(r[2])}

    def put_eod_snapshot(self, day, snap) -> bool:
        """T08: written once per day; an existing day is never overwritten (INSERT OR IGNORE).  Returns whether
        this call was the one that wrote it."""
        with self._lock:
            cur = self.db.execute("INSERT OR IGNORE INTO eod_snapshots VALUES(?,?,?,?)",
                                  (day, now_ms(), (snap or {}).get("content_hash"),
                                   json.dumps(snap, ensure_ascii=False, default=str)))
            return cur.rowcount > 0

    def eod_snapshot(self, day):
        with self._lock:
            r = self.db.execute("SELECT body FROM eod_snapshots WHERE day=?", (day,)).fetchone()
        return None if r is None else json.loads(r[0])

    def eod_snapshots(self, limit=14):
        """T31: read-only, newest day first, at most `limit` rows.  An unparsable body comes back as None
        (the caller reports it, nothing is repaired or rewritten)."""
        n = max(0, min(int(limit), 400))
        with self._lock:
            rows = self.db.execute("SELECT day, body FROM eod_snapshots ORDER BY day DESC LIMIT ?", (n,)).fetchall()
        out = []
        for day, body in rows:
            try:
                snap = json.loads(body)
            except Exception:
                snap = None
            out.append((day, snap if hasattr(snap, "get") else None))
        return out

    def prune(self, before_ms, accept_before_ms=None):
        """Retention for the high-frequency telemetry only (reports, sends and incidents are kept)."""
        with self._lock:
            for tb in ("telemetry", "counters", "rate_events", "loop_stalls"):
                self.db.execute(f"DELETE FROM {tb} WHERE at_ms<?", (int(before_ms),))
            if accept_before_ms is not None:
                self.db.execute("DELETE FROM accept_snapshots WHERE at_ms<?", (int(accept_before_ms),))

    # ------------------------------------------------------------------ v5: DATA-001 acceptance snapshots
    def put_accept(self, at_ms, process_started_ms, body):
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO accept_snapshots VALUES(?,?,?)",
                            (int(at_ms), process_started_ms, json.dumps(body, ensure_ascii=False, default=str)))

    def last_accept(self):
        """Son kabul anlık görüntüsü + o sürecin ilk görüntüsünün zamanı (ölçüm ne kadar sürdü)."""
        with self._lock:
            r = self.db.execute("SELECT at_ms, process_started_ms, body FROM accept_snapshots "
                                "ORDER BY at_ms DESC LIMIT 1").fetchone()
            if r is None:
                return None
            first = self.db.execute("SELECT MIN(at_ms), COUNT(*) FROM accept_snapshots WHERE process_started_ms IS ?",
                                    (r[1],)).fetchone()
        return {"at_ms": r[0], "process_started_ms": r[1], "first_at_ms": first[0], "snapshots": first[1],
                **json.loads(r[2])}

    def kv_get(self, k, default=None):
        with self._lock:
            r = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return default if r is None else json.loads(r[0])

    def kv_set(self, k, v):
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, json.dumps(v, default=str)))
