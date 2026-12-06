"""SQLite persistence: normalised candles, packets, quality events, checkpoints.

All writes are idempotent (``INSERT OR IGNORE`` on deterministic keys) so a
restart or a replayed record never creates duplicates.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time

from . import common as C
from .features import Candle
from .metrics import METRICS

SCHEMA = """
CREATE TABLE IF NOT EXISTS klines(
  symbol TEXT NOT NULL, interval TEXT NOT NULL, open_time_ms INTEGER NOT NULL,
  close_time_ms INTEGER, o TEXT, h TEXT, l TEXT, c TEXT, v_base TEXT, v_quote TEXT,
  trades INTEGER, taker_buy_base TEXT, taker_buy_quote TEXT, source TEXT, flags TEXT,
  PRIMARY KEY(symbol, interval, open_time_ms));
CREATE TABLE IF NOT EXISTS packets(
  snapshot_id TEXT PRIMARY KEY, symbol TEXT NOT NULL, event_type TEXT NOT NULL,
  bar_open_time_ms INTEGER, revision INTEGER, available_at_ms INTEGER, quality_state TEXT, body TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS ix_packets ON packets(symbol, event_type, bar_open_time_ms);
CREATE TABLE IF NOT EXISTS quality_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT, ts_ms INTEGER, state TEXT, reasons TEXT, detail TEXT);
CREATE INDEX IF NOT EXISTS ix_quality_sym_ts ON quality_events(symbol, ts_ms);
CREATE TABLE IF NOT EXISTS checkpoints(key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class StorageError(RuntimeError):
    pass


class Storage:
    def __init__(self, path: str = ":memory:"):
        self.path = path
        self._lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        if path != ":memory:":
            self.db.execute("PRAGMA journal_mode=WAL")
            from data_agent.sqlite_tune import tune
            tune(self.db)
            self.db.execute("PRAGMA synchronous=NORMAL")
        self.db.executescript(SCHEMA)
        self.fail_writes = False          # test hook: simulate disk failure
        self._owner = threading.get_ident()
        self._readers = threading.local()

    def _acquire(self, kind):
        t0 = time.perf_counter()
        self._lock.acquire()
        w = (time.perf_counter() - t0) * 1000
        if w > 0.05:
            METRICS.timing(f"db.lock_wait.storage.{kind}", w)

    def _w(self, sql, args=()):
        if self.fail_writes:
            raise StorageError("simulated write failure")
        try:
            self._acquire("write")
            try:
                return self.db.execute(sql, args)
            finally:
                self._lock.release()
        except sqlite3.Error as e:
            raise StorageError(str(e)) from e

    def _reader(self):
        """Other threads (backtest data loading, chart candle queries) read through their own
        connection: WAL lets them read without waiting for the live writer, and the writer never
        waits for a long read."""
        if self.path == ":memory:" or threading.get_ident() == self._owner:
            return None
        c = getattr(self._readers, "db", None)
        if c is None:
            c = sqlite3.connect(self.path, check_same_thread=True)
            from data_agent.sqlite_tune import tune
            tune(c)
            c.execute("PRAGMA query_only=1")
            self._readers.db = c
        return c

    def begin(self) -> None:
        self._w("BEGIN")

    def commit(self) -> None:
        self._w("COMMIT")

    def rollback(self) -> None:
        try:
            with self._lock:
                self.db.execute("ROLLBACK")
        except sqlite3.Error:
            pass

    def _r(self, sql, args=()):
        rd = self._reader()
        if rd is not None:
            return rd.execute(sql, args).fetchall()
        self._acquire("read")
        try:
            return self.db.execute(sql, args).fetchall()
        finally:
            self._lock.release()

    # ---------------------------------------------------------------- candles
    def save_candle(self, symbol: str, c: Candle, replace: bool = False) -> bool:
        verb = "INSERT OR REPLACE" if replace else "INSERT OR IGNORE"
        cur = self._w(f"{verb} INTO klines VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (symbol, C.INTERVAL, c.open_time_ms, c.close_time_ms, str(c.o), str(c.h), str(c.l),
                       str(c.c), str(c.v_base), str(c.v_quote), c.trades, str(c.taker_buy_base),
                       str(c.taker_buy_quote), c.source, json.dumps(c.flags)))
        return cur.rowcount > 0

    def load_candles(self, symbol: str, limit: int = 400) -> list[Candle]:
        rows = self._r("SELECT open_time_ms,close_time_ms,o,h,l,c,v_base,v_quote,trades,taker_buy_base,"
                       "taker_buy_quote,source,flags FROM klines WHERE symbol=? AND interval=? "
                       "ORDER BY open_time_ms DESC LIMIT ?", (symbol, C.INTERVAL, limit))
        out = []
        for r in reversed(rows):
            out.append(Candle(r[0], r[1], C.D(r[2]), C.D(r[3]), C.D(r[4]), C.D(r[5]), C.D(r[6]),
                              C.D(r[7]), r[8], C.D(r[9]), C.D(r[10]), True, r[11], json.loads(r[12] or "[]")))
        return out

    def load_candles_between(self, symbol: str, lo: int, hi: int) -> list[Candle]:
        rows = self._r("SELECT open_time_ms,close_time_ms,o,h,l,c,v_base,v_quote,trades,taker_buy_base,"
                       "taker_buy_quote,source,flags FROM klines WHERE symbol=? AND interval=? AND open_time_ms>=? "
                       "AND open_time_ms<? ORDER BY open_time_ms", (symbol, C.INTERVAL, lo, hi))
        return [Candle(r[0], r[1], C.D(r[2]), C.D(r[3]), C.D(r[4]), C.D(r[5]), C.D(r[6]), C.D(r[7]), r[8],
                       C.D(r[9]), C.D(r[10]), True, r[11], json.loads(r[12] or "[]")) for r in rows]

    def candle_range(self, symbol: str):
        r = self._r("SELECT MIN(open_time_ms), MAX(open_time_ms), COUNT(*) FROM klines WHERE symbol=? AND interval=?",
                    (symbol, C.INTERVAL))
        return {"first_ms": r[0][0], "last_ms": r[0][1], "count": r[0][2]} if r and r[0][0] is not None else None

    def last_closed_bar(self, symbol: str) -> int | None:
        r = self._r("SELECT MAX(open_time_ms) FROM klines WHERE symbol=? AND interval=?", (symbol, C.INTERVAL))
        return r[0][0] if r and r[0][0] is not None else None

    def count_candles_between(self, symbol: str, lo: int, hi: int) -> int:
        return self._r("SELECT COUNT(*) FROM klines WHERE symbol=? AND interval=? AND open_time_ms>=? AND open_time_ms<?",
                       (symbol, C.INTERVAL, lo, hi))[0][0]

    def count_candles(self, symbol: str) -> int:
        return self._r("SELECT COUNT(*) FROM klines WHERE symbol=? AND interval=?", (symbol, C.INTERVAL))[0][0]

    # ---------------------------------------------------------------- packets
    def save_packet(self, pkt: dict) -> bool:
        body = C.dumps(pkt)
        cur = self._w("INSERT OR IGNORE INTO packets VALUES(?,?,?,?,?,?,?,?)",
                      (pkt["snapshot_id"], pkt["symbol"], pkt["event_type"], pkt.get("bar_open_time_ms"),
                       pkt.get("revision", 0), pkt.get("available_at_ms"),
                       (pkt.get("quality") or {}).get("state"), body))
        return cur.rowcount > 0

    def has_packet(self, symbol: str, event_type: str, bar_open: int) -> bool:
        return bool(self._r("SELECT 1 FROM packets WHERE symbol=? AND event_type=? AND bar_open_time_ms=? "
                            "AND revision=0 LIMIT 1", (symbol, event_type, bar_open)))

    def recent_packets(self, symbol: str, event_types: tuple, limit: int = 20) -> list[dict]:
        q = ",".join("?" * len(event_types))
        rows = self._r(f"SELECT body FROM packets WHERE symbol=? AND event_type IN ({q}) "
                       "ORDER BY available_at_ms DESC, rowid DESC LIMIT ?", (symbol, *event_types, limit))
        return [json.loads(r[0]) for r in rows]

    def known_bars(self, symbol: str) -> list[tuple[str, int]]:
        rows = self._r("SELECT event_type, bar_open_time_ms FROM packets WHERE symbol=? AND revision=0 "
                       "AND event_type IN ('bar_closed','historical_backfill')", (symbol,))
        return [(r[0], r[1]) for r in rows]

    def count_packets(self, symbol: str, event_type: str) -> int:
        return self._r("SELECT COUNT(*) FROM packets WHERE symbol=? AND event_type=?", (symbol, event_type))[0][0]

    def all_packets(self, symbol: str, event_type: str) -> list[dict]:
        rows = self._r("SELECT body FROM packets WHERE symbol=? AND event_type=? "
                       "ORDER BY bar_open_time_ms, revision", (symbol, event_type))
        return [json.loads(r[0]) for r in rows]

    # ---------------------------------------------------------------- quality
    def save_quality_event(self, pkt: dict) -> None:
        q = pkt.get("quality") or {}
        self._w("INSERT INTO quality_events(symbol,ts_ms,state,reasons,detail) VALUES(?,?,?,?,?)",
                (pkt.get("symbol"), pkt.get("available_at_ms"), q.get("state"),
                 json.dumps(q.get("reason_codes", [])), json.dumps(q.get("missing_required", []))))

    def recent_quality_events(self, symbol: str, limit: int = 30) -> list[dict]:
        rows = self._r("SELECT ts_ms,state,reasons,detail FROM quality_events WHERE symbol=? "
                       "ORDER BY id DESC LIMIT ?", (symbol, limit))
        return [{"ts_ms": r[0], "state": r[1], "reason_codes": json.loads(r[2]),
                 "missing_required": json.loads(r[3])} for r in rows]

    # ------------------------------------------------------------ checkpoints
    def set_checkpoint(self, key: str, value) -> None:
        self._w("INSERT OR REPLACE INTO checkpoints VALUES(?,?)", (key, json.dumps(value)))

    def get_checkpoint(self, key: str, default=None):
        r = self._r("SELECT value FROM checkpoints WHERE key=?", (key,))
        return json.loads(r[0][0]) if r else default
