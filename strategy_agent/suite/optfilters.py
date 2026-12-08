"""MEMOBOT-OPT-003 D - optional entry filters for the existing strategies.

Every filter is OFF by default.  With all filters off nothing here runs and the strategy result is exactly
the result of the strategy itself (backward compatible, no parameter of the strategy changes).

A filter can only BLOCK a new entry (or the entry half of a reverse); it never creates a signal, never
changes a stop or a target and never touches an open position (exits / stop updates pass unchanged).
Each filter adds its own condition ("opt:<id>") to the evaluation so the decision is explainable.
A value that cannot be computed (warm-up, missing volume) is null and the filter does NOT pass
(DATA_MISSING) - nothing is estimated.

Filters that need data or logic this build does not have are listed with status NOT_IMPLEMENTED and
cannot be enabled (validation refuses them).
"""
from __future__ import annotations

import copy
import json
from collections import deque

from .ind import ADX, ATR, EMA, RSI

VERSION = "optfilters-1.3.0"                # 1.3.0: OPT-005 T01 - need()/need_bars(), WARMUP vs DATA_MISSING
# 1.2.0: OPT-004 T18 - confirm, stop_mult, adx tf_minutes, regression min_norm_slope, htf method/persist
# 1.1.0: OPT-003.1 J - retest, vwap_slope, vwap_residual_z, htf_trend

CONFIRM_TYPES = ("CLOSE_BEYOND_SIGNAL_EXTREME", "CLOSE_BEYOND_SIGNAL_CLOSE", "DIRECTIONAL_CANDLE")
HTF_METHODS = ("EMA", "REGRESSION", "ALPHATREND")
HTF_TF_LABEL = {30: "30m", 60: "1h", 120: "2h", 240: "4h", 1440: "1d"}     # ALPHATREND instance needs a strategy TF label
MODIFIERS = ("confirm", "stop_mult")          # not pass/fail conditions: they delay / reshape an entry that passed


def _p(default, label, lo=None, hi=None, kind="float", choices=None):
    return {"default": default, "label": label, "min": lo, "max": hi, "type": kind, "choices": choices}


# id -> {label, status, params, note}
CATALOG = {
    "adx_min": {"label": "ADX alt sınırı (trend gücü)", "status": "IMPLEMENTED_NOT_VALIDATED",
                "params": {"period": _p(14, "ADX periyodu", 2, 100, "int"), "min": _p(20.0, "En az ADX", 0, 100),
                           "tf_minutes": _p(0, "ADX zaman dilimi (dk, 0 = strateji TF)", 0, 1440, "int")},
                "note": "tf_minutes > 0: ADX yalnızca tamamlanmış üst zaman dilimi mumlarından hesaplanır (eksik kova atlanır)."},
    "rsi_band": {"label": "RSI yön bandı", "status": "IMPLEMENTED_NOT_VALIDATED",
                 "params": {"period": _p(14, "RSI periyodu", 2, 100, "int"),
                            "long_min": _p(50.0, "Long için en az RSI", 0, 100),
                            "short_max": _p(50.0, "Short için en çok RSI", 0, 100)}},
    "ema_trend": {"label": "Uzun EMA yön filtresi (aynı mum aralığı)", "status": "IMPLEMENTED_NOT_VALIDATED",
                  "params": {"length": _p(200, "EMA uzunluğu", 5, 1000, "int")},
                  "note": "Long: kapanış > EMA, Short: kapanış < EMA. Gerçek üst zaman dilimi (HTF) filtresi değildir."},
    "regression": {"label": "Regresyon eğimi + R² (SM06)", "status": "IMPLEMENTED_NOT_VALIDATED",
                   "params": {"window": _p(50, "Pencere (mum)", 5, 500, "int"), "r2_min": _p(0.3, "En az R²", 0, 1),
                              "min_norm_slope": _p(0.0, "En az normalize eğim (% / mum, SM06; 0 = kapalı)", 0, 100)},
                   "note": "Eğimin işareti yönle aynı ve R² ≥ eşik olmalı; min_norm_slope > 0 ise yönde |eğim| / ortalama fiyat × 100 ≥ eşik."},
    "volume_z": {"label": "Hacim z-skoru (SM02)", "status": "IMPLEMENTED_NOT_VALIDATED",
                 "params": {"window": _p(50, "Pencere (mum)", 5, 500, "int"), "z_min": _p(1.0, "En az z", -5, 10)}},
    "price_z": {"label": "Aşırı uzama sınırı (fiyat z-skoru, SM02)", "status": "IMPLEMENTED_NOT_VALIDATED",
                "params": {"window": _p(50, "Pencere (mum)", 5, 500, "int"), "max_abs": _p(2.5, "En çok |z| (yön tarafında)", 0.1, 10)},
                "note": "Long: z ≤ eşik, Short: z ≥ −eşik (yön tarafında aşırı uzamış girişi engeller)."},
    "roc_atr": {"label": "ROC + ATR momentum teyidi", "status": "IMPLEMENTED_NOT_VALIDATED",
                "params": {"roc_len": _p(10, "ROC uzunluğu (mum)", 1, 200, "int"), "atr_len": _p(14, "ATR periyodu", 2, 100, "int"),
                           "min_atr": _p(0.5, "En az hareket (ATR)", 0, 20)},
                "note": "Long: kapanış − kapanış[n] ≥ k×ATR, Short: ≤ −k×ATR."},
    "aroon": {"label": "Aroon yön teyidi", "status": "IMPLEMENTED_NOT_VALIDATED",
              "params": {"length": _p(25, "Aroon uzunluğu", 2, 200, "int"), "min_diff": _p(0.0, "En az Aroon farkı", -100, 100)},
              "note": "Long: AroonUp − AroonDown > fark, Short: AroonDown − AroonUp > fark."},
    "cooldown": {"label": "Sinyal bekleme süresi", "status": "IMPLEMENTED_NOT_VALIDATED",
                 "params": {"bars": _p(4, "Son giriş sinyalinden sonra beklenecek mum", 1, 500, "int")}},
    "retest": {"label": "EMA retest teyidi", "status": "IMPLEMENTED_NOT_VALIDATED",
               "params": {"length": _p(20, "EMA uzunluğu", 2, 400, "int"), "bars": _p(5, "Retest penceresi (mum)", 1, 50, "int")},
               "note": "Long: son N mumda low ≤ EMA (ve kapanış > EMA); Short: high ≥ EMA (ve kapanış < EMA). "
                       "Stratejinin kendi kırılım seviyesine retest DEĞİL, EMA retestidir."},
    "vwap_slope": {"label": "Kayan VWAP eğimi", "status": "IMPLEMENTED_NOT_VALIDATED",
                   "params": {"window": _p(48, "VWAP penceresi (mum)", 5, 1000, "int"),
                              "slope_bars": _p(4, "Eğim aralığı (mum)", 1, 100, "int")},
                   "note": "Kayan VWAP = Σ(tipik fiyat × hacim) / Σ hacim; eğim yönle aynı olmalı. Hacim yoksa DATA_MISSING."},
    "vwap_residual_z": {"label": "VWAP artık z-skoru (aşırı uzama)", "status": "IMPLEMENTED_NOT_VALIDATED",
                        "params": {"window": _p(48, "VWAP penceresi (mum)", 5, 1000, "int"),
                                   "z_window": _p(96, "Z penceresi (mum)", 10, 1000, "int"),
                                   "max_abs": _p(2.0, "En çok |z| (yön tarafında)", 0.1, 10)},
                        "note": "Artık = kapanış − kayan VWAP; z artık serisinden (ham fiyat z-skoru değil)."},
    "liquidity": {"label": "Likidite / emir defteri filtresi", "status": "NOT_IMPLEMENTED", "params": {},
                  "note": "Emir defteri derinliği verisi kaydedilmiyor."},
    "htf_trend": {"label": "Gerçek üst zaman dilimi trendi", "status": "IMPLEMENTED_NOT_VALIDATED",
                  "params": {"htf_minutes": _p(240, "Üst zaman dilimi (dk)", 30, 1440, "int"),
                             "length": _p(50, "HTF EMA uzunluğu / REGRESSION penceresi", 5, 400, "int"),
                             "method": _p("EMA", "HTF yön yöntemi", kind="choice", choices=list(HTF_METHODS)),
                             "persist_bars": _p(1, "Yönün sürmesi gereken tamamlanmış HTF mum sayısı", 1, 20, "int")},
                  "note": "Strateji mumlarından YALNIZCA tamamlanmış üst zaman dilimi mumları kurulur (eksik kova atlanır); "
                          "EMA: son HTF kapanış > HTF EMA ve EMA yükselen; REGRESSION: HTF kapanışlarının OLS eğimi (SM06); "
                          "ALPHATREND: HTF kapanış AlphaTrend çizgisinin üstünde (ayrı S01 örneği, HTF mumlarıyla beslenir; "
                          "yalnızca 30/60/120/240/1440 dk). Short tersi. persist_bars: son N tamamlanmış HTF mumunun hepsi aynı yönde."},
    "confirm": {"label": "Giriş teyidi (sinyal mumundan sonra)", "status": "IMPLEMENTED_NOT_VALIDATED",
                "params": {"type": _p("CLOSE_BEYOND_SIGNAL_EXTREME", "Teyit türü", kind="choice", choices=list(CONFIRM_TYPES)),
                           "bars": _p(1, "Ardışık teyit mumu", 1, 5, "int"),
                           "expiry_bars": _p(3, "Sinyal geçerlilik süresi (mum)", 1, 20, "int")},
                "note": "Giriş sinyali bekletilir; yalnızca KAPANMIŞ mumlar teyit sayılır. Teyitte giriş referansı teyit mumunun kapanışı, "
                        "stop ASIL sinyal mumunun stopudur. Çıkışlar / stop güncellemeleri gecikmez. Bekleyen sinyal yeniden "
                        "başlatmada SAKLANMAZ (kaybolur, yeniden kurulmaz)."},
    "stop_mult": {"label": "Stop genişletme çarpanı (giriş planı)", "status": "IMPLEMENTED_NOT_VALIDATED",
                  "params": {"k": _p(1.0, "Çarpan k (yalnızca genişletir)", 1.0, 3.0)},
                  "note": "Yalnızca girişlerde: stop = giriş − k × (giriş − stop). Stop genişleyince miktar Risk Ajanı boyutlandırmasıyla "
                          "azalır. Asıl stop plan.frozen.stop_mult içinde saklanır."},
}

# spec D: which filters are suggested per strategy (all implemented filters are allowed for every bar-driven strategy)
SUGGESTED = {
    "S01_ALPHATREND": ["adx_min", "regression", "roc_atr", "confirm", "htf_trend", "stop_mult"],
    "S02_EMA_TREND": ["retest", "adx_min", "rsi_band", "htf_trend", "regression", "aroon"],
    "S05_RANGE_MEANREV": ["price_z", "adx_min", "vwap_residual_z"],
    "S04_DONCHIAN": ["adx_min", "volume_z", "roc_atr"],
    "S06_VWAP_RECLAIM": ["volume_z", "vwap_slope", "vwap_residual_z", "retest", "price_z"],
    "S07_SQUEEZE": ["volume_z", "roc_atr", "aroon"],
    "S10_CVD_DIVERGENCE": ["liquidity", "price_z", "volume_z"],
    "S11_CROSS_CRYPTO_LEAD_LAG": [],
    "S13_ORDER_BLOCK_BOS_RETEST": ["volume_z", "regression"],
    "S20_SUPERTREND": ["adx_min", "regression", "roc_atr", "confirm", "htf_trend", "stop_mult"],
    "S21_ELLIOTT_WAVE": ["retest", "volume_z", "regression", "stop_mult"],
}


def defaults() -> dict:
    return {fid: {"enabled": False, **{k: m["default"] for k, m in c["params"].items()}} for fid, c in CATALOG.items()}


def enabled(cfg) -> dict:
    return {k: v for k, v in (cfg or {}).items() if isinstance(v, dict) and v.get("enabled") is True}


def key(cfg) -> str:
    """Part of the strategy instance key / config version: '' while every filter is off (unchanged history)."""
    e = enabled(cfg)
    return json.dumps(e, sort_keys=True) if e else ""


def validate(cfg, bar_driven=True) -> list[str]:
    err = []
    if cfg is None:
        return err
    if not isinstance(cfg, dict):
        return ["opt_filters bir nesne olmalı"]
    for fid, v in cfg.items():
        c = CATALOG.get(fid)
        if c is None:
            err.append(f"opt_filters: bilinmeyen filtre {fid}")
            continue
        if not isinstance(v, dict) or not isinstance(v.get("enabled", False), bool):
            err.append(f"opt_filters.{fid}: enabled true/false olmalı")
            continue
        if v.get("enabled") and c["status"] == "NOT_IMPLEMENTED":
            err.append(f"opt_filters.{fid}: NOT_IMPLEMENTED - etkinleştirilemez")
        if v.get("enabled") and not bar_driven:
            err.append(f"opt_filters.{fid}: bu strateji mum tabanlı değil; filtre katmanı bağlı değil (NOT_CONNECTED)")
        for k, m in c["params"].items():
            if k not in v:
                continue
            x = v[k]
            if m["type"] == "choice":
                if not isinstance(x, str) or x not in (m.get("choices") or ()):
                    err.append(f"opt_filters.{fid}.{k}: geçerli değerler {list(m.get('choices') or [])}")
            elif isinstance(x, bool) or not isinstance(x, (int, float)):
                err.append(f"opt_filters.{fid}.{k}: sayı olmalı")
            elif m["type"] == "int" and int(x) != x:
                err.append(f"opt_filters.{fid}.{k}: tam sayı olmalı")
            elif (m["min"] is not None and x < m["min"]) or (m["max"] is not None and x > m["max"]):
                err.append(f"opt_filters.{fid}.{k}: {m['min']} – {m['max']} aralığında olmalı")
        bad = set(v) - set(c["params"]) - {"enabled"}
        if bad:
            err.append(f"opt_filters.{fid}: bilinmeyen alan {sorted(bad)}")
        m = merged({fid: v})[fid]
        try:
            if fid == "confirm" and m["bars"] > m["expiry_bars"]:
                err.append("opt_filters.confirm: bars, expiry_bars değerinden büyük olamaz (hiç teyit edilemez)")
            if fid == "adx_min" and m["tf_minutes"] and (m["tf_minutes"] < 30 or m["tf_minutes"] % 15):
                err.append("opt_filters.adx_min.tf_minutes: 0 veya 15'in katı olan en az 30 dk olmalı")
            if fid == "htf_trend" and m["method"] == "ALPHATREND" and m["htf_minutes"] not in HTF_TF_LABEL:
                err.append(f"opt_filters.htf_trend: ALPHATREND için htf_minutes {sorted(HTF_TF_LABEL)} olmalı")
        except TypeError:                          # a wrong-typed value was already reported above
            pass
    return err


def merged(cfg) -> dict:
    out = defaults()
    for fid, v in (cfg or {}).items():
        if fid in out and isinstance(v, dict):
            out[fid].update(v)
    return out


def describe() -> dict:
    return {"version": VERSION, "catalog": CATALOG, "suggested": SUGGESTED,
            "note": "Tüm filtreler varsayılan KAPALI. Filtre yalnızca yeni girişi engelleyebilir; sinyal üretmez, "
                    "stop/hedef ve açık pozisyonu değiştirmez. Hesaplanamayan değer null'dır ve filtre geçmez."}


class Aroon:
    def __init__(self, n):
        self.n, self.h, self.l = n, deque(maxlen=n + 1), deque(maxlen=n + 1)

    def update(self, h, l):
        self.h.append(h)
        self.l.append(l)
        if len(self.h) < self.n + 1:
            return None
        hs, ls = list(self.h), list(self.l)
        ih = max(range(len(hs)), key=lambda i: (hs[i], i))          # most recent extreme on ties
        il = min(range(len(ls)), key=lambda i: (ls[i], -i))
        up = 100.0 * (self.n - (self.n - ih)) / self.n
        dn = 100.0 * (self.n - (self.n - il)) / self.n
        return up, dn


class HtfBuckets:
    """Completed higher-TF buckets only: a bucket is closed when its last strategy bar closes and every bar of it
    was seen; a gap (or joining mid-bucket) discards the bucket - never synthesised.  add(b) returns the completed
    bucket as (open_ms, o, h, l, c, v) or None.  Shared by htf_trend and adx_min(tf_minutes)."""

    def __init__(self, htf_ms):
        self.ms = htf_ms
        self.cur, self.n, self.o, self.h, self.l, self.c, self.v = None, 0, None, None, None, None, None

    def add(self, b):
        tf = getattr(b, "tf_ms", None)
        if not tf or self.ms <= tf or self.ms % tf:
            return None
        start = b.open_ms - b.open_ms % self.ms
        if self.cur != start:
            self.cur, self.n = (start, 1) if b.open_ms == start else (None, 0)
            if self.cur is not None:
                self.o, self.h, self.l, self.c, self.v = b.o, b.h, b.l, b.c, b.v
        elif self.cur is not None:
            self.n += 1
            self.h, self.l, self.c = max(self.h, b.h), min(self.l, b.l), b.c
            self.v = None if self.v is None or b.v is None else self.v + b.v
        done = None
        if self.cur is not None and b.open_ms + tf == start + self.ms:
            if self.n == self.ms // tf:
                done = (start, self.o, self.h, self.l, self.c, self.v)
            self.cur, self.n = None, 0
        return done


class Filter:
    """Per (strategy, symbol) instance.  update() is called on every closed bar of the strategy's time frame,
    apply() on the strategy result of that bar.

    confirm (T18) keeps ONE pending entry per instance in memory.  It is NOT persisted: after a restart a pending
    signal is lost and not rebuilt (the entry is simply never taken)."""

    def __init__(self, cfg, tf_ms=None):
        self.tf_ms = tf_ms                       # strategy bar length (for HTF warm-up arithmetic); else first bar's
        self.cfg = copy.deepcopy(enabled(merged(cfg)))
        c = self.cfg
        self.checks = {k: v for k, v in c.items() if k not in MODIFIERS}      # pass / fail conditions
        self.last_bar = None
        self.pend, self.pend_event = None, None
        n = max([int(v.get("window", 0)) for v in c.values()] + [int(c.get("roc_atr", {}).get("roc_len", 0)) + 1, 2])
        self.closes, self.vols = deque(maxlen=n), deque(maxlen=n)
        self.adx = ADX(int(c["adx_min"]["period"])) if "adx_min" in c else None
        self.rsi = RSI(int(c["rsi_band"]["period"])) if "rsi_band" in c else None
        self.ema = EMA(int(c["ema_trend"]["length"])) if "ema_trend" in c else None
        self.atr = ATR(int(c["roc_atr"]["atr_len"])) if "roc_atr" in c else None
        self.aroon = Aroon(int(c["aroon"]["length"])) if "aroon" in c else None
        self.ar = None
        self.rt = EMA(int(c["retest"]["length"])) if "retest" in c else None
        self.rt_hist = deque(maxlen=int(c["retest"]["bars"])) if "retest" in c else None
        vw = max(int(c.get("vwap_slope", {}).get("window", 0)), int(c.get("vwap_residual_z", {}).get("window", 0)))
        self.pv, self.vv = deque(maxlen=vw or 1), deque(maxlen=vw or 1)
        self.vw_hist = deque(maxlen=max(int(c.get("vwap_slope", {}).get("slope_bars", 0)) + 1,
                                        int(c.get("vwap_residual_z", {}).get("z_window", 0)) + 1, 2))
        self.vw_ok = vw > 0
        h = c.get("htf_trend")
        self.htf_ms = int(h["htf_minutes"]) * 60_000 if h else None
        self.htf_ema = EMA(int(h["length"])) if h else None
        self.htf_last, self.htf_prev_ema = None, None
        self.htf_method = h["method"] if h else None
        self.htf_dirs = deque(maxlen=int(h["persist_bars"])) if h else None      # per completed HTF bar: (long_ok, short_ok) | None
        self.htf_closes = deque(maxlen=int(h["length"])) if h else None
        self.htf_at, self.htf_at_n = None, 0
        if h and self.htf_method == "ALPHATREND":         # separate S01 instance, fed completed HTF bars only; .at read-only
            from .strategies import CLASSES
            self.htf_at = CLASSES["S01_ALPHATREND"]("HTF", {}, HTF_TF_LABEL.get(int(h["htf_minutes"]), "4h"))
        self.adx_ms = int(c["adx_min"]["tf_minutes"]) * 60_000 if "adx_min" in c and int(c["adx_min"].get("tf_minutes", 0)) > 0 else None
        self.bk = {ms: HtfBuckets(ms) for ms in {x for x in (self.htf_ms, self.adx_ms) if x}}
        self.bar = 0
        self.last_entry_bar = None

    # ---------------------------------------------------------------- OPT-005 T01: warm-up need / diagnosis
    def need(self, fid) -> int:
        """Strategy-TF bars this filter needs (contiguous, with volume) before its value can exist.  HTF filters
        include one bucket of alignment slack (a bucket joined mid-way is discarded)."""
        p = self.cfg.get(fid) or {}
        if fid == "adx_min":
            n = 2 * int(p["period"]) + 1
            k = (self.adx_ms // self.tf_ms) if self.adx_ms and self.tf_ms else 1
            return (n + 1) * k if self.adx_ms else n
        if fid == "rsi_band":
            return int(p["period"]) + 1
        if fid in ("ema_trend",):
            return int(p["length"])
        if fid in ("regression", "volume_z", "price_z"):
            return int(p["window"])
        if fid == "roc_atr":
            return max(int(p["roc_len"]), int(p["atr_len"])) + 1
        if fid == "aroon":
            return int(p["length"]) + 1
        if fid == "retest":
            return int(p["length"]) + int(p["bars"]) - 1
        if fid == "vwap_slope":
            return int(p["window"]) + int(p["slope_bars"])
        if fid == "vwap_residual_z":
            return int(p["window"]) + int(p["z_window"])
        if fid == "htf_trend":
            k = (self.htf_ms // self.tf_ms) if self.tf_ms else 1
            m = p["method"]
            nb = (int(p["length"]) + 1 if m == "EMA" else int(p["length"]) if m == "REGRESSION"
                  else max(self.htf_at.need_bars(), 4)) + int(p["persist_bars"]) - 1
            return (nb + 1) * k
        return 0

    def need_bars(self) -> int:
        return max([self.need(f) for f in self.checks] + [0])

    def update(self, b):
        if self.tf_ms is None:
            self.tf_ms = getattr(b, "tf_ms", None)
        self.bar += 1
        self.last_bar = b
        self.closes.append(b.c)
        self.vols.append(b.v)
        if self.adx and self.adx_ms is None:
            self.adx.update(b.h, b.l, b.c)
        if self.rsi:
            self.rsi.update(b.c)
        if self.ema:
            self.ema.update(b.c)
        if self.atr:
            self.atr.update(b.h, b.l, b.c)
        if self.aroon:
            self.ar = self.aroon.update(b.h, b.l)
        if self.rt:
            e = self.rt.update(b.c)
            self.rt_hist.append((b.h, b.l, e))
        if self.vw_ok:
            if b.v is None:
                self.pv.clear(), self.vv.clear(), self.vw_hist.clear()       # missing volume: restart, never filled
            else:
                self.pv.append((b.h + b.l + b.c) / 3 * b.v)
                self.vv.append(b.v)
                if len(self.vv) == self.vv.maxlen and sum(self.vv) > 0:
                    vwap = sum(self.pv) / sum(self.vv)
                    self.vw_hist.append((vwap, b.c - vwap))
        for ms, bk in self.bk.items():
            done = bk.add(b)
            if done is None:
                continue
            if ms == self.adx_ms:
                self.adx.update(done[2], done[3], done[4])
            if ms == self.htf_ms:
                self._htf_done(done, b)
        self._eval_confirm(b)

    def _htf_done(self, done, b):
        """One completed HTF bucket -> HTF trend state (EMA / REGRESSION / ALPHATREND)."""
        _, o, hi, lo, c, v = done
        self.htf_prev_ema = self.htf_ema.v
        self.htf_ema.update(c)
        self.htf_last = c
        self.htf_closes.append(c)
        m = self.htf_method
        if m == "EMA":
            e, pe = self.htf_ema.v, self.htf_prev_ema
            d = None if e is None or pe is None else (c > e and e > pe, c < e and e < pe)
        elif m == "REGRESSION":
            from statlib.core import slope_r2
            n = self.htf_closes.maxlen
            r = slope_r2(list(self.htf_closes), n) if len(self.htf_closes) >= n else {}
            d = None if r.get("status") != "OK" or r.get("slope") is None else (r["slope"] > 0, r["slope"] < 0)
        else:                                               # ALPHATREND: read-only .at of the separate instance
            from .tf import XBar
            self.htf_at.on_bar(XBar(done[0], self.htf_ms, o, hi, lo, c, v), {})
            self.htf_at_n += 1
            at = self.htf_at.at
            d = (c > at[-1], c < at[-1]) if self.htf_at_n >= self.htf_at.need_bars() and len(at) >= 4 else None
        self.htf_dirs.append(d)

    def _check(self, fid, p, d):
        """-> (passed, value, rule).  passed None = DATA_MISSING (treated as not passed)."""
        sg = 1 if d == "LONG" else -1
        if fid == "adx_min":
            v = self.adx.v
            return (None if v is None else v >= p["min"]), v, f"ADX{p['period']} ≥ {p['min']}"
        if fid == "rsi_band":
            v = self.rsi.v
            ok = None if v is None else (v >= p["long_min"] if sg > 0 else v <= p["short_max"])
            return ok, v, f"RSI{p['period']} long ≥ {p['long_min']} / short ≤ {p['short_max']}"
        if fid == "ema_trend":
            v = self.ema.v
            c = self.closes[-1]
            return (None if v is None else (c > v if sg > 0 else c < v)), v, f"kapanış {'>' if sg > 0 else '<'} EMA{p['length']}"
        if fid == "regression":
            from statlib.core import slope_r2
            r = slope_r2(list(self.closes), int(p["window"]))
            if r.get("status") != "OK" or r.get("r2") is None:
                return None, None, "SM06 hesaplanamadı"
            ok = bool(r["slope"] * sg > 0 and r["r2"] >= p["r2_min"])
            extra = ""
            if p.get("min_norm_slope", 0.0) > 0:                  # SM06 slope_pct_per_bar (OLS slope / mean price x 100)
                sp = r.get("slope_pct_per_bar")
                if sp is None:
                    return None, None, "SM06 normalize eğim hesaplanamadı"
                ok = ok and sp * sg >= p["min_norm_slope"]
                extra = f" ve normalize eğim yönde ≥ {p['min_norm_slope']} %/mum (eğim {sp:.6g} %)"
            return ok, r["r2"], f"eğim yönle aynı ve R² ≥ {p['r2_min']} (eğim {r['slope']:.6g}){extra}"
        if fid == "volume_z":
            vs = list(self.vols)[-int(p["window"]):]
            if len(vs) < int(p["window"]) or any(v is None for v in vs):
                return None, None, "hacim verisi eksik"
            from statlib.core import zscore
            r = zscore(vs, int(p["window"]))
            if r.get("status") != "OK":
                return None, None, "SM02 hesaplanamadı"
            return r["z"] >= p["z_min"], r["z"], f"hacim z ≥ {p['z_min']}"
        if fid == "price_z":
            from statlib.core import zscore
            r = zscore(list(self.closes), int(p["window"]))
            if r.get("status") != "OK":
                return None, None, "SM02 hesaplanamadı"
            z = r["z"]
            return (z <= p["max_abs"] if sg > 0 else z >= -p["max_abs"]), z, f"yön tarafında |z| ≤ {p['max_abs']}"
        if fid == "roc_atr":
            n = int(p["roc_len"])
            a = self.atr.v
            if a is None or len(self.closes) < n + 1:
                return None, None, "ROC/ATR ısınma"
            mv = (self.closes[-1] - self.closes[-1 - n]) / a if a > 0 else None
            if mv is None:
                return None, None, "ATR sıfır"
            return mv * sg >= p["min_atr"], mv, f"ROC{n} / ATR{p['atr_len']} yönde ≥ {p['min_atr']}"
        if fid == "aroon":
            if self.ar is None:
                return None, None, "Aroon ısınma"
            up, dn = self.ar
            diff = (up - dn) * sg
            return diff > p["min_diff"], diff, f"Aroon farkı yönde > {p['min_diff']}"
        if fid == "retest":
            h = list(self.rt_hist)
            if len(h) < int(p["bars"]) or any(e is None for _, _, e in h):
                return None, None, "EMA ısınma"
            c, e = self.closes[-1], h[-1][2]
            ok = (any(lo <= ee for _, lo, ee in h) and c > e) if sg > 0 else (any(hi >= ee for hi, _, ee in h) and c < e)
            return ok, e, f"son {int(p['bars'])} mumda EMA{int(p['length'])} retest"
        if fid == "vwap_slope":
            k = int(p["slope_bars"])
            if len(self.vw_hist) < k + 1:
                return None, None, "VWAP / hacim verisi eksik"
            sl = self.vw_hist[-1][0] - self.vw_hist[-1 - k][0]
            return sl * sg > 0, sl, f"kayan VWAP{int(p['window'])} {k} mum eğimi yönle aynı"
        if fid == "vwap_residual_z":
            n = int(p["z_window"])
            if len(self.vw_hist) < n + 1:
                return None, None, "VWAP artık serisi yetersiz"
            ref = [r for _, r in list(self.vw_hist)[-n - 1:-1]]
            m = sum(ref) / n
            sd = (sum((x - m) ** 2 for x in ref) / (n - 1)) ** 0.5
            if sd <= 0:
                return None, None, "artık varyansı sıfır"
            z = (self.vw_hist[-1][1] - m) / sd
            return (z <= p["max_abs"] if sg > 0 else z >= -p["max_abs"]), z, f"VWAP artık z yön tarafında ≤ {p['max_abs']}"
        if fid == "htf_trend":
            k = int(p["persist_bars"])
            ds = list(self.htf_dirs)[-k:]
            if len(ds) < k or any(x is None for x in ds):
                return None, None, "tamamlanmış HTF mumu yetersiz"
            ok = all(x[0 if sg > 0 else 1] for x in ds)
            e = self.htf_ema.v if p["method"] == "EMA" else (self.htf_at.at[-1] if p["method"] == "ALPHATREND" else self.htf_last)
            if p["method"] == "EMA" and k == 1:
                return ok, e, f"{int(p['htf_minutes'])} dk HTF EMA{int(p['length'])} yönü"
            return ok, e, f"{int(p['htf_minutes'])} dk HTF {p['method']}{int(p['length']) if p['method'] != 'ALPHATREND' else ''} yönü (son {k} HTF mum)"
        if fid == "cooldown":
            lb = self.last_entry_bar
            since = None if lb is None else self.bar - lb
            return (lb is None or since > int(p["bars"])), since, f"son giriş sinyalinden > {int(p['bars'])} mum"
        return None, None, "bilinmeyen filtre"

    # ---------------------------------------------------------------- confirm (T18)
    def _confirms(self, b, p) -> bool:
        t = self.cfg["confirm"]["type"]
        sg = 1 if p["dir"] == "LONG" else -1
        if t == "CLOSE_BEYOND_SIGNAL_EXTREME":
            return b.c > p["h"] if sg > 0 else b.c < p["l"]
        if t == "CLOSE_BEYOND_SIGNAL_CLOSE":
            return b.c > p["c"] if sg > 0 else b.c < p["c"]
        return b.c > b.o if sg > 0 else b.c < b.o                      # DIRECTIONAL_CANDLE

    def _eval_confirm(self, b):
        """Called from update() with the bar that has just CLOSED (never an open bar -> no look-ahead).  The signal
        bar itself is never a confirming bar."""
        p = self.pend
        if p is None or "confirm" not in self.cfg or b.open_ms <= p["open_ms"]:
            return
        if p["state"] == "CONFIRMED":                                   # apply() did not consume it on its bar
            self.pend, self.pend_event = None, "OPT_CONFIRM_EXPIRED"
            return
        cf = self.cfg["confirm"]
        p["since"] += 1
        p["streak"] = p["streak"] + 1 if self._confirms(b, p) else 0
        if p["streak"] >= int(cf["bars"]):
            p["state"] = "CONFIRMED"
        elif p["since"] >= int(cf["expiry_bars"]):
            self.pend, self.pend_event = None, "OPT_CONFIRM_EXPIRED"

    def _stop_mult(self, r):
        sm = self.cfg.get("stop_mult")
        if not sm or r.plan is None or float(sm["k"]) == 1.0:
            return
        pl, k = r.plan, float(sm["k"])
        e, s = pl["entry_ref"], pl["stop"]
        pl["frozen"] = {**(pl.get("frozen") or {}), "stop_mult": {"k": k, "original_stop": s}}
        pl["stop"] = e - k * (e - s)                                    # same formula for long and short (mirror)
        r.conditions.append({"name": "opt:stop_mult", "passed": True, "value": round(pl["stop"], 8),
                             "rule": f"stop = giriş − {k} × (giriş − asıl stop {s})"})
        r.reason_codes.append("OPT_STOP_MULT_APPLIED")

    def _cond_confirm(self, r, passed, rule):
        r.conditions.append({"name": "opt:confirm", "passed": passed, "value": None, "rule": rule})

    def _release(self, r, p, b):
        """The held entry is confirmed on THIS closed bar: plan copy, entry_ref = confirming close, ORIGINAL stop."""
        self.pend = None
        plan = copy.deepcopy(p["plan"])
        plan["entry_ref"], plan["tf_bar_open_ms"] = b.c, b.open_ms
        plan["frozen"] = {**(plan.get("frozen") or {}),
                          "confirm": {"signal_bar": p["open_ms"], "bars": int(self.cfg["confirm"]["bars"]),
                                      "type": self.cfg["confirm"]["type"]}}
        if not (plan["stop"] < b.c if p["dir"] == "LONG" else plan["stop"] > b.c):
            r.reason_codes.append("OPT_CONFIRM_STOP_WRONG_SIDE")
            self._cond_confirm(r, False, "teyit kapanışına göre asıl stop yanlış tarafta")
            return r
        r.result, r.plan, r.reverse = p["dir"], plan, False
        r.reason_codes.append("OPT_CONFIRM_CONFIRMED")
        self._cond_confirm(r, True, f"{self.cfg['confirm']['type']} × {int(self.cfg['confirm']['bars'])} mum teyit edildi")
        self._stop_mult(r)
        return r

    def apply(self, r, has_pos: bool, tb=None):
        """Mutates the strategy Res in place.  Only an entry (flat entry or the entry half of a reverse) is filtered."""
        if r is None or not self.cfg:
            return r
        ev, self.pend_event = self.pend_event, None
        if ev:
            r.reason_codes.append(ev)
            self._cond_confirm(r, False, ev)
        entry = r.result in ("LONG", "SHORT") and r.plan is not None and (not has_pos or r.reverse)
        p = self.pend
        if p is not None:                        # exits / stop updates of r are never touched, only the entry side
            if has_pos or (entry and r.result != p["dir"]):
                self.pend = None
                r.reason_codes.append("OPT_CONFIRM_CANCELLED_OPPOSITE")
                self._cond_confirm(r, False, "karşı sinyal veya açık pozisyon")
            elif entry:
                self.pend = None                 # a fresh same-direction signal replaces the held one
                r.reason_codes.append("OPT_CONFIRM_SUPERSEDED")
            elif p["state"] == "CONFIRMED" and r.result in ("HOLD", "NONE"):
                return self._release(r, p, tb or self.last_bar)
        if r.result not in ("LONG", "SHORT") or r.plan is None:
            return r
        if has_pos and not r.reverse:
            return r
        failed = []
        for fid in sorted(self.checks):
            ok, val, rule = self._check(fid, self.cfg[fid], r.result)
            # OPT-005 T01: a missing value is WARMUP while the filter has seen fewer bars than it needs (normal after a
            # start / new symbol), otherwise DATA_MISSING (volume missing, HTF bucket gap, zero variance)
            vol_gone = fid in ("volume_z", "vwap_slope", "vwap_residual_z") and bool(self.vols) and self.vols[-1] is None
            miss = None if ok is not None else ("WARMUP" if self.bar < self.need(fid) and not vol_gone else "DATA_MISSING")
            r.conditions.append({"name": f"opt:{fid}", "passed": bool(ok), "value": None if val is None else
                                 (round(float(val), 8) if isinstance(val, (int, float)) else val),
                                 "rule": rule + ("" if miss is None else
                                                 f" - {miss} ({self.bar}/{self.need(fid)} mum)" if miss == "WARMUP"
                                                 else " - DATA_MISSING")})
            if not ok:
                failed.append(fid if miss is None else f"{fid}:{miss}")
        if "cooldown" in self.cfg and not failed:
            self.last_entry_bar = self.bar
        if failed:
            r.reason_codes.append("OPT_FILTER_BLOCKED:" + ",".join(failed))
            r.result, r.plan, r.reverse = "NONE", None, False
        elif "confirm" in self.cfg:              # hold the entry: copy of the plan + signal bar h / l / c
            b = tb or self.last_bar
            self.pend = {"dir": r.result, "plan": copy.deepcopy(r.plan), "open_ms": b.open_ms, "h": b.h, "l": b.l, "c": b.c,
                         "since": 0, "streak": 0, "state": "PENDING"}
            r.reason_codes.append("OPT_CONFIRM_PENDING")
            self._cond_confirm(r, False, f"{self.cfg['confirm']['type']}: teyit bekleniyor")
            r.result, r.plan, r.reverse = "NONE", None, False
        else:
            self._stop_mult(r)
        return r
