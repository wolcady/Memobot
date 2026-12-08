"""Risk Manager (paper trading only).

Validates Strategy Agent candidates against deterministic risk rules, sizes the position
from the strategy's own stop, reserves risk / slots / notional before any simulated entry,
re-checks everything at fill time, and keeps the simulated account ledger (equity, peak,
Istanbul trading day, locks).  It never produces trade signals, never interprets news
(it only reads the news policy mode the Strategy Agent computed), never moves stops, and
never blocks exits, protective stops or closes.  No exchange orders, no API keys.

Decisions: APPROVE | APPROVE_REDUCED | REJECT | HALT_NEW_ENTRIES.
Priority of states: drawdown lock > daily lock > reduced risk mode > normal mode.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from data_agent import common as DC
from data_agent.storage import StorageError

from .sizing import (bracket_for, cost_model, filters_for, liquidation_price, ns, round_down, validate_config)

IV = DC.INTERVAL_MS
RISK_VERSION = "1.0.0"
SYMBOLS = ("BTCUSDT", "ETHUSDT")
REASONS = ("STALE_CANDIDATE", "INVALID_CANDIDATE", "DATA_NOT_READY", "ACCOUNT_STATE_UNKNOWN", "NEWS_WAIT",
           "NEWS_HALTED", "NEWS_DIRECTION_BLOCK", "DAILY_LOSS_LIMIT", "DRAWDOWN_LOCK", "DRAWDOWN_REDUCED_RISK",
           "TOTAL_RISK_LIMIT", "POSITION_LIMIT", "GROSS_NOTIONAL_LIMIT", "LEVERAGE_LIMIT", "MARGIN_PER_TRADE_LIMIT", "STOP_INVALID",
           "COST_MODEL_UNAVAILABLE", "EXCHANGE_FILTER_REJECT", "LIQUIDATION_BUFFER_UNKNOWN",
           "LIQUIDATION_BUFFER_INSUFFICIENT", "DUPLICATE_OR_EXISTING_POSITION", "CONFIG_INVALID",
           "NEWS_COVERAGE_UNAVAILABLE", "STOP_WIDEN_NOT_SUPPORTED")
CAND_FIELDS = ("symbol", "direction", "supporting_strategies", "evaluation_id", "created_ms", "entry_reference_price",
               "stop_price", "target_r", "valid_until_ms", "signal_id")


def sha(*a) -> str:
    return hashlib.sha256("|".join(str(x) for x in a).encode()).hexdigest()[:24]


def _num(x):
    return isinstance(x, (int, float)) and x == x and x not in (float("inf"), float("-inf"))


class RiskManager:
    record_sink = None                            # optional callable(kind, record), see backtest/ledger.py
    records_max = 5000                            # in-memory window for the UI (performance.agent_record_window)
    def __init__(self, cfg, mode="LIVE", run_id=None, data=None, store=None, price_basis="MARKET_DATA", limits_path=None,
                 exec_mode=None, profile=None):
        self.cfg, self.r, self.mode, self.data, self.store = cfg, cfg.risk, mode, data, store
        self.exec_mode = exec_mode                    # shown in the audit record of a limit change (e.g. BINANCE_DEMO)
        # user-editable limits (Risk Paneli → Risk Ayarları): stored separately (data/risk_limits.json) so the
        # config hash / run id / ledger never change; validated against hard caps; affect NEW entries only
        self.limits_path = limits_path
        self.profile = profile or ("BACKTEST" if mode in ("REPLAY", "BACKTEST") else (exec_mode or "BINANCE_DEMO"))
        if self.profile not in self.ENVS:
            self.profile = "BINANCE_DEMO"
        self.profiles = {e: self._blank_profile() for e in self.ENVS}
        self.limits_info = {"updated_at_ms": None, "by": None, "version": 0, "load_error": None}
        self._load_limits()
        # MARKET_DATA: real bid/ask + mark/last trade.  CANDLE_CLOSE_APPROX: only for the explicitly
        # labelled CANDLE_APPROXIMATION execution mode (closed 15m candle close, never shown as a quote)
        self.price_basis = price_basis
        self.problems = validate_config(self.r)
        self.costs, self.cost_source = cost_model(self.r)
        self.fee_rate_fn = None       # BINANCE_DEMO: sym -> this account's taker rate (fraction) or None (set by main)
        # entry guards (giriş korumaları): config top-level `entry_guards` (outside cfg.risk: the config hash / run id
        # stays the same); default OFF - while off they only record closes, never block anything
        from .guards import EntryGuards
        from . import guards as _G
        import os as _os
        self.guards_path = _os.path.join(_os.path.dirname(limits_path), "entry_guards.json") if limits_path else None
        gs = _G.settings_from(getattr(cfg, "entry_guards", None))
        self._guards_cfg = dict(gs)                  # config.yaml part (what a missing file falls back to)
        self.guards_info = {"source": "config.yaml", "updated_at_ms": None, "by": None, "load_error": None}
        fs, ferr = _G.read_file(self.guards_path)
        if fs is not None:
            gs.update(fs)
            self.guards_info["source"] = "data/entry_guards.json (Risk sayfası)"
            self.guards_info.update(_G.file_meta(self.guards_path))
        self.guards_info["load_error"] = ferr
        self.guards_info["file_mtime_ns"] = _G.file_mtime_ns(self.guards_path)
        self.guards = EntryGuards(gs, getattr(self.r, "day_timezone", "Europe/Istanbul"))
        # common trailing stop policy (same in every mode; only the stop adapter differs) - kept outside
        # cfg.risk so the Risk Manager's config hash / run id is unchanged
        from .trailing import TrailingEngine, TrailingSettings
        ts = getattr(cfg, "trailing_stop", None)
        tsd = json.loads(DC.dumps(_deep(ts))) if ts is not None else None
        self.trailing = TrailingEngine(TrailingSettings(tsd), self.costs)
        rd = json.loads(DC.dumps(_deep(cfg.risk)))
        self.config_hash = hashlib.sha256(json.dumps(rd, sort_keys=True).encode()).hexdigest()[:16]
        self.run_id = run_id or f"{mode.lower()}-risk-{self.config_hash}"
        self.tz = ZoneInfo(self.r.day_timezone) if not any("day_timezone" in p for p in self.problems) else timezone.utc
        cap = self.r.bot_capital_usdt
        self.capital = float(cap) if _num(cap) and cap > 0 else None
        self.flows = 0.0
        self.realized = 0.0                  # net: trade PnL - fees +/- funding
        self.fees = 0.0
        self.funding = 0.0
        self.positions: dict[str, dict] = {}
        self.pending: dict[str, dict] = {}   # signal_id -> reservation
        self.peak = self.capital
        self.day_key = None
        self.day_start = None
        self.daily_lock_day = None
        self.dd_lock = None                  # {"since_ms", "drawdown_pct", ...}
        self.risk_mode = "NORMAL"
        self.last_equity = None
        self.last_update_ms = -1
        self.funding_applied: set = set()
        self.alarms: list[dict] = []
        self.records: list[dict] = []
        self.known: set[str] = set()
        self.storage_failed = False
        self.last_decision = None
        if store is not None:
            for k in ("decision", "state", "account_event"):
                self.known |= store.ids(self.run_id, k)
            self._restore()

    # ------------------------------------------------------------- records
    def _emit(self, kind, rec) -> list[dict]:
        rec["record_kind"], rec["event_type"], rec["run_id"] = kind, f"risk_{kind}", self.run_id
        rec["data_mode"], rec["risk_version"], rec["config_hash"] = self.mode, RISK_VERSION, self.config_hash
        if rec["record_id"] in self.known:
            return []
        self.known.add(rec["record_id"])
        self.records.append(rec)
        del self.records[:-self.records_max]
        if self.record_sink is not None:          # e.g. backtest run ledger: every record, not a window
            self.record_sink(kind, rec)
        if self.store is not None:
            try:
                self.store.put(kind, rec)
                self.storage_failed = False
            except StorageError:
                self.storage_failed = True
        return [rec]

    def snapshot(self) -> dict:
        return {"capital": self.capital, "flows": self.flows, "realized": self.realized, "fees": self.fees,
                "funding": self.funding, "positions": self.positions, "pending": self.pending, "peak": self.peak,
                "day_key": self.day_key, "day_start": self.day_start, "daily_lock_day": self.daily_lock_day,
                "dd_lock": self.dd_lock, "risk_mode": self.risk_mode, "funding_applied": sorted(self.funding_applied)}

    def _state_record(self, t, why) -> list[dict]:
        snap = self.snapshot()
        rid = sha("state", self.run_id, t, why, json.dumps(snap, sort_keys=True, default=str))
        return self._emit("state", {"record_id": rid, "symbol": None, "at_ms": t, "at_utc": DC.iso(t), "why": why,
                                    "istanbul_day": self._day(t), "equity": self.last_equity, **self.view(t, False),
                                    "ledger": snap})

    def _restore(self):
        rows = self.store.get(self.run_id, "state", limit=1)
        if not rows:
            return
        s = rows[0]["ledger"]
        for k in ("flows", "realized", "fees", "funding", "positions", "peak", "day_key", "day_start",
                  "daily_lock_day", "dd_lock", "risk_mode"):
            setattr(self, k, s[k])
        self.funding_applied = set(map(tuple, s.get("funding_applied", []))) if s.get("funding_applied") else set()
        if s.get("pending"):
            # strategy candidates do not survive a restart: release their reservations explicitly
            self.restart_released = list(s["pending"])
        self.pending = {}

    # ---------------------------------------------------------- valuation
    def _day(self, t):
        return datetime.fromtimestamp(t / 1000, tz=self.tz).date().isoformat()

    def _candle_px(self, sym, t):
        lc = getattr(self.data.syms[sym], "last_close", None) if self.data is not None and sym in self.data.syms else None
        if lc is None or lc["recv_ms"] > t or t - lc["recv_ms"] > IV + 60_000:
            return None
        return lc

    def price(self, sym, t, source):
        if self.data is None or sym not in self.data.syms:
            return None
        if self.price_basis == "CANDLE_CLOSE_APPROX":
            lc = self._candle_px(sym, t)
            return float(lc["price"]) if lc else None
        st = self.data.syms[sym]
        if source == "MARK_PRICE":
            m = st.mark
            if m is None or t - m["recv_ms"] > self.r.price_max_age_ms or m["recv_ms"] > t:
                return None
            return float(m["mark"])
        lt = st.last_trade
        if lt is None or t - lt["recv_ms"] > self.r.price_max_age_ms or lt["recv_ms"] > t:
            return None
        return float(lt["price"])

    def _price_ages(self, syms, t) -> dict:
        """DATA-001 (T13) tanı: eksik değerleme fiyatının yaşı (ms; None = hiç gelmedi / sembol yok). Kural değişmez."""
        out = {}
        for sym in syms:
            st = self.data.syms.get(sym) if self.data is not None else None
            src = None
            if st is not None:
                src = st.mark if self.r.valuation_price == "MARK_PRICE" else st.last_trade
            out[sym] = None if not src else t - src["recv_ms"]
        return out

    def tradable(self, sym) -> bool:
        """Core symbols, or a coin the Data Agent is actually scanning (real public data)."""
        if sym in SYMBOLS:
            return True
        st = getattr(self.data, "syms", {}).get(sym) if self.data is not None else None
        if st is None:
            return False
        # historical runs: the market object only holds the symbols the run was built for
        return self.mode != "LIVE" or bool(getattr(st, "scan", False))

    def brackets(self, sym):
        """(maintenance brackets, source).  Configured per symbol first; a scanned coin without
        its own entry uses the explicit conservative scanner assumption (labelled as such)."""
        brk = ns(self.r.liquidation.brackets).get(sym)
        if brk or sym in SYMBOLS:
            return brk, self.r.liquidation.brackets_source
        sc = getattr(self.cfg, "scanner", None)
        dflt = getattr(sc, "default_liquidation_brackets", None) if sc is not None else None
        if not dflt:
            return None, self.r.liquidation.brackets_source
        return list(dflt), \
            getattr(sc, "default_liquidation_bracket_source", "scanner default (assumption)")

    def quote(self, sym, t):
        if self.data is None or sym not in self.data.syms:
            return None
        if self.price_basis == "CANDLE_CLOSE_APPROX":
            lc = self._candle_px(sym, t)
            return None if lc is None else {"bid": lc["price"], "ask": lc["price"], "recv_ms": lc["recv_ms"],
                                            "basis": "CANDLE_CLOSE_APPROX (not a quote)"}
        q = self.data.syms[sym].bt
        if q is None or t - q["recv_ms"] > self.r.price_max_age_ms or q["recv_ms"] > t:
            return None
        return q

    def equity(self, t):
        """(equity or None, components).  Unknown valuation is never treated as zero."""
        if self.capital is None:
            return None, {"missing": "bot_capital_usdt"}
        upnl, missing = 0.0, []
        for sym, p in self.positions.items():
            if p["qty"] <= 0:
                continue
            px = self.price(sym, t, self.r.valuation_price)
            if px is None:
                missing.append(sym)
                continue
            upnl += p["side"] * p["qty"] * (px - p["entry"])
        comp = {"capital": self.capital, "net_flows": self.flows, "realized_net": self.realized, "unrealized": upnl,
                "fees_paid": self.fees, "funding_net": self.funding, "valuation_price": self.r.valuation_price}
        if missing:
            return None, {**comp, "missing_prices": missing, "missing_price_age_ms": self._price_ages(missing, t)}
        return self.capital + self.flows + self.realized + upnl, comp

    # --------------------------------------------------------------- update
    def _apply_funding(self, t) -> list[dict]:
        out = []
        if self.data is None:
            return out
        for sym, p in self.positions.items():
            st = self.data.syms.get(sym)
            if st is None:
                continue
            for ft, f in sorted(st.funding_hist.items()):
                key = (sym, ft)
                if ft <= p["opened_ms"] or ft > t or key in self.funding_applied:
                    continue
                if f.get("recv_ms") is not None and f["recv_ms"] > t:
                    continue
                mark = float(f.get("mark_price") or p["entry"])
                amt = -p["side"] * float(f["rate"]) * p["qty"] * mark
                self.funding_applied.add(key)
                self.funding += amt
                self.realized += amt
                p["funding"] = p.get("funding", 0.0) + amt
                out += self._emit("account_event", {"record_id": sha("fund", self.run_id, sym, ft), "symbol": sym,
                                                    "at_ms": t, "kind": "FUNDING", "funding_time_ms": ft,
                                                    "rate": float(f["rate"]), "amount_usdt": amt})
        return out

    def update(self, t, force=False) -> list[dict]:
        if not force and t - self.last_update_ms < 1000:
            return []
        self.last_update_ms = t
        out = self._apply_funding(t)
        eq, _ = self.equity(t)
        changed = []
        day = self._day(t)
        if day != self.day_key:
            self.day_key, self.day_start = day, eq          # None if unknown at the boundary
            changed.append("ISTANBUL_DAY_START")
            if self.daily_lock_day is not None and self.daily_lock_day != day:
                self.daily_lock_day = None
                changed.append("DAILY_LOCK_RESET")
        if eq is None:
            self.last_equity = None
            return out + (self._state_record(t, ",".join(changed)) if changed else [])
        if self.day_start is None:
            self.day_start = eq
            changed.append("DAY_START_EQUITY_KNOWN")
        self.last_equity = eq
        if self.peak is None or eq > self.peak:
            self.peak = eq
        dd = (self.peak - eq) / self.peak * 100 if self.peak else 0.0
        daily = (self.day_start - eq) / self.day_start * 100 if self.day_start else 0.0
        lim = self.effective_limits()                # same values the UI shows (Risk Ayarları, active environment)
        if dd >= lim["drawdown_lock_pct"] and self.dd_lock is None:
            self.dd_lock = {"since_ms": t, "since_utc": DC.iso(t), "drawdown_pct": dd, "equity": eq, "peak": self.peak,
                            "unlock": "manual review/reset only (risk_agent.admin reset-lock)"}
            changed.append("DRAWDOWN_LOCK")
        if daily >= lim["daily_loss_limit_pct"] and self.daily_lock_day != day:
            self.daily_lock_day = day
            changed.append("DAILY_LOSS_LIMIT")
        if self.risk_mode == "NORMAL" and dd >= self.r.reduced.enter_drawdown_pct:
            self.risk_mode = "REDUCED"
            changed.append("REDUCED_RISK_ON")
        elif self.risk_mode == "REDUCED" and dd < self.r.reduced.exit_drawdown_pct:
            self.risk_mode = "NORMAL"
            changed.append("REDUCED_RISK_OFF")
        if changed:
            out += self._state_record(t, ",".join(changed))
        return out

    def drawdown_pct(self, eq):
        return (self.peak - eq) / self.peak * 100 if eq is not None and self.peak else None

    def daily_loss_pct(self, eq):
        return (self.day_start - eq) / self.day_start * 100 if eq is not None and self.day_start else None

    # ----------------------------------------------------------- user limits
    # Risk Ajanı → Risk Ayarları.  Only limits the Risk Manager ALREADY applies are editable (no new control).
    # Per environment (data/risk_limits.json "profiles"): BINANCE_DEMO = the running demo / testnet account,
    # BACKTEST = applied to backtest runs started afterwards (frozen in each run's snapshot), LIVE = locked.
    LIMIT_FIELDS = {
        "risk_per_trade_pct": ("İşlem başı azami risk (% özsermaye)", float, 0.01, 2.0),
        "max_margin_per_trade_usdt": ("İşlem başı azami teminat (USDT, 0 = kapalı)", float, 0.0, 1_000_000.0),
        "leverage": ("Kaldıraç (x, izole)", int, 1, 20),
        "daily_loss_limit_pct": ("Günlük zarar limiti (% gün başı özsermaye)", float, 0.1, 10.0),
        "total_reserved_risk_pct": ("Toplam ayrılmış risk limiti (% özsermaye)", float, 0.05, 5.0),
        "max_gross_notional_x_equity": ("Brüt nominal maruziyet limiti (× özsermaye)", float, 0.1, 5.0),
        "max_positions": ("Maksimum eşzamanlı açık pozisyon", int, 1, 50),
        "max_positions_per_symbol": ("Sembol başına maksimum açık pozisyon", int, 1, 1),
        "drawdown_lock_pct": ("Düşüş kilidi eşiği (% zirveden)", float, 0.5, 50.0),
    }
    LIMIT_GROUPS = [
        ("İşlem başı risk", ["risk_per_trade_pct", "max_margin_per_trade_usdt"]),
        ("Günlük zarar", ["daily_loss_limit_pct"]),
        ("Toplam maruziyet", ["total_reserved_risk_pct", "max_gross_notional_x_equity"]),
        ("Pozisyon sayısı", ["max_positions", "max_positions_per_symbol"]),
        ("Düşüş kilidi", ["drawdown_lock_pct"]),
        ("Kaldıraç", ["leverage"]),
    ]
    LIMIT_HELP = {
        "leverage": {
            "measures": "Yeni pozisyonlarda kullanılan izole kaldıraç. Teminat = nominal / kaldıraç. Miktar stop mesafesine "
                        "göre risk %'sinden hesaplandığı için stopa kadar zarar kaldıraçla artmaz; kaldıraç bağlanan "
                        "teminatı azaltır, tasfiye fiyatını girişe yaklaştırır.",
            "unit": "x (1–20; config risk.max_leverage üst sınırı)",
            "blocks": "Tasfiye fiyatı stopa çok yakın kalırsa (tampon yetersiz) giriş reddedilir. Binance Demo hesabında "
                      "sembolün kaldıracı bu değerle aynı olmalı; değilse o sembolde emir gönderilmez (Demo "
                      "kaldıraç/marjini otomatik hizala onayınla eşitler). Açık pozisyonların kaldıracı değişmez."},
        "max_margin_per_trade_usdt": {
            "measures": "Bir işleme bağlanan azami teminat (marjin). Pozisyon büyüklüğü en fazla teminat × kaldıraç olur "
                        "(ör. 200 USDT × 3x = 600 USDT nominal).",
            "unit": "USDT (0 = kapalı)",
            "blocks": "Hesaplanan miktar bu sınıra göre küçültülür; diğer limitler (risk %, toplam risk, nominal) daha "
                      "küçükse onlar geçerlidir. Sınırla minimum emir miktarı açılamıyorsa giriş reddedilir. Açık "
                      "pozisyonlar değişmez."},
        "risk_per_trade_pct": {
            "measures": "Bir işlemin stopa kadar kaybedebileceği azami tutar (ücret ve kayma payı dahil boyutlandırma).",
            "unit": "% özsermaye (risk hesabındaki özsermaye)",
            "blocks": "Yeni pozisyonun miktarı bu tutara göre hesaplanır; minimum emir miktarı bu riskle açılamıyorsa giriş reddedilir."},
        "daily_loss_limit_pct": {
            "measures": "Bugünkü kayıp = (gün başı özsermaye − güncel özsermaye) / gün başı özsermaye. Gün İstanbul saatiyle "
                        "00:00'da başlar; gün başı değeri o anda kaydedilir. Gerçekleşen + gerçekleşmemiş PnL, ücret ve funding dahildir.",
            "unit": "% gün başı özsermaye",
            "blocks": "Limite ulaşılınca o İstanbul günü boyunca YENİ GİRİŞ yok. Açık pozisyonların stop / hedef / kapanış "
                      "yönetimi sürer. Gün değişince kendiliğinden kalkar; limit değiştirmek bugünkü sayacı veya tetiklenmiş kilidi sıfırlamaz."},
        "total_reserved_risk_pct": {
            "measures": "Açık pozisyonlar + onaylanmış ama dolmamış girişlerin stopa kadar risklerinin toplamı.",
            "unit": "% özsermaye",
            "blocks": "Toplam bu limiti aşacaksa yeni giriş küçültülür; kalan bütçe minimum miktara yetmiyorsa reddedilir."},
        "max_gross_notional_x_equity": {
            "measures": "Açık pozisyonlar + bekleyen girişlerin toplam nominal değeri (miktar × giriş fiyatı).",
            "unit": "× özsermaye (1,0 = özsermaye kadar nominal)",
            "blocks": "Toplam bu sınırı aşacaksa yeni giriş küçültülür / reddedilir. Kaldıraç ve teminat limiti ayrıca uygulanır."},
        "max_positions": {
            "measures": "Açık pozisyonlar + Risk onayı almış ama henüz dolmamış giriş yerleri (stratejiden bağımsız, tüm "
                        "semboller). Reddedilen, iptal edilen ve kapanışı doğrulanmış pozisyonlar sayılmaz; kapanış borsada "
                        "doğrulanana kadar pozisyon açık sayılır.",
            "unit": "adet (1–50)",
            "blocks": "Sayı limite ulaşınca yeni giriş yok (POSITION_LIMIT). Limit düşürülürse açık pozisyon kapatılmaz; "
                      "sayı limitin altına inene kadar yeni giriş beklenir."},
        "max_positions_per_symbol": {
            "measures": "Aynı sembolde açık pozisyon + bekleyen giriş sayısı.",
            "unit": "adet",
            "blocks": "Binance Demo tek yönlü (one-way) modda sembol başına tek net pozisyon olduğundan sabit 1."},
        "drawdown_lock_pct": {
            "measures": "Düşüş = (en yüksek özsermaye − güncel özsermaye) / en yüksek özsermaye.",
            "unit": "% zirveden",
            "blocks": "Eşiğe ulaşılınca yeni girişler kilitlenir (açık pozisyonların yönetimi sürer). Kilit yalnızca manuel "
                      "inceleme / sıfırlama ile kalkar; eşiği yükseltmek etkin kilidi kaldırmaz."},
    }
    ENVS = ("BINANCE_DEMO", "BACKTEST", "LIVE")
    ENV_TR = {"BINANCE_DEMO": "BINANCE DEMO (testnet / demo hesabı)", "BACKTEST": "BACKTEST (yeni başlatılan koşular)",
              "LIVE": "LIVE (kilitli)"}
    PER_SYMBOL_NOTE = ("Binance Demo tek yönlü (one-way) pozisyon modunda sembol başına tek net pozisyon vardır "
                       "(hedge modu engellidir). Bu yüzden üst sınır 1'dir.")
    INDEPENDENT_NOTE = ("Limitler birbirinden bağımsızdır: birini artırmak diğerlerini artırmaz (ör. pozisyon sayısını "
                        "artırmak toplam risk veya nominal limitini yükseltmez). Hiçbir limit değişikliği kill-switch'i, "
                        "düşüş kilidini veya diğer risk kontrollerini kapatmaz.")

    @property
    def active_env(self):
        return self.profile

    @property
    def user_limits(self):
        return self.profiles[self.profile]["limits"]

    def _blank_profile(self):
        return {"limits": {}, "updated_at_ms": None, "by": None, "version": 0, "history": []}

    def config_limits(self) -> dict:
        r = self.r
        return {"risk_per_trade_pct": float(r.normal.risk_per_trade_pct),
                "daily_loss_limit_pct": float(r.daily_loss_limit_pct),
                "total_reserved_risk_pct": float(r.normal.total_reserved_risk_pct),
                "max_gross_notional_x_equity": float(r.max_gross_notional_x_equity),
                "max_positions": int(r.max_positions), "max_positions_per_symbol": 1,
                "drawdown_lock_pct": float(r.drawdown_lock_pct),
                "max_margin_per_trade_usdt": float(getattr(r, "max_margin_per_trade_usdt", 0) or 0),
                "leverage": int(float(r.leverage))}

    def effective_limits(self, env=None) -> dict:
        env = env or self.profile
        return {**self.config_limits(), **(self.profiles.get(env) or {}).get("limits", {})}

    def _validate_limits(self, d, env=None) -> list[str]:
        e = []
        for k, v in d.items():
            if k not in self.LIMIT_FIELDS:
                e.append(f"bilinmeyen alan: {k}")
                continue
            lbl, typ, lo, hi = self.LIMIT_FIELDS[k]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or (typ is int and int(v) != v):
                e.append(f"{lbl}: {'tam sayı' if typ is int else 'sayı'} olmalı")
            elif not lo <= v <= hi:
                e.append(f"{lbl}: {lo}–{hi} aralığında olmalı (güvenlik üst sınırı)" +
                         (" — " + self.PER_SYMBOL_NOTE if k == "max_positions_per_symbol" else ""))
        m = {**self.effective_limits(env), **{k: v for k, v in d.items() if k in self.LIMIT_FIELDS}}
        if not e and m["leverage"] > float(self.r.max_leverage):
            e.append(f"Kaldıraç en fazla {float(self.r.max_leverage):g}x olabilir (config risk.max_leverage)")
        if not e and m["risk_per_trade_pct"] > m["total_reserved_risk_pct"]:
            e.append("İşlem başı risk, toplam ayrılmış risk limitinden büyük olamaz")
        return e

    @classmethod
    def read_profiles(cls, path) -> tuple[dict, str | None]:
        """{env: profile} from data/risk_limits.json (old single-profile file -> BINANCE_DEMO)."""
        import os
        if not path or not os.path.exists(path):
            return {}, None
        try:
            with open(path, encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, ValueError) as ex:
            return {}, f"risk ayar dosyası okunamadı: {ex}"
        if isinstance(raw.get("profiles"), dict):
            return {k: v for k, v in raw["profiles"].items() if k in cls.ENVS and isinstance(v, dict)}, None
        return {"BINANCE_DEMO": {k: raw.get(k) for k in ("limits", "updated_at_ms", "by", "version", "history")}}, None

    def _load_limits(self):
        profs, err = self.read_profiles(self.limits_path)
        if err:
            self.limits_info["load_error"] = err
        for env, pr in profs.items():
            vals = pr.get("limits") or {}
            errs = self._validate_limits(vals, env)
            if errs:
                if env == self.profile:
                    self.limits_info["load_error"] = (f"{env} için kayıtlı risk ayarı geçersiz, yapılandırma değerleri "
                                                      "kullanılıyor: " + "; ".join(errs))
                continue
            self.profiles[env] = {"limits": {k: (int(v) if self.LIMIT_FIELDS[k][1] is int else float(v))
                                             for k, v in vals.items()},
                                  "updated_at_ms": pr.get("updated_at_ms"), "by": pr.get("by"),
                                  "version": int(pr.get("version") or 0), "history": list(pr.get("history") or [])[-50:]}

    def set_profile_limits(self, vals: dict) -> list[str]:
        """Backtest: the BACKTEST profile copied into the run at its start (validated; no file)."""
        errs = self._validate_limits(vals or {})
        if not errs:
            self.profiles[self.profile]["limits"] = {k: (int(v) if self.LIMIT_FIELDS[k][1] is int else float(v))
                                                     for k, v in (vals or {}).items()}
        return errs

    def env_view(self, env):
        pr = self.profiles.get(env) or self._blank_profile()
        return {"env": env, "label": self.ENV_TR[env], "active": env == self.profile, "editable": env != "LIVE",
                "updated_at_ms": pr.get("updated_at_ms"), "by": pr.get("by"), "version": pr.get("version"),
                "applies": ("şu an çalışan hesap: kaydedince yeni girişlerde hemen geçerli" if env == self.profile else
                            "yalnızca bundan sonra başlatılan backtest koşularında (koşu kaydına kopyalanır)" if env == "BACKTEST"
                            else "LIVE kilitli: düzenlenemez, emir gönderilmez")}

    @staticmethod
    def _direction(k, old, new) -> str:
        """INCREASE = the limit gets looser (needs confirmation).  For the per-trade margin cap 0 means OFF (no cap),
        so 0 -> 200 tightens, 200 -> 0 or 200 -> 300 loosens."""
        if k == "max_margin_per_trade_usdt":
            o, n = (old or float("inf")), (new or float("inf"))
            return "INCREASE" if n > o else "DECREASE"
        return "INCREASE" if new > old else "DECREASE"

    def capacity(self, t, eq=None) -> dict:
        """Every capacity limit separately (Risk Paneli): current / limit."""
        if eq is None:
            eq, _ = self.equity(t)
        lim = self.limits()
        res = self.reserved()
        per_sym = {}
        for p in self.positions.values():
            per_sym[p["symbol"]] = per_sym.get(p["symbol"], 0) + 1
        for x in self.pending.values():
            per_sym[x["symbol"]] = per_sym.get(x["symbol"], 0) + 1
        total_lim = eq * lim["total_reserved_risk_pct"] / 100 if eq else None
        return {"open_positions": len(self.positions), "pending_entries": len(self.pending), "slots_used": res["slots"],
                "max_positions": lim["max_positions"], "symbol_positions": per_sym,
                "max_symbol_positions_used": max(per_sym.values()) if per_sym else 0,
                "max_positions_per_symbol": lim["max_positions_per_symbol"],
                "reserved_risk_usdt": res["risk"], "reserved_risk_pct": res["risk"] / eq * 100 if eq else None,
                "total_reserved_risk_pct_limit": lim["total_reserved_risk_pct"],
                "remaining_risk_usdt": (total_lim - res["risk"]) if total_lim is not None else None,
                "remaining_risk_pct": (lim["total_reserved_risk_pct"] - res["risk"] / eq * 100) if eq else None,
                "risk_per_trade_pct_limit": lim["risk_per_trade_pct"],
                "gross_notional_usdt": res["notional"],
                "gross_notional_limit_usdt": eq * lim["max_gross_notional_x_equity"] if eq else None,
                "gross_notional_limit_x_equity": lim["max_gross_notional_x_equity"],
                "daily_loss_pct": self.daily_loss_pct(eq), "daily_loss_limit_pct": lim["daily_loss_limit_pct"],
                "equity": eq, "risk_mode": self.risk_mode}

    def limits_view(self, t, env=None) -> dict:
        env = env if env in self.ENVS else self.profile
        pr = self.profiles.get(env) or self._blank_profile()
        cap = self.capacity(t) if env == self.profile else None
        return {"env": env, "active_env": self.profile, "environments": [self.env_view(e) for e in self.ENVS],
                "config": self.config_limits(), "effective": self.effective_limits(env), "user_overrides": dict(pr["limits"]),
                "fields": {k: {"label": v[0], "type": v[1].__name__, "min": v[2], "max": v[3], **self.LIMIT_HELP[k]}
                           for k, v in self.LIMIT_FIELDS.items()},
                "groups": [{"title": g, "fields": f} for g, f in self.LIMIT_GROUPS],
                "per_symbol_note": self.PER_SYMBOL_NOTE, "independent_note": self.INDEPENDENT_NOTE,
                "info": {**{k: v for k, v in self.limits_info.items() if k != "history"},
                         **{k: pr.get(k) for k in ("updated_at_ms", "by", "version")}},
                "history": list(pr.get("history") or [])[-20:], "capacity": cap,
                "usage": self.usage(t) if env == self.profile else None,
                "daily_loss": {"definition": self.LIMIT_HELP["daily_loss_limit_pct"]["measures"],
                               "timezone": str(self.r.day_timezone), "day": self.day_key,
                               "locked_today": self.daily_lock_day is not None and self.daily_lock_day == self.day_key},
                "reduced_mode": {"risk_per_trade_pct": self.r.reduced.risk_per_trade_pct,
                                 "total_reserved_risk_pct": self.r.reduced.total_reserved_risk_pct,
                                 "note": "Azaltılmış risk modunda (düşüş) yapılandırma değerleri kullanılır; normal "
                                         "değerlerden büyükse normal değer uygulanır."},
                "applies_to": "yalnızca yeni pozisyon girişleri; açık pozisyonların miktarı, stopu, MFE'si ve takip "
                              "durumu değişmez"}

    def usage(self, t) -> dict:
        """used / limit for every editable limit (the same numbers the decision uses)."""
        eq, _ = self.equity(t)
        c = self.capacity(t, eq)
        lim = self.limits()
        return {"risk_per_trade_pct": {"used": None, "limit": lim["risk_per_trade_pct"],
                                       "note": "işlem başına uygulanır (sonraki işlem için azami risk: kalan bütçe ile sınırlı)"},
                "daily_loss_limit_pct": {"used": None if c["daily_loss_pct"] is None else max(0.0, c["daily_loss_pct"]),
                                         "limit": lim["daily_loss_limit_pct"]},
                "total_reserved_risk_pct": {"used": c["reserved_risk_pct"], "limit": lim["total_reserved_risk_pct"]},
                "max_gross_notional_x_equity": {"used": c["gross_notional_usdt"] / eq if eq else None,
                                                "limit": lim["max_gross_notional_x_equity"]},
                "max_positions": {"used": c["slots_used"], "limit": lim["max_positions"],
                                  "detail": f"{c['open_positions']} açık + {c['pending_entries']} bekleyen giriş"},
                "max_positions_per_symbol": {"used": c["max_symbol_positions_used"], "limit": lim["max_positions_per_symbol"]},
                "max_margin_per_trade_usdt": {"used": None, "limit": lim.get("max_margin_per_trade_usdt") or None,
                                              "detail": (f"pozisyon en fazla {lim['max_margin_per_trade_usdt'] * self.leverage_now():,.0f} USDT "
                                                       f"nominal ({self.leverage_now():g}x kaldıraç)") if lim.get("max_margin_per_trade_usdt")
                                              else "kapalı"},
                "drawdown_lock_pct": {"used": self.drawdown_pct(eq), "limit": lim["drawdown_lock_pct"],
                                      "locked": self.dd_lock is not None}}

    def preview_limits(self, body, t) -> tuple[list[str], dict | None]:
        body = body or {}
        env = body.get("env") or self.profile
        if env not in self.ENVS:
            return [f"bilinmeyen ortam: {env}"], None
        new = {k: v for k, v in body.items() if k in self.LIMIT_FIELDS}
        errs = self._validate_limits({k: v for k, v in body.items() if k not in ("confirm", "by", "note", "env")}, env)
        if errs:
            return errs, None
        old = self.effective_limits(env)
        merged = {**old, **new}
        changes = []
        for k in self.LIMIT_FIELDS:
            if merged[k] != old[k]:
                changes.append({"field": k, "label": self.LIMIT_FIELDS[k][0], "old": old[k], "new": merged[k],
                                "direction": self._direction(k, old[k], merged[k])})
        out = {"env": env, "changes": changes, "increase": any(c["direction"] == "INCREASE" for c in changes),
               "old": old, "new": merged, "effect": None}
        if env != self.profile:
            out["effect"] = {"notes": [self.env_view(env)["applies"], self.INDEPENDENT_NOTE]}
            return [], out
        eq, _ = self.equity(t)
        res = self.reserved()
        rem_old = (eq * old["total_reserved_risk_pct"] / 100 - res["risk"]) if eq else None
        rem_new = (eq * merged["total_reserved_risk_pct"] / 100 - res["risk"]) if eq else None
        nxt = None if rem_new is None else min(eq * merged["risk_per_trade_pct"] / 100, max(rem_new, 0))
        eff = {"open_positions": len(self.positions), "pending_entries": len(self.pending),
               "free_slots_old": max(old["max_positions"] - res["slots"], 0),
               "free_slots_new": max(merged["max_positions"] - res["slots"], 0),
               "reserved_risk_usdt": res["risk"], "reserved_risk_pct": res["risk"] / eq * 100 if eq else None,
               "remaining_risk_usdt_old": rem_old, "remaining_risk_usdt_new": rem_new,
               "next_trade_max_risk_usdt": nxt, "equity": eq,
               "notes": []}
        if rem_new is not None and rem_new <= 0:
            eff["notes"].append("Toplam ayrılmış risk limiti dolu: pozisyon sayısı artsa bile yeni giriş açılamaz.")
        elif nxt is not None and eq and nxt < eq * merged["risk_per_trade_pct"] / 100 - 1e-9:
            eff["notes"].append("Kalan risk bütçesi işlem başı riskten küçük: yeni pozisyon kalan bütçeye göre küçültülür; "
                                "minimum emir miktarına yetmezse açık gerekçeyle reddedilir.")
        if res["slots"] > merged["max_positions"]:
            eff["notes"].append("Açık pozisyon sayısı yeni limitin üstünde: açık pozisyonlar kapatılmaz, yalnızca yeni "
                                "girişler limit altına inene kadar durur.")
        if eq and res["notional"] > eq * merged["max_gross_notional_x_equity"]:
            eff["notes"].append("Mevcut brüt nominal yeni limitin üstünde: pozisyonlar kapatılmaz; yeni girişler bekler.")
        dd, dl = self.drawdown_pct(eq), self.daily_loss_pct(eq)
        if dd is not None and dd >= merged["drawdown_lock_pct"] and self.dd_lock is None:
            eff["notes"].append(f"Mevcut düşüş (%{dd:.2f}) yeni eşiğe ulaşıyor: düşüş kilidi devreye girer (yeni giriş yok; "
                                "manuel sıfırlama gerekir).")
        if dl is not None and dl >= merged["daily_loss_limit_pct"]:
            eff["notes"].append(f"Bugünkü kayıp (%{dl:.2f}) yeni limite ulaşıyor: bugün yeni giriş yapılmaz.")
        if self.dd_lock is not None and merged["drawdown_lock_pct"] > old["drawdown_lock_pct"]:
            eff["notes"].append("Etkin düşüş kilidi eşiği yükseltmekle kalkmaz.")
        if self.daily_lock_day is not None and self.daily_lock_day == self.day_key and \
                merged["daily_loss_limit_pct"] > old["daily_loss_limit_pct"]:
            eff["notes"].append("Bugün tetiklenmiş günlük zarar kilidi limit yükseltilerek kaldırılmaz (gün değişince kalkar).")
        eff["notes"].append(self.INDEPENDENT_NOTE)
        eff["notes"].append("Açık pozisyonların miktarı, stopu, MFE'si ve takip durumu değişmez.")
        out["effect"] = eff
        return [], out

    def apply_limits(self, body, t, by=None) -> tuple[int, dict, list[dict]]:
        body = body or {}
        env = body.get("env") or self.profile
        if env == "LIVE":
            return 409, {"error": "LIVE kilitli: risk ayarları düzenlenemez", "code": "LIVE_LOCKED", "applied": False}, []
        errs, pv = self.preview_limits(body, t)
        if errs:
            return 400, {"error": "; ".join(errs), "errors": errs, "applied": False}, []
        if not pv["changes"]:
            return 200, {"ok": True, "unchanged": True, "preview": pv, "applied": False}, []
        if pv["increase"] and body.get("confirm") is not True:
            return 409, {"error": "limit artırımı onay gerektirir (confirm: true)", "code": "CONFIRM_REQUIRED",
                         "preview": pv, "applied": False}, []
        cfgv = self.config_limits()
        new_limits = {k: v for k, v in pv["new"].items() if v != cfgv[k]}
        who = str(by or "arayüz (yerel kullanıcı)")[:80]
        audit = {"at_ms": t, "at_utc": DC.iso(t), "by": who, "env": env, "mode": env,
                 "active_env": self.profile, "changes": pv["changes"], "note": str(body.get("note") or "")[:300]}
        old = self.profiles.get(env) or self._blank_profile()
        newp = {"limits": new_limits, "updated_at_ms": t, "by": who, "version": int(old.get("version") or 0) + 1,
                "history": (list(old.get("history") or []) + [audit])[-50:]}
        saved = None
        if self.limits_path:                       # write FIRST; nothing is applied when the file cannot be written
            import os
            profs, _ = self.read_profiles(self.limits_path)
            profs = {**{k: v for k, v in profs.items()}, **{e: p for e, p in self.profiles.items() if p.get("version")}}
            profs[env] = newp
            try:
                tmp = self.limits_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump({"schema": 2, "profiles": profs}, fh, ensure_ascii=False, indent=1)
                os.replace(tmp, self.limits_path)
                saved = True
            except OSError as ex:
                return 500, {"ok": False, "applied": False, "saved": False, "code": "SAVE_FAILED",
                             "error": f"Risk ayarı KAYDEDİLEMEDİ ve UYGULANMADI ({type(ex).__name__}: {ex}). "
                                      "Önceki limitler geçerli."}, []
        self.profiles[env] = newp
        if env == self.profile:
            self.limits_info.update(updated_at_ms=t, by=who, version=newp["version"])
        recs = self._emit("account_event", {"record_id": sha("limits", self.run_id, env, t, json.dumps(pv["changes"])),
                                            "symbol": None, "at_ms": t, "kind": "RISK_LIMITS_CHANGED", **audit,
                                            "applies_to": "new entries only" if env == self.profile else
                                            "backtest runs started after this change"})
        if env == self.profile:
            recs += self._state_record(t, "RISK_LIMITS_CHANGED")
        return 200, {"ok": True, "applied": True, "saved": saved, "env": env, "audit": audit,
                     "limits": self.effective_limits(env), "preview": pv}, recs

    def leverage_now(self) -> float:
        """The leverage NEW entries use: the user's Risk Ayarları value, else config risk.leverage."""
        return float(self.effective_limits().get("leverage") or self.r.leverage)

    def limits(self):
        m = self.r.reduced if self.risk_mode == "REDUCED" else self.r.normal
        u = self.effective_limits()
        rpt, trr = u["risk_per_trade_pct"], u["total_reserved_risk_pct"]
        if self.risk_mode == "REDUCED":                 # reduced mode never exceeds the normal (user) values
            rpt, trr = min(m.risk_per_trade_pct, rpt), min(m.total_reserved_risk_pct, trr)
        return {"risk_mode": self.risk_mode, "risk_per_trade_pct": rpt,
                "total_reserved_risk_pct": trr, "max_positions": u["max_positions"],
                "max_positions_per_symbol": u["max_positions_per_symbol"],
                "max_gross_notional_x_equity": u["max_gross_notional_x_equity"], "leverage": self.leverage_now(),
                "max_leverage": self.r.max_leverage, "daily_loss_limit_pct": u["daily_loss_limit_pct"],
                "drawdown_lock_pct": u["drawdown_lock_pct"], "limits_env": self.profile,
                "max_margin_per_trade_usdt": u.get("max_margin_per_trade_usdt") or 0.0}

    def reserved(self, exclude=None):
        risk = sum(p["reserved_risk"] for p in self.positions.values())
        risk += sum(x["reserved_risk"] for k, x in self.pending.items() if k != exclude)
        notional = sum(p["qty"] * p["entry"] for p in self.positions.values())
        notional += sum(x["notional"] for k, x in self.pending.items() if k != exclude)
        margin = sum(p["margin"] for p in self.positions.values())
        margin += sum(x["margin"] for k, x in self.pending.items() if k != exclude)
        slots = len(self.positions) + sum(1 for k in self.pending if k != exclude)
        return {"risk": risk, "notional": notional, "margin": margin, "slots": slots}

    # ------------------------------------------------------------ decision
    def evaluate(self, c: dict, t: int, phase: str, policy: dict | None, fill_price=None, data_ok=True) -> dict:
        reasons, halt = [], False
        sym = c.get("symbol")
        out_extra = {}
        if self.problems:
            return self._decision(c, t, phase, "HALT_NEW_ENTRIES", ["CONFIG_INVALID"], policy,
                                  {"config_problems": self.problems})
        eq, comp = self.equity(t)
        if self.dd_lock is not None:
            reasons.append("DRAWDOWN_LOCK")
            halt = True
        if self.daily_lock_day is not None and self.daily_lock_day == self._day(t):
            reasons.append("DAILY_LOSS_LIMIT")
            halt = True
        if halt:
            return self._decision(c, t, phase, "HALT_NEW_ENTRIES", reasons, policy, {"equity": eq, "equity_components": comp})
        # the exit target is not used for sizing: a strategy may have a fixed target price, an R
        # multiple, or explicitly none (AlphaTrend: stop / opposite signal only) - but the field
        # must be present so "no target" is a stated choice, never a silently missing value
        missing = [f for f in CAND_FIELDS if f != "target_r" and c.get(f) in (None, "", [])]
        if "target_r" not in c or (c.get("target_r") in (None, "") and "target_price" not in c):
            missing.append("target_r")
        bar_open = c.get("bar_open_ms") or (int(c["evaluation_ms_bar"]) if c.get("evaluation_ms_bar") else None)
        if missing:
            reasons.append("INVALID_CANDIDATE")
            out_extra["missing_fields"] = missing
        if not self.tradable(sym) or c.get("direction") not in ("LONG", "SHORT"):
            reasons.append("INVALID_CANDIDATE")
        # must rest on a CLOSED, UTC-aligned bar: 15m for every strategy; Strategy 11 decides on its own closed
        # 1m bar at a 10-minute boundary (same rule, its data interval)
        biv = 60_000 if (c.get("data_interval") == "1m" and c.get("owner_strategy") == "S11_CROSS_CRYPTO_LEAD_LAG") else IV
        if bar_open is None or bar_open % biv or (c.get("created_ms") or 0) < bar_open + biv:
            reasons.append("INVALID_CANDIDATE")
            out_extra["bar_check"] = f"candidate must reference a closed, UTC-aligned {'1m' if biv != IV else '15m'} bar"
        if c.get("valid_until_ms") is not None and t > c["valid_until_ms"]:
            reasons.append("STALE_CANDIDATE")
        if c.get("created_ms") is not None and c["created_ms"] > t:
            reasons.append("INVALID_CANDIDATE")
        if not data_ok:
            reasons.append("DATA_NOT_READY")
        q = self.quote(sym, t) if self.tradable(sym) else None
        if q is None:
            reasons.append("DATA_NOT_READY")
            out_extra["quote"] = "no fresh bid/ask"
        if eq is None or self.day_start is None:
            reasons.append("ACCOUNT_STATE_UNKNOWN")
        if policy is None:
            reasons.append("NEWS_WAIT")
            out_extra["news"] = "news policy unknown (not treated as NORMAL)"
        else:
            m = policy.get("mode")
            if m == "WAIT":
                reasons.append("NEWS_WAIT")
                if "NEWS_COVERAGE_UNAVAILABLE" in (policy.get("reason_codes") or []):
                    reasons.append("NEWS_COVERAGE_UNAVAILABLE")
            elif m == "HALTED":
                reasons.append("NEWS_HALTED")
            elif c.get("direction") not in (policy.get("allowed_directions") or []):
                reasons.append("NEWS_DIRECTION_BLOCK")
        entry = float(fill_price if fill_price is not None else c.get("entry_reference_price") or 0)
        stop = c.get("stop_price")
        side = 1 if c.get("direction") == "LONG" else -1
        if not (_num(entry) and entry > 0 and _num(stop)) or (side == 1 and stop >= entry) or \
                (side == -1 and stop <= entry):
            reasons.append("STOP_INVALID")
        own = c.get("signal_id")
        if sym in self.positions or any(x["symbol"] == sym for k, x in self.pending.items() if k != own):
            reasons.append("DUPLICATE_OR_EXISTING_POSITION")
        res = self.reserved(exclude=own)
        if res["slots"] >= self.limits()["max_positions"]:
            reasons.append("POSITION_LIMIT")
        out_extra["capacity"] = self.capacity(t, eq)
        if self.costs is None:
            reasons.append("COST_MODEL_UNAVAILABLE")
        if self.guards.enabled:
            gb = self.guards.blocked(sym, t, c.get("owner_strategy"))
            if gb is not None:
                reasons.append("ENTRY_GUARD_" + gb[0])
                out_extra["entry_guard"] = {"rule": gb[0], "until_ms": gb[1]}
        if reasons:
            return self._decision(c, t, phase, "REJECT", sorted(set(reasons)), policy,
                                  {"equity": eq, "equity_components": comp, "reserved_before": res, **out_extra})
        # ------------------------------------------------------------ sizing
        lim = self.limits()
        sd = abs(entry - stop) / entry
        sc, sc_src = self.sym_costs(sym)
        cr = sc["cost_ratio"]
        budget = eq * lim["risk_per_trade_pct"] / 100
        total_room = eq * lim["total_reserved_risk_pct"] / 100 - res["risk"]
        gross_room = eq * lim["max_gross_notional_x_equity"] - res["notional"]
        free_margin = eq - res["margin"]
        caps = {"risk_per_trade": budget / (sd + cr), "total_reserved_risk": max(total_room, 0) / (sd + cr),
                "gross_notional": max(gross_room, 0), "leverage_margin": max(free_margin, 0) * self.leverage_now()}
        if lim.get("max_margin_per_trade_usdt"):            # user's per-trade margin cap (USDT) -> notional cap
            caps["margin_per_trade"] = float(lim["max_margin_per_trade_usdt"]) * self.leverage_now()
        binding = min(caps, key=caps.get)
        notional = caps[binding]
        info = self.data.syms[sym].info if self.data is not None and sym in self.data.syms else None
        flt = filters_for(info)
        sizing = {"entry": entry, "stop": stop, "stop_distance": sd, "cost_ratio": cr, "costs": sc,
                  "cost_source": sc_src, "risk_budget": budget, "total_risk_room": total_room,
                  "gross_room": gross_room, "free_margin": free_margin, "caps_notional": caps, "binding": binding,
                  "filters": flt}
        base = {"equity": eq, "equity_components": comp, "reserved_before": res, "limits": lim, "sizing": sizing,
                "capacity": out_extra.get("capacity")}
        if notional <= 0:
            code = {"total_reserved_risk": "TOTAL_RISK_LIMIT", "gross_notional": "GROSS_NOTIONAL_LIMIT",
                    "leverage_margin": "LEVERAGE_LIMIT", "risk_per_trade": "TOTAL_RISK_LIMIT",
                    "margin_per_trade": "MARGIN_PER_TRADE_LIMIT"}[binding]
            return self._decision(c, t, phase, "REJECT", [code], policy, base)
        if flt is None:
            return self._decision(c, t, phase, "REJECT", ["EXCHANGE_FILTER_REJECT"], policy,
                                  {**base, "detail": "exchange filters unknown (exchangeInfo missing)"})
        qty = round_down(min(notional / entry, flt["max_qty"]), flt["step_size"])
        if phase == "PRE_FILL" and own in self.pending:
            qty = min(qty, self.pending[own]["qty"])          # never above what was reserved
        if qty < flt["min_qty"] or (flt["min_notional"] is not None and qty * entry < flt["min_notional"]):
            codes_ = ["EXCHANGE_FILTER_REJECT"]
            det = "minimum quantity / notional would exceed the risk limits"
            if binding in ("total_reserved_risk", "gross_notional", "leverage_margin", "margin_per_trade"):
                codes_.append("RISK_BUDGET_BELOW_MIN_QTY")
                det = (f"kalan bütçe ({binding}) ile hesaplanan miktar {qty} borsanın minimum miktar / nominal "
                       "değerine yetmiyor; limit aşılmadı, giriş reddedildi")
            return self._decision(c, t, phase, "REJECT", codes_, policy,
                                  {**base, "qty_after_rounding": qty, "detail": det,
                                   "sizing_detail": {"binding": binding, "caps_notional": caps}})
        notional = qty * entry
        margin = notional / self.leverage_now()
        planned_risk = qty * entry * (sd + cr)
        # ------------------------------------------------------ liquidation
        brk, src = self.brackets(sym)
        liq = {"source": src, "price": None, "buffer_pct": None}
        if not brk:
            return self._decision(c, t, phase, "REJECT", ["LIQUIDATION_BUFFER_UNKNOWN"], policy,
                                  {**base, "liquidation": {**liq, "detail": "no maintenance-margin brackets configured"}})
        b = bracket_for(brk, notional)
        if b is None:
            return self._decision(c, t, phase, "REJECT", ["LIQUIDATION_BUFFER_UNKNOWN"], policy,
                                  {**base, "liquidation": {**liq, "detail": "notional above configured brackets"}})
        lp = liquidation_price(side, qty, entry, margin, float(b["mmr"]), float(b.get("maint_amount", 0)))
        buf = (stop - lp) / entry * 100 if side == 1 else (lp - stop) / entry * 100
        liq.update(price=lp, buffer_pct=buf, mmr=float(b["mmr"]), maint_amount=float(b.get("maint_amount", 0)),
                   formula="LP=(WB+cum-side*Q*EP)/(Q*MMR-side*Q), isolated", note="simulation estimate; exchange result may differ")
        if lp is None or buf < self.r.liquidation.min_buffer_pct_of_price:
            return self._decision(c, t, phase, "REJECT", ["LIQUIDATION_BUFFER_INSUFFICIENT"], policy,
                                  {**base, "liquidation": liq})
        codes = []
        if self.risk_mode == "REDUCED":
            codes.append("DRAWDOWN_REDUCED_RISK")
        if binding != "risk_per_trade":
            codes.append({"total_reserved_risk": "TOTAL_RISK_LIMIT", "gross_notional": "GROSS_NOTIONAL_LIMIT",
                          "leverage_margin": "LEVERAGE_LIMIT", "margin_per_trade": "MARGIN_PER_TRADE_LIMIT"}[binding])
        dec = "APPROVE_REDUCED" if codes else "APPROVE"
        valid_until = min(int(c["valid_until_ms"]), t + int(self.r.approval_ttl_ms))
        return self._decision(c, t, phase, dec, codes, policy, {
            **base, "quantity": qty, "max_quantity": qty, "approval_valid_until_ms": valid_until,
            "approval_valid_until_utc": DC.iso(valid_until), "price_basis": self.price_basis,
            "notional": notional, "margin": margin, "effective_leverage": notional / margin,
            "planned_risk_usdt": planned_risk, "planned_risk_pct_equity": planned_risk / eq * 100,
            "liquidation": liq,
            "reserved_after": {"risk": res["risk"] + planned_risk, "notional": res["notional"] + notional,
                               "margin": res["margin"] + margin, "slots": res["slots"] + 1},
            "loss_note": "planned risk is not a maximum loss: stop slippage and gaps can exceed it"})

    def _decision(self, c, t, phase, decision, reasons, policy, extra) -> dict:
        d = {"record_id": sha("rdec", self.run_id, c.get("signal_id"), phase, t), "decision": decision,
             "reason_codes": reasons, "phase": phase, "symbol": c.get("symbol"), "side": c.get("direction"),
             "strategy_ids": c.get("supporting_strategies"), "owner_strategy": c.get("owner_strategy"),
             "signal_id": c.get("signal_id"), "ref_id": c.get("signal_id"), "at_ms": t, "at_utc": DC.iso(t),
             "istanbul_day": self._day(t), "risk_mode": self.risk_mode, "data_snapshot_id": c.get("data_snapshot_id"),
             "evaluation_id": c.get("evaluation_id"),
             "news_policy_snapshot_id": (policy or {}).get("news_policy_snapshot_id"),
             "news_policy_mode": (policy or {}).get("mode"), "target_r": c.get("target_r"),
             "stop_price": c.get("stop_price"), "entry_reference_price": c.get("entry_reference_price"),
             "locks": {"drawdown_lock": self.dd_lock, "daily_lock_day": self.daily_lock_day},
             "note": "risk decision only; strategy stop/target are never modified", **extra}
        d["quantity"] = extra.get("quantity", 0.0)
        self.last_decision = d
        return d

    # ----------------------------------------------------- lifecycle hooks
    def on_candidate(self, c, policy, t, data_ok=True):
        out = self.update(t, force=True)
        d = self.evaluate(c, t, "SIGNAL", policy, None, data_ok)
        out += self._emit("decision", d)
        ok = d["decision"] in ("APPROVE", "APPROVE_REDUCED")
        if ok:                                           # reserve before any (simulated) order
            self.pending[c["signal_id"]] = {"symbol": c["symbol"], "side": 1 if c["direction"] == "LONG" else -1,
                                            "qty": d["quantity"], "notional": d["notional"], "margin": d["margin"],
                                            "reserved_risk": d["planned_risk_usdt"], "decision_id": d["record_id"],
                                            "stop": c["stop_price"], "created_ms": t,
                                            "strategy_id": c.get("owner_strategy")}
            out += self._state_record(t, "RESERVED")
        return ok, d, out

    def pre_fill(self, c, price, t, policy):
        out = self.update(t, force=True)
        d = self.evaluate(c, t, "PRE_FILL", policy, price, True)
        out += self._emit("decision", d)
        sid = c["signal_id"]
        ok = d["decision"] in ("APPROVE", "APPROVE_REDUCED") and sid in self.pending
        if ok:                                           # reservation follows the re-sized quantity
            r = self.pending[sid]
            r.update(qty=d["quantity"], notional=d["notional"], margin=d["margin"],
                     reserved_risk=d["planned_risk_usdt"], decision_id=d["record_id"])
        else:
            if sid not in self.pending:
                d["reason_codes"] = sorted(set(d["reason_codes"]) | {"INVALID_CANDIDATE"})
                d["detail"] = "no prior risk reservation for this candidate"
            out += self.release(sid, t, "PRE_FILL_" + d["decision"])
        return ok, d, out

    # ----------------------------------------------------- multi-leg groups (S17 / S19)
    def reserve_group(self, sig, t, policies, caps=None) -> tuple[bool, dict]:
        """A PAIR / BASKET group through the SAME checks and the SAME book as a single-symbol entry: locks, news
        policy (per leg), duplicate / existing position, slots, entry guards, cost model, exchange filters,
        liquidation buffer, risk-per-trade (the group is one trade), total reserved risk, gross notional and margin.
        Over budget -> every leg is scaled down by the same factor (hedge ratio kept), never above the requested
        quantity.  Each leg is reserved in self.pending as '<group_id>|<symbol>' - counted by reserved()/capacity()
        exactly like a pending single-symbol entry.  caps (multileg config) can only tighten."""
        self.update(t, force=True)
        gid, legs, sid = sig.get("group_id"), list(sig.get("legs") or []), sig.get("strategy_id")
        syms = [lg.get("symbol") for lg in legs]
        c0 = {"signal_id": gid, "symbol": ",".join(map(str, syms)), "direction": "GROUP", "owner_strategy": sid}
        pol0 = next(iter(policies.values()), None) if policies else None
        if self.problems:
            return False, self._decision(c0, t, "GROUP", "HALT_NEW_ENTRIES", ["CONFIG_INVALID"], pol0, {})
        eq, comp = self.equity(t)
        halt = (["DRAWDOWN_LOCK"] if self.dd_lock is not None else []) + \
            (["DAILY_LOSS_LIMIT"] if self.daily_lock_day is not None and self.daily_lock_day == self._day(t) else [])
        if halt:
            return False, self._decision(c0, t, "GROUP", "HALT_NEW_ENTRIES", halt, pol0, {"equity": eq})
        reasons, caps = [], caps or {}
        if len(legs) < 2 or len(set(syms)) != len(syms):
            reasons.append("INVALID_CANDIDATE")
        if any(k.startswith(f"{gid}|") for k in self.pending):
            reasons.append("DUPLICATE_GROUP")
        if eq is None or self.day_start is None:
            reasons.append("ACCOUNT_STATE_UNKNOWN")
        if self.costs is None:
            reasons.append("COST_MODEL_UNAVAILABLE")
        res, lim = self.reserved(), self.limits()
        if res["slots"] + len(legs) > lim["max_positions"]:
            reasons.append("POSITION_LIMIT")
        n_groups = len({x.get("group_id") for x in self.pending.values() if x.get("group_id")})
        if caps.get("max_active_groups") is not None and n_groups >= int(caps["max_active_groups"]):
            reasons.append("GROUP_LIMIT")
        rows = []
        for lg in legs:
            sym, d = lg.get("symbol"), "LONG" if lg.get("side") == "BUY" else "SHORT"
            pol = (policies or {}).get(sym)
            if pol is None:
                reasons.append(f"NEWS_WAIT:{sym}")
            elif pol.get("mode") == "WAIT":
                reasons.append(f"NEWS_WAIT:{sym}")
            elif pol.get("mode") == "HALTED":
                reasons.append(f"NEWS_HALTED:{sym}")
            elif d not in (pol.get("allowed_directions") or []):
                reasons.append(f"NEWS_DIRECTION_BLOCK:{sym}")
            if not self.tradable(sym):
                reasons.append(f"INVALID_CANDIDATE:{sym}")
                continue
            if self.quote(sym, t) is None:
                reasons.append(f"DATA_NOT_READY:{sym}")
            entry, stop, q = lg.get("expected_entry_price"), lg.get("catastrophic_stop"), lg.get("requested_quantity")
            side = 1 if d == "LONG" else -1
            if not (_num(entry) and entry > 0 and _num(stop) and _num(q) and q > 0) or \
                    (side == 1 and stop >= entry) or (side == -1 and stop <= entry):
                reasons.append(f"STOP_INVALID:{sym}")
                continue
            if sym in self.positions or any(x["symbol"] == sym for x in self.pending.values()):
                reasons.append(f"DUPLICATE_OR_EXISTING_POSITION:{sym}")
            if self.guards.enabled:
                gb = self.guards.blocked(sym, t, sid)
                if gb is not None:
                    reasons.append(f"ENTRY_GUARD_{gb[0]}:{sym}")
            info = self.data.syms[sym].info if self.data is not None and sym in self.data.syms else None
            flt = filters_for(info)
            if flt is None:
                reasons.append(f"EXCHANGE_FILTER_REJECT:{sym}")
                continue
            sc, _ = self.sym_costs(sym) if self.costs is not None else ({"cost_ratio": 0.0}, None)
            rows.append({"lg": lg, "sym": sym, "side": side, "entry": float(entry), "stop": float(stop), "q": float(q),
                         "sd": abs(float(entry) - float(stop)) / float(entry), "cr": sc["cost_ratio"], "flt": flt})
        base = {"equity": eq, "equity_components": comp, "reserved_before": res, "limits": lim, "group_id": gid,
                "legs": syms, "group_caps": caps}
        if reasons:
            return False, self._decision(c0, t, "GROUP", "REJECT", sorted(set(reasons)), pol0, base)
        # ------------------------------------------------ sizing: the group is ONE trade of the Risk Agent
        lev = self.leverage_now()
        risk = sum(r["q"] * r["entry"] * (r["sd"] + r["cr"]) for r in rows)
        notional = sum(r["q"] * r["entry"] for r in rows)
        room = {"risk_per_trade": eq * lim["risk_per_trade_pct"] / 100 / risk,
                "total_reserved_risk": max(eq * lim["total_reserved_risk_pct"] / 100 - res["risk"], 0) / risk,
                "gross_notional": max(eq * lim["max_gross_notional_x_equity"] - res["notional"], 0) / notional,
                "leverage_margin": max(eq - res["margin"], 0) * lev / notional}
        if lim.get("max_margin_per_trade_usdt"):
            room["margin_per_trade"] = float(lim["max_margin_per_trade_usdt"]) * lev / notional
        if caps.get("max_group_risk_usdt"):
            room["max_group_risk_usdt"] = float(caps["max_group_risk_usdt"]) / risk
        binding = min(room, key=room.get)
        k = min(1.0, room[binding])
        code = {"risk_per_trade": "TOTAL_RISK_LIMIT", "total_reserved_risk": "TOTAL_RISK_LIMIT",
                "gross_notional": "GROSS_NOTIONAL_LIMIT", "leverage_margin": "LEVERAGE_LIMIT",
                "margin_per_trade": "MARGIN_PER_TRADE_LIMIT", "max_group_risk_usdt": "GROUP_RISK_LIMIT"}[binding]
        if k <= 0:
            return False, self._decision(c0, t, "GROUP", "REJECT", [code], pol0, {**base, "scale": room})
        legs_out, bad = {}, []
        for r in rows:
            f = r["flt"]
            qn = round_down(min(r["q"] * k, f["max_qty"]), f["step_size"])
            if qn is None or qn < f["min_qty"] or (f["min_notional"] is not None and qn * r["entry"] < f["min_notional"]):
                bad.append(f"RISK_BUDGET_BELOW_MIN_QTY:{r['sym']}")
                continue
            ntl = qn * r["entry"]
            brk, src = self.brackets(r["sym"])
            b = bracket_for(brk, ntl) if brk else None
            if b is None:
                bad.append(f"LIQUIDATION_BUFFER_UNKNOWN:{r['sym']}")
                continue
            lp = liquidation_price(r["side"], qn, r["entry"], ntl / lev, float(b["mmr"]), float(b.get("maint_amount", 0)))
            buf = None if lp is None else ((r["stop"] - lp) if r["side"] == 1 else (lp - r["stop"])) / r["entry"] * 100
            if buf is None or buf < self.r.liquidation.min_buffer_pct_of_price:
                bad.append(f"LIQUIDATION_BUFFER_INSUFFICIENT:{r['sym']}")
                continue
            legs_out[r["sym"]] = {"qty": qn, "notional": ntl, "margin": ntl / lev,
                                  "reserved_risk": qn * r["entry"] * (r["sd"] + r["cr"]), "stop": r["stop"],
                                  "side": r["side"], "liquidation_buffer_pct": buf}
        if bad:
            return False, self._decision(c0, t, "GROUP", "REJECT", sorted(set(bad)), pol0, {**base, "scale": k})
        codes = ([] if k >= 1.0 else [code]) + (["DRAWDOWN_REDUCED_RISK"] if self.risk_mode == "REDUCED" else [])
        dec = self._decision(c0, t, "GROUP", "APPROVE_REDUCED" if codes else "APPROVE", codes, pol0, {
            **base, "scale": k, "binding": binding, "leg_quantities": {s: v["qty"] for s, v in legs_out.items()},
            "legs_detail": legs_out, "planned_risk_usdt": sum(v["reserved_risk"] for v in legs_out.values()),
            "notional": sum(v["notional"] for v in legs_out.values()),
            "note": "grup tek işlem sayılır; bacaklar aynı oranda küçültülür (hedge oranı korunur)"})
        for s, v in legs_out.items():
            self.pending[f"{gid}|{s}"] = {"symbol": s, "side": v["side"], "qty": v["qty"], "notional": v["notional"],
                                         "margin": v["margin"], "reserved_risk": v["reserved_risk"],
                                         "decision_id": dec["record_id"], "stop": v["stop"], "created_ms": t,
                                         "strategy_id": sid, "group_id": gid}
        self._emit("decision", dec)
        self._state_record(t, "RESERVED")
        return True, dec

    def release_group(self, group_id, t, why, keep_symbols=()) -> list[dict]:
        """Group legs leave the book only after reconciliation; a leg still open on the exchange stays reserved."""
        out = []
        for k in [k for k, x in self.pending.items() if x.get("group_id") == group_id and x["symbol"] not in keep_symbols]:
            out += self.release(k, t, why)
        return out

    def reservation(self, signal_id):
        r = self.pending.get(signal_id)
        return dict(r) if r else None

    def entry_block_reasons(self, t) -> list[str]:
        """Account-level reasons that stop every new entry right now (no candidate needed)."""
        out = []
        if self.problems:
            out.append("CONFIG_INVALID")
        if self.dd_lock is not None:
            out.append("DRAWDOWN_LOCK")
        if self.daily_lock_day is not None and self.daily_lock_day == self._day(t):
            out.append("DAILY_LOSS_LIMIT")
        return out

    def sym_costs(self, sym):
        """(cost model, source) for one symbol: the configured model, with the taker fee replaced by this Binance
        account's rate for the symbol when it is known (Binance charges different rates per coin).  Slippage and
        funding allowances are unchanged; risk limits are not touched - only the cost ESTIMATE is more exact."""
        fn = self.fee_rate_fn
        r = None
        if fn is not None and self.costs is not None:
            try:
                r = fn(sym)
            except Exception:                              # noqa: BLE001 - unknown -> configured model
                r = None
        if r is None:
            return self.costs, self.cost_source
        c = dict(self.costs)
        c["taker_fee_bps"] = float(r) * 10000
        c["cost_ratio"] = (2 * c["taker_fee_bps"] + c["entry_slippage_bps"] + c["stop_slippage_bps"]
                           + c["funding_allowance_bps"]) / 10000
        return c, "BINANCE_COMMISSION_RATE"

    def on_fill(self, signal_id, qty, price, t, partial=False, fee_usdt=None) -> list[dict]:
        """Filled quantity becomes an open position; an unfilled remainder stays reserved.
        fee_usdt: the fee actually charged by the execution simulator (replaces the estimate,
        so the fee is booked once)."""
        res = self.pending.get(signal_id)
        if res is None:
            return []
        sym = res["symbol"]
        sc = self.sym_costs(sym)[0]
        fee = sc["taker_fee_bps"] / 10000 * qty * price if fee_usdt is None else float(fee_usdt)
        self.fees += fee
        self.realized -= fee
        sd = abs(price - res["stop"]) / price
        p = self.positions.get(sym)
        if p is None:
            p = self.positions[sym] = {"symbol": sym, "side": res["side"], "qty": 0.0, "entry": price, "stop": res["stop"],
                                       "initial_stop": res["stop"], "reserved_risk": 0.0, "margin": 0.0,
                                       "opened_ms": t, "signal_id": signal_id, "decision_id": res["decision_id"],
                                       "fees": 0.0, "strategy_id": res.get("strategy_id"),
                                       "planned_risk_usdt": res.get("reserved_risk")}
        new_qty = p["qty"] + qty
        p["entry"] = (p["entry"] * p["qty"] + price * qty) / new_qty
        p["qty"] = new_qty
        p["fees"] += fee
        add_risk = qty * price * (sd + sc["cost_ratio"])
        p["reserved_risk"] += add_risk
        p["margin"] += qty * price / self.leverage_now()
        res["qty"] -= qty
        if res["qty"] <= 1e-12 or not partial:
            self.pending.pop(signal_id)
        else:
            frac = res["qty"] / (res["qty"] + qty)
            res["notional"] *= frac
            res["margin"] *= frac
            res["reserved_risk"] *= frac
        out = self._emit("account_event", {"record_id": sha("fill", self.run_id, signal_id, t, qty), "symbol": sym,
                                           "at_ms": t, "kind": "PARTIAL_FILL" if partial and signal_id in self.pending
                                           else "FILL", "qty": qty, "price": price, "fee_usdt": fee,
                                           "ref_id": signal_id})
        return out + self._state_record(t, "FILL")

    def on_reduce(self, sym, qty, price, t, why, fee_usdt=None) -> list[dict]:
        """Reduce-only partial close: realise PnL on qty, release risk/margin proportionally."""
        p = self.positions.get(sym)
        if p is None or qty <= 0:
            return []
        if qty >= p["qty"] - 1e-12:
            return self.on_close(sym, price, t, why, fee_usdt)
        fee = self.sym_costs(sym)[0]["taker_fee_bps"] / 10000 * qty * price if fee_usdt is None else float(fee_usdt)
        gross = p["side"] * qty * (price - p["entry"])
        self.fees += fee
        self.realized += gross - fee
        frac = (p["qty"] - qty) / p["qty"]
        p["qty"] -= qty
        p["reserved_risk"] *= frac
        p["margin"] *= frac
        out = self._emit("account_event", {"record_id": sha("reduce", self.run_id, p["signal_id"], t, qty), "symbol": sym,
                                           "at_ms": t, "kind": "PARTIAL_CLOSE", "why": why, "qty": qty, "exit": price,
                                           "gross_pnl_usdt": gross, "exit_fee_usdt": fee, "remaining_qty": p["qty"],
                                           "ref_id": p["signal_id"]})
        return out + self._state_record(t, "PARTIAL_CLOSE")

    def on_close(self, sym, price, t, why, fee_usdt=None) -> list[dict]:
        p = self.positions.pop(sym, None)
        if p is None:
            return []
        fee = self.sym_costs(sym)[0]["taker_fee_bps"] / 10000 * p["qty"] * price if fee_usdt is None else float(fee_usdt)
        gross = p["side"] * p["qty"] * (price - p["entry"])
        self.fees += fee
        self.realized += gross - fee
        self.guards.on_close(sym, t, why, gross - fee - p["fees"] + p.get("funding", 0.0), strategy=p.get("strategy_id"),
                             key=p.get("signal_id"), risk_usdt=p.get("planned_risk_usdt"))
        out = self._emit("account_event", {"record_id": sha("close", self.run_id, p["signal_id"], t), "symbol": sym,
                                           "at_ms": t, "kind": "CLOSE", "why": why, "qty": p["qty"], "entry": p["entry"],
                                           "exit": price, "gross_pnl_usdt": gross, "exit_fee_usdt": fee,
                                           "entry_fee_usdt": p["fees"], "funding_usdt": p.get("funding", 0.0),
                                           "net_pnl_usdt": gross - fee - p["fees"] + p.get("funding", 0.0),
                                           "planned_risk_usdt": p["reserved_risk"], "ref_id": p["signal_id"],
                                           "note": "loss can exceed planned risk (slippage, gaps)"})
        out += self._state_record(t, "CLOSE")
        return out + self.update(t, force=True)

    def release(self, signal_id, t, why) -> list[dict]:
        r = self.pending.pop(signal_id, None)
        if r is None:
            return []
        out = self._emit("account_event", {"record_id": sha("rel", self.run_id, signal_id, why), "symbol": r["symbol"],
                                           "at_ms": t, "kind": "RESERVATION_RELEASED", "why": why, "ref_id": signal_id,
                                           "released_risk_usdt": r["reserved_risk"]})
        return out + self._state_record(t, "RELEASED")

    def stop_change(self, sym, new_stop, t) -> dict:
        """Strategies do not move stops in this version.  Widening is refused; tightening is
        accepted but the original risk reservation is NOT released (no new budget)."""
        p = self.positions.get(sym)
        if p is None:
            return {"accepted": False, "reason": "NO_POSITION"}
        widen = (p["side"] == 1 and new_stop < p["stop"]) or (p["side"] == -1 and new_stop > p["stop"])
        if widen:
            self._emit("account_event", {"record_id": sha("widen", self.run_id, sym, t, new_stop), "symbol": sym,
                                         "at_ms": t, "kind": "ALARM", "why": "STOP_WIDEN_NOT_SUPPORTED",
                                         "requested_stop": new_stop, "current_stop": p["stop"]})
            return {"accepted": False, "reason": "STOP_WIDEN_NOT_SUPPORTED"}
        p["stop"] = new_stop
        return {"accepted": True, "reserved_risk_unchanged": p["reserved_risk"]}

    def stop_check(self, pos: dict, t: int):
        """Protective stop for a simulated position.  Trigger source is configured explicitly.
        Returns (triggered, fill_price, info).  The fill is never assumed equal to the trigger:
        executable bid/ask (or the trigger price if no quote) minus configured stop slippage."""
        src = self.r.stop_trigger
        px = self.price(pos["symbol"], t, src)
        if px is None:
            return False, None, {"alarm": "STOP_TRIGGER_PRICE_UNAVAILABLE", "source": src}
        side = 1 if pos["direction"] == "LONG" else -1
        hit = px <= pos["stop"] if side == 1 else px >= pos["stop"]
        if not hit:
            return False, None, {"source": src, "trigger_price": px}
        q = self.quote(pos["symbol"], t)
        base = (float(q["bid"]) if side == 1 else float(q["ask"])) if q else px
        slip = (self.costs or {}).get("stop_slippage_bps", 0.0) / 10000
        fill = base * (1 - side * slip)
        return True, fill, {"source": src, "trigger_price": px, "executable_ref": base, "slippage_bps": slip * 10000,
                            "gap_vs_stop_pct": side * (fill - pos["stop"]) / pos["stop"] * 100}

    # ------------------------------------------------------------- admin
    def manual_reset(self, reviewer: str, note: str, t: int) -> list[dict]:
        if not self.r.manual_reset_enabled:
            return []
        if self.dd_lock is None or not reviewer:
            return []
        eq, _ = self.equity(t)
        if eq is None:
            return []
        prev = self.dd_lock
        self.dd_lock = None
        self.peak = eq                                   # re-baseline after an explicit review
        self.risk_mode = "NORMAL"
        out = self._emit("account_event", {"record_id": sha("reset", self.run_id, t, reviewer), "symbol": None,
                                           "at_ms": t, "kind": "MANUAL_DRAWDOWN_RESET", "reviewer": reviewer,
                                           "note": note, "previous_lock": prev, "new_peak": eq})
        return out + self._state_record(t, "MANUAL_DRAWDOWN_RESET")

    def cash_flow(self, amount: float, t: int, note: str) -> list[dict]:
        """Deposits (+) / withdrawals (-) are not PnL: equity, peak and day start move together."""
        self.flows += amount
        if self.peak is not None:
            self.peak += amount
        if self.day_start is not None:
            self.day_start += amount
        out = self._emit("account_event", {"record_id": sha("flow", self.run_id, t, amount, note), "symbol": None,
                                           "at_ms": t, "kind": "DEPOSIT" if amount > 0 else "WITHDRAWAL",
                                           "amount_usdt": amount, "note": note,
                                           "performance_adjustment": "peak and day-start equity adjusted by the same amount"})
        return out + self._state_record(t, "CASH_FLOW")

    # -------------------------------------------------------------- view
    def guards_view(self, t) -> dict:
        from .guards import LABEL_ALL
        info = {k: v for k, v in self.guards_info.items() if k != "file_mtime_ns"}
        return {**self.guards.view(t), "labels": LABEL_ALL, "info": info, "sync": self.guards_sync(t),
                "revision": self.guards_info.get("updated_at_ms"),
                "note": "yalnızca YENİ girişi durdurur; stop, çıkış, açık pozisyon ve kill-switch etkilenmez"}

    def guards_sync(self, t=None) -> dict:
        """ADIM4: saved record (data/entry_guards.json) vs the settings the Risk Manager enforces right now.
        IN_SYNC / CONFIG_ONLY (no file: config.yaml) / FILE_UNREADABLE / FILE_CHANGED_EXTERNALLY / RUNTIME_DIFFERS.
        Read-only: nothing is applied from here (the operator reloads or saves on the Risk page)."""
        from . import guards as G
        run = dict(self.guards.s)
        if not self.guards_path:
            return {"state": "CONFIG_ONLY", "in_sync": True, "diff": [], "note": "ayar dosyası yolu yok (config.yaml)"}
        mt = G.file_mtime_ns(self.guards_path)
        if mt is None:
            want, state = dict(self._guards_cfg), "CONFIG_ONLY"
        else:
            fs, ferr = G.read_file(self.guards_path)
            if fs is None:
                return {"state": "FILE_UNREADABLE", "in_sync": False, "diff": [], "error": ferr,
                        "note": "kayıt okunamadı: çalışan ayarlar son geçerli ayarlardır"}
            want = {**self._guards_cfg, **fs}
            state = "IN_SYNC"
        diff = [{"key": k, "runtime": run.get(k), "saved": want.get(k)} for k in G.DEFAULTS if run.get(k) != want.get(k)]
        if diff:
            state = "FILE_CHANGED_EXTERNALLY" if mt != self.guards_info.get("file_mtime_ns") else "RUNTIME_DIFFERS"
        return {"state": state, "in_sync": not diff, "diff": diff,
                "saved_updated_at_ms": G.file_meta(self.guards_path).get("updated_at_ms") if mt is not None else None}

    def guards_post(self, body, t, by=None) -> tuple[int, dict, list[dict]]:
        """Risk sayfası → Giriş korumaları: validated, written to data/entry_guards.json FIRST, then applied.
        Affects new entries only; nothing else changes."""
        import json
        import os
        from . import guards as G
        if not isinstance(body, dict) or body.get("confirm") is not True:
            return 400, {"error": "confirm: true gerekli"}, []
        if body.get("reload") is True:
            return self._guards_reload(t, by)
        # ADIM4: lost-update guard - a form opened on another device (phone / laptop) cannot silently overwrite a newer
        # save; old clients that send no revision keep working
        # T04 B3: a record changed outside the app (or unreadable) is never overwritten blindly - load it first
        if self.guards_path:
            sy = self.guards_sync(t)
            if sy.get("state") in ("FILE_CHANGED_EXTERNALLY", "FILE_UNREADABLE"):
                return 409, {"error": "Kayıt dosyası dışarıdan değişmiş veya okunamıyor; önce Kayıttan yükle "
                                      "(hiçbir şey değişmedi)", "sync_state": sy.get("state"),
                             "revision": self.guards_info.get("updated_at_ms")}, []
        file_rev = G.file_meta(self.guards_path).get("updated_at_ms") if self.guards_path else None
        if "base_revision" in body and (body.get("base_revision") != self.guards_info.get("updated_at_ms") or
                                        (file_rev is not None and body.get("base_revision") != file_rev)):
            return 409, {"error": "Giriş koruması ayarları bu form açıldıktan sonra değişti; sayfayı yenileyip tekrar "
                                  "deneyin (hiçbir şey değişmedi)", "revision": self.guards_info.get("updated_at_ms")}, []
        new = dict(self.guards.s)
        for k in G.DEFAULTS:
            if k in body:
                new[k] = body[k]
        errs = G.validate(new)
        if errs:
            return 400, {"error": "; ".join(errs), "errors": errs}, []
        old = dict(self.guards.s)
        if self.guards_path:
            try:
                tmp = self.guards_path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump({"settings": new, "updated_at_ms": t, "by": by}, fh, ensure_ascii=False, indent=1)
                os.replace(tmp, self.guards_path)
            except OSError as e:
                return 500, {"error": f"ayar dosyası yazılamadı, hiçbir şey değişmedi: {type(e).__name__}"}, []
            back, berr = G.read_file(self.guards_path)              # ADIM4: the record is read back before it is used
            if back is None or any(back.get(k) != new.get(k) for k in G.DEFAULTS):
                return 500, {"error": "ayar dosyası geri okunamadı / farklı: çalışan ayarlar değişmedi",
                             "detail": berr}, []
        self.guards.apply(new)
        self.guards_info.update({"source": "data/entry_guards.json (Risk sayfası)", "updated_at_ms": t, "by": by,
                                 "load_error": None, "file_mtime_ns": G.file_mtime_ns(self.guards_path)})
        rec = {"kind": "ENTRY_GUARDS_CHANGED", "at_ms": t, "by": by, "before": old, "after": new,
               "note": "giriş korumaları değişti (yalnızca yeni girişler)"}
        return 200, {"ok": True, "entry_guards": self.guards_view(t), "record": rec}, [rec]

    def _guards_reload(self, t, by) -> tuple[int, dict, list[dict]]:
        """Operator: apply the SAVED record (data/entry_guards.json) to the running Risk Manager.  An unreadable or
        missing file changes nothing."""
        from . import guards as G
        fs, ferr = G.read_file(self.guards_path)
        if fs is None:
            return 400, {"error": "kayıtlı ayar dosyası yok veya okunamadı; çalışan ayarlar değişmedi",
                         "detail": ferr}, []
        old = dict(self.guards.s)
        new = {**self._guards_cfg, **fs}
        self.guards.apply(new)
        meta = G.file_meta(self.guards_path)
        self.guards_info.update({"source": "data/entry_guards.json (Risk sayfası)", "load_error": None,
                                 "updated_at_ms": meta.get("updated_at_ms"), "by": meta.get("by"),
                                 "file_mtime_ns": G.file_mtime_ns(self.guards_path)})
        rec = {"kind": "ENTRY_GUARDS_RELOADED", "at_ms": t, "by": by, "before": old, "after": dict(self.guards.s),
               "note": "giriş korumaları kayıttan yeniden yüklendi (yalnızca yeni girişler)"}
        return 200, {"ok": True, "entry_guards": self.guards_view(t), "record": rec}, [rec]

    def seed_guards(self, closes) -> int:
        """Start-up: the guard learns the closed bot trades of the last 2 days from the trade ledger, so a restart
        does not forget today's stops.  closes: (symbol, close_ms, why, net) in close order."""
        n = 0
        for row in closes:
            sym, t, why, net = row[:4]
            ex = row[4] if len(row) > 4 and isinstance(row[4], dict) else {}
            self.guards.on_close(sym, t, why, net, strategy=ex.get("strategy_id"), key=ex.get("signal_id"),
                                 risk_usdt=ex.get("risk_usdt"))
            n += 1
        return n

    def view(self, t, with_records=True) -> dict:
        eq, comp = self.equity(t)
        res = self.reserved()
        lim = self.limits()
        v = {"now_ms": t, "istanbul_day": self._day(t), "config_ok": not self.problems,
             "config_problems": self.problems, "risk_mode": self.risk_mode, "limits": lim,
             "equity": eq, "equity_components": comp, "peak_equity": self.peak, "day_start_equity": self.day_start,
             "drawdown_pct": self.drawdown_pct(eq), "daily_loss_pct": self.daily_loss_pct(eq),
             "locks": {"drawdown_lock": self.dd_lock,
                       "daily_lock": self.daily_lock_day == self._day(t) if self.daily_lock_day else False},
             "state": ("HALT_NEW_ENTRIES" if self.problems or self.dd_lock or self.daily_lock_day == self._day(t)
                       else self.risk_mode),
             "reserved": {"open_risk_usdt": sum(p["reserved_risk"] for p in self.positions.values()),
                          "pending_risk_usdt": sum(x["reserved_risk"] for x in self.pending.values()),
                          "total_risk_usdt": res["risk"],
                          "total_risk_pct": res["risk"] / eq * 100 if eq else None,
                          "gross_notional_usdt": res["notional"], "slots_used": res["slots"]},
             "positions": self.positions, "pending": self.pending, "costs": self.costs, "cost_source": self.cost_source,
             "entry_guards": self.guards_view(t),
             "stop_trigger": self.r.stop_trigger, "valuation_price": self.r.valuation_price,
             "liquidation_brackets_source": self.r.liquidation.brackets_source,
             "liquidation_brackets_configured": sorted(ns(self.r.liquidation.brackets)),
             "storage_failed": self.storage_failed}
        if with_records:
            v["last_decision"] = self.last_decision
        return v


def _deep(o):
    if hasattr(o, "__dict__"):
        return {k: _deep(v) for k, v in vars(o).items()}
    if isinstance(o, list):
        return [_deep(x) for x in o]
    return o
