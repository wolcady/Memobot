"""What each strategy really uses, for the decision chart (Telegram / analysis).

For every bar-driven strategy this module reads - AFTER (or, where the strategy uses the value from before
the bar, BEFORE) ``on_bar`` - the indicator values the strategy itself just computed, and, from the frozen
plan of a signal, the levels / zones / structures it recorded.  Nothing is recomputed with other settings,
nothing is estimated: a value the strategy did not have is ``None`` and is drawn as missing.

It lives outside strategies.py on purpose: the S01-S10 class sources stay byte-identical (their hash is
pinned by a test); this module only READS their state.

Strategy 11 (Lead-Lag) is not bar-driven (own 10-minute clock, 1m feed): no bar chart; text fallback.
"""
from __future__ import annotations

from collections import deque

SCHEMA = "chart-1"
KEEP = 80                                             # strategy-timeframe bars kept for the chart

# meta: key -> (label, pane, colour, style)   pane: "price" | "sub"
_M = {
    "S01_ALPHATREND": {"at": ("AlphaTrend", "price", "#7e57c2", "-"), "at2": ("AlphaTrend[2]", "price", "#b39ddb", "--"),
                       "osc": ("MFI/RSI (AP) · 50 eşiği", "sub", "#5c6bc0", "-")},
    "S02_EMA_TREND": {"ef": ("EMA tetik (vars. 20)", "price", "#f9a825", "-"), "em": ("EMA filtre hızlı (vars. 50)", "price", "#ef6c00", "-"),
                      "es": ("EMA filtre yavaş (vars. 200)", "price", "#6d4c41", "-")},
    "S03_FVG": {"ema": ("EMA (vars. 200) filtre", "price", "#6d4c41", "-")},
    "S04_DONCHIAN": {"hh": ("Donchian üst (önceki N, sinyal mumu hariç)", "price", "#00897b", "-"),
                     "ll": ("Donchian alt (önceki N)", "price", "#00897b", "--")},
    "S05_RANGE_MEANREV": {"up": ("Bollinger üst", "price", "#78909c", "--"), "mid": ("Bollinger orta (hedef)", "price", "#546e7a", "-"),
                          "lo": ("Bollinger alt", "price", "#78909c", "--"), "rsi": ("RSI (vars. 7)", "sub", "#5c6bc0", "-"),
                          "adx": ("ADX 1s (HTF filtresi, vars. < 20)", "sub", "#8d6e63", "-")},
    "S06_VWAP_RECLAIM": {"vwap": ("Günlük VWAP (UTC)", "price", "#8e24aa", "-")},
    "S07_SQUEEZE": {"bu": ("Bollinger üst", "price", "#78909c", "--"), "bl": ("Bollinger alt", "price", "#78909c", "--"),
                    "ku": ("Keltner üst", "price", "#26a69a", "-"), "kl": ("Keltner alt", "price", "#26a69a", "-"),
                    "vol": ("Hacim", "sub", "#90a4ae", "bar"), "med": ("Hacim medyanı (önceki N)", "sub", "#37474f", "-")},
    "S08_FUNDING_OI": {"swh": ("Salınım tepesi (son N)", "price", "#00897b", "--"), "swl": ("Salınım dibi (son N)", "price", "#00897b", "--")},
    "S09_PREV_DAY_FAIL": {"pdh": ("Önceki gün tepesi (PDH)", "price", "#3949ab", "-"), "pdl": ("Önceki gün dibi (PDL)", "price", "#3949ab", "--"),
                          "vwap": ("Günlük VWAP", "price", "#8e24aa", ":")},
    "S10_CVD_DIVERGENCE": {"cvd": ("CVD (taker alış − satış)", "sub", "#5c6bc0", "-")},
    "S12_FIBONACCI_TREND_PULLBACK": {"e50": ("EMA50 (4s)", "price", "#ef6c00", "-"), "e200": ("EMA200 (4s)", "price", "#6d4c41", "-")},
    "S13_ORDER_BLOCK_BOS_RETEST": {"e50": ("EMA50 4s (HTF trend)", "price", "#ef6c00", "-"), "e200": ("EMA200 4s (HTF trend)", "price", "#6d4c41", "-")},
    "S14_SUPPLY_DEMAND_RETEST": {"e50": ("EMA50 4s (HTF trend)", "price", "#ef6c00", "-"), "e200": ("EMA200 4s (HTF trend)", "price", "#6d4c41", "-")},
    "S15_PIVOT_SR_BREAKOUT_RETEST": {},
    "S16_SMC_SWEEP_MSS_RETEST": {},
    "S18_INTRADAY_MOMENTUM": {"dopen": ("Gün açılışı (UTC) - yalnızca eski mod", "price", "#3949ab", "--"),
                              "ema20": ("EMA20", "price", "#00897b", "-"), "ema50": ("EMA50", "price", "#fb8c00", "-"),
                              "ema200": ("EMA200", "price", "#6d4c41", "-")},
    "S20_SUPERTREND": {},          # S15/S16 ile aynı desen: ayrı bir seri kaydedilmiyor, ham mum + sinyal yeter
    "S21_ELLIOTT_WAVE": {},
}
SUB_REFS = {"S01_ALPHATREND": [50], "S05_RANGE_MEANREV": [20, 30, 70]}
NOTES = {
    "S08_FUNDING_OI": ["Fonlama ve açık pozisyon dağılımı mum grafiğine çizilmez; karar anındaki değerler kutuda yazılıdır."],
    "S10_CVD_DIVERGENCE": ["Uyumsuzluk pivotunun tarihi kayıtlı değil; yalnızca pivot fiyatı çizilir."],
    "S03_FVG": ["FVG'nin oluşum zamanı plan kaydında yok: bölge sinyal mumuna kadar gösterilir, başlangıcı işaretlenmez."],
}
UNSUPPORTED = {"S11_CROSS_CRYPTO_LEAD_LAG": "S11 mum tabanlı değil (1 dk akış, 10 dakikalık saat): grafik yok, metin bildirimi.",
               "S17_COINTEGRATION_PAIRS": "S17 iki bacaklı ve motora bağlı değil (NOT_CONNECTED): grafik yok.",
               "S19_CROSS_SECTIONAL_MOMENTUM": "S19 kesitsel ve motora bağlı değil (NOT_CONNECTED): grafik yok."}


def supported(sid) -> bool:
    return sid in _M


def _r(x):
    if x is None:
        return None
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return float(f"{f:.10g}") if f == f else None


def _v(o):
    return None if o is None else getattr(o, "v", None)


# ------------------------------------------------------------------ per-bar values the strategy used
def pre(sid, o) -> dict:
    """Values the strategy reads BEFORE adding this bar (window of previous bars)."""
    if sid == "S04_DONCHIAN":
        return {"hh": o.hi.max(), "ll": o.lo.min()}
    if sid == "S07_SQUEEZE":
        return {"med": o.vol.median()}
    return {}


def post(sid, o, b, before) -> dict:
    p = getattr(o, "p", {})
    if sid == "S01_ALPHATREND":
        m = _v(o.mfi)
        osc = m if (p.get("use_mfi") and b.v is not None and m is not None) else _v(o.rsi)
        ok = _v(o.atr) is not None and osc is not None and len(o.at) > 0
        a = list(o.at)
        return {"at": a[-1] if ok else None, "at2": a[-3] if ok and len(a) >= 3 else None, "osc": osc}
    if sid == "S02_EMA_TREND":
        return {"ef": _v(o.ef), "em": _v(o.em), "es": _v(o.es)}
    if sid == "S03_FVG":
        return {"ema": _v(o.ema)}
    if sid == "S04_DONCHIAN":
        return dict(before)
    if sid == "S05_RANGE_MEANREV":
        mid, sd = o.bb.value, o.bb.stdev
        k = p.get("bb_k", 2.0)
        return {"mid": mid, "up": None if mid is None or sd is None else mid + k * sd,
                "lo": None if mid is None or sd is None else mid - k * sd, "rsi": _v(o.rsi), "adx": o.adx_v}
    if sid == "S06_VWAP_RECLAIM":
        return {"vwap": o.pv}
    if sid == "S18_INTRADAY_MOMENTUM":
        return {"dopen": o.day_open, "ema20": getattr(o.e_f, "v", None), "ema50": getattr(o.e_m, "v", None),
                "ema200": getattr(o.e_s, "v", None)}
    if sid == "S07_SQUEEZE":
        mid, sd, e, ka = o.bb.value, o.bb.stdev, _v(o.kce), _v(o.kca)
        k, km = p.get("bb_k", 2.0), p.get("kc_mult", 1.5)
        return {"bu": None if mid is None or sd is None else mid + k * sd, "bl": None if mid is None or sd is None else mid - k * sd,
                "ku": None if e is None or ka is None else e + km * ka, "kl": None if e is None or ka is None else e - km * ka,
                "vol": b.v, "med": before.get("med")}
    if sid == "S08_FUNDING_OI":
        full = len(o.hi) == o.hi.maxlen
        return {"swh": max(o.hi)[0] if full else None, "swl": min(o.lo)[0] if full else None}
    if sid == "S09_PREV_DAY_FAIL":
        pdv = o.pd or {}
        return {"pdh": pdv.get("hi"), "pdl": pdv.get("lo"),
                "vwap": None if o.vbad or not o.cv else o.cq / o.cv}
    if sid == "S10_CVD_DIVERGENCE":
        return {"cvd": o.cvd if getattr(b, "delta", None) is not None else None}
    if sid == "S12_FIBONACCI_TREND_PULLBACK":
        return {"e50": _v(o.e50), "e200": _v(o.e200)}
    if sid in ("S13_ORDER_BLOCK_BOS_RETEST", "S14_SUPPLY_DEMAND_RETEST"):
        tv = o.trend_vals or {}
        return {"e50": tv.get("ema50_4h"), "e200": tv.get("ema200_4h")}
    return {}


def htf_text(sid, o) -> str | None:
    """The higher-time-frame filter as it stood at the decision (text on the chart)."""
    if sid == "S05_RANGE_MEANREV":
        a = o.adx_v
        return None if a is None else f"1s ADX {a:.1f} (yatay rejim için < {o.p.get('adx_max')})"
    if sid in ("S13_ORDER_BLOCK_BOS_RETEST", "S14_SUPPLY_DEMAND_RETEST"):
        tv = o.trend_vals or {}
        if tv.get("ema50_4h") is None or tv.get("ema200_4h") is None:
            return "4s trend: veri yetersiz"
        return f"4s trend: EMA50 {tv['ema50_4h']:.6g} {'>' if o.trend == 'LONG' else '<'} EMA200 {tv['ema200_4h']:.6g} → {o.trend or 'yok'}"
    if sid == "S16_SMC_SWEEP_MSS_RETEST":
        br = o.h_break or {}
        if o.h_dir is None:
            return "1s yön: yok (" + ("iki yön aynı mumda kırıldı" if o.h_conflict else "teyitli kırılım yok") + ")"
        pv = (br.get("pivot") or {}).get("price")
        return (f"1s yön: {'YUKARI → yalnızca LONG' if o.h_dir == 'LONG' else 'AŞAĞI → yalnızca SHORT'}"
                f" (kırılan pivot {pv:.6g})" if pv is not None else f"1s yön: {o.h_dir}")
    if sid == "S12_FIBONACCI_TREND_PULLBACK":
        e50, e200 = _v(o.e50), _v(o.e200)
        return None if e50 is None or e200 is None else f"4s trend: EMA50 {e50:.6g} / EMA200 {e200:.6g}"
    return None


# ------------------------------------------------------------------ levels / zones from the frozen plan
def _bar_mark(label, bar, kind="bar", color="#455a64"):
    if not bar:
        return None
    return {"kind": kind, "label": label, "t0": bar.get("open_ms"), "t1": bar.get("close_ms"), "h": bar.get("h"),
            "l": bar.get("l"), "color": color}


def marks(sid, plan) -> list[dict]:
    fz = (plan or {}).get("frozen") or {}
    out = []

    def hl(label, y, color="#455a64", style="--", t0=None):
        if y is not None:
            out.append({"kind": "hline", "label": label, "y": _r(y), "color": color, "style": style, "t0": t0})

    def zone(label, lo, hi, color, t0=None, strong=False):
        if lo is not None and hi is not None:
            out.append({"kind": "zone", "label": label, "lo": _r(min(lo, hi)), "hi": _r(max(lo, hi)), "color": color,
                        "t0": t0, "strong": strong})

    def pt(label, t, y, color="#455a64", marker="o"):
        if t is not None and y is not None:
            out.append({"kind": "point", "label": label, "t": t, "y": _r(y), "color": color, "marker": marker})

    if sid == "S03_FVG":
        zone("FVG", fz.get("fvg_bottom"), fz.get("fvg_top"), "#42a5f5")
    elif sid == "S05_RANGE_MEANREV":
        hl("Hedef: orta band (sinyal anı)", fz.get("bb_mid"), "#2e7d32")
    elif sid == "S06_VWAP_RECLAIM":
        hl("VWAP (sinyal anı)", fz.get("vwap"), "#8e24aa")
    elif sid == "S07_SQUEEZE":
        hl("Keltner üst (sinyal)", fz.get("keltner_up"), "#26a69a", ":")
        hl("Keltner alt (sinyal)", fz.get("keltner_lo"), "#26a69a", ":")
    elif sid == "S09_PREV_DAY_FAIL":
        hl("PDH", fz.get("pdh"), "#3949ab", "-")
        hl("PDL", fz.get("pdl"), "#3949ab", "-")
    elif sid == "S10_CVD_DIVERGENCE":
        hl("Uyumsuzluk pivotu", fz.get("pivot_price"), "#5c6bc0")
    elif sid == "S12_FIBONACCI_TREND_PULLBACK":
        s0, s1 = fz.get("swing_start") or {}, fz.get("swing_end") or {}
        pt("Swing başlangıcı", s0.get("bar_open_ms"), s0.get("price"), "#6d4c41", "s")
        pt("Swing sonu", s1.get("bar_open_ms"), s1.get("price"), "#6d4c41", "s")
        lv = fz.get("fib_levels") or {}
        for k, v in (lv.items() if isinstance(lv, dict) else []):
            hl(f"Fib {k}", v, "#9e9d24", ":", fz.get("swing_anchored_ms"))
        z = fz.get("fib_zone")
        if isinstance(z, (list, tuple)) and len(z) == 2:
            zone("Fib %38,2–%61,8 alanı", z[0], z[1], "#cddc39", fz.get("swing_anchored_ms"), True)
    elif sid == "S13_ORDER_BLOCK_BOS_RETEST":
        ob = fz.get("order_block") or {}
        bos = fz.get("bos_bar") or {}
        zone("Order block", ob.get("low"), ob.get("high"), "#42a5f5", bos.get("close_ms"), True)
        pv = fz.get("bos_pivot") or {}
        hl("BOS swing seviyesi", pv.get("price"), "#455a64", "--", pv.get("bar_open_ms"))
        out.append(_bar_mark("BOS", bos))
        out.append(_bar_mark("OB mumu", ob.get("ob_bar"), "bar", "#1e88e5"))
    elif sid == "S14_SUPPLY_DEMAND_RETEST":
        z = fz.get("zone") or {}
        zone("Arz/talep bölgesi", z.get("low"), z.get("high"), "#42a5f5", z.get("active_ms"), True)
        hl("Uzak sınır (distal)", z.get("distal"), "#455a64", ":", z.get("active_ms"))
        out.append(_bar_mark("Displacement (4s)", z.get("displacement_bar")))
    elif sid == "S15_PIVOT_SR_BREAKOUT_RETEST":
        lv = fz.get("level") or {}
        zone(f"{lv.get('type') or 'Seviye'} bandı (4s)", lv.get("lo"), lv.get("hi"), "#42a5f5", lv.get("valid_from_ms"), True)
        out.append(_bar_mark("Kırılım", fz.get("breakout_bar")))
        cl = fz.get("counter_level") or {}
        zone("Karşı seviye", cl.get("lo"), cl.get("hi"), "#bdbdbd")
    elif sid == "S16_SMC_SWEEP_MSS_RETEST":
        sw = fz.get("sweep") or {}
        sp = sw.get("swept_pivot") or {}
        hl("Süpürülen likidite", sp.get("price"), "#6a1b9a", "--", sp.get("bar_open_ms"))
        pt("Likidite pivotu", sp.get("bar_open_ms"), sp.get("price"), "#6a1b9a", "o")
        out.append(_bar_mark("Sweep", sw.get("sweep_bar"), "bar", "#6a1b9a"))
        ms = fz.get("mss") or {}
        lp = ms.get("level_pivot") or {}
        hl("MSS seviyesi (internal)", lp.get("price"), "#455a64", "--", lp.get("bar_open_ms"))
        out.append(_bar_mark(f"MSS ({(ms.get('displacement') or {}).get('ratio', 0):.2f}×ATR)", ms.get("bar")))
        ch = (fz.get("chosen_zone") or {}).get("type")
        f, ob = fz.get("fvg"), fz.get("order_block")
        if f:
            zone("FVG", f.get("low"), f.get("high"), "#42a5f5", f.get("active_ms"), ch == "FVG")
        if ob:
            zone("Order block", ob.get("low"), ob.get("high"), "#ab47bc", ob.get("active_ms"), ch == "OB")
        hl("Geçersizlik (sweep ucu)", fz.get("invalidation_level"), "#c62828", ":", (sw.get("sweep_bar") or {}).get("open_ms"))
        br = ((fz.get("htf_1h") or {}).get("break") or {})
        pv = (br.get("pivot") or {}).get("price")
        hl("1s kırılan pivot (yön)", pv, "#8d6e63", "-.")
    return [m for m in out if m]


def info(sid, plan) -> list[str]:
    """Recorded values that are not prices (shown as text in the chart box)."""
    fz = (plan or {}).get("frozen") or {}
    if sid == "S08_FUNDING_OI":
        return [f"Fonlama {fz.get('funding_rate')} (yüzdelik {fz.get('funding_pct')})",
                f"OI 24s değişim {fz.get('oi_change')} (yüzdelik {fz.get('oi_pct')})"]
    if sid == "S16_SMC_SWEEP_MSS_RETEST":
        return [fz.get("disclaimer") or ""]
    return []


# ------------------------------------------------------------------ recorder (one per strategy instance)
class Recorder:
    def __init__(self, sid, tf_ms):
        self.sid, self.tf_ms = sid, tf_ms
        self.bars: deque = deque(maxlen=KEEP)
        self.vals: deque = deque(maxlen=KEEP)
        self._pre = {}

    def before(self, o):
        try:
            self._pre = pre(self.sid, o)
        except Exception:                                # noqa: BLE001 - a chart never breaks a strategy
            self._pre = {}

    def after(self, o, b):
        try:
            v = post(self.sid, o, b, self._pre)
        except Exception:                                # noqa: BLE001
            v = {}
        self.bars.append([b.open_ms, _r(b.o), _r(b.h), _r(b.l), _r(b.c)])
        self.vals.append({k: _r(x) for k, x in v.items()})

    def payload(self, o, plan, htf_tf=None) -> dict:
        meta = _M.get(self.sid, {})
        keys = list(meta)
        series = {k: [v.get(k) for v in self.vals] for k in keys}
        try:
            ht = htf_text(self.sid, o)
        except Exception:                                # noqa: BLE001
            ht = None
        try:
            mk = marks(self.sid, plan)
            extra = info(self.sid, plan)
        except Exception:                                # noqa: BLE001
            mk, extra = [], ["seviye / bölge kaydı okunamadı"]
        return {"schema": SCHEMA, "strategy_id": self.sid, "tf_ms": self.tf_ms, "htf": htf_tf,
                "decision_bar_open_ms": self.bars[-1][0] if self.bars else None,
                "bars": [list(x) for x in self.bars], "series": series,
                "meta": {k: {"label": m[0], "pane": m[1], "color": m[2], "style": m[3]} for k, m in meta.items()},
                "sub_refs": SUB_REFS.get(self.sid, []), "htf_text": ht, "marks": mk, "info": [x for x in extra if x],
                "notes": list(NOTES.get(self.sid, [])),
                "source": "karar anındaki kapanmış mumlar ve stratejinin o an hesapladığı değerler (sonradan değişmez)"}
