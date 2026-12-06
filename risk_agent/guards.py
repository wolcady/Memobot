"""Entry guards (giriş korumaları) - freqtrade "protections" fikri, Memobot'un Risk Ajanı içinde.

Rules that only ever BLOCK NEW ENTRIES (stops, trailing, exits, open positions, reconciliation and the kill-switch
are never touched):

  * STOPS_IN_ROW       N consecutive counted losses/stops on the same scope -> no new entry there for M minutes
  * DAILY_STOP_LIMIT   K counted stop exits in one day (Istanbul, reset hour) on the scope -> no new entry until reset
  * LOW_PROFIT_SYMBOL  the last L closed trades of a coin are below the thresholds -> no new entry on it for H hours
  * SYMBOL_DAILY_LOSS  (OPT-003 B5, own switch, default OFF) a coin's realised loss today >= limit -> blocked

Default: DISABLED (entry_guards.enabled: false).  The same class runs the "what if" report (`simulate`) on finished
trades - one implementation for the report and for the live rule.  Turning it on is the user's decision.

OPT-003 B1-B5 additions (all backward compatible; a settings file without them keeps working):
  scope (GLOBAL / SYMBOL / STRATEGY / STRATEGY_SYMBOL) for the daily stop count and the consecutive-loss chain;
  reset_timezone / reset_hour; what is counted as a stop (initial stop, losing / winning trailing stop, manual loss,
  PROTECTION_FAILED - the latter is always kept on its own operational counter); a minimum loss in USDT / R below
  which a 'stop' (e.g. a break-even stop closed slightly negative by commissions) is not counted; the same close is
  never counted twice (key = signal id); low-profit minimum sample and optional profit-factor threshold; an
  audit-friendly view with counters, remaining allowance and active blocks.
"""
from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

DEFAULTS = {"enabled": False, "stops_in_row": 3, "stops_in_row_cooldown_min": 120, "daily_stop_limit": 8,
            "low_profit_lookback": 6, "low_profit_block_h": 12,
            # --- OPT-003 B1 / B2 (daily stop counting)
            "scope": "GLOBAL", "reset_timezone": "Europe/Istanbul", "reset_hour": 0,
            "count_initial_stop": True, "count_negative_trailing_stop": True, "count_positive_trailing_stop": False,
            "count_manual_loss": False, "count_protection_failure": False,
            "minimum_loss_threshold_usdt": 0.0, "minimum_loss_threshold_r": 0.0,
            # --- B3 (consecutive losses)
            "consecutive_scope": "SYMBOL", "reset_on_profitable_trade": True, "count_only_stop_exits": True,
            # --- B4 (low-performing symbol)
            # min sample 0 = the lookback itself; pf threshold 0 = off
            "low_profit_min_sample": 0, "low_profit_net_threshold": 0.0, "low_profit_pf_threshold": 0.0,
            # --- B5 (symbol daily loss) - own switch, OFF
            "symbol_daily_loss_enabled": False, "max_daily_symbol_loss_usdt": 0.0, "max_daily_symbol_loss_r": 0.0,
            "symbol_cooldown_minutes": 0}
LABEL = {"STOPS_IN_ROW": "art arda stop sonrası bekleme", "DAILY_STOP_LIMIT": "günlük stop sınırı",
         "LOW_PROFIT_SYMBOL": "kârsız coin geçici dışlama"}
LABEL_ALL = {**LABEL, "SYMBOL_DAILY_LOSS": "coin günlük zarar sınırı"}
WHATIF_RULES = tuple(LABEL)
SCOPES = ("GLOBAL", "SYMBOL", "STRATEGY", "STRATEGY_SYMBOL")
_NUM = (("stops_in_row", 0, 50), ("stops_in_row_cooldown_min", 0, 10080), ("daily_stop_limit", 0, 500),
        ("low_profit_lookback", 0, 200), ("low_profit_block_h", 0, 720), ("reset_hour", 0, 23),
        ("minimum_loss_threshold_usdt", 0, 1e6), ("minimum_loss_threshold_r", 0, 100),
        ("low_profit_min_sample", 0, 200), ("low_profit_net_threshold", -1e6, 1e6), ("low_profit_pf_threshold", 0, 100),
        ("max_daily_symbol_loss_usdt", 0, 1e7), ("max_daily_symbol_loss_r", 0, 100), ("symbol_cooldown_minutes", 0, 10080))
_BOOL = ("enabled", "count_initial_stop", "count_negative_trailing_stop", "count_positive_trailing_stop",
         "count_manual_loss", "count_protection_failure", "reset_on_profitable_trade", "count_only_stop_exits",
         "symbol_daily_loss_enabled")


def is_stop(why) -> bool:
    w = str(why or "").upper()
    return "STOP" in w and not w.startswith("STRATEGY_EXIT")


def close_kind(why) -> str:
    """PROTECTION_FAILED | TRAILING_STOP | INITIAL_STOP | MANUAL | OTHER (target, strategy exit ...)."""
    w = str(why or "").upper()
    if "PROTECTION_FAILED" in w:
        return "PROTECTION_FAILED"
    if is_stop(w):
        return "TRAILING_STOP" if ("TRAIL" in w or "BREAKEVEN" in w or "BREAK_EVEN" in w) else "INITIAL_STOP"
    if "MANUAL" in w:
        return "MANUAL"
    return "OTHER"


def settings_from(cfg_obj) -> dict:
    """entry_guards (namespace or dict) -> settings dict; unknown / missing keys take the defaults (so
    reset_timezone is the file / DEFAULTS value, never the risk config's day_timezone)."""
    src = cfg_obj if isinstance(cfg_obj, dict) else (vars(cfg_obj) if cfg_obj is not None else {})
    out = dict(DEFAULTS)
    for k in DEFAULTS:
        if k in src and src[k] is not None:
            out[k] = src[k]
    return out


def read_file(path):
    """(settings dict | None, error | None) from data/entry_guards.json (written by the Risk page)."""
    import json
    import os
    if not path or not os.path.exists(path):
        return None, None
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        s = d.get("settings") if isinstance(d, dict) else None
        errs = validate(s or {})
        if not isinstance(s, dict) or errs:
            return None, "; ".join(errs) or "biçim hatalı"
        return {k: s[k] for k in DEFAULTS if k in s}, None
    except (OSError, ValueError) as e:
        return None, f"{type(e).__name__}: {e}"[:200]


def file_mtime_ns(path):
    """Modification time of the settings file (None: no file).  Used to tell an outside edit from our own save."""
    import os
    try:
        return os.stat(path).st_mtime_ns if path else None
    except OSError:
        return None


def file_meta(path) -> dict:
    """{'updated_at_ms', 'by'} recorded in the settings file ({} when missing / unreadable)."""
    import json
    try:
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return {"updated_at_ms": d.get("updated_at_ms"), "by": d.get("by")} if isinstance(d, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def validate(d) -> list[str]:
    err = []
    s = d if isinstance(d, dict) else {}
    for k in _BOOL:
        if not isinstance(s.get(k, DEFAULTS[k]), bool):
            err.append(f"entry_guards.{k} true/false olmalı")
    for k, lo, hi in _NUM:
        v = s.get(k, DEFAULTS[k])
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            err.append(f"entry_guards.{k}: {lo:g}–{hi:g} arası sayı olmalı (0 = bu kural kapalı)")
    for k in ("scope", "consecutive_scope"):
        if s.get(k, DEFAULTS[k]) not in SCOPES:
            err.append(f"entry_guards.{k}: {' / '.join(SCOPES)}")
    try:
        ZoneInfo(str(s.get("reset_timezone", DEFAULTS["reset_timezone"])))
    except Exception:                                            # noqa: BLE001
        err.append("entry_guards.reset_timezone geçerli bir IANA saat dilimi olmalı (ör. Europe/Istanbul)")
    return err


def _skey(scope, sym, strategy) -> str:
    return {"GLOBAL": "*", "SYMBOL": f"sym:{sym}", "STRATEGY": f"str:{strategy}",
            "STRATEGY_SYMBOL": f"{strategy}|{sym}"}.get(scope, "*")


class EntryGuards:
    def __init__(self, settings: dict | None = None, tz: str = "Europe/Istanbul"):
        # reset_timezone comes from the settings file / DEFAULTS (settings_from always fills it); `tz` is kept only
        # for call compatibility - the risk config's day_timezone does NOT override it
        self.s = settings_from(settings or {})
        self.closes: dict[str, deque] = {}           # sym -> (t, counted_stop, net, strategy)
        self.day_stops: dict[tuple, int] = {}        # (day, scope key) -> counted stop exits
        self.day_ops: dict[str, int] = {}            # day -> PROTECTION_FAILED (operational counter, B1)
        self.day_sym_loss: dict[tuple, list] = {}    # (day, sym) -> [net usdt, R]
        self.chain: dict[str, int] = {}              # consecutive scope key -> counted losses in a row
        self.blocks: dict[str, tuple] = {}           # sym -> (until_ms, rule)
        self.scope_blocks: dict[str, tuple] = {}     # consecutive scope key (non-symbol) -> (until_ms, rule)
        self.day_blocks: set[tuple] = set()          # (day, scope key) blocked by DAILY_STOP_LIMIT
        self.counter_note = None                     # set when the scope changed (counters rebuilt)
        self.inherited_blocks: list[dict] = []       # STOPS_IN_ROW blocks of a previous consecutive scope (until they end)
        self.seen: set = set()                     # closes already counted (key) - never twice
        self.events: deque = deque(maxlen=200)       # block starts (for the UI / one notification each)

    def apply(self, settings: dict) -> None:
        """New settings (Risk page); the recorded closes stay.  When the daily scope or limit changes, today's
        counters / daily blocks are recomputed from the counters (the limit is never loosened implicitly: a block
        exists exactly when counter >= limit).  Other blocks keep their end time."""
        old = self.s
        self.s = settings_from(settings)
        if old["scope"] != self.s["scope"]:
            # counters are rebuilt from the recorded closes (last ~50 per coin; older closes are not available)
            self.day_stops = {}
            for sym, q in self.closes.items():
                for x in q:
                    if x[1]:
                        k = (self._day(x[0]), _skey(self.s["scope"], sym, x[3] if len(x) > 3 else None))
                        self.day_stops[k] = self.day_stops.get(k, 0) + 1
            self.counter_note = "sayaç kapsam değişiminden itibaren (kayıtlı son kapanışlardan yeniden kuruldu)"
        if old["scope"] != self.s["scope"] or old["daily_stop_limit"] != self.s["daily_stop_limit"]:
            lim = int(self.s["daily_stop_limit"] or 0)
            self.day_blocks = {k for k, v in self.day_stops.items() if lim and v >= lim}
        if old["consecutive_scope"] != self.s["consecutive_scope"]:
            self._replay_chain(old["consecutive_scope"])

    def _replay_chain(self, old_scope) -> None:
        """T05: the consecutive scope changed -> `chain` is rebuilt from the recorded closes (all symbols merged,
        time-ordered) with the same rule as on_close.  The limit is never loosened: an active STOPS_IN_ROW block of the
        old (non-symbol) scope is kept as an inherited block until its own end time, and a rebuilt chain at / over the
        limit sets the block on the new scope (until = last close + cooldown) - checked by blocked() against the clock.
        Known limits: closes carry no risk_usdt, so with count_only_stop_exits=False the R threshold cannot be applied
        exactly (only the absolute loss threshold is); history is the last ~50 closes per coin, so a rebuilt chain is a
        lower bound.  The close tuple schema is unchanged."""
        s = self.s
        for key, (until, rule) in list(self.scope_blocks.items()):
            if rule == "STOPS_IN_ROW":
                self.inherited_blocks.append({"scope": old_scope, "key": key, "until_ms": until, "rule": rule})
        self.scope_blocks = {}
        self.chain = {}
        rows = []
        for sym, q in self.closes.items():
            for x in q:
                rows.append((x[0], sym, bool(x[1]), x[2] if len(x) > 2 else None, x[3] if len(x) > 3 else None))
        rows.sort(key=lambda r: (r[0], r[1]))
        n = int(s["stops_in_row"] or 0)
        for t, sym, st, net, strategy in rows:
            ck = _skey(s["consecutive_scope"], sym, strategy)
            loss = self._is_loss(net, None)
            if st or (not s["count_only_stop_exits"] and loss):
                self.chain[ck] = self.chain.get(ck, 0) + 1
            elif net is not None and net > 0 and not s["reset_on_profitable_trade"]:
                pass
            else:
                self.chain[ck] = 0
            if n and self.chain.get(ck, 0) >= n:
                until = t + int(s["stops_in_row_cooldown_min"]) * 60_000
                if s["consecutive_scope"] == "SYMBOL":
                    cur = self.blocks.get(sym)
                    if cur is None or until > cur[0]:
                        self.blocks[sym] = (until, "STOPS_IN_ROW")
                else:
                    cur = self.scope_blocks.get(ck)
                    if cur is None or until > cur[0]:
                        self.scope_blocks[ck] = (until, "STOPS_IN_ROW")
        note = ("ardışık zarar zinciri kapsam değişiminden sonra kayıtlı son kapanışlardan yeniden kuruldu "
                "(geçmiş sınırlı: zincir alt sınırdır; R eşiği kapanış kaydında risk tutarı olmadığından birebir uygulanamaz)")
        self.counter_note = f"{self.counter_note}; {note}" if self.counter_note else note

    @property
    def enabled(self) -> bool:
        return bool(self.s["enabled"])

    @property
    def day_block(self):                               # backward compatible view (GLOBAL scope)
        return next((d for d, k in self.day_blocks if k == "*"), None)

    def _day(self, t) -> str:
        tz = ZoneInfo(str(self.s.get("reset_timezone") or "Europe/Istanbul"))
        dt = datetime.fromtimestamp(t / 1000, tz=tz) - timedelta(hours=int(self.s.get("reset_hour") or 0))
        return dt.date().isoformat()

    def _day_end_ms(self, t) -> int:
        tz = ZoneInfo(str(self.s.get("reset_timezone") or "Europe/Istanbul"))
        h = int(self.s.get("reset_hour") or 0)
        dt = datetime.fromtimestamp(t / 1000, tz=tz)
        start = dt.replace(hour=h, minute=0, second=0, microsecond=0)
        if start > dt:
            start -= timedelta(days=1)
        return int((start + timedelta(days=1)).timestamp() * 1000)

    def _is_loss(self, net, risk_usdt) -> bool | None:
        if net is None:
            return None
        s = self.s
        if net >= 0 or -net <= float(s["minimum_loss_threshold_usdt"] or 0):
            return False
        r = float(s["minimum_loss_threshold_r"] or 0)
        if r and risk_usdt and risk_usdt > 0 and -net / risk_usdt < r:
            return False
        return True

    def counted_stop(self, why, net, risk_usdt=None) -> bool:
        """B1: does this close count as a stop for the daily limit / consecutive chain?"""
        s, k = self.s, close_kind(why)
        loss = self._is_loss(net, risk_usdt)
        if k == "PROTECTION_FAILED":
            return bool(s["count_protection_failure"])
        if k == "INITIAL_STOP":
            return bool(s["count_initial_stop"]) and loss is not False
        if k == "TRAILING_STOP":
            if loss is False:
                # a winning trailing stop; a 'stop' closed within the minimum-loss band counts as a winner here
                return bool(s["count_positive_trailing_stop"])
            return bool(s["count_negative_trailing_stop"])
        if k == "MANUAL":
            return bool(s["count_manual_loss"]) and loss is True
        return False

    def on_close(self, sym, t, why, net, strategy=None, key=None, risk_usdt=None) -> None:
        """Record a closed trade (always - also while disabled, so turning it on starts with real history).
        key: the trade's signal id - the same close is never counted twice (restart seeding + live close)."""
        if key is not None:
            if key in self.seen:
                return
            self.seen.add(key)
        s = self.s
        net = None if net is None else float(net)
        st = self.counted_stop(why, net, risk_usdt)
        d = self._day(t)
        if close_kind(why) == "PROTECTION_FAILED":
            self.day_ops[d] = self.day_ops.get(d, 0) + 1
        q = self.closes.setdefault(sym, deque(maxlen=max(50, int(s["low_profit_lookback"]) + 5,
                                                         int(s["low_profit_min_sample"]) + 5)))
        q.append((t, st, net, strategy))
        # DAILY_STOP_LIMIT on the configured scope
        if st:
            sk = _skey(s["scope"], sym, strategy)
            self.day_stops[(d, sk)] = self.day_stops.get((d, sk), 0) + 1
            if s["daily_stop_limit"] and self.day_stops[(d, sk)] >= s["daily_stop_limit"] and (d, sk) not in self.day_blocks:
                self.day_blocks.add((d, sk))
                self.events.append({"rule": "DAILY_STOP_LIMIT", "scope": sk, "at_ms": t, "until_ms": self._day_end_ms(t)})
        # STOPS_IN_ROW: consecutive counted losses on the consecutive scope
        ck = _skey(s["consecutive_scope"], sym, strategy)
        loss = self._is_loss(net, risk_usdt)
        if st or (not s["count_only_stop_exits"] and loss):
            self.chain[ck] = self.chain.get(ck, 0) + 1
        elif net is not None and net > 0 and not s["reset_on_profitable_trade"]:
            pass                                              # a winner does not break the chain (user setting)
        else:
            self.chain[ck] = 0
        n = int(s["stops_in_row"])
        if n and self.chain.get(ck, 0) >= n:
            until = t + int(s["stops_in_row_cooldown_min"]) * 60_000
            if s["consecutive_scope"] == "SYMBOL":
                self._block(sym, until, "STOPS_IN_ROW", t)
            else:
                self._block_scope(ck, until, "STOPS_IN_ROW", t)
        # LOW_PROFIT_SYMBOL: never on an insufficient sample; a block needs a NEW close to be set again (no loop)
        L = int(s["low_profit_lookback"])
        need = max(L, int(s["low_profit_min_sample"] or 0))
        if L and len(q) >= need:
            last = list(q)[-L:]
            if all(x[2] is not None for x in last):
                tot = sum(x[2] for x in last)
                gw = sum(x[2] for x in last if x[2] > 0)
                gl = -sum(x[2] for x in last if x[2] < 0)
                pf = (gw / gl) if gl > 0 else None
                pf_thr = float(s["low_profit_pf_threshold"] or 0)
                if tot < float(s["low_profit_net_threshold"] or 0) or (pf_thr and pf is not None and pf < pf_thr):
                    self._block(sym, t + int(s["low_profit_block_h"]) * 3_600_000, "LOW_PROFIT_SYMBOL", t)
        # SYMBOL_DAILY_LOSS (own switch)
        if net is not None:
            acc = self.day_sym_loss.setdefault((d, sym), [0.0, 0.0])
            acc[0] += net
            if risk_usdt and risk_usdt > 0:
                acc[1] += net / risk_usdt
            if s["symbol_daily_loss_enabled"]:
                lim_u, lim_r = float(s["max_daily_symbol_loss_usdt"] or 0), float(s["max_daily_symbol_loss_r"] or 0)
                if (lim_u and -acc[0] >= lim_u) or (lim_r and -acc[1] >= lim_r):
                    cd = int(s["symbol_cooldown_minutes"] or 0)
                    self._block(sym, t + cd * 60_000 if cd else self._day_end_ms(t), "SYMBOL_DAILY_LOSS", t)

    def _block(self, sym, until, rule, t=None):
        cur = self.blocks.get(sym)
        if cur is None or until > cur[0]:
            if cur is None or (t is not None and t >= cur[0]):
                self.events.append({"rule": rule, "symbol": sym, "at_ms": t, "until_ms": until})
            self.blocks[sym] = (until, rule)

    def _block_scope(self, key, until, rule, t=None):
        cur = self.scope_blocks.get(key)
        if cur is None or until > cur[0]:
            if cur is None or (t is not None and t >= cur[0]):
                self.events.append({"rule": rule, "scope": key, "at_ms": t, "until_ms": until})
            self.scope_blocks[key] = (until, rule)

    def blocked(self, sym, t, strategy=None):
        """(rule, until_ms) when a NEW entry on `sym` (by `strategy`) at t would be blocked, else None."""
        d = self._day(t)
        if (d, _skey(self.s["scope"], sym, strategy)) in self.day_blocks:
            return "DAILY_STOP_LIMIT", self._day_end_ms(t)
        b = self.blocks.get(sym)
        if b is not None and t < b[0]:
            if b[1] != "SYMBOL_DAILY_LOSS" or self.s["symbol_daily_loss_enabled"]:
                return b[1], b[0]
        sb = self.scope_blocks.get(_skey(self.s["consecutive_scope"], sym, strategy))
        if sb is not None and t < sb[0]:
            return sb[1], sb[0]
        for ib in self.inherited_blocks:                # kept from a previous scope: the limit does not loosen
            if t < ib["until_ms"] and _skey(ib["scope"], sym, strategy) == ib["key"]:
                return ib["rule"], ib["until_ms"]
        return None

    def view(self, t) -> dict:
        d = self._day(t)
        lim = int(self.s["daily_stop_limit"] or 0)
        counts = {k: v for (dd, k), v in self.day_stops.items() if dd == d}
        scope = self.s["scope"]
        # the limit applies per scope key: show the busiest key (GLOBAL: the single "*" key), not the sum
        top_key = "*" if scope == "GLOBAL" else (max(sorted(counts), key=lambda k: counts[k]) if counts else None)
        top_n = counts.get(top_key, 0) if top_key is not None else 0
        return {"enabled": self.enabled, "settings": dict(self.s),
                # OPT-003.1 L1: blocks below are COUNTED while disabled but only ENFORCED when enabled is true
                "enforced": self.enabled,
                "enforcement_note": None if self.enabled else "Korumalar KAPALI: aşağıdaki engeller yalnızca sayılır, "
                                                              "yeni girişi durdurmaz (Risk sayfasından açılıp kaydedilmeli)",
                "blocked_symbols": {s: {"rule": r, "until_ms": u, "remaining_ms": u - t}
                                    for s, (u, r) in self.blocks.items() if t < u and
                                    (r != "SYMBOL_DAILY_LOSS" or self.s["symbol_daily_loss_enabled"])},
                "blocked_scopes": {k: {"rule": r, "until_ms": u, "remaining_ms": u - t}
                                   for k, (u, r) in self.scope_blocks.items() if t < u},
                "inherited_blocks": [dict(b, remaining_ms=b["until_ms"] - t) for b in self.inherited_blocks
                                     if t < b["until_ms"]],
                "daily_block": any(dd == d for dd, _ in self.day_blocks),
                "daily_blocked_scopes": sorted(k for dd, k in self.day_blocks if dd == d),
                "counter_note": self.counter_note,
                "stops_today": counts.get("*", sum(counts.values())), "stops_today_by_scope": counts,
                "daily_scope": scope, "stops_today_scope_key": top_key, "stops_today_scope": top_n,
                "stops_remaining_by_scope": {k: max(0, lim - v) for k, v in counts.items()} if lim else None,
                "stops_remaining": max(0, lim - top_n) if lim else None,
                "protection_failures_today": self.day_ops.get(d, 0),
                "day": d, "day_ends_ms": self._day_end_ms(t),
                "recent_blocks": [e for e in self.events if (e.get("until_ms") or 0) > t][-20:]}


def simulate(trades, settings: dict | None = None, tz: str = "Europe/Istanbul", rules=None) -> dict:
    """'Olsaydı' raporu: finished trades in entry order; a trade whose entry falls into a block is skipped (it would
    not have been opened), the others feed the guard as they close.  rules: subset of the three rule names to test
    one rule alone (None = all three).  Only complete closed trades with a net value are used."""
    s = dict(settings_from(settings or {}), enabled=True)
    if rules is not None:
        if "STOPS_IN_ROW" not in rules:
            s["stops_in_row"] = 0
        if "DAILY_STOP_LIMIT" not in rules:
            s["daily_stop_limit"] = 0
        if "LOW_PROFIT_SYMBOL" not in rules:
            s["low_profit_lookback"] = 0
        if "SYMBOL_DAILY_LOSS" not in rules:
            s["symbol_daily_loss_enabled"] = False
    if "reset_timezone" not in (settings or {}):
        s["reset_timezone"] = tz
    g = EntryGuards(s, tz)
    ts = sorted((t for t in trades if t.get("net_usdt") is not None and t.get("entry_ms") and t.get("exit_ms")),
                key=lambda t: (t["entry_ms"], str(t.get("position_id"))))
    pending = []                                     # accepted trades not closed yet (time order of exits)
    kept, skipped, by_rule = [], [], {}
    for t in ts:
        for p in sorted([p for p in pending if p["exit_ms"] <= t["entry_ms"]], key=lambda p: p["exit_ms"]):
            g.on_close(p["symbol"], p["exit_ms"], p.get("exit_reason"), p["net_usdt"], strategy=p.get("strategy_id"),
                       risk_usdt=p.get("risk_usdt"))
            pending.remove(p)
        b = g.blocked(t["symbol"], t["entry_ms"], t.get("strategy_id"))
        if b is not None:
            skipped.append(t)
            r = by_rule.setdefault(b[0], {"trades": 0, "net_usdt": 0.0})
            r["trades"] += 1
            r["net_usdt"] += t["net_usdt"]
            continue
        kept.append(t)
        pending.append(t)
    base = sum(t["net_usdt"] for t in ts)
    after = sum(t["net_usdt"] for t in kept)
    fees_saved = sum(t.get("fees_usdt") or 0.0 for t in skipped)
    return {"settings": {k: s[k] for k in ("stops_in_row", "stops_in_row_cooldown_min", "daily_stop_limit",
                                           "low_profit_lookback", "low_profit_block_h")},
            "rules": sorted(rules) if rules else sorted(WHATIF_RULES),
            "trades": len(ts), "skipped": len(skipped), "net_before_usdt": base, "net_after_usdt": after,
            "difference_usdt": after - base, "fees_avoided_usdt": fees_saved,
            "skipped_net_usdt": sum(t["net_usdt"] for t in skipped),
            "skipped_winners": sum(1 for t in skipped if t["net_usdt"] > 0), "by_rule": by_rule,
            "note": "atlanan işlem = koruma açık olsaydı hiç açılmayacak işlem; sonraki işlemler aynı kabul edildi "
                    "(yaklaşım: atlanan işlemin sermayesi başka işleme kullanılmazdı)"}


def whatif(trades, settings=None, tz="Europe/Istanbul") -> dict:
    """The three classic rules together + each rule alone."""
    out = {"combined": simulate(trades, settings, tz)}
    out["each"] = {r: simulate(trades, settings, tz, rules={r}) for r in WHATIF_RULES}
    out["labels"] = {k: LABEL[k] for k in WHATIF_RULES}
    return out
