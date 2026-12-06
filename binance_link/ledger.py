"""Persistent trade ledger for the Binance Testnet / Demo account (data/trade_ledger.db).

Sources (Binance USDⓈ-M, read-only):
  * GET /fapi/v1/userTrades   - every fill: id (trade id), orderId, side, positionSide, price, qty, realizedPnl,
                                commission, commissionAsset, time (one symbol, <= 7-day window per request)
  * GET /fapi/v1/income       - REALIZED_PNL / COMMISSION / FUNDING_FEE / TRANSFER ... : tranId (unique per incomeType),
                                tradeId, symbol, asset, income, time (Binance keeps ~3 months -> we fetch regularly
                                and keep our own copy; the archive is never assumed to exist on Binance)
  * GET /fapi/v1/order        - clientOrderId / type / origType of an order seen in a fill (close source)
  * user data stream ORDER_TRADE_UPDATE (x=TRADE) - the same fill in real time (trade id t) -> deduplicated
  * GET /fapi/v3/positionRisk, /fapi/v3/account - open positions (both position modes), margin, balance

Double counting is avoided by construction: realized PnL and commission are taken ONLY from the fills
(userTrades / stream).  The income REALIZED_PNL / COMMISSION rows are kept as raw records and used as a
cross-check (difference -> flag), never added.  Funding comes ONLY from income FUNDING_FEE.  TRANSFER, deposits,
withdrawals and every other non-trading income type are stored but never part of a trade's PnL.

Trade cycle: per (symbol, positionSide) the signed position is replayed from the fills.  0 -> non-zero opens a cycle
(new trade_cycle_id), back to 0 closes it; partial closes stay in the same cycle; a one-way flip in one fill closes
one cycle and opens the next (the fill is split, realized PnL to the closing part, commission pro rata).  A cycle
whose first entry fill is not a Memobot order is MANUAL/UNASSIGNED - no strategy is invented.

Migrations are forward-only (schema_version); nothing is ever dropped or cleared at start-up.
"""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import threading
import time
from collections import defaultdict

ENV = "BINANCE_DEMO"
USER_TRADES_WINDOW_MS = 7 * 86_400_000 - 1          # documented max startTime..endTime for userTrades
INCOME_RETENTION_MS = 90 * 86_400_000                # Binance: only the last ~3 months of income are served
INITIAL_LOOKBACK_MS = 30 * 86_400_000
SYNC_ACTIVE_MS = 60_000
SYNC_IDLE_MS = 10 * 60_000
TRADING_INCOME = ("REALIZED_PNL", "COMMISSION", "FUNDING_FEE")
CLOSE_SOURCES = ("BOT", "MEMOBOT_MANUAL", "BINANCE_MANUAL", "STOP_LOSS", "TAKE_PROFIT", "LIQUIDATION", "ADL",
                 "SETTLEMENT", "DELIVERY", "BINANCE_OTHER", "UNKNOWN")
CLOSE_SOURCE_TR = {"BOT": "Bot", "MEMOBOT_MANUAL": "Memobot arayüzünden manuel", "BINANCE_MANUAL": "Binance arayüzünden manuel",
                   "STOP_LOSS": "Stop-loss", "TAKE_PROFIT": "Take-profit", "LIQUIDATION": "Tasfiye (Binance)",
                   "ADL": "Otomatik kaldıraç azaltma (ADL)", "SETTLEMENT": "Uzlaşma kapanışı (Binance)",
                   "DELIVERY": "Teslim kapanışı (Binance)", "BINANCE_OTHER": "Binance (diğer)",
                   "UNKNOWN": "Bilinmiyor (emir bilgisi okunamadı)"}
SCORE_K = 25.0                                       # realized_trade_score = clamp(1, 100, round(50 + 25 R)) - all strategies
SAMPLE_K = 20                                        # strategy_confidence sample factor n / (n + 20)

MIGRATIONS = [
    (1, """
CREATE TABLE IF NOT EXISTS fills (env TEXT NOT NULL, symbol TEXT NOT NULL, trade_id INTEGER NOT NULL, order_id INTEGER,
  side TEXT, position_side TEXT, price REAL, qty REAL, quote_qty REAL, realized_pnl REAL, commission REAL,
  commission_asset TEXT, maker INTEGER, time_ms INTEGER, source TEXT, raw TEXT, ingested_ms INTEGER,
  PRIMARY KEY (env, symbol, trade_id));
CREATE INDEX IF NOT EXISTS fills_sym_time ON fills(env, symbol, time_ms);
CREATE TABLE IF NOT EXISTS income (env TEXT NOT NULL, income_type TEXT NOT NULL, tran_id INTEGER NOT NULL, symbol TEXT,
  asset TEXT, amount REAL, info TEXT, trade_id TEXT, time_ms INTEGER, raw TEXT, ingested_ms INTEGER,
  PRIMARY KEY (env, income_type, tran_id));
CREATE INDEX IF NOT EXISTS income_sym_time ON income(env, symbol, time_ms);
CREATE TABLE IF NOT EXISTS orders (env TEXT NOT NULL, symbol TEXT NOT NULL, order_id INTEGER NOT NULL, client_order_id TEXT,
  type TEXT, orig_type TEXT, side TEXT, position_side TEXT, reduce_only INTEGER, close_position INTEGER, status TEXT,
  update_ms INTEGER, source TEXT, raw TEXT, PRIMARY KEY (env, symbol, order_id));
CREATE TABLE IF NOT EXISTS cycles (cycle_id TEXT PRIMARY KEY, env TEXT, symbol TEXT, position_side TEXT, direction TEXT,
  status TEXT, origin TEXT, strategy_id TEXT, strategy_version TEXT, bot_trade_id TEXT, signal_id TEXT,
  opened_ms INTEGER, closed_ms INTEGER, close_source TEXT, close_reason TEXT, net_pnl REAL, r_multiple REAL,
  score INTEGER, outcome TEXT, rating_status TEXT, reconciliation TEXT, body TEXT NOT NULL, first_seen_ms INTEGER,
  updated_ms INTEGER);
CREATE INDEX IF NOT EXISTS cycles_strategy ON cycles(strategy_id, strategy_version, status);
CREATE INDEX IF NOT EXISTS cycles_closed ON cycles(env, closed_ms);
CREATE TABLE IF NOT EXISTS entry_snapshots (cycle_id TEXT PRIMARY KEY, body TEXT NOT NULL, created_ms INTEGER);
CREATE TABLE IF NOT EXISTS cursors (name TEXT PRIMARY KEY, value INTEGER);
CREATE TABLE IF NOT EXISTS account_snapshots (env TEXT, at_ms INTEGER, wallet REAL, unrealized REAL, equity REAL,
  available REAL, raw TEXT, PRIMARY KEY (env, at_ms));
"""),
    (2, """
CREATE TABLE IF NOT EXISTS sync_log (at_ms INTEGER, kind TEXT, detail TEXT);
"""),
    (3, """
CREATE TABLE IF NOT EXISTS rates (asset TEXT NOT NULL, minute_ms INTEGER NOT NULL, rate REAL NOT NULL, symbol TEXT,
  source TEXT, fetched_ms INTEGER, PRIMARY KEY (asset, minute_ms));
"""),
    (4, """
CREATE TABLE IF NOT EXISTS entry_snapshot_supplements (cycle_id TEXT NOT NULL, field TEXT NOT NULL, value TEXT,
  source TEXT, created_ms INTEGER, PRIMARY KEY (cycle_id, field));
"""),
]
QTY_EPS = 1e-9                                       # position arithmetic: |amount| below this is flat (float noise)
POS_REFRESH_MS = 10_000                              # light positionRisk / account refresh for the main screen
RATE_FETCH_MAX = 40                                  # commission conversion klines fetched per sync (bounded)


def sha(*a) -> str:
    return hashlib.sha256("|".join(str(x) for x in a).encode()).hexdigest()[:24]


def now_ms() -> int:
    return int(time.time() * 1000)


def _f(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


# =============================================================================== storage
class LedgerDB:
    def __init__(self, path=":memory:"):
        self.path = path
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        if path != ":memory:":
            self.db.execute("PRAGMA journal_mode=WAL")
        self.migrate()

    def migrate(self):
        with self.lock:
            self.db.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY, applied_ms INTEGER)")
            have = {r[0] for r in self.db.execute("SELECT version FROM schema_version")}
            for v, sql in MIGRATIONS:                    # forward only; never DROP / DELETE existing data
                if v in have:
                    continue
                self.db.executescript(sql)
                self.db.execute("INSERT INTO schema_version VALUES(?,?)", (v, now_ms()))

    @property
    def version(self):
        return max([r[0] for r in self.db.execute("SELECT version FROM schema_version")] or [0])

    def x(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql, args)

    def q(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    # ----------------------------------------------------------------- raw records (idempotent)
    def add_fill(self, f: dict) -> bool:
        cur = self.x("INSERT OR IGNORE INTO fills VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (f["env"], f["symbol"], int(f["trade_id"]), f.get("order_id"), f.get("side"), f.get("position_side"),
                      f.get("price"), f.get("qty"), f.get("quote_qty"), f.get("realized_pnl"), f.get("commission"),
                      f.get("commission_asset"), 1 if f.get("maker") else 0, f.get("time_ms"), f.get("source"),
                      json.dumps(f.get("raw"), default=str), now_ms()))
        return cur.rowcount > 0

    def add_income(self, r: dict) -> bool:
        cur = self.x("INSERT OR IGNORE INTO income VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                     (r["env"], r["income_type"], int(r["tran_id"]), r.get("symbol") or None, r.get("asset"), r.get("amount"),
                      r.get("info"), r.get("trade_id") or None, r.get("time_ms"), json.dumps(r.get("raw"), default=str),
                      now_ms()))
        return cur.rowcount > 0

    def put_order(self, o: dict):
        old = self.q("SELECT client_order_id, type, orig_type FROM orders WHERE env=? AND symbol=? AND order_id=?",
                     (o["env"], o["symbol"], int(o["order_id"])))
        if old and old[0][0] and not o.get("client_order_id"):
            return                                       # never replace a known client id with an unknown one
        self.x("INSERT OR REPLACE INTO orders VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (o["env"], o["symbol"], int(o["order_id"]), o.get("client_order_id"), o.get("type"), o.get("orig_type"),
                o.get("side"), o.get("position_side"), 1 if o.get("reduce_only") else 0, 1 if o.get("close_position") else 0,
                o.get("status"), o.get("update_ms"), o.get("source"), json.dumps(o.get("raw"), default=str)))

    def fills(self, env, symbol):
        rows = self.q("SELECT symbol, trade_id, order_id, side, position_side, price, qty, quote_qty, realized_pnl, "
                      "commission, commission_asset, maker, time_ms, source FROM fills WHERE env=? AND symbol=? "
                      "ORDER BY time_ms, trade_id", (env, symbol))
        k = ("symbol", "trade_id", "order_id", "side", "position_side", "price", "qty", "quote_qty", "realized_pnl",
             "commission", "commission_asset", "maker", "time_ms", "source")
        return dedupe_fills([dict(zip(k, r)) for r in rows])

    def income(self, env, symbol=None, types=None, lo=None, hi=None):
        sql, a = "SELECT income_type, tran_id, symbol, asset, amount, info, trade_id, time_ms FROM income WHERE env=?", [env]
        if symbol is not None:
            sql += " AND symbol=?"
            a.append(symbol)
        if types:
            sql += f" AND income_type IN ({','.join('?' * len(types))})"
            a += list(types)
        if lo is not None:
            sql += " AND time_ms>=?"
            a.append(lo)
        if hi is not None:
            sql += " AND time_ms<=?"
            a.append(hi)
        k = ("income_type", "tran_id", "symbol", "asset", "amount", "info", "trade_id", "time_ms")
        return [dict(zip(k, r)) for r in self.q(sql + " ORDER BY time_ms", a)]

    def orders(self, env, symbol):
        k = ("order_id", "client_order_id", "type", "orig_type", "side", "position_side", "reduce_only", "close_position",
             "status", "update_ms", "source")
        return {r[0]: dict(zip(k, r)) for r in self.q(
            "SELECT order_id, client_order_id, type, orig_type, side, position_side, reduce_only, close_position, status, "
            "update_ms, source FROM orders WHERE env=? AND symbol=?", (env, symbol))}

    def symbols(self, env):
        return sorted({r[0] for r in self.q("SELECT DISTINCT symbol FROM fills WHERE env=?", (env,))})

    def cursor(self, name, default=None):
        r = self.q("SELECT value FROM cursors WHERE name=?", (name,))
        return r[0][0] if r else default

    def set_cursor(self, name, v):
        self.x("INSERT OR REPLACE INTO cursors VALUES(?,?)", (name, int(v)))

    def entry_snapshot(self, cycle_id):
        r = self.q("SELECT body FROM entry_snapshots WHERE cycle_id=?", (cycle_id,))
        return json.loads(r[0][0]) if r else None

    def put_entry_snapshot(self, cycle_id, body) -> bool:
        """Write-once: the snapshot taken when the trade opened is never changed afterwards."""
        cur = self.x("INSERT OR IGNORE INTO entry_snapshots VALUES(?,?,?)", (cycle_id, json.dumps(body, default=str), now_ms()))
        return cur.rowcount > 0

    def supplements(self, cycle_id) -> dict:
        return {f: {"value": json.loads(v), "source": src, "created_ms": t} for f, v, src, t in self.q(
            "SELECT field, value, source, created_ms FROM entry_snapshot_supplements WHERE cycle_id=?", (cycle_id,))}

    def put_supplement(self, cycle_id, field, value, source) -> bool:
        """Fills a field the write-once entry snapshot did not have, from a verifiable record; write-once too."""
        cur = self.x("INSERT OR IGNORE INTO entry_snapshot_supplements VALUES(?,?,?,?,?)",
                     (cycle_id, field, json.dumps(value), source, now_ms()))
        return cur.rowcount > 0

    def supersede(self, env, symbol, keep_ids) -> int:
        """Cycles of a symbol that a full replay no longer produces (an earlier replay split the fills differently)
        are marked SUPERSEDED - never deleted, never counted as open or closed trades."""
        rows = self.q("SELECT cycle_id, body FROM cycles WHERE env=? AND symbol=? AND status<>'SUPERSEDED'", (env, symbol))
        n = 0
        for cid, body in rows:
            if cid in keep_ids:
                continue
            b = json.loads(body)
            b.update(status="SUPERSEDED", superseded_ms=now_ms(),
                     superseded_note="yeni fill eşleştirmesi bu döngüyü üretmiyor (eski hatalı bölünme)")
            self.x("UPDATE cycles SET status='SUPERSEDED', body=?, updated_ms=? WHERE cycle_id=?",
                   (json.dumps(b, default=str), now_ms(), cid))
            n += 1
        return n

    def put_cycle(self, c: dict):
        old = self.q("SELECT first_seen_ms FROM cycles WHERE cycle_id=?", (c["cycle_id"],))
        first = old[0][0] if old else now_ms()
        self.x("INSERT OR REPLACE INTO cycles VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (c["cycle_id"], c["env"], c["symbol"], c["position_side"], c["direction"], c["status"], c["origin"],
                c.get("strategy_id"), c.get("strategy_version"), c.get("bot_trade_id"), c.get("signal_id"), c.get("opened_ms"),
                c.get("closed_ms"), c.get("close_source"), c.get("close_reason"), c.get("net_pnl_usdt"), c.get("r_multiple"),
                c.get("realized_trade_score"), c.get("outcome"), c.get("rating_status"), c.get("reconciliation"),
                json.dumps(c, default=str), first, now_ms()))

    def cycles(self, env=ENV, status=None):
        sql, a = "SELECT body FROM cycles WHERE env=?", [env]
        if status:
            sql += " AND status=?"
            a.append(status)
        else:
            sql += " AND status<>'SUPERSEDED'"
        return [json.loads(r[0]) for r in self.q(sql + " ORDER BY opened_ms", a)]

    def cycle(self, cycle_id):
        r = self.q("SELECT body FROM cycles WHERE cycle_id=?", (cycle_id,))
        return json.loads(r[0][0]) if r else None

    def add_account(self, env, at, wallet, unrealized, available, raw=None):
        eq = None if wallet is None or unrealized is None else wallet + unrealized
        self.x("INSERT OR IGNORE INTO account_snapshots VALUES(?,?,?,?,?,?,?)",
               (env, int(at), wallet, unrealized, eq, available, json.dumps(raw, default=str) if raw else None))

    def accounts(self, env, lo=None):
        k = ("at_ms", "wallet", "unrealized", "equity", "available")
        return [dict(zip(k, r)) for r in self.q("SELECT at_ms, wallet, unrealized, equity, available FROM account_snapshots "
                                                 "WHERE env=? AND at_ms>=? ORDER BY at_ms", (env, lo or 0))]

    def put_rate(self, asset, minute_ms, rate, symbol, source):
        self.x("INSERT OR IGNORE INTO rates VALUES(?,?,?,?,?,?)", (asset, int(minute_ms), float(rate), symbol, source, now_ms()))

    def get_rate(self, asset, minute_ms):
        r = self.q("SELECT rate FROM rates WHERE asset=? AND minute_ms=?", (asset, int(minute_ms)))
        return r[0][0] if r else None

    def non_usdt_commissions(self, env):
        return self.q("SELECT DISTINCT commission_asset, (time_ms / 60000) * 60000 FROM fills WHERE env=? AND "
                      "commission_asset IS NOT NULL AND commission_asset != 'USDT' AND commission != 0", (env,))

    def log(self, kind, detail):
        self.x("INSERT INTO sync_log VALUES(?,?,?)", (now_ms(), kind, str(detail)[:500]))

    def recent_log(self, n=30):
        return [{"at_ms": a, "kind": b, "detail": c} for a, b, c in
                self.q("SELECT at_ms, kind, detail FROM sync_log ORDER BY at_ms DESC LIMIT ?", (n,))]


# =============================================================================== close source
AUTO_PREFIX = (("autoclose-", "LIQUIDATION"), ("adl_autoclose", "ADL"), ("settlement_autoclose", "SETTLEMENT"),
               ("delivery_autoclose", "DELIVERY"))


def classify_close(order: dict | None, bot_trade: dict | None) -> tuple[str, str]:
    """(close_source, close_reason) of the fill that reduced / closed a position."""
    cid = (order or {}).get("client_order_id") or ""
    typ = ((order or {}).get("orig_type") or (order or {}).get("type") or "").upper()
    exit_reason = (bot_trade or {}).get("exit_reason")
    for p, why in AUTO_PREFIX:
        if cid.startswith(p):
            return why, why                               # LIQUIDATION / ADL / SETTLEMENT / DELIVERY (Binance-initiated)
    if cid.startswith("mbx"):                             # Memobot reduce-only close order
        if exit_reason == "MANUAL_CLOSE":
            return "MEMOBOT_MANUAL", "MANUAL_CLOSE"
        return "BOT", exit_reason or "BOT_EXIT"
    if cid.startswith("mbs") or typ in ("STOP_MARKET", "STOP", "TRAILING_STOP_MARKET"):
        mine = cid.startswith("mbs") or (bot_trade is not None and exit_reason in ("STOP", "TRAILING_STOP"))
        return "STOP_LOSS", (exit_reason if mine and exit_reason in ("STOP", "TRAILING_STOP") else
                             "STOP" if mine else "EXTERNAL_STOP_ORDER")
    if cid.startswith("mbt") or typ in ("TAKE_PROFIT_MARKET", "TAKE_PROFIT"):
        mine = cid.startswith("mbt") or (bot_trade is not None and exit_reason == "TARGET")
        return "TAKE_PROFIT", "TARGET" if mine else "EXTERNAL_TP_ORDER"
    if order is None or not cid:
        if exit_reason in ("STOP", "TRAILING_STOP"):
            return "STOP_LOSS", exit_reason
        if exit_reason == "TARGET":
            return "TAKE_PROFIT", "TARGET"
        if exit_reason == "MANUAL_CLOSE":
            return "MEMOBOT_MANUAL", "MANUAL_CLOSE"
        return "UNKNOWN", "ORDER_INFO_MISSING"
    if cid.startswith("mb"):
        return "BOT", exit_reason or "BOT_ORDER"
    return "BINANCE_MANUAL", "NON_MEMOBOT_ORDER"            # Binance web / app / another API key


# =============================================================================== cycles
def dedupe_fills(fills):
    """One execution = one fill.  The user stream and REST userTrades both deliver fills; normally with the same
    trade id (primary key).  If a stream fill of an order has no REST counterpart with its id while REST fills of
    that order exist, REST is authoritative and the stream copy is dropped (it would double the quantity)."""
    rest_by_order = defaultdict(set)
    for f in fills:
        if f.get("source") == "REST" and f.get("order_id") is not None:
            rest_by_order[f["order_id"]].add(f["trade_id"])
    out = []
    for f in fills:
        if f.get("source") == "STREAM" and rest_by_order.get(f.get("order_id")) and f["trade_id"] not in rest_by_order[f["order_id"]]:
            continue
        out.append(f)
    return out


def _sgn(side):
    return 1.0 if side == "BUY" else -1.0


def build_cycles(env, symbol, fills, orders, bot_by_entry_order, bot_by_order, position_now=None, position_ms=None):
    """Replay the fills of one symbol.  position_now: {position_side: amount} from positionRisk (None = unknown),
    read at position_ms: only fills up to that moment are compared with it (a fill that arrived after the read
    must not create a 'pre-ledger' seed - that mis-split every later cycle of the symbol)."""
    by_ps = defaultdict(list)
    for f in fills:
        if not f.get("qty"):
            continue
        by_ps[f.get("position_side") or "BOTH"].append(f)
    out = []
    for ps, fl in by_ps.items():
        fl.sort(key=lambda x: (x["time_ms"] or 0, x["trade_id"]))
        upto = [f for f in fl if position_ms is None or (f["time_ms"] or 0) <= position_ms]
        total = round(sum(_sgn(f["side"]) * f["qty"] for f in upto), 10)
        seed = None
        if position_now is not None and ps in position_now:
            s = round(position_now[ps] - total, 10)
            if abs(s) > QTY_EPS:
                seed = s                                 # position existed before the first stored fill
        amt, cur = 0.0, None
        if seed:
            amt = seed
            cur = _new_cycle(env, symbol, ps, seed, fl[0], pre=True)
        for f in fl:
            q = f["qty"] * _sgn(f["side"])
            rest = q
            while abs(rest) > QTY_EPS:
                if abs(amt) < QTY_EPS:                   # flat -> this fill opens a cycle
                    cur = _new_cycle(env, symbol, ps, rest, f)
                    part = rest
                    _add(cur, f, part, "ENTRY")
                    amt = round(amt + part, 10)
                    rest = 0.0
                elif (amt > 0) == (rest > 0):            # adds to the position
                    _add(cur, f, rest, "ENTRY")
                    amt = round(amt + rest, 10)
                    rest = 0.0
                else:                                    # reduces (possibly through zero in one-way mode)
                    part = -amt if abs(rest) > abs(amt) else rest
                    _add(cur, f, part, "EXIT")
                    amt = round(amt + part, 10)
                    rest = round(rest - part, 10)
                    if abs(amt) < QTY_EPS:
                        amt = 0.0
                        cur["status"] = "CLOSED"
                        cur["closed_ms"] = f["time_ms"]
                        out.append(cur)
                        cur = None
                        if ps != "BOTH":
                            rest = 0.0                   # hedge mode never flips inside one side
        if cur is not None:
            cur["open_amount"] = amt
            out.append(cur)
    for c in out:
        _finish_cycle(c, orders, bot_by_entry_order, bot_by_order)
    return out


def _new_cycle(env, symbol, ps, signed_qty, f, pre=False):
    d = "LONG" if signed_qty > 0 else "SHORT"
    return {"cycle_id": "cy-" + sha(env, symbol, ps, f["trade_id"], "pre" if pre else "fill"), "env": env, "symbol": symbol,
            "position_side": ps, "direction": d, "status": "OPEN", "opened_ms": f["time_ms"] if not pre else None,
            "pre_ledger": pre, "pre_ledger_qty": abs(signed_qty) if pre else None, "closed_ms": None, "legs": []}


def _add(c, f, signed_part, role):
    share = abs(signed_part) / f["qty"] if f["qty"] else 0.0
    c["legs"].append({"trade_id": f["trade_id"], "order_id": f["order_id"], "role": role, "side": f["side"],
                      "qty": abs(signed_part), "price": f["price"], "time_ms": f["time_ms"],
                      "realized_pnl": (f.get("realized_pnl") or 0.0) if role == "EXIT" else 0.0,
                      "commission": None if f.get("commission") is None else f["commission"] * share,
                      "commission_asset": f.get("commission_asset"), "share": share, "source": f.get("source")})


def _finish_cycle(c, orders, bot_by_entry_order, bot_by_order):
    ent = [x for x in c["legs"] if x["role"] == "ENTRY"]
    ex = [x for x in c["legs"] if x["role"] == "EXIT"]
    eq = sum(x["qty"] for x in ent)
    c["entry_qty"] = eq + (c.get("pre_ledger_qty") or 0.0)
    c["entry_avg"] = (sum(x["qty"] * x["price"] for x in ent) / eq) if eq and not c.get("pre_ledger") else None
    xq = sum(x["qty"] for x in ex)
    c["exit_qty"] = xq
    c["exit_avg"] = (sum(x["qty"] * x["price"] for x in ex) / xq) if xq else None
    if c.get("opened_ms") is None and c["legs"]:
        c["opened_ms"] = None                            # pre-ledger: opening time unknown, never invented
    bot = None
    first = ent[0] if ent else None
    if first is not None and first["order_id"] in bot_by_entry_order:
        bot = bot_by_entry_order[first["order_id"]]
    elif c.get("pre_ledger"):
        for x in ex:                                     # a bot trade that was already open when the ledger started
            if x["order_id"] in bot_by_order:
                bot = bot_by_order[x["order_id"]]
                break
    c["origin"] = "BOT" if bot else "MANUAL_UNASSIGNED"
    c["strategy_id"] = (bot or {}).get("strategy_id")
    c["strategy_version"] = (bot or {}).get("strategy_version")
    c["bot_trade_id"] = (bot or {}).get("trade_id")
    c["signal_id"] = (bot or {}).get("signal_id")
    partials = []
    for x in ex:
        o = orders.get(x["order_id"])
        tr = bot or bot_by_order.get(x["order_id"])
        src, why = classify_close(o, tr)
        partials.append({"time_ms": x["time_ms"], "qty": x["qty"], "price": x["price"], "order_id": x["order_id"],
                         "client_order_id": (o or {}).get("client_order_id"), "close_source": src, "close_reason": why})
    c["reductions"] = partials
    if c["status"] == "CLOSED" and partials:
        c["close_source"], c["close_reason"] = partials[-1]["close_source"], partials[-1]["close_reason"]
    else:
        c["close_source"] = c["close_reason"] = None


# =============================================================================== PnL / risk / score
def reconcile_cycle(c, income_rows, snapshot, contract, rate, income_synced_to, hedge_overlap=False, bot_trade=None):
    """Fills -> realized PnL + commission; income FUNDING_FEE -> funding; never both for the same movement."""
    miss = []
    usdt = c["symbol"].endswith("USDT")
    if not usdt:
        miss.append("NON_USDT_SETTLEMENT")
    rp = sum(x["realized_pnl"] for x in c["legs"] if x["role"] == "EXIT")
    comm_usdt, comm_detail = 0.0, defaultdict(float)
    for x in c["legs"]:
        if x["commission"] is None:
            miss.append("COMMISSION_UNKNOWN")
            continue
        a = x["commission_asset"] or "?"
        comm_detail[a] += x["commission"]
        if a == "USDT":
            comm_usdt += x["commission"]
        else:
            r = rate(a, x["time_ms"]) if rate else None
            if r is None:
                miss.append(f"COMMISSION_RATE_MISSING:{a}")
            else:
                comm_usdt += x["commission"] * r
    lo = c.get("opened_ms")
    hi = c.get("closed_ms") or now_ms()
    fund = [r for r in income_rows if r["income_type"] == "FUNDING_FEE" and lo is not None and lo <= r["time_ms"] <= hi]
    if lo is None:
        miss.append("ENTRY_BEFORE_LEDGER")
    if hedge_overlap and fund:
        miss.append("FUNDING_AMBIGUOUS_HEDGE")
    if any((r["asset"] or "USDT") != "USDT" for r in fund):
        miss.append("FUNDING_NON_USDT")
    funding = sum(r["amount"] or 0 for r in fund if (r["asset"] or "USDT") == "USDT")
    if c["status"] == "CLOSED" and (income_synced_to is None or income_synced_to < hi):
        miss.append("FUNDING_NOT_YET_SYNCED")
    # cross-check only (never added): income REALIZED_PNL / COMMISSION of the same trade ids
    tids = {str(x["trade_id"]) for x in c["legs"]}
    inc_rp = [r for r in income_rows if r["income_type"] == "REALIZED_PNL" and str(r.get("trade_id")) in tids]
    checks = {}
    if inc_rp:
        got = {str(r.get("trade_id")) for r in inc_rp}       # compare only the fills that have an income row
        d = sum(r["amount"] or 0 for r in inc_rp) - sum(x["realized_pnl"] for x in c["legs"]
                                                        if x["role"] == "EXIT" and str(x["trade_id"]) in got)
        checks["realized_pnl_vs_income"] = round(d, 8)
        if abs(d) > 1e-6 and not any(x.get("share", 1) < 1 for x in c["legs"]):
            miss.append("REALIZED_PNL_MISMATCH")
    # cross-check only (never added): the Binance Demo adapter's own entry + exit commission of the same bot trade
    if bot_trade and c["status"] == "CLOSED" and not any(m.startswith("COMMISSION") for m in miss):
        ec, xc = bot_trade.get("entry_commission_usdt"), bot_trade.get("exit_commission_usdt")
        if bot_trade.get("entry_commission_status") == "OK" and bot_trade.get("exit_commission_status") == "OK" \
                and ec is not None and xc is not None:
            checks["adapter_commission_diff_usdt"] = round(comm_usdt - (float(ec) + float(xc)), 8)
    signed_comm = -comm_usdt                             # userTrades commission > 0 = paid -> negative cash flow
    c.update(realized_pnl_usdt=rp, funding_net_usdt=funding, signed_commission_usdt=signed_comm,
             commission_by_asset=dict(comm_detail), funding_records=len(fund), income_checks=checks,
             net_pnl_usdt=rp + funding + signed_comm, gross_pnl_usdt=rp)
    # ---------------------------------------------------------------- risk (entry snapshot) and score
    risk_reason = None
    stop = (snapshot or {}).get("initial_stop")
    mult = (contract or {}).get("multiplier")
    if c["origin"] != "BOT":
        risk_reason = "bot tarafından açılmadı (MANUAL/UNASSIGNED): ilk stop yok"
    elif not snapshot:
        risk_reason = "giriş snapshot'ı yok"
    elif stop is None:
        risk_reason = "ilk stop fiyatı kaydedilmemiş"
    elif c.get("entry_avg") is None or not c.get("entry_qty"):
        risk_reason = "gerçek giriş fiyatı / dolum miktarı yok (giriş defter öncesi)"
    elif mult is None:
        risk_reason = "sözleşme çarpanı doğrulanamadı"
    elif bot_trade and bot_trade.get("entry_qty") and \
            abs(c["entry_qty"] - float(bot_trade["entry_qty"])) > max(1e-9, float(bot_trade["entry_qty"]) * 0.01):
        # the fills of this cycle do not add up to the bot trade's filled entry: the replay split the fills
        # differently (R would be computed on the wrong quantity - e.g. 58R on 0.06 of a 9-unit trade)
        risk_reason = (f"döngü giriş miktarı ({c['entry_qty']:.10g}) bot işleminin dolan miktarıyla "
                       f"({bot_trade['entry_qty']}) uyuşmuyor")
    risked = None if risk_reason else abs(c["entry_avg"] - float(stop)) * c["entry_qty"] * mult
    if risked is not None and risked <= 0:
        risk_reason, risked = "risk tutarı sıfır", None
        c["risk_status"] = "ZERO_INITIAL_RISK"          # OPT-004 T06: stop at the entry price - not 'missing'
    else:
        c["risk_status"] = "MISSING" if risked is None else "OK"
    c["risked_amount_usdt"] = risked
    c["risk_basis"] = None if risked is None else {"entry": c["entry_avg"], "initial_stop": float(stop), "qty": c["entry_qty"],
                                                  "multiplier": mult, "multiplier_source": (contract or {}).get("source")}
    c["missing"] = sorted(set(miss))
    c["reconciliation"] = "COMPLETE" if not c["missing"] else "INCOMPLETE"
    net = c["net_pnl_usdt"]
    c["outcome"] = None if c["status"] != "CLOSED" else ("WIN" if net > 0 else "LOSS" if net < 0 else "BREAKEVEN")
    c["r_multiple"] = c["realized_trade_score"] = c["return_on_risk_pct"] = None
    if c["status"] != "CLOSED":
        c["rating_status"] = "OPEN"
    elif risk_reason:
        c["rating_status"], c["unrated_reason"] = "UNRATED_MISSING_RISK", risk_reason
    elif c["missing"]:
        c["rating_status"], c["unrated_reason"] = "UNRATED_INCOMPLETE_RECONCILIATION", ", ".join(c["missing"])
    else:
        R = net / risked
        c["r_multiple"] = R
        c["return_on_risk_pct"] = 100 * R
        c["realized_trade_score"] = int(max(1, min(100, round(50 + SCORE_K * R))))
        c["rating_status"], c["unrated_reason"] = "RATED", None
    return c


def strategy_confidence(cycles, strategy_id, strategy_version, at_ms=None, lo=None, hi=None):
    """G = exp(mean ln score_i); confidence = round(50 + (G - 50) * n / (n + 20)).  NOT a win probability."""
    rows = [c for c in cycles if c.get("strategy_id") == strategy_id and c.get("strategy_version") == strategy_version
            and c.get("status") == "CLOSED" and c.get("rating_status") == "RATED"
            and (at_ms is None or (c.get("closed_ms") or 0) <= at_ms)
            and (lo is None or (c.get("closed_ms") or 0) >= lo) and (hi is None or (c.get("closed_ms") or 0) <= hi)]
    n = len(rows)
    base = {"strategy_id": strategy_id, "strategy_version": strategy_version, "n": n, "computed_at_ms": at_ms or now_ms(),
            "formula": "G = exp(ortalama(ln skor)); güven = round(50 + (G − 50) × n/(n+20))",
            "note": "Kazanma olasılığı DEĞİLDİR; uzlaştırılmış kapanmış işlemlerin risk başına sonucuna dayalı güven endeksi."}
    if n == 0:
        return {**base, "status": "UNRATED", "confidence": None, "geometric_mean": None,
                "classification": "YETERSİZ ÖRNEKLEM", **_perf(rows)}
    G = math.exp(sum(math.log(c["realized_trade_score"]) for c in rows) / n)
    conf = round(50 + (G - 50) * n / (n + SAMPLE_K))
    perf = _perf(rows)
    return {**base, "status": "RATED", "confidence": conf, "geometric_mean": G, "sample_factor": n / (n + SAMPLE_K),
            "classification": classify_strategy(n, perf), **perf}


def _perf(rows):
    nets = [c["net_pnl_usdt"] for c in rows]
    gp = sum(x for x in nets if x > 0)
    gl = -sum(x for x in nets if x < 0)
    rs = [c["r_multiple"] for c in rows if c.get("r_multiple") is not None]
    return {"total_net_pnl_usdt": sum(nets), "avg_r": (sum(rs) / len(rs)) if rs else None,
            "profit_factor": (gp / gl) if gl > 0 else (None if gp == 0 else float("inf")),
            "wins": sum(1 for x in nets if x > 0), "losses": sum(1 for x in nets if x < 0),
            "breakeven": sum(1 for x in nets if x == 0)}


def classify_strategy(n, p):
    if n < 20:
        return "YETERSİZ ÖRNEKLEM"
    pf = p["profit_factor"]
    if p["total_net_pnl_usdt"] > 0 and (p["avg_r"] or 0) > 0 and pf is not None and pf > 1:
        return "GEÇMİŞTE KÂRLI"
    if p["total_net_pnl_usdt"] < 0 and (p["avg_r"] or 0) < 0 and pf is not None and pf < 1:
        return "GEÇMİŞTE ZARARLI"
    return "KARMA/NET DEĞİL"


# =============================================================================== reconciler (worker thread)
class TradeLedger:
    def __init__(self, path=":memory:", env=ENV, clock=now_ms):
        self.db = LedgerDB(path)
        self.env, self.clock = env, clock
        self.lock = threading.Lock()
        self.dirty: set[str] = set()
        self.full_resync = True
        self.last_sync_ms = None
        self.last_error = None
        self.positions: list[dict] = []                  # last positionRisk read (both position modes)
        self.positions_ms = None
        self.position_mode = None
        self.account = None
        self.contracts: dict[str, dict] = {}
        self._rate_cache: dict = {}
        self.stats = {"syncs": 0, "fills_added": 0, "income_added": 0, "orders_queried": 0, "stream_fills": 0}
        self.positions_error = None

    # ----------------------------------------------------------------- stream (event-loop thread, fast)
    def on_stream(self, ev: dict):
        try:
            et = ev.get("e")
            if et == "ORDER_TRADE_UPDATE":
                o = ev.get("o") or {}
                sym = o.get("s")
                if not sym:
                    return
                self.db.put_order({"env": self.env, "symbol": sym, "order_id": o.get("i"), "client_order_id": o.get("c"),
                                   "type": o.get("o"), "orig_type": o.get("ot"), "side": o.get("S"),
                                   "position_side": o.get("ps"), "reduce_only": o.get("R"), "close_position": o.get("cp"),
                                   "status": o.get("X"), "update_ms": o.get("T") or ev.get("E"), "source": "STREAM", "raw": o})
                if o.get("x") == "TRADE" and o.get("t") is not None and _f(o.get("l")):
                    added = self.db.add_fill({"env": self.env, "symbol": sym, "trade_id": o.get("t"), "order_id": o.get("i"),
                                              "side": o.get("S"), "position_side": o.get("ps") or "BOTH",
                                              "price": _f(o.get("L")), "qty": _f(o.get("l")),
                                              "quote_qty": (_f(o.get("L")) or 0) * (_f(o.get("l")) or 0),
                                              "realized_pnl": _f(o.get("rp")) or 0.0, "commission": _f(o.get("n")),
                                              "commission_asset": o.get("N"), "maker": o.get("m"),
                                              "time_ms": o.get("T") or ev.get("E"), "source": "STREAM", "raw": o})
                    self.stats["stream_fills"] += 1 if added else 0
                with self.lock:
                    self.dirty.add(sym)
            elif et == "ACCOUNT_UPDATE":
                with self.lock:
                    for p in (ev.get("a") or {}).get("P") or []:
                        if p.get("s"):
                            self.dirty.add(p["s"])
        except Exception as e:                           # noqa: BLE001 - never breaks the stream
            self.last_error = f"stream: {type(e).__name__}: {e}"[:300]

    def on_reconnect(self):
        """User stream (re)connected: missed events are recovered from REST at the next sync."""
        self.full_resync = True

    def due(self, busy=False) -> bool:
        if self.full_resync or self.dirty:
            return True
        if self.last_sync_ms is None:
            return True
        return self.clock() - self.last_sync_ms >= (SYNC_ACTIVE_MS if busy else SYNC_IDLE_MS)

    # ----------------------------------------------------------------- REST sync (worker thread)
    def sync(self, cl, bot_trades: dict, extra_symbols=()):
        t = self.clock()
        self.stats["syncs"] += 1
        try:
            self._read_positions(cl, t)
            inc_syms = self._sync_income(cl, t, bot_trades)
            with self.lock:
                dirty, self.dirty = set(self.dirty), set()
                full = self.full_resync
                self.full_resync = False
            syms = set(dirty) | inc_syms | set(extra_symbols) | {p["symbol"] for p in self.positions}
            syms |= {tr["symbol"] for tr in bot_trades.values() if tr.get("state") in ("OPEN", "CLOSING", "SENDING", "CLOSED")
                     and (tr.get("closed_ms") or t) >= t - INITIAL_LOOKBACK_MS}
            if full:
                syms |= set(self.db.symbols(self.env))
            for s in sorted(syms):
                self._sync_trades(cl, s, t, bot_trades)
            self._sync_rates(cl)
            self.rebuild(bot_trades, syms if not full else None)
            self.last_sync_ms, self.last_error = t, None
            self.db.log("SYNC", f"{len(syms)} sembol")
        except Exception as e:                           # noqa: BLE001 - visible; retried at the next sync
            self.last_error = f"{type(e).__name__}: {str(e)[:250]}"
            with self.lock:
                self.full_resync = True
            self.db.log("SYNC_ERROR", self.last_error)
        return self.last_error is None

    def _read_positions(self, cl, t):
        rows = cl.get("/fapi/v3/positionRisk", signed=True) or []
        try:
            conf = cl.get("/fapi/v1/accountConfig", signed=True) or {}
            self.position_mode = "HEDGE" if conf.get("dualSidePosition") else "ONE_WAY"
        except Exception:                                # noqa: BLE001
            self.position_mode = None
        out = []
        for x in rows:
            amt = _f(x.get("positionAmt")) or 0.0
            if not amt:
                continue
            ps = x.get("positionSide") or "BOTH"
            margin = _f(x.get("positionInitialMargin"))
            if margin is None:
                margin = _f(x.get("initialMargin"))
            iso = _f(x.get("isolatedMargin"))
            out.append({"symbol": x.get("symbol"), "position_side": ps,
                        "direction": "LONG" if (amt > 0 if ps == "BOTH" else ps == "LONG") else "SHORT",
                        "amount": amt, "entry_price": _f(x.get("entryPrice")), "mark_price": _f(x.get("markPrice")),
                        "unrealized_pnl": _f(x.get("unRealizedProfit")),
                        "margin_usdt": iso if iso else margin, "margin_kind": "isolated" if iso else
                        ("initial" if margin is not None else None),
                        "liquidation_price": _f(x.get("liquidationPrice")), "notional": _f(x.get("notional")),
                        "update_ms": x.get("updateTime")})
        self.positions, self.positions_ms = out, t
        try:
            acc = cl.get("/fapi/v3/account", signed=True) or {}
            self.account = {"at_ms": t, "wallet": _f(acc.get("totalWalletBalance")),
                            "unrealized": _f(acc.get("totalUnrealizedProfit")),
                            "margin_balance": _f(acc.get("totalMarginBalance")),
                            "available": _f(acc.get("availableBalance")),
                            "assets": [{"asset": a.get("asset"), "wallet": _f(a.get("walletBalance"))}
                                       for a in acc.get("assets") or [] if _f(a.get("walletBalance"))]}
            if self.account["wallet"] is None:          # older shape: per-asset only (USDT)
                u = next((a for a in self.account["assets"] if a["asset"] == "USDT"), None)
                self.account["wallet"] = (u or {}).get("wallet")
            last = self.db.accounts(self.env, t - 5 * 60_000)
            if not last:
                self.db.add_account(self.env, t, self.account["wallet"], self.account["unrealized"],
                                    self.account["available"])
        except Exception as e:                           # noqa: BLE001
            self.account = {"at_ms": t, "error": f"{type(e).__name__}: {str(e)[:150]}"}

    def _sync_income(self, cl, t, bot_trades):
        start = self.db.cursor("income_ms")
        if start is None:
            first_bot = min([tr.get("created_ms") or t for tr in bot_trades.values()] or [t])
            start = max(t - INCOME_RETENTION_MS + 3600_000, min(first_bot - 3600_000, t - INITIAL_LOOKBACK_MS))
        syms, cur = set(), start
        for _ in range(50):                              # pagination by time (limit 1000); duplicates ignored
            rows = cl.get("/fapi/v1/income", {"startTime": int(cur), "endTime": int(t), "limit": 1000}, signed=True) or []
            for r in rows:
                if self.db.add_income({"env": self.env, "income_type": r.get("incomeType"), "tran_id": r.get("tranId"),
                                       "symbol": r.get("symbol"), "asset": r.get("asset"), "amount": _f(r.get("income")),
                                       "info": r.get("info"), "trade_id": r.get("tradeId"), "time_ms": r.get("time"), "raw": r}):
                    self.stats["income_added"] += 1
                if r.get("symbol") and r.get("incomeType") in TRADING_INCOME:
                    syms.add(r["symbol"])
            if len(rows) < 1000:
                break
            nxt = max(int(r.get("time") or cur) for r in rows)
            cur = nxt if nxt > cur else cur + 1
        self.db.set_cursor("income_ms", t)
        return syms

    def _sync_trades(self, cl, sym, t, bot_trades):
        key = f"trades_ms:{sym}"
        start = self.db.cursor(key)
        if start is None:
            first = min([tr.get("created_ms") or t for tr in bot_trades.values() if tr.get("symbol") == sym] or [t])
            start = min(first - 3600_000, t - INITIAL_LOOKBACK_MS)
        lo = start
        new_orders = set()
        while lo <= t:
            hi = min(t, lo + USER_TRADES_WINDOW_MS)
            rows = cl.get("/fapi/v1/userTrades", {"symbol": sym, "startTime": int(lo), "endTime": int(hi), "limit": 1000},
                          signed=True) or []
            for x in rows:
                if self.db.add_fill({"env": self.env, "symbol": sym, "trade_id": x.get("id"), "order_id": x.get("orderId"),
                                     "side": x.get("side"), "position_side": x.get("positionSide") or "BOTH",
                                     "price": _f(x.get("price")), "qty": _f(x.get("qty")), "quote_qty": _f(x.get("quoteQty")),
                                     "realized_pnl": _f(x.get("realizedPnl")) or 0.0, "commission": _f(x.get("commission")),
                                     "commission_asset": x.get("commissionAsset"), "maker": x.get("maker"),
                                     "time_ms": x.get("time"), "source": "REST", "raw": x}):
                    self.stats["fills_added"] += 1
                new_orders.add(x.get("orderId"))
            if len(rows) >= 1000:                        # dense window: continue from the last fill time
                lo = max(int(r.get("time") or lo) for r in rows)
                continue
            lo = hi + 1
        self.db.set_cursor(key, max(start, t - 60_000))  # small overlap: late fills are picked up (dedupe by id)
        known = self.db.orders(self.env, sym)
        bot_ids = {tr.get("entry_order_id") for tr in bot_trades.values()}
        for oid in sorted(x for x in new_orders if x is not None and x not in known)[:30]:
            try:
                o = cl.get("/fapi/v1/order", {"symbol": sym, "orderId": int(oid)}, signed=True) or {}
                self.stats["orders_queried"] += 1
                self.db.put_order({"env": self.env, "symbol": sym, "order_id": oid, "client_order_id": o.get("clientOrderId"),
                                   "type": o.get("type"), "orig_type": o.get("origType"), "side": o.get("side"),
                                   "position_side": o.get("positionSide"), "reduce_only": o.get("reduceOnly"),
                                   "close_position": o.get("closePosition"), "status": o.get("status"),
                                   "update_ms": o.get("updateTime"), "source": "REST", "raw": o})
            except Exception as e:                       # noqa: BLE001 - close source becomes UNKNOWN, shown
                if oid not in bot_ids:
                    self.db.log("ORDER_QUERY_FAILED", f"{sym} {oid}: {str(e)[:120]}")

    def _sync_rates(self, cl):
        """Non-USDT commission (e.g. BNB): the 1-minute kline of <asset>USDT on the SAME Binance environment for the
        minute of the fill (close price).  Recorded with its source; if it cannot be read the trade stays
        'reconciliation incomplete' - a rate is never guessed."""
        n = 0
        for asset, minute in self.db.non_usdt_commissions(self.env):
            if self.db.get_rate(asset, minute) is not None or n >= RATE_FETCH_MAX:
                continue
            n += 1
            sym = f"{asset}USDT"
            try:
                rows = cl.get("/fapi/v1/klines", {"symbol": sym, "interval": "1m", "startTime": int(minute),
                                                   "endTime": int(minute) + 59_999, "limit": 1}) or []
            except Exception as e:                       # noqa: BLE001 - stays missing, shown
                self.db.log("RATE_MISSING", f"{sym} {minute}: {str(e)[:120]}")
                continue
            row = next((r for r in rows if isinstance(r, list) and len(r) > 4 and int(r[0]) == int(minute)), None)
            px = _f(row[4]) if row else None
            if px:
                self.db.put_rate(asset, minute, px, sym, "Binance Demo /fapi/v1/klines 1m kapanış (dolum dakikası)")
            else:
                self.db.log("RATE_MISSING", f"{sym} {minute}: dakika mumu yok")

    def positions_due(self) -> bool:
        return self.positions_ms is None or self.clock() - self.positions_ms >= POS_REFRESH_MS

    def refresh_positions(self, cl):
        """Main screen: open positions / margin / mark / balance straight from Binance (light, worker thread)."""
        try:
            self._read_positions(cl, self.clock())
            self.positions_error = None
        except Exception as e:                           # noqa: BLE001 - shown with the last good read time
            self.positions_error = f"{type(e).__name__}: {str(e)[:200]}"

    # ----------------------------------------------------------------- cycles
    def contract(self, sym):
        return self.contracts.get(sym)

    def set_contracts(self, info_by_symbol: dict):
        """exchangeInfo -> validated contract multiplier: USDⓈ-M linear perpetual, quantity in base asset -> 1."""
        for s, x in info_by_symbol.items():
            ok = x.get("contract_type") == "PERPETUAL" and (x.get("quote_asset") in (None, "USDT")) and s.endswith("USDT")
            self.contracts[s] = {"multiplier": 1.0 if ok else None,
                                 "source": "exchangeInfo: USDⓈ-M doğrusal perpetual, miktar baz varlık cinsinden"
                                 if ok else f"doğrulanamadı ({x.get('contract_type')}, {x.get('quote_asset')})"}

    def rate(self, asset, t):
        return None if t is None else self.db.get_rate(asset, (int(t) // 60_000) * 60_000)

    def rebuild(self, bot_trades: dict, symbols=None):
        by_entry = {}
        by_order = {}
        for tr in bot_trades.values():
            if tr.get("entry_order_id") is not None:
                by_entry[tr["entry_order_id"]] = tr
                by_order[tr["entry_order_id"]] = tr
        inc_to = self.db.cursor("income_ms")
        pos_now = defaultdict(dict)
        for p in self.positions:
            pos_now[p["symbol"]][p["position_side"]] = p["amount"]
        out = []
        for s in (symbols if symbols is not None else self.db.symbols(self.env)):
            fills = self.db.fills(self.env, s)
            if not fills:
                continue
            orders = self.db.orders(self.env, s)
            for oid, o in orders.items():                # exits placed by Memobot belong to the bot trade of the symbol
                cid = o.get("client_order_id") or ""
                if cid.startswith(("mbx", "mbs", "mbt")):
                    tr = next((x for x in bot_trades.values() if x.get("symbol") == s and _cid_of(x, cid)), None)
                    if tr is not None:
                        by_order[oid] = tr
            cyc = build_cycles(self.env, s, fills, orders, by_entry, by_order,
                               pos_now.get(s, {}) if self.positions_ms else None, self.positions_ms)
            inc = self.db.income(self.env, s)
            sides = defaultdict(list)
            for c in cyc:
                sides[c["position_side"]].append(c)
            for c in cyc:
                overlap = c["position_side"] != "BOTH" and any(
                    o is not c and o["position_side"] != c["position_side"] and _overlap(o, c) for o in cyc)
                snap = self.db.entry_snapshot(c["cycle_id"])
                tr = (bot_trades.get(c["bot_trade_id"]) or {}) if c["origin"] == "BOT" else {}
                if snap is None and c["origin"] == "BOT":
                    if tr.get("initial_stop") is None and tr.get("state") in ("SENDING", "OPEN") and not tr.get("stop") \
                            and tr.get("stop_planned") is None:
                        snap = None                      # entry still being protected: snapshot taken at a later sync
                    else:
                        self.db.put_entry_snapshot(c["cycle_id"], entry_snapshot_from_trade(tr, c))
                        snap = self.db.entry_snapshot(c["cycle_id"])
                elif snap is None:
                    snap = {"origin": "MANUAL_UNASSIGNED", "note": "Memobot tarafından açılmadı; strateji atanmadı",
                            "first_seen_ms": now_ms()}
                    self.db.put_entry_snapshot(c["cycle_id"], snap)
                if snap is not None and c["origin"] == "BOT":
                    snap = self._supplemented(c["cycle_id"], snap, tr)
                c["entry_snapshot"] = snap
                if (snap or {}).get("strategy_version"):
                    c["strategy_version"] = snap["strategy_version"]
                reconcile_cycle(c, inc, snap, self.contract(s), self.rate, inc_to, overlap, bot_trade=tr or None)
                c["open_amount_binance"] = pos_now.get(s, {}).get(c["position_side"]) if c["status"] == "OPEN" else None
                out.append(c)
            self._exchange_check(s, cyc, pos_now.get(s, {}))
            for c in cyc:
                self.db.put_cycle(c)
            n = self.db.supersede(self.env, s, {c["cycle_id"] for c in cyc})
            if n:
                self.db.log("SUPERSEDED", f"{s}: {n} eski döngü kaydı yeni eşleştirmeyle değiştirildi")
        return out

    def _exchange_check(self, sym, cyc, pos):
        """Ledger OPEN cycles vs Binance positionRisk per position side (quantity, direction).  Only flags - the
        fills decide the cycles; a mismatch is shown and such a cycle is not counted as an open position."""
        if not self.positions_ms:
            for c in cyc:
                if c["status"] == "OPEN":
                    c["exchange_check"] = {"state": "UNKNOWN", "note": "Binance pozisyonları okunmadı"}
            return
        led = defaultdict(float)
        for c in cyc:
            if c["status"] == "OPEN":
                led[c["position_side"]] += c.get("open_amount") or 0.0
        for c in cyc:
            if c["status"] != "OPEN":
                continue
            b = pos.get(c["position_side"], 0.0) or 0.0
            l_ = round(led[c["position_side"]], 10)
            if abs(b) < QTY_EPS:
                st = "EXCHANGE_FLAT"
            elif abs(l_ - b) <= max(QTY_EPS, abs(b) * 1e-6):
                st = "MATCH"
            else:
                st = "QTY_OR_SIDE_MISMATCH"
            c["exchange_check"] = {"state": st, "ledger_amount": l_, "binance_amount": b, "at_ms": self.positions_ms}

    decision_lookup = None              # set by main: signal_id -> Orchestrator decision_snapshot record (or None)

    def _decision_supplements(self, cycle_id, snap, tr) -> dict:
        """OPT-002 P1 / OPT-003 A3: strategy_version and signal_score were null on every Binance Demo trade (the
        adapter never received them).  They are completed ONLY from the Orchestrator's immutable decision snapshot of
        the SAME signal: content hash verified, same symbol, same strategy - never estimated.  Write-once, with
        provenance; the original snapshot row is not changed."""
        need = [f for f in ("strategy_version", "signal_score") if snap.get(f) is None]
        sup = self.db.supplements(cycle_id)
        need = [f for f in need if f not in sup]
        fn = self.decision_lookup
        sid = snap.get("signal_id") or (tr or {}).get("signal_id")
        miss = self.__dict__.setdefault("_ds_miss", set())
        if need and fn is not None and sid and sid not in miss:
            try:
                ds = fn(sid)
            except Exception:                                   # noqa: BLE001 - try again at a later sync
                ds = None
            else:
                if not ds:
                    miss.add(sid)                               # no snapshot for this signal: not looked up again
            if ds:
                from orchestrator.decision_snapshot import verify
                same = (verify(ds)[0] and ds.get("ref_id") == sid
                        and ds.get("symbol") == (tr or {}).get("symbol", ds.get("symbol"))
                        and (ds.get("decision") or {}).get("strategy_id") == snap.get("strategy_id"))
                if same:
                    src = f"karar anlık görüntüsü {ds.get('record_id')} (içerik özeti doğrulandı, signal_id eşleşti)"
                    sc = ds.get("scores") or {}
                    vals = {"strategy_version": sc.get("strategy_version_key"), "signal_score": sc.get("signal_score")}
                    for f in need:
                        if vals.get(f) is not None:
                            self.db.put_supplement(cycle_id, f, vals[f], src)
                    sup = self.db.supplements(cycle_id)
        return sup

    def _supplemented(self, cycle_id, snap, tr):
        """Write-once snapshot without an initial stop: completed ONLY from the bot trade's own verified record
        (initial stop recorded at entry, else the version-1 stop Binance confirmed open).  Provenance is kept."""
        sup = self._decision_supplements(cycle_id, snap, tr)
        extra = {}
        for f in ("strategy_version", "signal_score"):
            if snap.get(f) is None and f in sup:
                extra[f] = sup[f]["value"]
                extra[f + "_source"] = sup[f]["source"]
        if extra:
            snap = {**snap, **extra, "supplemented": True}
        if snap.get("initial_stop") is not None or not tr:
            return snap
        sup = self.db.supplements(cycle_id)
        if "initial_stop" not in sup:
            val, src = None, None
            if tr.get("initial_stop") is not None:
                val, src = tr["initial_stop"], "bot işlem kaydı: Binance'te doğrulanan ilk stop (sonradan tamamlandı)"
            else:
                v1 = [x for x in [tr.get("stop")] + list(tr.get("stop_history") or [])
                      if x and x.get("version") == 1 and x.get("verified_ms") and x.get("price") is not None]
                if v1:
                    val, src = v1[0]["price"], "bot işlem kaydı: sürüm 1 stop emri (Binance doğrulaması var)"
            if val is None:
                return snap
            self.db.put_supplement(cycle_id, "initial_stop", val, src)
            sup = self.db.supplements(cycle_id)
        return {**snap, "initial_stop": sup["initial_stop"]["value"],
                "initial_stop_source": sup["initial_stop"]["source"], "supplemented": True}

    # ----------------------------------------------------------------- queries
    def confidence(self, strategy_id, strategy_version, at_ms=None):
        return strategy_confidence(self.db.cycles(self.env, "CLOSED"), strategy_id, strategy_version, at_ms)

    def view(self):
        return {"env": self.env, "schema_version": self.db.version, "last_sync_ms": self.last_sync_ms,
                "last_error": self.last_error, "positions_ms": self.positions_ms, "position_mode": self.position_mode,
                "positions_error": self.positions_error,
                "stats": dict(self.stats), "income_synced_to_ms": self.db.cursor("income_ms"),
                "log": self.db.recent_log(15)}


def _cid_of(tr, cid):
    xs = [tr.get("stop"), tr.get("target")] + list(tr.get("stop_history") or [])
    return any((x or {}).get("client_id") == cid for x in xs) or cid in (tr.get("exit_client_ids") or [])


def _overlap(a, b):
    a0, a1 = a.get("opened_ms") or 0, a.get("closed_ms") or 10**15
    b0, b1 = b.get("opened_ms") or 0, b.get("closed_ms") or 10**15
    return a0 <= b1 and b0 <= a1


def entry_snapshot_from_trade(tr, c):
    """Taken from the bot trade record written when the order was sent (never from later data)."""
    es = tr.get("entry_scores") or {}
    return {"origin": "BOT", "bot_trade_id": tr.get("trade_id"), "signal_id": tr.get("signal_id"),
            "strategy_id": tr.get("strategy_id"), "strategy_version": tr.get("strategy_version") or es.get("strategy_version"),
            "initial_stop": tr.get("initial_stop") if tr.get("initial_stop") is not None else tr.get("stop_planned"),
            "initial_stop_source": "Binance'te doğrulanan ilk stop" if tr.get("initial_stop") is not None
            else ("Risk onaylı plan stopu" if tr.get("stop_planned") is not None else None),
            "planned_qty": tr.get("risk_qty"), "risk_decision_id": tr.get("risk_decision_id"),
            "signal_score": es.get("signal_score"), "signal_score_components": es.get("signal_score_components"),
            "signal_score_flags": es.get("signal_score_flags"), "strategy_confidence": es.get("strategy_confidence"),
            "strategy_confidence_n": es.get("strategy_confidence_n"),
            "strategy_confidence_status": es.get("strategy_confidence_status"),
            "news_summary": es.get("news_summary"), "decision_snapshot_ref": tr.get("signal_id"),
            "signal_score_partial": es.get("signal_score_partial"), "signal_score_status": es.get("signal_score_status"),
            "strategy_config": es.get("strategy_config"),
            "created_ms": tr.get("created_ms"), "snapshot_taken_ms": now_ms()}
