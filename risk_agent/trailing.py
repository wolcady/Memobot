"""Common trailing stop policy (Risk Yöneticisi) - the SAME rule for BINANCE DEMO and the backtest.

Only the execution adapter that applies a new stop level differs per mode (execution_agent/stop_adapters.py).
Nothing here sends an order or touches an exchange.

Rule (trailing-2, user spec "MASRAFLAR DAHİL BAŞABAŞ KORUMASI" + "DAHA SIKI TRAILING KURALI"):
  * frozen at the open: actual average entry, actual quantity, initial stop;  1R = |entry - initial stop|.
    No initial stop (or R <= 0) -> ERROR_NO_INITIAL_STOP, the stop never moves.
  * MFE = best favourable MARK price since the open (LONG highest / SHORT lowest), persisted with the position
    (restart keeps it; if it cannot be recovered the tracking restarts and this is shown - never invented).
  * break-even: net unrealised PnL = gross - realised entry commission - estimated exit commission - slippage
    estimate + accrued funding.  When it is > 0 the stop moves to the cost-adjusted break-even price (which is
    not the entry price).  A non-USDT commission / unknown funding is never treated as zero: break-even is then
    INCOMPLETE and not applied.
  * ATR trailing once MFE >= activation_r (0.5) R:  LONG best - atr_mult (0.75) x ATR(14), SHORT best + ...;
    ATR of the strategy's signal time frame, closed candles only.  A candidate worse than break-even keeps BE.
  * the stop only tightens (LONG up / SHORT down), never below the initial Risk stop, needs >= 1 tick
    improvement after protective tick rounding, and is not placed if the mark would trigger it at once (the
    existing protective stop stays; re-evaluated at the next price update).
  * BINANCE DEMO: evaluated on each demo mark-price update; BACKTEST: at each CLOSED 15m bar (close as the mark
    stand-in, high/low for the extreme) and applied from the next bar - never inside the bar it came from.
  * 0.5R / 0.75 x ATR are starting settings, not an optimum and no profit claim; never auto-optimised.
"""
from __future__ import annotations

import copy
import json
import math
import os
import threading
import time
from collections import deque

from strategy_agent.suite.ind import ATR
from strategy_agent.suite.tf import TF_MS

IV = 900_000
VERSION = "trailing-2.0"
ACTIVATION_CHOICES = (0.5, 0.75, 1.0)            # backtest comparison grid (spec)
MULT_CHOICES = (0.75, 1.0, 1.25, 1.5)
PRICE_SOURCE = "EXCHANGE_MARK_PRICE"
PRICE_SOURCE_TR = ("Binance Demo mark fiyatı (stop emrinin tetiklendiği fiyat); backtestte kapanmış 15 dk mumların "
                   "en yüksek / en düşük değeri")
GENERAL_FIELDS = {
    "enabled": "Takip eden stop (genel)",
    "activation_r": "Etkinleşme (R, pozisyon lehine)",
    "atr_mult": "Takip mesafesi (ATR katsayısı)",
    "atr_period": "ATR periyodu",
    "management_interval": "Stop güncelleme aralığı",
}
DEFAULTS = {"enabled": True, "activation_r": 0.5, "atr_mult": 0.75, "atr_period": 14, "management_interval": "15m"}
STRATEGY_MODES = ("DEFAULT", "OFF", "CUSTOM")

# ---- OPT-003 C2-C6: optional stages.  Every default reproduces trailing-2 exactly (NET_PROFIT break-even, ATR
# trailing, no profit lock, no partial take profit, 1-tick improvement, no minimum interval).
EXT_FIELDS = {
    "breakeven_trigger_type": "Başabaş tetik türü (NET_PROFIT / R / PERCENT / ATR)",
    "breakeven_trigger_r": "Başabaş tetiği (R)",
    "breakeven_trigger_pct": "Başabaş tetiği (%)",
    "breakeven_trigger_atr": "Başabaş tetiği (ATR katı)",
    "breakeven_buffer_bps": "Başabaş tamponu (bps, maliyet dahil seviyenin ötesine)",
    "profit_lock_enabled": "Kademeli kâr kilitleme",
    "profit_lock_levels": "Kademeler [[etkinleşme R, kilitlenen R | null=maliyet dahil başabaş], ...]",
    "trailing_method": "Takip yöntemi (ATR_TRAILING / PERCENT_TRAILING / R_MULTIPLE_TRAILING)",
    "trailing_distance_pct": "Yüzde takip mesafesi (%)",
    "trailing_r_distance": "R cinsinden takip mesafesi",
    "minimum_stop_update_ticks": "En az stop iyileşmesi (tick)",
    "minimum_stop_update_interval_ms": "İki stop güncellemesi arası en az süre (ms)",
    "partial_tp_enabled": "Kısmi kâr alma",
    "partial_tp_trigger_r": "Kısmi kâr tetiği (R)",
    "partial_tp_close_pct": "Kısmi kapanış oranı (%)",
    # OPT-003.1 K1-K3 (only read when the matching trailing_method is chosen)
    "chandelier_lookback": "Chandelier: en yüksek/en düşük için kapanmış bar sayısı",
    "chandelier_atr_mult": "Chandelier: ATR katı",
    "swing_left": "Swing: pivot sol bar sayısı",
    "swing_right": "Swing: pivot sağ (onay) bar sayısı",
    "swing_buffer_atr": "Swing: pivotun ötesine ATR tamponu",
    "statvol_mult": "İstatistiksel vol: σ katı",
    "statvol_horizon_bars": "İstatistiksel vol: ufuk (bar)",
    "statvol_min_pct": "İstatistiksel vol: en az mesafe (%)",
    "statvol_max_pct": "İstatistiksel vol: en çok mesafe (%)",
}
EXT_DEFAULTS = {"breakeven_trigger_type": "NET_PROFIT", "breakeven_trigger_r": 0.5, "breakeven_trigger_pct": 0.5,
                "breakeven_trigger_atr": 1.0, "breakeven_buffer_bps": 0.0, "profit_lock_enabled": False,
                "profit_lock_levels": [[0.5, None], [1.0, 0.25], [1.5, 0.75], [2.0, 1.25]],
                "trailing_method": "ATR_TRAILING", "trailing_distance_pct": 1.0, "trailing_r_distance": 1.0,
                "minimum_stop_update_ticks": 1, "minimum_stop_update_interval_ms": 0,
                "partial_tp_enabled": False, "partial_tp_trigger_r": 1.0, "partial_tp_close_pct": 50.0,
                "chandelier_lookback": 22, "chandelier_atr_mult": 3.0, "swing_left": 2, "swing_right": 2,
                "swing_buffer_atr": 0.2, "statvol_mult": 2.0, "statvol_horizon_bars": 4, "statvol_min_pct": 0.2,
                "statvol_max_pct": 10.0}
BAR_METHODS = ("CHANDELIER_TRAILING", "SWING_STRUCTURE_TRAILING", "STATISTICAL_VOLATILITY_TRAILING")
TRAIL_METHODS = ("ATR_TRAILING", "PERCENT_TRAILING", "R_MULTIPLE_TRAILING") + BAR_METHODS
NOT_IMPLEMENTED_METHODS = ()
BE_TYPES = ("NET_PROFIT", "R", "PERCENT", "ATR")


def validate_ext(o: dict) -> list[str]:
    e = []
    g = {**EXT_DEFAULTS, **{k: v for k, v in o.items() if k in EXT_FIELDS}}
    if g["breakeven_trigger_type"] not in BE_TYPES:
        e.append(f"breakeven_trigger_type {list(BE_TYPES)} içinden olmalı")
    for k, lo, hi in (("breakeven_trigger_r", 0.05, 5), ("breakeven_trigger_pct", 0.01, 50),
                      ("breakeven_trigger_atr", 0.1, 10), ("breakeven_buffer_bps", 0, 500),
                      ("trailing_distance_pct", 0.05, 50), ("trailing_r_distance", 0.1, 10),
                      ("minimum_stop_update_ticks", 1, 1000), ("minimum_stop_update_interval_ms", 0, 3_600_000),
                      ("partial_tp_trigger_r", 0.1, 20), ("partial_tp_close_pct", 1, 99),
                      ("chandelier_lookback", 2, 200), ("chandelier_atr_mult", 0.1, 10), ("swing_left", 1, 10),
                      ("swing_right", 1, 10), ("swing_buffer_atr", 0, 5), ("statvol_mult", 0.5, 10),
                      ("statvol_horizon_bars", 1, 96), ("statvol_min_pct", 0.05, 20), ("statvol_max_pct", 0.1, 50)):
        if not _num(g[k], lo, hi, integer=k in ("minimum_stop_update_ticks", "minimum_stop_update_interval_ms",
                                                 "chandelier_lookback", "swing_left", "swing_right",
                                                 "statvol_horizon_bars")):
            e.append(f"{k} {lo}–{hi} arasında olmalı")
    for k in ("profit_lock_enabled", "partial_tp_enabled"):
        if not isinstance(g[k], bool):
            e.append(f"{k} true/false olmalı")
    if _num(g["statvol_min_pct"], 0.05, 20) and _num(g["statvol_max_pct"], 0.1, 50) and \
            g["statvol_min_pct"] >= g["statvol_max_pct"]:
        e.append("statvol_min_pct < statvol_max_pct olmalı")
    if g["trailing_method"] not in TRAIL_METHODS:
        e.append(f"trailing_method {list(TRAIL_METHODS)} içinden olmalı")
    lv = g["profit_lock_levels"]
    if not isinstance(lv, list) or not lv or len(lv) > 10:
        e.append("profit_lock_levels 1–10 kademelik liste olmalı")
    else:
        prev = 0.0
        for x in lv:
            if not (isinstance(x, list) and len(x) == 2 and _num(x[0], 0.05, 20) and
                    (x[1] is None or (_num(x[1], -1, 20) and x[1] < x[0]))):
                e.append("her kademe [etkinleşme R, kilitlenen R < etkinleşme | null] olmalı")
                break
            if x[0] <= prev:
                e.append("kademeler artan etkinleşme sırasıyla yazılmalı")
                break
            prev = x[0]
    return e



def _num(v, lo, hi, integer=False):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return False
    if integer and int(v) != v:
        return False
    return lo <= v <= hi


def validate_general(g: dict) -> list[str]:
    e = []
    if not isinstance(g.get("enabled"), bool):
        e.append("enabled true/false olmalı")
    if not _num(g.get("activation_r"), 0.1, 5.0):
        e.append("activation_r 0,1–5 arasında olmalı")
    if not _num(g.get("atr_mult"), 0.1, 10.0):
        e.append("atr_mult 0,1–10 arasında olmalı")
    if not _num(g.get("atr_period"), 2, 100, integer=True):
        e.append("atr_period 2–100 arasında tam sayı olmalı")
    if g.get("management_interval") != "15m":
        e.append("management_interval: yalnızca 15m destekleniyor (ATR kapanmış mumlarla; Binance Demo stopu her mark "
                 "güncellemesinde, backtest her kapanmış 15 dk mumda değerlendirir)")
    extra = set(g) - set(GENERAL_FIELDS) - set(EXT_FIELDS)
    if extra:
        e.append(f"bilinmeyen alan: {sorted(extra)}")
    return e + validate_ext(g)


def validate_strategy(o: dict) -> list[str]:
    e = []
    if o.get("mode") not in STRATEGY_MODES:
        e.append(f"mode {list(STRATEGY_MODES)} içinden olmalı")
    if o.get("mode") == "CUSTOM":
        if not _num(o.get("activation_r"), 0.1, 5.0):
            e.append("activation_r 0,1–5 arasında olmalı")
        if not _num(o.get("atr_mult"), 0.1, 10.0):
            e.append("atr_mult 0,1–10 arasında olmalı")
    if o.get("atr_timeframe") is not None and o["atr_timeframe"] not in TF_MS:
        e.append(f"atr_timeframe {list(TF_MS)} içinden olmalı (boş = stratejinin mum aralığı)")
    extra = set(o) - {"mode", "activation_r", "atr_mult", "atr_timeframe"} - set(EXT_FIELDS)
    if extra:
        e.append(f"bilinmeyen alan: {sorted(extra)}")
    if set(o) & set(EXT_FIELDS):
        e += validate_ext(o)
    return e


class TrailingSettings:
    """General + per-strategy trailing settings.  Defaults from config.yaml (risk.trailing_stop); the UI
    stores changes with a version in data/trailing_stop.json (atomic write).  Every strategy without an
    override uses the general setting (DEFAULT) - so all 10 strategies trail by default.
    A change applies to positions opened AFTER it: an open position keeps the parameters it started with."""

    def __init__(self, defaults: dict | None = None, path: str | None = None):
        self.path = path
        self._lock = threading.Lock()
        self.general = {**DEFAULTS, **{k: v for k, v in (defaults or {}).items() if k in GENERAL_FIELDS or k in EXT_FIELDS}}
        self.strategies: dict[str, dict] = {}
        self.version, self.updated_at_ms, self.load_error = 1, None, None
        self.migration_note = None
        self.default_problems = validate_general(self.general)
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as fh:
                    raw = json.load(fh)
                g = {**self.general, **{k: v for k, v in (raw.get("general") or {}).items() if k in GENERAL_FIELDS or k in EXT_FIELDS}}
                errs = validate_general(g)
                st = raw.get("strategies") or {}
                for sid, o in st.items():
                    errs += [f"{sid}: {x}" for x in validate_strategy(o)]
                if errs:
                    self.load_error = "kayıtlı takip stopu ayarı geçersiz: " + "; ".join(errs)
                else:
                    self.general, self.strategies = g, {k: dict(v) for k, v in st.items()}
                    self.version = int(raw.get("version", 1))
                    self.updated_at_ms = raw.get("updated_at_ms")
                    # trailing-1 saved the old default 1.0 x ATR; the trailing-2 rule starts at 0.75 x ATR (user spec).
                    # Only the untouched old default is moved; any other saved value is the user's choice and is kept.
                    if raw.get("policy") != VERSION and self.general.get("atr_mult") == 1.0:
                        self.general["atr_mult"] = DEFAULTS["atr_mult"]
                        self.migration_note = ("trailing-2 kuralı: kayıtlı eski varsayılan 1,0×ATR → 0,75×ATR "
                                               "(başlangıç ayarı; arayüzden değiştirilebilir)")
            except (OSError, ValueError) as ex:
                self.load_error = f"takip stopu ayar dosyası okunamadı: {ex}"

    @classmethod
    def from_snapshot(cls, snap: dict) -> "TrailingSettings":
        """Frozen copy (backtest runs): exactly the settings recorded in the run snapshot."""
        s = cls(snap.get("general"))
        s.strategies = copy.deepcopy(snap.get("strategies") or {})
        s.version = snap.get("version", 1)
        return s

    def problems(self) -> list[str]:
        return validate_general(self.general) + ([self.load_error] if self.load_error else [])

    def snapshot(self) -> dict:
        with self._lock:
            return {"version": self.version, "general": copy.deepcopy(self.general),
                    "strategies": copy.deepcopy(self.strategies)}

    def effective(self, sid: str | None, strategy_tf: str | None, snap: dict | None = None) -> dict:
        """Resolved parameters for one strategy (what a new position will freeze)."""
        s = snap or self.snapshot()
        g = s["general"]
        o = (s["strategies"] or {}).get(sid) or {"mode": "DEFAULT"}
        tf = o.get("atr_timeframe") or strategy_tf
        tf_src = "strateji ayarı (özel ATR aralığı)" if o.get("atr_timeframe") else \
            ("stratejinin mum aralığı" if strategy_tf else None)
        if tf not in TF_MS:
            tf, tf_src = "15m", ("Strateji 11 1 dk veriyle karar verir; ortak takip stopu 15m kapanışlarla yönetilir"
                                 if strategy_tf == "1m" else "strateji ayarı bulunamadı: varsayılan 15m")
        enabled = bool(g["enabled"]) and o.get("mode") != "OFF"
        custom = o.get("mode") == "CUSTOM"
        return {"enabled": enabled, "source": "STRATEGY_OFF" if o.get("mode") == "OFF" else
                ("GENERAL_OFF" if not g["enabled"] else ("STRATEGY_CUSTOM" if custom else "GENERAL")),
                "activation_r": float(o["activation_r"] if custom else g["activation_r"]),
                "atr_mult": float(o["atr_mult"] if custom else g["atr_mult"]),
                "atr_period": int(g["atr_period"]), "atr_timeframe": tf, "atr_timeframe_source": tf_src,
                "management_interval": g["management_interval"], "price_source": PRICE_SOURCE,
                "settings_version": s["version"], "policy_version": VERSION,
                **{k: copy.deepcopy(o[k] if custom and k in o else g.get(k, EXT_DEFAULTS[k])) for k in EXT_FIELDS}}

    def update(self, general: dict | None = None, strategies: dict | None = None):
        if general is not None and not isinstance(general, dict):
            return False, ["general bir nesne olmalı"], None
        if strategies is not None and not isinstance(strategies, dict):
            return False, ["strategies bir nesne olmalı"], None
        with self._lock:
            g = {**self.general, **(general or {})}
            st = copy.deepcopy(self.strategies)
            for sid, o in (strategies or {}).items():
                if o is None or (isinstance(o, dict) and o.get("mode") == "DEFAULT" and len(o) == 1):
                    st.pop(sid, None)
                else:
                    st[sid] = dict(o)
            errs = validate_general(g)
            for sid, o in st.items():
                errs += [f"{sid}: {x}" for x in validate_strategy(o)]
            if errs:
                return False, errs, None
            self.general, self.strategies = g, st
            self.version += 1
            self.updated_at_ms = int(time.time() * 1000)
            self.load_error = None
            if self.path:
                tmp = self.path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as fh:
                    json.dump({"version": self.version, "policy": VERSION, "updated_at_ms": self.updated_at_ms, "general": g,
                               "strategies": st}, fh, ensure_ascii=False, indent=1)
                os.replace(tmp, self.path)
        return True, [], self.snapshot()


# ------------------------------------------------------------------ ATR from closed 15m candles
def atr_value(bars15, tf: str, period: int, upto_close_ms: int):
    """ATR(period, Wilder/RMA - same indicator as the strategies) on `tf`, from closed 15m bars
    [(open_ms, h, l, c)] ascending.  Only complete UTC buckets that closed at or before
    `upto_close_ms` are used (no future data, no synthesised bar).  -> (value, info) or (None, reason)."""
    tfm = TF_MS[tf]
    need = tfm // IV
    buckets: dict[int, list] = {}
    for o, h, l, c in bars15:
        b = o - o % tfm
        if b + tfm > upto_close_ms:
            continue
        buckets.setdefault(b, []).append((o, h, l, c))
    xs = []
    for b in sorted(buckets):
        sub = buckets[b]
        if len(sub) != need:
            xs = []                                 # gap in the 15m data: restart (never bridged)
            continue
        sub.sort()
        xs.append((b, max(x[1] for x in sub), min(x[2] for x in sub), sub[-1][3]))
    if len(xs) < period + 1:
        return None, f"ATR_INSUFFICIENT_HISTORY:{len(xs)}<{period + 1} ({tf})"
    a = ATR(period)
    v = None
    for _, h, l, c in xs:
        v = a.update(h, l, c)
    if v is None or not math.isfinite(v) or v <= 0:
        return None, "ATR_UNAVAILABLE"
    # "bars": the same complete closed tf bars (OPT-003.1 K1-K3 chandelier / swing / statistical volatility read
    # them); the caller removes them before the info is stored in the trailing state
    return v, {"timeframe": tf, "period": period, "tf_bar_open_ms": xs[-1][0], "bars_used": len(xs), "bars": xs[-300:]}


# ------------------------------------------------------------------ cost-aware break-even
def net_upnl(side, entry, qty, mark, entry_fee, funding, fee_rate, slip):
    """Net unrealised PnL if the position were closed at `mark` now: gross - REALISED entry commission
    - estimated exit commission - estimated exit slippage + funding received (negative = paid)."""
    return side * qty * (mark - entry) - entry_fee - (fee_rate + slip) * qty * mark + funding


def breakeven_level(side, entry, qty, entry_fee, funding, fee_rate, slip):
    """Price P where net_upnl(P) == 0 (exact inverse of net_upnl).  Not necessarily the entry price."""
    k = fee_rate + slip
    adj = (entry_fee - funding) / qty
    return (entry + adj) / (1 - k) if side == 1 else (entry - adj) / (1 + k)


def cost_inputs(entry_fee, entry_fee_status, funding, funding_status, fee_rate, slip, fee_rate_source=None) -> dict:
    """Validated cost inputs.  A missing / non-USDT commission or unknown funding is NEVER read as zero:
    the break-even level is then reported INCOMPLETE and break-even protection is not applied."""
    miss = []
    if entry_fee is None or entry_fee_status != "OK":
        miss.append(f"ENTRY_COMMISSION_{entry_fee_status or 'UNKNOWN'}")
    if funding is None or funding_status != "OK":
        miss.append(f"FUNDING_{funding_status or 'UNKNOWN'}")
    if fee_rate is None:
        miss.append("EXIT_FEE_RATE_UNKNOWN")
    if slip is None:
        miss.append("SLIPPAGE_ESTIMATE_UNKNOWN")
    return {"entry_fee": entry_fee, "funding": funding, "fee_rate": fee_rate, "slip": slip, "missing": miss,
            "fee_rate_source": fee_rate_source}


def breakeven_view(st) -> dict:
    """Pure display/report mapping of a trailing state (or decision) dict: a runtime 'INCOMPLETE:<reasons>'
    break-even status is shown as UNRATED + reasons (never as 0).  Runtime status strings are unchanged."""
    s = (st or {}).get("breakeven_status")
    if s is None:
        return {"status": "UNRATED", "reasons": ["BREAKEVEN_STATUS_UNKNOWN"]}
    if isinstance(s, str) and s.startswith("INCOMPLETE"):
        rs = [r for r in s.partition(":")[2].split(",") if r]
        return {"status": "UNRATED", "reasons": rs or ["INCOMPLETE"]}
    return {"status": s, "reasons": []}


def _round(level, tick, side):
    """Protective rounding to the price step: LONG up, SHORT down (never looser than the computed level)."""
    from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
    t = Decimal(str(tick))
    q = (Decimal(str(level)) / t).to_integral_value(rounding=ROUND_CEILING if side == 1 else ROUND_FLOOR)
    return float(q * t)


def _bar_method(method, x, side, best, atr, bars):
    """OPT-003.1 K1-K3 candidate from CLOSED bars of the strategy time frame [(open_ms, h, l, c)] (the same complete
    buckets the ATR uses; nothing from the bar still forming).  -> (candidate | None, reason / status)."""
    from risk_agent import trail_methods as TM
    sd = "LONG" if side == 1 else "SHORT"
    bars = list(bars or [])
    hs, ls, cs = [b[1] for b in bars], [b[2] for b in bars], [b[3] for b in bars]
    if method == "CHANDELIER_TRAILING":
        n = int(x["chandelier_lookback"])
        if atr is None:
            return None, "ACTIVE_ATR_UNAVAILABLE"
        c = TM.chandelier(sd, hs, ls, atr, n, float(x["chandelier_atr_mult"]))
        return (c, f"chandelier: {'en yüksek' if side == 1 else 'en düşük'}({n}) {'−' if side == 1 else '+'} "
                   f"{x['chandelier_atr_mult']}×ATR") if c is not None else (None, "CHANDELIER_INSUFFICIENT_BARS")
    if method == "SWING_STRUCTURE_TRAILING":
        if atr is None:
            return None, "ACTIVE_ATR_UNAVAILABLE"
        c = TM.swing_structure(sd, hs, ls, atr, int(x["swing_left"]), int(x["swing_right"]), float(x["swing_buffer_atr"]))
        return (c, f"son onaylı swing {'dibi' if side == 1 else 'tepesi'} {'−' if side == 1 else '+'} "
                   f"{x['swing_buffer_atr']}×ATR") if c is not None else (None, "SWING_NO_CONFIRMED_PIVOT")
    # STATISTICAL_VOLATILITY: EWMA (lambda 0.94, SM14) per-bar sigma of log returns x sqrt(horizon)
    if len(cs) < 31:
        return None, "STATVOL_INSUFFICIENT_BARS"
    r = [math.log(cs[i] / cs[i - 1]) for i in range(1, len(cs)) if cs[i] > 0 and cs[i - 1] > 0]
    if len(r) < 30:
        return None, "STATVOL_INSUFFICIENT_BARS"
    var = sum(v * v for v in r[:20]) / 20
    for v in r[20:]:
        var = 0.94 * var + 0.06 * v * v
    sig_h = math.sqrt(var) * math.sqrt(int(x["statvol_horizon_bars"]))
    o = TM.statistical_volatility(sd, best, sig_h, float(x["statvol_mult"]), best * float(x["statvol_min_pct"]) / 100,
                                  best * float(x["statvol_max_pct"]) / 100)
    if o["candidate"] is None:
        return None, "STATVOL_NO_FORECAST"
    return o["candidate"], (f"en iyi mark {'−' if side == 1 else '+'} {x['statvol_mult']}×σ(EWMA, "
                            f"{x['statvol_horizon_bars']} bar) = {o['distance']:.8g}")


def decide(p: dict, side: int, entry: float, qty: float, initial_stop: float, current_stop: float, mark: float,
           best: float, atr, tick, costs: dict, bars=None) -> dict:
    """THE common rule (Binance Demo and backtest call exactly this).  Pure.

      1R      = |actual average entry - initial stop|
      MFE     = best favourable price since the open (LONG highest / SHORT lowest), in R
      BE      = cost-adjusted break-even (realised entry commission, estimated exit commission + slippage,
                accrued funding).  Eligible only while net unrealised PnL at `mark` > 0 and the cost data is complete.
      ATR     = once MFE >= activation_r: best -/+ atr_mult x ATR(period) of the strategy's time frame (closed bars);
                a candidate worse than an eligible BE is lifted to BE.
      target  = most protective of {BE, ATR}; rounded protectively to the tick; must improve the current stop by at
                least one tick (never loosened, never below the initial Risk stop) and must not trigger at once
                (LONG: <= mark - tick, SHORT: >= mark + tick) - otherwise the existing stop stays and the rule is
                evaluated again at the next price update."""
    out = {"r_value": None, "mfe_r": None, "net_upnl": None, "breakeven": None, "breakeven_status": None,
           "activated": False, "atr_candidate": None, "candidate": None, "kind": None, "rule": None,
           "proposal": None, "status": None, "fee_rate_source": (costs or {}).get("fee_rate_source"),
           "slip": (costs or {}).get("slip"), "entry_fee": (costs or {}).get("entry_fee"),
           "funding": (costs or {}).get("funding")}
    r = abs(float(entry) - float(initial_stop))
    if r <= 0:
        out["status"] = "ERROR_NO_INITIAL_STOP"
        return out
    out["r_value"] = r
    fav = (best - entry) if side == 1 else (entry - best)
    out["mfe_r"] = fav / r
    out["activated"] = fav >= p["activation_r"] * r - 1e-12
    x = {k: p.get(k, v) for k, v in EXT_DEFAULTS.items()}             # OPT-003 options (old states: defaults)
    be_ok = False
    be_type = x["breakeven_trigger_type"]
    if costs.get("missing"):
        out["breakeven_status"] = "INCOMPLETE:" + ",".join(costs["missing"])
    else:
        be = breakeven_level(side, entry, qty, costs["entry_fee"], costs["funding"], costs["fee_rate"], costs["slip"])
        if x["breakeven_buffer_bps"]:
            be += side * entry * float(x["breakeven_buffer_bps"]) / 10000.0
        net = net_upnl(side, entry, qty, mark, costs["entry_fee"], costs["funding"], costs["fee_rate"], costs["slip"])
        out.update(breakeven=be, net_upnl=net)
        if be_type == "NET_PROFIT":
            be_ok = net > 0
        elif be_type == "R":
            be_ok = fav >= float(x["breakeven_trigger_r"]) * r - 1e-12
        elif be_type == "PERCENT":
            be_ok = fav >= float(x["breakeven_trigger_pct"]) / 100.0 * entry - 1e-12
        else:                                                         # ATR
            be_ok = atr is not None and fav >= float(x["breakeven_trigger_atr"]) * atr - 1e-12
        out["breakeven_status"] = "ELIGIBLE" if be_ok else ("WAITING_NET_PROFIT" if be_type == "NET_PROFIT"
                                                             else f"WAITING_{be_type}_TRIGGER")
    cands = []
    if be_ok:
        cands.append(("BREAKEVEN", out["breakeven"], "net gerçekleşmemiş PnL (masraflar sonrası) > 0 → stop masraf ayarlı "
                                                     "başabaşa" if be_type == "NET_PROFIT" else
                      f"başabaş tetiği ({be_type}) sağlandı → stop masraf ayarlı başabaşa"))
    if x["profit_lock_enabled"]:
        lv = [lv_ for lv_ in x["profit_lock_levels"] if out["mfe_r"] >= lv_[0] - 1e-12]
        if lv:
            act, lock = lv[-1]
            if lock is None:
                if out["breakeven"] is not None:
                    cands.append(("PROFIT_LOCK", out["breakeven"], f"MFE ≥ {act}R → maliyet dahil başabaş kilitlendi"))
            else:
                cands.append(("PROFIT_LOCK", entry + side * lock * r, f"MFE ≥ {act}R → +{lock}R kilitlendi"))
    if out["activated"]:
        method = x["trailing_method"]
        c = None
        if method == "PERCENT_TRAILING":
            d_ = best * float(x["trailing_distance_pct"]) / 100.0
            c, why = (best - d_ if side == 1 else best + d_), f"en iyi mark {'−' if side == 1 else '+'} %{x['trailing_distance_pct']}"
        elif method == "R_MULTIPLE_TRAILING":
            d_ = float(x["trailing_r_distance"]) * r
            c, why = (best - d_ if side == 1 else best + d_), f"en iyi mark {'−' if side == 1 else '+'} {x['trailing_r_distance']}R"
        elif method in BAR_METHODS:
            c, why = _bar_method(method, x, side, best, atr, bars)
            if c is None:
                out["status"] = why                                    # e.g. CHANDELIER_INSUFFICIENT_BARS: stop stays
        elif atr is None:
            out["status"] = "ACTIVE_ATR_UNAVAILABLE"
        else:
            c = best - p["atr_mult"] * atr if side == 1 else best + p["atr_mult"] * atr
            why = f"en iyi mark {'−' if side == 1 else '+'} {p['atr_mult']}×ATR({p.get('atr_period', 14)})"
        if c is not None:
            out["atr_candidate"] = c
            if be_ok and ((side == 1 and c < out["breakeven"]) or (side == -1 and c > out["breakeven"])):
                cands[0] = ("BREAKEVEN", out["breakeven"], f"MFE ≥ {p['activation_r']}R ama takip adayı ({c:.8g}) "
                                                          "başabaştan kötü → başabaş korunur")
            else:
                cands.append(("ATR_TRAILING" if method == "ATR_TRAILING" else method, c,
                              f"MFE ≥ {p['activation_r']}R → {why}"))
    if not cands:
        out["status"] = out["status"] or ("WAITING_ACTIVATION" if out["breakeven_status"] != "WAITING_NET_PROFIT"
                                          else "WAITING_NET_PROFIT")
        if out["breakeven_status"] and out["breakeven_status"].startswith("INCOMPLETE") and not out["activated"]:
            out["status"] = "BREAKEVEN_INCOMPLETE"
        return out
    kind, lvl, rule = max(cands, key=lambda x: x[1]) if side == 1 else min(cands, key=lambda x: x[1])
    out.update(candidate=lvl, kind=kind, rule=rule)
    if tick is None or not tick > 0:
        out["status"] = "TICK_SIZE_UNKNOWN"
        return out
    lv = _round(lvl, tick, side)
    nt = int(x["minimum_stop_update_ticks"]) * tick
    better = lv >= current_stop + nt - 1e-12 if side == 1 else lv <= current_stop - nt + 1e-12
    if not better:
        out["status"] = "HOLD_NO_TICK_IMPROVEMENT"
        return out
    if (side == 1 and lv > mark - tick + 1e-12) or (side == -1 and lv < mark + tick - 1e-12):
        out["status"] = "WAIT_PRICE_WOULD_TRIGGER"
        return out
    out.update(proposal=lv, status="PROPOSE")
    return out


def new_state(params: dict, pos: dict, initial_stop, t: int, late: bool, be_ratio=None) -> dict:
    """Frozen at the open: actual entry, actual quantity, initial stop, 1R.  `late`: the best price before t is
    unknown (no MFE is invented: tracking starts at t and this is shown)."""
    entry, side = pos.get("avg_entry"), pos.get("side")
    r = abs(float(entry) - float(initial_stop)) if entry is not None and initial_stop is not None else None
    st = {"schema": VERSION, "params": dict(params), "price_source": PRICE_SOURCE, "price_source_tr": PRICE_SOURCE_TR,
          "trigger_source": pos.get("trigger_source"), "started_ms": int(t), "started_late": bool(late),
          "track_from_ms": int(t) if late else int(pos.get("opened_ms") or t),
          "initial_stop": initial_stop, "entry_price": entry, "entry_qty": pos.get("entry_qty") or pos.get("qty"),
          "r_value": r, "breakeven": None, "breakeven_status": None, "net_upnl": None, "mfe_r": None,
          "best_price": None, "best_at_ms": None, "activated": False, "activated_ms": None,
          "activated_best_price": None, "activated_close": None, "atr": None, "atr_info": None,
          "last_bar_open_ms": None, "last_mark_ms": None, "last_mark": None, "updates": [], "status": "WAITING_ACTIVATION",
          "decision": None, "pending": None, "stages": {"computed": None, "sent": None, "verified": None,
                                                         "rejected": None, "triggered": None}, "notes": []}
    if late:
        st["notes"].append("TRAIL_STARTED_LATE: pozisyon açılışından beri görülen en iyi fiyat kurtarılamadı; MFE bu andan "
                           "itibaren izlenir (ilerleme uydurulmaz), doğrulanmış mevcut stop korunur")
    if not params.get("enabled"):
        st["status"] = "DISABLED"
    elif initial_stop is None or entry is None or not r:
        st["status"] = "ERROR_NO_INITIAL_STOP"
        st["notes"].append("İlk stop kaydı yok veya R = 0: R hesaplanmaz, takip stopu uygulanmaz (stop değişmez)")
    return st


def _too_soon(st, at_ms) -> bool:
    """OPT-003 C5 minimum_stop_update_interval_ms (default 0 = off): a new proposal within the interval waits."""
    iv = int((st.get("params") or {}).get("minimum_stop_update_interval_ms") or 0)
    last = st.get("last_proposal_ms")
    if iv and last is not None and at_ms - last < iv:
        st["status"] = "HOLD_MIN_INTERVAL"
        return True
    return False


def _apply_decision(st, d, at_ms):
    st["r_value"] = d["r_value"]
    st["breakeven"], st["breakeven_status"], st["net_upnl"] = d["breakeven"], d["breakeven_status"], d["net_upnl"]
    st["mfe_r"] = d["mfe_r"]
    st["status"] = d["status"]
    st["decision"] = {k: d[k] for k in ("candidate", "kind", "rule", "proposal", "atr_candidate", "status")}
    if d["candidate"] is not None:
        st["stages"]["computed"] = {"at_ms": at_ms, "level": d["proposal"] if d["proposal"] is not None else d["candidate"],
                                    "kind": d["kind"], "status": d["status"]}
    if d["activated"] and not st["activated"]:
        st.update(activated=True, activated_ms=at_ms, activated_best_price=st["best_price"])


def _upd(st, d, pos, at_ms, mark, extra):
    return {"computed_at_ms": at_ms, "applies_from_ms": at_ms, "best_price": st["best_price"], "atr": st["atr"],
            "atr_timeframe": (st["atr_info"] or {}).get("timeframe") if isinstance(st["atr_info"], dict) else None,
            "atr_mult": st["params"]["atr_mult"], "candidate": d["candidate"], "old_stop": float(pos["stop"]),
            "new_stop": d["proposal"], "kind": d["kind"], "rule": d["rule"], "breakeven": d["breakeven"],
            "net_upnl": d["net_upnl"], "mfe_r": d["mfe_r"], "mark": mark, "r_value": d["r_value"],
            "breakeven_status": d.get("breakeven_status"), "fee_rate_source": d.get("fee_rate_source"),
            "slip": d.get("slip"), "entry_fee": d.get("entry_fee"), "funding": d.get("funding"), **extra}


def step(st: dict, pos: dict, bar, atr_fn, costs: dict | None = None, tick=None) -> tuple[dict, dict | None]:
    """BACKTEST (candle simulation): one CLOSED 15m bar.  The bar's high/low updates the favourable extreme, the
    bar's close stands in for the mark price; the level is applied from the NEXT bar (never inside this bar).
    Same `decide` rule as Binance Demo.  -> (new state, update | None)."""
    st = copy.deepcopy(st)
    o_ms, h, l, c = bar
    close_ms = o_ms + IV
    if st["status"] in ("DISABLED", "ERROR_NO_INITIAL_STOP"):
        return st, None
    if st["last_bar_open_ms"] is not None and o_ms <= st["last_bar_open_ms"]:
        return st, None                               # same bar twice: idempotent
    if o_ms < st["track_from_ms"]:
        return st, None                               # (part of) this bar is before the entry / start
    st["last_bar_open_ms"] = o_ms
    side, entry = pos["side"], float(pos["avg_entry"])
    nb = h if side == 1 else l
    best = st["best_price"]
    if best is None or (side == 1 and nb > best) or (side == -1 and nb < best):
        st["best_price"], st["best_at_ms"] = nb, close_ms
    atr, info = (None, None)
    fav = (st["best_price"] - entry) if side == 1 else (entry - st["best_price"])
    if st["activated"] or fav >= st["params"]["activation_r"] * abs(entry - float(st["initial_stop"])) - 1e-12:
        atr, info = atr_fn(close_ms)
    bars = info.pop("bars", None) if isinstance(info, dict) else None
    st["atr"], st["atr_info"] = atr, info
    qty = float(pos.get("qty") or st.get("entry_qty") or 0)
    costs = dict(costs or cost_inputs(None, None, None, None, None, None))
    if not qty > 0:
        costs["missing"] = list(costs.get("missing") or []) + ["POSITION_QTY_UNKNOWN"]    # BE skipped, ATR rule still runs
    d = decide(st["params"], side, entry, qty or None,
               float(st["initial_stop"]), float(pos["stop"]), c, st["best_price"], atr, tick, costs, bars=bars)
    _apply_decision(st, d, close_ms)
    if d["proposal"] is None or _too_soon(st, close_ms):
        return st, None
    st["last_proposal_ms"] = int(close_ms)
    return st, _upd(st, d, pos, close_ms, c, {"bar_open_ms": o_ms, "reference_close": c,
                                               "atr_tf_bar_open_ms": (info or {}).get("tf_bar_open_ms")})


def step_mark(st: dict, pos: dict, mark: float, mark_ms: int, atr_fn, costs: dict, tick) -> tuple[dict, dict | None]:
    """BINANCE DEMO: one mark-price update of the exchange (the price the protective STOP_MARKET triggers on).
    The extreme is the persisted best mark since the open; ATR comes from CLOSED bars of the strategy time frame."""
    st = copy.deepcopy(st)
    if st["status"] in ("DISABLED", "ERROR_NO_INITIAL_STOP"):
        return st, None
    if st.get("last_mark_ms") is not None and mark_ms <= st["last_mark_ms"]:
        return st, None                               # same / older update: idempotent
    if mark_ms < st["track_from_ms"]:
        return st, None
    st["last_mark_ms"], st["last_mark"] = int(mark_ms), float(mark)
    side, entry = pos["side"], float(pos["avg_entry"])
    best = st["best_price"]
    if best is None or (side == 1 and mark > best) or (side == -1 and mark < best):
        st["best_price"], st["best_at_ms"] = float(mark), int(mark_ms)
    atr, info = atr_fn(mark_ms)
    bars = info.pop("bars", None) if isinstance(info, dict) else None
    st["atr"], st["atr_info"] = atr, info
    d = decide(st["params"], side, entry, float(pos["qty"]), float(st["initial_stop"]), float(pos["stop"]), float(mark),
               st["best_price"], atr, tick, costs, bars=bars)
    _apply_decision(st, d, mark_ms)
    if d["proposal"] is None or _too_soon(st, mark_ms):
        return st, None
    st["last_proposal_ms"] = int(mark_ms)
    return st, _upd(st, d, pos, mark_ms, float(mark), {"atr_tf_bar_open_ms": (info or {}).get("tf_bar_open_ms")
                                                        if isinstance(info, dict) else None})


class TrailingEngine:
    """Keeps recent closed 15m bars per symbol (for ATR) and runs the common rule for open positions.
    Owned by the Risk Manager; mode-independent."""

    def __init__(self, settings: TrailingSettings, costs: dict | None, maxlen: int = 1600, loader=None):
        self.settings = settings
        self.costs = costs
        self.bars: dict[str, deque] = {}
        self.maxlen = maxlen
        self.loader = loader                     # (sym, n) -> [Candle] (live: local verified store)
        self.loaded: set[str] = set()

    def feed(self, sym: str, c) -> None:
        d = c.to_dict() if hasattr(c, "to_dict") else c
        o = int(d["open_time_ms"])
        q = self.bars.setdefault(sym, deque(maxlen=self.maxlen))
        if q and o <= q[-1][0]:
            return                                       # history arrives in order; never rewrite
        q.append((o, float(d["high"]), float(d["low"]), float(d["close"])))

    def warm(self, sym: str, candles) -> None:
        rows = []
        for c in candles:
            d = c.to_dict() if hasattr(c, "to_dict") else c
            rows.append((int(d["open_time_ms"]), float(d["high"]), float(d["low"]), float(d["close"])))
        old = list(self.bars.get(sym) or [])
        m = {r[0]: r for r in rows}
        m.update({r[0]: r for r in old})
        self.bars[sym] = deque(sorted(m.values()), maxlen=self.maxlen)

    def _ensure(self, sym, upto_ms):
        if self.loader is not None and sym not in self.loaded:
            self.loaded.add(sym)
            try:
                self.warm(sym, [c for c in self.loader(sym, self.maxlen) if (c.open_time_ms if hasattr(c, "open_time_ms")
                                                                              else c["open_time_ms"]) + IV <= upto_ms])
            except Exception:                            # noqa: BLE001 - ATR then reports insufficient history
                pass

    def start(self, pos: dict, initial_stop, t: int, late: bool, sid, strategy_tf) -> dict:
        return new_state(self.settings.effective(sid, strategy_tf), pos, initial_stop, t, late)

    def _atr_fn(self, sym, p):
        def atr_fn(upto_ms):
            return atr_value(list(self.bars.get(sym) or []), p["atr_timeframe"], p["atr_period"], upto_ms)
        return atr_fn

    def on_bar(self, st: dict, pos: dict, sym: str, bar, costs=None, tick=None) -> tuple[dict, dict | None]:
        self._ensure(sym, bar[0] + IV)
        return step(st, pos, bar, self._atr_fn(sym, st["params"]), costs, tick)

    def on_mark(self, st: dict, pos: dict, sym: str, mark: float, mark_ms: int, costs: dict, tick):
        self._ensure(sym, mark_ms)
        return step_mark(st, pos, mark, mark_ms, self._atr_fn(sym, st["params"]), costs, tick)
