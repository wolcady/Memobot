"""Strategies 12-15: structural research candidates (Fibonacci pullback, order block, supply/demand,
pivot support/resistance).  Same contract as strategies 1-10 (strategies.Base): they read ONLY closed
bars of their fixed time frames (built from verified 15m candles, UTC aligned, a bucket only when all
of its 15m bars exist), return a raw technical result with every condition, and never size, fill,
look at news or manage exits - the initial stop is structural; exits are the common Risk Manager
trailing stop / Risk / Execution rules.  No fixed profit target.

Causality rules shared by all four
  * a swing pivot (3 left / 3 right) exists only after its 3 right-hand bars have CLOSED
    (Pivots below); a pivot is never used before its confirmation time;
  * a structure (swing, order block, zone, level) is stored with the time it became known
    (``active_ms`` = close of the bar that completed it) and is only tested by bars that OPEN at or
    after that time; its geometry is frozen in the record and never redrawn from later data;
  * "body >= x * ATR" uses the ATR known BEFORE that bar (the previous closed bar), so a large bar
    cannot inflate its own threshold; stop buffers use the ATR known at the signal close;
  * prices are rounded to the symbol's tickSize (exchangeInfo PRICE_FILTER) in the protective
    direction (LONG stop down, SHORT stop up); an unknown tick size blocks the signal
    (TICK_SIZE_UNKNOWN) - it is never assumed.

These are research / backtest candidates.  Nothing here claims they are profitable.
"""
from __future__ import annotations

from collections import deque
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from .ind import ATR, EMA
from .strategies import Base, P, cond

PIVOT_LEFT = PIVOT_RIGHT = 3


# ------------------------------------------------------------------------------ helpers
def tick_of(ctx) -> float | None:
    v = (ctx or {}).get("tick")
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f > 0 else None


def to_tick(price: float, tick: float, direction: str) -> float:
    """Protective rounding of a stop: LONG -> down, SHORT -> up (Decimal, no float drift)."""
    t, p = Decimal(str(tick)), Decimal(repr(float(price)))
    q = (p / t).to_integral_value(rounding=ROUND_FLOOR if direction == "LONG" else ROUND_CEILING) * t
    return float(q)


def upper_q(b) -> bool:
    """Close in the upper 25% of the bar's range."""
    return b.h > b.l and (b.c - b.l) >= 0.75 * (b.h - b.l)


def lower_q(b) -> bool:
    return b.h > b.l and (b.h - b.c) >= 0.75 * (b.h - b.l)


def bx(b) -> dict:
    """A closed bar as recorded in the decision snapshot."""
    return {"open_ms": b.open_ms, "close_ms": b.close_ms, "o": b.o, "h": b.h, "l": b.l, "c": b.c}


class Pivots:
    """Swing pivots confirmed only after `right` further bars have CLOSED.  Strict: the pivot bar's
    high (low) is higher (lower) than every other bar of the left+right window."""

    def __init__(self, left=PIVOT_LEFT, right=PIVOT_RIGHT):
        self.L, self.R = left, right
        self.win = deque(maxlen=left + right + 1)
        self.n = 0

    def update(self, b) -> list[dict]:
        self.n += 1
        self.win.append((self.n, b))
        out = []
        if len(self.win) == self.win.maxlen:
            k, c = self.win[self.L]
            others = [x for j, (_, x) in enumerate(self.win) if j != self.L]
            base = {"i": k, "bar_open_ms": c.open_ms, "confirmed_ms": b.close_ms, "confirm_i": self.n}
            if all(c.h > x.h for x in others):
                out.append({**base, "kind": "H", "price": c.h})
            if all(c.l < x.l for x in others):
                out.append({**base, "kind": "L", "price": c.l})
        return out


def _buffer(tick, atr, k):
    return max(tick, k * atr)


class _Struct(Base):
    research = True
    version = "0.1.0"

    def _stop(self, d, level, atr, k):
        """Structural stop beyond `level` by max(1 tick, k x ATR), rounded protectively."""
        buf = _buffer(self.tick, atr, k)
        raw = level - buf if d == "LONG" else level + buf
        return to_tick(raw, self.tick, d), buf


# ============================================================================== 12
class S12FibPullback(_Struct):
    sid, name = "S12_FIBONACCI_TREND_PULLBACK", "Fibonacci Trend Geri Çekilmesi"
    desc = "4 saatlik EMA50/EMA200 trendi yönünde, teyitli son swing'in %38,2–%61,8 geri çekilme alanında teyit kapanışı."
    default_tf, tfs = "4h", ("4h",)
    methodology = [{"timeframe": "4h", "role": "analiz: EMA50/EMA200 trend, 3 sol / 3 sağ pivot, Fibonacci alanı, teyit mumu"}]
    rules = ["Yalnızca kapanmış 4 saatlik mumlar (16 eksiksiz 15 dk mumdan, UTC sınırlı). EMA50 > EMA200: yalnızca LONG; "
             "EMA50 < EMA200: yalnızca SHORT; eşitlik / yetersiz geçmiş: yeni pozisyon yok.",
             "Pivot (3 sol / 3 sağ) üç sağ mum kapanınca teyitli. LONG swing: teyitli pivot low → onu izleyen teyitli pivot high "
             "(low swing'in en düşük, high en yüksek noktası olmalı); SHORT tersi. Swing, high/low teyit edildiği anda sabitlenir.",
             "Fib seviyeleri swing low'dan high'a (LONG) / high'dan low'a (SHORT): %38,2, %50, %61,8. Fırsat alanı %38,2–%61,8.",
             "LONG: sabitlenmeden sonra kapanan 4s mum alanı test eder (dip ≤ %38,2), yeşil kapanır ve %38,2'nin üzerinde kapanır. SHORT tersi.",
             "Swing başlangıcının (LONG: swing low) ötesinde kapanış setup'ı iptal eder. Bir swing en fazla bir sinyal üretir; "
             "yeni sinyal için yeni teyitli swing gerekir; yeni swing eskisinin yerine geçer, eski seviyeler yeniden çizilmez.",
             "Stop: swing başlangıcının ötesi, tampon max(1 tick, k × ATR14 4s) (k ayarlanabilir, vars. 0,10), tick'e yuvarlanır. "
             "Sabit hedef yok: ortak takip eden stop. Boyut ve nihai onay Risk Ajanı'nda. Kârlılık iddiası yoktur."]
    PARAMS = {"stop_buf_atr": P(0.10, "Stop tamponu (ATR14 çarpanı; en az 1 tick)", 0.0, 2.0, 0.05)}
    FIB = (0.382, 0.5, 0.618)

    def reset(self):
        super().reset()
        self.e50, self.e200, self.atr, self.piv = EMA(50), EMA(200), ATR(14), Pivots()
        self.n = 0
        self.hist = deque(maxlen=400)
        self.lows, self.highs = deque(maxlen=8), deque(maxlen=8)
        self.setup = {"LONG": None, "SHORT": None}

    def need_bars(self):
        return 210

    def _make(self, d, a, z, now_ms):
        """d=LONG: a = pivot low (start), z = pivot high (end) - and vice versa."""
        bars = [b for i, b in self.hist if i >= a["i"]]
        if not bars:
            return None
        if d == "LONG":
            if not (a["price"] < z["price"]) or min(b.l for b in bars) < a["price"] or \
                    max(b.h for i, b in self.hist if a["i"] <= i <= z["i"]) > z["price"]:
                return None
            rng = z["price"] - a["price"]
            lv = {f"{r * 100:.1f}": z["price"] - r * rng for r in self.FIB}
        else:
            if not (a["price"] > z["price"]) or max(b.h for b in bars) > a["price"] or \
                    min(b.l for i, b in self.hist if a["i"] <= i <= z["i"]) < z["price"]:
                return None
            rng = a["price"] - z["price"]
            lv = {f"{r * 100:.1f}": z["price"] + r * rng for r in self.FIB}
        return {"dir": d, "start": a, "end": z, "levels": lv, "zone": sorted((lv["38.2"], lv["61.8"])),
                "anchored_ms": now_ms, "id": f"fib{a['bar_open_ms']}-{z['bar_open_ms']}"}

    def on_bar(self, b, ctx):
        e50, e200, atr = self.e50.update(b.c), self.e200.update(b.c), self.atr.update(b.h, b.l, b.c)
        self.n += 1
        self.hist.append((self.n, b))
        out = self.res(b)
        cs, why = out.conditions, out.reason_codes
        trend = None if (e50 is None or e200 is None or e50 == e200) else ("LONG" if e50 > e200 else "SHORT")
        cs.append(cond("ema50_vs_ema200_4h", trend is not None, None if trend is None else e50 - e200,
                       "EMA50 > EMA200 → LONG, < → SHORT, eşit/eksik → yeni pozisyon yok"))
        sig = None
        # 1) existing setups (anchored before this bar) - invalidation / confirmation
        for d in ("LONG", "SHORT"):
            s = self.setup[d]
            if s is None or b.open_ms < s["anchored_ms"]:
                continue
            f382, start = s["levels"]["38.2"], s["start"]["price"]
            if (d == "LONG" and b.c < start) or (d == "SHORT" and b.c > start):
                self.setup[d] = None
                why.append(f"{d}_SETUP_INVALIDATED_SWING_START_BROKEN")
                continue
            touch = b.l <= f382 if d == "LONG" else b.h >= f382
            conf = touch and ((b.c > b.o and b.c > f382) if d == "LONG" else (b.c < b.o and b.c < f382))
            cs.append(cond(f"{d.lower()}_fib_zone_test_and_confirm", conf, b.c,
                           f"alan {s['zone'][0]:.6g}–{s['zone'][1]:.6g}; teyit: "
                           + ("yeşil ve %38,2 üstünde kapanış" if d == "LONG" else "kırmızı ve %38,2 altında kapanış")))
            if conf:
                if trend != d:
                    why.append("TREND_FILTER_MISMATCH")
                elif sig is None:
                    sig = s
        # 2) new pivots confirmed by this bar -> new swing (applies from the NEXT bar)
        for pv in self.piv.update(b):
            if pv["kind"] == "L":
                self.lows.append(pv)
                h = next((x for x in reversed(self.highs) if x["i"] < pv["i"]), None)
                if h is not None:
                    s = self._make("SHORT", h, pv, b.close_ms)
                    if s:
                        self.setup["SHORT"] = s
            else:
                self.highs.append(pv)
                lo = next((x for x in reversed(self.lows) if x["i"] < pv["i"]), None)
                if lo is not None:
                    s = self._make("LONG", lo, pv, b.close_ms)
                    if s:
                        self.setup["LONG"] = s
        if atr is None or e200 is None:
            out.result = "HOLD"
            why.append("WARMUP")
            return out
        if trend is None:
            why.append("EMA50_EQUALS_EMA200")
        if sig is None:
            if not why:
                why.append("NO_CONFIRMED_SETUP_TRIGGER")
            return out
        d = sig["dir"]
        self.setup[d] = None                                     # one swing -> at most one signal
        if ctx.get("pos") is not None:
            why.append("OWN_POSITION_OPEN")
            return out
        if self.tick is None:
            why.append("TICK_SIZE_UNKNOWN")
            return out
        stop, buf = self._stop(d, sig["start"]["price"], atr, self.p["stop_buf_atr"])
        if not self.side_ok(d, b.c, stop):
            why.append("STOP_WRONG_SIDE")
            return out
        out.result = d
        out.plan = self.plan(d, b, stop, setup=sig["id"], stop_rule="swing başlangıcı ∓ max(1 tick, k×ATR14 4s), tick'e yuvarlı",
                             frozen={"swing_start": sig["start"], "swing_end": sig["end"], "swing_anchored_ms": sig["anchored_ms"],
                                     "fib_levels": sig["levels"], "fib_zone": sig["zone"], "signal_bar": bx(b),
                                     "ema50_4h": e50, "ema200_4h": e200, "atr14_4h": atr, "stop_buffer": buf,
                                     "tick_size": self.tick, "timeframes": {"analysis": "4h"}})
        return out


# ============================================================================== 13
class S13OrderBlock(_Struct):
    sid, name = "S13_ORDER_BLOCK_BOS_RETEST", "Order Block BOS Retest"
    desc = "1 saatlik yapı kırılımından (BOS) önceki ters renkli mumun order block'una ilk retest; 4 saat EMA50/EMA200 trend filtresi."
    default_tf, tfs, htf = "1h", ("1h",), "4h"
    methodology = [{"timeframe": "1h", "role": "pivot (3/3), BOS, order block, retest teyidi, ATR14"},
                   {"timeframe": "4h", "role": "trend filtresi: EMA50 / EMA200"}]
    rules = ["4s EMA50 > EMA200: yalnızca bullish (LONG) order block; < : yalnızca bearish (SHORT); yetersiz geçmiş/eşitlik: yeni pozisyon yok.",
             "1s pivot (3/3) üç sağ mum kapanınca teyitli. Bullish BOS: kapanmış 1s mum en son teyitli swing high'ın üstünde kapanır; "
             "gövde ≥ ATR14 (1s, BOS mumundan önce bilinen). Bearish BOS tersi. Bir swing seviyesi bir BOS üretir.",
             "OB: BOS'tan önceki 1–5 tamamlanmış mum içinde BOS yönüne ters renkteki en yakın mum. Bullish OB alt = mum low, "
             "üst = mum open; bearish OB alt = mum open, üst = mum high. OB, BOS mumu kapandıktan sonra aktif; bir BOS = bir OB.",
             "Yalnızca ilk retest: OB'ye ilk dokunan kapanmış 1s mum. Bullish teyit: kapanış OB orta noktasının üstünde ve 4s trend "
             "hâlâ bullish (bearish tersi). İlk dokunuş teyitsizse OB tüketilir.",
             "Geçersizlik: 1s kapanış bullish OB altının altında / bearish OB üstünün üstünde; BOS'tan sonra 48 mum içinde retest yoksa "
             "süre dolar; 4s trend tersine dönerse bekleyen kurulum iptal.",
             "Stop: OB sınırının ötesi, tampon max(1 tick, k × ATR14 1s) (k vars. 0,10), tick'e yuvarlı. ATR×2 stop yok, sabit hedef yok: "
             "ortak takip eden stop. Backtest girişi sinyalden sonraki ilk 15 dk açılışı (ortak dolum modeli)."]
    PARAMS = {"stop_buf_atr": P(0.10, "Stop tamponu (ATR14 çarpanı; en az 1 tick)", 0.0, 2.0, 0.05)}
    OB_LOOKBACK, MAX_AGE = 5, 48

    def reset(self):
        super().reset()
        self.atr, self.piv = ATR(14), Pivots()
        self.atr_v = None
        self.e50, self.e200 = EMA(50), EMA(200)
        self.trend, self.trend_vals = None, None
        self.n = 0
        self.bars = deque(maxlen=self.OB_LOOKBACK)
        self.sh = self.sl = None                    # latest confirmed, not yet broken swing high / low
        self.obs = []

    def need_bars(self):
        return 14 + self.MAX_AGE + 10

    def need_htf(self):
        return 205

    def on_htf(self, hb):
        e50, e200 = self.e50.update(hb.c), self.e200.update(hb.c)
        self.trend = None if (e50 is None or e200 is None or e50 == e200) else ("LONG" if e50 > e200 else "SHORT")
        self.trend_vals = {"ema50_4h": e50, "ema200_4h": e200, "bar_open_ms": hb.open_ms, "close_ms": hb.close_ms}

    def on_bar(self, b, ctx):
        atr_prev = self.atr_v
        self.atr_v = atr = self.atr.update(b.h, b.l, b.c)
        self.n += 1
        out = self.res(b)
        cs, why = out.conditions, out.reason_codes
        cs.append(cond("trend_4h_ema50_vs_ema200", self.trend is not None, None if not self.trend_vals or self.trend is None
                       else self.trend_vals["ema50_4h"] - self.trend_vals["ema200_4h"], f"4s trend: {self.trend or 'yok'}"))
        sig = None
        # 1) retest of order blocks that are already active (BOS closed before this bar opened)
        keep = []
        for ob in self.obs:
            if b.open_ms < ob["active_ms"]:
                keep.append(ob)
                continue
            d = ob["dir"]
            if self.n - ob["bos_i"] > self.MAX_AGE:
                why.append("OB_EXPIRED_48")
                continue
            if self.trend != d:
                why.append("OB_CANCELLED_TREND_FLIP")
                continue
            touch = b.l <= ob["high"] if d == "LONG" else b.h >= ob["low"]
            if not touch:
                keep.append(ob)
                continue
            # first retest: the OB is used now, whatever the outcome
            if (d == "LONG" and b.c < ob["low"]) or (d == "SHORT" and b.c > ob["high"]):
                why.append("OB_INVALIDATED_CLOSE_BEYOND")
                continue
            ok = b.c > ob["mid"] if d == "LONG" else b.c < ob["mid"]
            cs.append(cond(f"{d.lower()}_ob_first_retest_mid_confirm", ok, b.c,
                           f"OB {ob['low']:.6g}–{ob['high']:.6g}, orta {ob['mid']:.6g}"))
            if not ok:
                why.append("FIRST_RETEST_NOT_CONFIRMED")
            elif sig is None or ob["bos_i"] > sig["bos_i"]:
                sig = {**ob, "retest_bar": bx(b), "age_bars": self.n - ob["bos_i"]}
        self.obs = keep
        # 2) BOS with swing levels confirmed BEFORE this bar
        for d, lvl in (("LONG", self.sh), ("SHORT", self.sl)):
            if lvl is None or atr_prev is None:
                continue
            brk = b.c > lvl["price"] if d == "LONG" else b.c < lvl["price"]
            body = abs(b.c - b.o)
            if not brk or body < atr_prev or (b.c > b.o) != (d == "LONG"):
                continue
            if d == "LONG":
                self.sh = None
            else:
                self.sl = None
            cs.append(cond(f"{'bullish' if d == 'LONG' else 'bearish'}_bos", True, b.c,
                           f"swing {lvl['price']:.6g} kırıldı, gövde {body:.6g} ≥ ATR14 {atr_prev:.6g}"))
            if self.trend != d:
                why.append("BOS_AGAINST_4H_TREND")
                continue
            cand = next((x for x in reversed(self.bars) if (x.c < x.o if d == "LONG" else x.c > x.o)), None)
            if cand is None:
                why.append("NO_OPPOSITE_CANDLE_IN_5")
                continue
            lo, hi = (cand.l, cand.o) if d == "LONG" else (cand.o, cand.h)
            if hi <= lo:
                continue
            self.obs.append({"dir": d, "low": lo, "high": hi, "mid": (lo + hi) / 2, "ob_bar": bx(cand), "bos_bar": bx(b),
                             "bos_pivot": lvl, "bos_atr14": atr_prev, "bos_i": self.n, "active_ms": b.close_ms,
                             "id": f"ob{b.open_ms}{d[0]}"})
        # 3) pivots confirmed by this bar become BOS levels from the next bar
        for pv in self.piv.update(b):
            if pv["kind"] == "H":
                self.sh = pv
            else:
                self.sl = pv
        self.bars.append(b)
        if atr is None or self.trend_vals is None:
            out.result = "HOLD"
            why.append("WARMUP")
            return out
        if sig is None:
            if not why:
                why.append("NO_ORDER_BLOCK_RETEST")
            return out
        d = sig["dir"]
        if ctx.get("pos") is not None:
            why.append("OWN_POSITION_OPEN")
            return out
        if self.tick is None:
            why.append("TICK_SIZE_UNKNOWN")
            return out
        stop, buf = self._stop(d, sig["low"] if d == "LONG" else sig["high"], atr, self.p["stop_buf_atr"])
        if not self.side_ok(d, b.c, stop):
            why.append("STOP_WRONG_SIDE")
            return out
        out.result = d
        out.plan = self.plan(d, b, stop, setup=sig["id"], stop_rule="OB sınırı ∓ max(1 tick, k×ATR14 1s), tick'e yuvarlı",
                             frozen={"order_block": {k: sig[k] for k in ("low", "high", "mid", "ob_bar")},
                                     "bos_bar": sig["bos_bar"], "bos_pivot": sig["bos_pivot"], "bos_atr14_1h": sig["bos_atr14"],
                                     "ob_age_bars": sig["age_bars"], "retest_bar": sig["retest_bar"],
                                     "trend_4h": {**self.trend_vals, "trend": self.trend}, "atr14_1h": atr, "stop_buffer": buf,
                                     "tick_size": self.tick, "timeframes": {"structure": "1h", "trend": "4h"}})
        return out


# ============================================================================== 14
class S14SupplyDemand(_Struct):
    sid, name = "S14_SUPPLY_DEMAND_RETEST", "Supply & Demand Retest"
    desc = "4 saatlik dar base + yapı kıran displacement ile oluşan arz/talep bölgesine ilk retestte 15 dakikalık teyit."
    default_tf, tfs, htf = "15m", ("15m",), "4h"
    methodology = [{"timeframe": "4h", "role": "bölge: ATR14, pivot (3/3), base + displacement/BOS, EMA50/EMA200 trend"},
                   {"timeframe": "15m", "role": "ilk retest teyidi, stop tamponu için ATR14"}]
    rules = ["4s ATR14 yalnızca kapanmış 4s mumlardan; pivot (3/3) üç sağ mum kapanınca teyitli.",
             "Base: displacement öncesi 1–4 ardışık 4s mum; toplam aralık ≤ 1,25 × ATR14 (base başlangıcında bilinen). "
             "Displacement base'ten sonraki en fazla 3 mum içinde.",
             "Bullish displacement: en son teyitli swing high üstünde kapanış, gövde ≥ 0,8 × ATR14, kapanış mum aralığının üst %25'inde, "
             "base altından kapanışa ≥ 1,0 × ATR14. Bearish tersi.",
             "Demand: distal = base en düşük low, proximal = base gövdelerinin en yüksek max(open, close). Supply: proximal = gövdelerin "
             "en düşük min(open, close), distal = base en yüksek high. Genişlik ≥ 1 tick ve ≤ 1,25 × ATR14.",
             "Bölge displacement mumu kapanınca aktif; sembol ve yön başına en fazla 3 aktif bölge (en eski silinir); 30 kapanmış 4s mum "
             "geçerli; 4s kapanış distal sınırın ötesinde → geçersiz.",
             "EMA50 > EMA200 (4s): yalnızca demand LONG; < : yalnızca supply SHORT. Yalnızca ilk retest: ilk dokunan kapanmış 15 dk mum "
             "teyit vermezse bölge kullanılmış sayılır. LONG teyit: yeşil, kapanış proximal üstünde ve aralığın üst %25'inde (SHORT tersi).",
             "Stop: distal ∓ max(1 tick, 0,10 × ATR14 15 dk), tick'e yuvarlı. Sabit hedef yok: ortak takip eden stop."]
    PARAMS = {}
    BASE_MAX, DISP_WITHIN, MAX_ZONES, ZONE_LIFE = 4, 3, 3, 30

    def reset(self):
        super().reset()
        self.atr15 = ATR(14)
        self.atr4, self.piv4, self.e50, self.e200 = ATR(14), Pivots(), EMA(50), EMA(200)
        self.atr4_v = None
        self.trend, self.trend_vals = None, None
        self.h4 = deque(maxlen=self.BASE_MAX + self.DISP_WITHIN + 2)
        self.n4 = 0
        self.sh = self.sl = None
        self.zones = {"LONG": [], "SHORT": []}
        self.events = []                        # 4h events since the last 15m evaluation (for the record)

    def need_bars(self):
        return 20

    def need_htf(self):
        return 205

    def on_htf(self, hb):
        atr_prev = self.atr4_v
        self.atr4_v = self.atr4.update(hb.h, hb.l, hb.c)
        e50, e200 = self.e50.update(hb.c), self.e200.update(hb.c)
        self.trend = None if (e50 is None or e200 is None or e50 == e200) else ("LONG" if e50 > e200 else "SHORT")
        self.trend_vals = {"ema50_4h": e50, "ema200_4h": e200, "bar_open_ms": hb.open_ms, "close_ms": hb.close_ms}
        self.n4 += 1
        # zones created earlier: expiry / distal invalidation by this 4h close
        for d in ("LONG", "SHORT"):
            keep = []
            for z in self.zones[d]:
                if self.n4 - z["created_i"] > self.ZONE_LIFE:
                    self.events.append(f"{d}_ZONE_EXPIRED")
                elif (d == "LONG" and hb.c < z["distal"]) or (d == "SHORT" and hb.c > z["distal"]):
                    self.events.append(f"{d}_ZONE_INVALIDATED_DISTAL")
                else:
                    keep.append(z)
            self.zones[d] = keep
        if atr_prev is not None:
            for d, lvl in (("LONG", self.sh), ("SHORT", self.sl)):
                if lvl is not None:
                    z = self._displacement(d, lvl, hb, atr_prev)
                    if z:
                        if d == "LONG":
                            self.sh = None
                        else:
                            self.sl = None
                        self.zones[d].append(z)
                        self.zones[d] = sorted(self.zones[d], key=lambda x: x["created_i"])[-self.MAX_ZONES:]
                        self.events.append(f"{d}_ZONE_CREATED")
        self.h4.append({"i": self.n4, "b": hb, "atr_before": atr_prev})
        for pv in self.piv4.update(hb):
            if pv["kind"] == "H":
                self.sh = pv
            else:
                self.sl = pv

    def _displacement(self, d, lvl, D, atr_ref):
        up = d == "LONG"
        if not (D.c > lvl["price"] if up else D.c < lvl["price"]):
            return None
        body = (D.c - D.o) if up else (D.o - D.c)
        if body < 0.8 * atr_ref or not (upper_q(D) if up else lower_q(D)):
            return None
        hist = {x["i"]: x for x in self.h4}
        for j in range(1, self.DISP_WITHIN + 1):              # base ends j bars before D (nearest first)
            end = self.n4 - j
            for k in range(self.BASE_MAX, 0, -1):             # fullest base that still qualifies
                idx = list(range(end - k + 1, end + 1))
                if any(i not in hist for i in idx):
                    continue
                base = [hist[i]["b"] for i in idx]
                a0 = hist[idx[0]]["atr_before"]
                if a0 is None:
                    continue
                lo, hi = min(x.l for x in base), max(x.h for x in base)
                if hi - lo > 1.25 * a0:
                    continue
                if up:
                    distal, prox = lo, max(max(x.o, x.c) for x in base)
                    dist = D.c - lo
                else:
                    distal, prox = hi, min(min(x.o, x.c) for x in base)
                    dist = hi - D.c
                width = abs(prox - distal)
                if dist < 1.0 * atr_ref or width <= 0 or width > 1.25 * a0 or (self.tick is not None and width < self.tick):
                    continue
                return {"dir": d, "distal": distal, "proximal": prox, "low": min(distal, prox), "high": max(distal, prox),
                        "base_bars": [bx(x) for x in base], "displacement_bar": bx(D), "bos_pivot": lvl,
                        "atr14_4h_at_base_start": a0, "atr14_4h_before_displacement": atr_ref, "created_i": self.n4,
                        "active_ms": D.close_ms, "id": f"sd{D.open_ms}{d[0]}"}
        return None

    def on_bar(self, b, ctx):
        atr = self.atr15.update(b.h, b.l, b.c)
        out = self.res(b)
        cs, why = out.conditions, out.reason_codes
        why += self.events
        self.events = []
        cs.append(cond("trend_4h_ema50_vs_ema200", self.trend is not None, None if self.trend is None
                       else self.trend_vals["ema50_4h"] - self.trend_vals["ema200_4h"], f"4s trend: {self.trend or 'yok'}"))
        sig = None
        for d in ("LONG", "SHORT"):
            keep = []
            for z in self.zones[d]:
                if b.open_ms < z["active_ms"]:
                    keep.append(z)
                    continue
                touch = b.l <= z["proximal"] if d == "LONG" else b.h >= z["proximal"]
                if not touch:
                    keep.append(z)
                    continue
                # first retest -> the zone is used, confirmed or not
                ok = (b.c > b.o and b.c > z["proximal"] and upper_q(b)) if d == "LONG" else \
                     (b.c < b.o and b.c < z["proximal"] and lower_q(b))
                cs.append(cond(f"{'demand' if d == 'LONG' else 'supply'}_first_retest_confirm", ok, b.c,
                               f"bölge {z['low']:.6g}–{z['high']:.6g}"))
                if not ok:
                    why.append("FIRST_RETEST_NOT_CONFIRMED")
                elif self.trend != d:
                    why.append("TREND_FILTER_MISMATCH")
                elif sig is None:
                    sig = {**z, "retest_bar": bx(b)}
            self.zones[d] = keep
        if atr is None or self.trend_vals is None:
            out.result = "HOLD"
            why.append("WARMUP")
            return out
        if sig is None:
            if not why:
                why.append("NO_ZONE_RETEST")
            return out
        d = sig["dir"]
        if ctx.get("pos") is not None:
            why.append("OWN_POSITION_OPEN")
            return out
        if self.tick is None:
            why.append("TICK_SIZE_UNKNOWN")
            return out
        stop, buf = self._stop(d, sig["distal"], atr, 0.10)
        if not self.side_ok(d, b.c, stop):
            why.append("STOP_WRONG_SIDE")
            return out
        out.result = d
        out.plan = self.plan(d, b, stop, setup=sig["id"], stop_rule="distal ∓ max(1 tick, 0,10×ATR14 15dk), tick'e yuvarlı",
                             frozen={"zone": {k: sig[k] for k in ("distal", "proximal", "low", "high", "base_bars",
                                                                 "displacement_bar", "bos_pivot", "atr14_4h_at_base_start",
                                                                 "atr14_4h_before_displacement", "active_ms")},
                                     "retest_bar": sig["retest_bar"], "trend_4h": {**self.trend_vals, "trend": self.trend},
                                     "atr14_15m": atr, "stop_buffer": buf, "tick_size": self.tick,
                                     "timeframes": {"zone": "4h", "confirm": "15m", "trend": "4h"}})
        return out


# ============================================================================== 15
class S15PivotSR(_Struct):
    sid, name = "S15_PIVOT_SR_BREAKOUT_RETEST", "Pivot Destek/Direnç Kırılımı ve Retest"
    desc = "4 saatlik teyitli pivot kümelerinden yatay destek/direnç; 15 dakikalık kırılım, ilk retestte teyit. EMA filtresi yok."
    default_tf, tfs, htf = "15m", ("15m",), "4h"
    methodology = [{"timeframe": "4h", "role": "seviye: ATR14, pivot (3/3) kümeleri, 60 mum geçerlilik"},
                   {"timeframe": "15m", "role": "kırılım, ilk retest teyidi, ATR14 eşikleri ve stop tamponu"}]
    rules = ["4s ATR14 yalnızca kapanmış 4s mumlardan; pivot (3/3) üç sağ mum kapanınca teyitli. Direnç = pivot high kümesi, destek = pivot low kümesi.",
             "Küme: aynı tipte en az iki teyitli pivot, fiyat farkı ≤ 0,25 × ATR14 4s, aralarında ≥ 3 kapanmış 4s mum; bir pivot tek kümede. "
             "Küme ikinci pivot teyit edildiği anda aktif (geçmişe dönük işlem aranmaz).",
             "Bant: pivot min/max ∓ max(1 tick, 0,05 × ATR14 4s); genişlik > 0,60 × ATR14 ise kullanılmaz. Ek pivot temas sayısını artırır; "
             "geometri değişirse yeni zaman damgalı sürüm saklanır (eski sinyaller eski sürümü kullanır). Kesişen aynı tip seviyeler o andan "
             "itibaren birleşir. Seviye 60 kapanmış 4s mum geçerli.",
             "LONG kırılım: kapanmış 15 dk mum direnç üst sınırının ≥ max(1 tick, 0,05 × ATR14 15dk) üstünde kapanır (önceki kapanış bandın "
             "üstünde değilken), gövde ≥ 0,60 × ATR14 15dk, kapanış üst %25'te. Kırılımda pozisyon açılmaz; bekleyen kurulum. SHORT tersi.",
             "Retest en fazla 8 kapanmış 15 dk mum içinde: bantla kesişen ilk mum; LONG teyit: yeşil, bandın üstünde ve üst %25'te kapanış. "
             "İlk retest teyitsizse kurulum tüketilir; retest öncesi bandın altında kapanış kurulumu iptal eder.",
             "Karşıt seviye: sinyal anında bilinen en yakın karşıt 4s seviyeye mesafe < 1,5 × stop mesafesi ise işlem yok; karşıt seviye "
             "yoksa kontrol uygulanamadı olarak kaydedilir.",
             "Stop: kırılan bandın karşı sınırı ∓ max(1 tick, 0,10 × ATR14 15dk), tick'e yuvarlı. Ek EMA filtresi ve sabit hedef yok."]
    PARAMS = {}
    CLUSTER_ATR, MIN_GAP, BUF_ATR, MAX_W_ATR, LIFE = 0.25, 3, 0.05, 0.60, 60
    RETEST_BARS, BRK_ATR, BODY_ATR, STOP_ATR, COUNTER_MULT = 8, 0.05, 0.60, 0.10, 1.5

    def reset(self):
        super().reset()
        self.atr15, self.atr15_v = ATR(14), None
        self.atr4, self.piv4 = ATR(14), Pivots()
        self.atr4_v = None
        self.n4 = self.n = 0
        self.free = {"H": deque(maxlen=40), "L": deque(maxlen=40)}
        self.levels = []
        self.setups = []
        self.prev_c = None
        self.events = []
        self.seq = 0

    def need_bars(self):
        return 30

    def need_htf(self):
        return 14 + self.LIFE + 10

    # ---------------------------------------------------------------- 4h levels
    def _geometry(self, pivots, atr, t_ms):
        if self.tick is None or atr is None:
            return None
        buf = max(self.tick, self.BUF_ATR * atr)
        ps = [p["price"] for p in pivots]
        lo, hi = min(ps) - buf, max(ps) + buf
        if hi - lo > self.MAX_W_ATR * atr:
            return None
        return {"lo": lo, "hi": hi, "pmin": min(ps), "pmax": max(ps), "buffer": buf, "atr14_4h": atr,
                "valid_from_ms": t_ms, "touches": len(pivots)}

    def on_htf(self, hb):
        self.atr4_v = atr = self.atr4.update(hb.h, hb.l, hb.c)
        self.n4 += 1
        keep = []
        for lv in self.levels:
            if self.n4 - lv["created_i"] > self.LIFE:
                self.events.append("LEVEL_EXPIRED_60")
            else:
                keep.append(lv)
        self.levels = keep
        for pv in self.piv4.update(hb):
            self._add_pivot(pv, atr, hb.close_ms)

    def _add_pivot(self, pv, atr, t_ms):
        typ = "RESISTANCE" if pv["kind"] == "H" else "SUPPORT"
        if atr is None:
            self.free[pv["kind"]].append(pv)
            return
        # extra touch of an active level of the same type
        for lv in sorted((x for x in self.levels if x["type"] == typ), key=lambda x: x["created_i"]):
            g = lv["versions"][-1]
            near = max(g["pmin"] - pv["price"], pv["price"] - g["pmax"], 0.0) <= self.CLUSTER_ATR * atr
            if near and pv["i"] - max(p["i"] for p in lv["pivots"]) >= self.MIN_GAP:
                ng = self._geometry(lv["pivots"] + [pv], atr, t_ms)
                if ng is not None:
                    lv["pivots"].append(pv)
                    lv["versions"].append(ng)
                    self._merge(lv, atr, t_ms)
                    return
        # new cluster with a free pivot of the same kind
        cands = [q for q in self.free[pv["kind"]] if abs(q["price"] - pv["price"]) <= self.CLUSTER_ATR * atr
                 and abs(pv["i"] - q["i"]) >= self.MIN_GAP]
        cands.sort(key=lambda q: (abs(q["price"] - pv["price"]), -q["i"]))
        for q in cands:
            g = self._geometry([q, pv], atr, t_ms)
            if g is None:
                continue
            self.free[pv["kind"]].remove(q)
            self.seq += 1
            lv = {"id": f"lvl{pv['bar_open_ms']}{pv['kind']}{self.seq}", "type": typ, "pivots": [q, pv], "versions": [g],
                  "created_i": self.n4, "active_ms": t_ms, "broken": False}
            self.levels.append(lv)
            self.events.append(f"{typ}_LEVEL_CREATED")
            self._merge(lv, atr, t_ms)
            return
        self.free[pv["kind"]].append(pv)

    def _merge(self, lv, atr, t_ms):
        """Overlapping same-type levels are merged from now on (older keeps its id); never retroactive."""
        for other in sorted(self.levels, key=lambda x: x["created_i"]):
            if other is lv or other["type"] != lv["type"]:
                continue
            a, c = lv["versions"][-1], other["versions"][-1]
            if a["lo"] <= c["hi"] and c["lo"] <= a["hi"]:
                old, new = (other, lv) if other["created_i"] <= lv["created_i"] else (lv, other)
                g = self._geometry(old["pivots"] + new["pivots"], atr, t_ms)
                if g is None:
                    continue                                    # merged band too wide: both stay as they are
                old["pivots"] = old["pivots"] + new["pivots"]
                old["versions"].append({**g, "merged_from": new["id"]})
                old["broken"] = old["broken"] or new["broken"]
                self.levels.remove(new)
                self.events.append("LEVELS_MERGED")
                return

    # ---------------------------------------------------------------- 15m
    def on_bar(self, b, ctx):
        atr_prev = self.atr15_v
        self.atr15_v = atr = self.atr15.update(b.h, b.l, b.c)
        self.n += 1
        prev_c, self.prev_c = self.prev_c, b.c
        out = self.res(b)
        cs, why = out.conditions, out.reason_codes
        why += self.events
        self.events = []
        sig = None
        # 1) pending breakout setups -> first retest
        keep = []
        for s in self.setups:
            d, g = s["dir"], s["level"]
            if self.n - s["break_i"] > self.RETEST_BARS:
                why.append("SETUP_EXPIRED_8")
                continue
            if (d == "LONG" and b.c < g["lo"]) or (d == "SHORT" and b.c > g["hi"]):
                why.append("SETUP_CANCELLED_CLOSE_BACK_THROUGH_BAND")
                continue
            if not (b.l <= g["hi"] and b.h >= g["lo"]):
                keep.append(s)
                continue
            ok = (b.c > b.o and b.c > g["hi"] and upper_q(b)) if d == "LONG" else (b.c < b.o and b.c < g["lo"] and lower_q(b))
            cs.append(cond(f"{d.lower()}_first_retest_confirm", ok, b.c, f"bant {g['lo']:.6g}–{g['hi']:.6g}"))
            if not ok:
                why.append("FIRST_RETEST_NOT_CONFIRMED")
            elif sig is None:
                sig = {**s, "retest_bar": bx(b)}
        self.setups = keep
        # 2) breakout of active levels (known before this bar opened) -> pending setup, no position
        if atr_prev is not None and self.tick is not None and prev_c is not None:
            thr = max(self.tick, self.BRK_ATR * atr_prev)
            for lv in self.levels:
                if lv["broken"] or b.open_ms < lv["active_ms"]:
                    continue
                g = lv["versions"][-1]
                if lv["type"] == "RESISTANCE":
                    ok = prev_c <= g["hi"] and b.c >= g["hi"] + thr and b.c - b.o >= self.BODY_ATR * atr_prev and upper_q(b)
                    d = "LONG"
                else:
                    ok = prev_c >= g["lo"] and b.c <= g["lo"] - thr and b.o - b.c >= self.BODY_ATR * atr_prev and lower_q(b)
                    d = "SHORT"
                if ok:
                    lv["broken"] = True
                    self.setups.append({"dir": d, "level_id": lv["id"], "level_type": lv["type"], "level": dict(g),
                                        "level_pivots": list(lv["pivots"]), "break_bar": bx(b), "break_i": self.n,
                                        "break_atr14_15m": atr_prev, "id": f"{lv['id']}-{d[0]}"})
                    cs.append(cond(f"{d.lower()}_breakout_pending_retest", True, b.c, f"seviye {g['lo']:.6g}–{g['hi']:.6g}"))
        if atr is None or self.atr4_v is None:
            out.result = "HOLD"
            why.append("WARMUP")
            return out
        if sig is None:
            if not why:
                why.append("NO_BREAKOUT_RETEST")
            return out
        d = sig["dir"]
        if ctx.get("pos") is not None:
            why.append("OWN_POSITION_OPEN")
            return out
        if self.tick is None:
            why.append("TICK_SIZE_UNKNOWN")
            return out
        g = sig["level"]
        stop, buf = self._stop(d, g["lo"] if d == "LONG" else g["hi"], atr, self.STOP_ATR)
        if not self.side_ok(d, b.c, stop):
            why.append("STOP_WRONG_SIDE")
            return out
        sd = abs(b.c - stop)
        counter = None
        for lv in self.levels:
            if lv["id"] == sig["level_id"] or b.open_ms < lv["active_ms"]:
                continue
            v = lv["versions"][-1]
            if d == "LONG" and v["hi"] > b.c:
                dist = max(0.0, v["lo"] - b.c)
            elif d == "SHORT" and v["lo"] < b.c:
                dist = max(0.0, b.c - v["hi"])
            else:
                continue
            if counter is None or dist < counter["distance"]:
                counter = {"level_id": lv["id"], "type": lv["type"], "lo": v["lo"], "hi": v["hi"], "distance": dist}
        if counter is None:
            cs.append(cond("counter_level_gap", True, None, "karşıt seviye yok: kontrol uygulanamadı (seviye uydurulmaz)"))
        else:
            gap_ok = counter["distance"] >= self.COUNTER_MULT * sd
            cs.append(cond("counter_level_gap", gap_ok, counter["distance"] / sd if sd else None,
                           f"karşıt seviyeye mesafe ≥ {self.COUNTER_MULT} × stop mesafesi"))
            if not gap_ok:
                why.append("COUNTER_LEVEL_TOO_CLOSE")
                return out
        out.result = d
        out.plan = self.plan(d, b, stop, setup=sig["id"], stop_rule="kırılan bandın karşı sınırı ∓ max(1 tick, 0,10×ATR14 15dk), tick'e yuvarlı",
                             frozen={"level": {"id": sig["level_id"], "type": sig["level_type"], **sig["level"],
                                               "pivots": sig["level_pivots"]},
                                     "breakout_bar": sig["break_bar"], "breakout_atr14_15m": sig["break_atr14_15m"],
                                     "retest_bar": sig["retest_bar"], "counter_level": counter,
                                     "counter_check": "NOT_APPLICABLE_NO_COUNTER_LEVEL" if counter is None else "PASSED",
                                     "atr14_15m": atr, "stop_buffer": buf, "tick_size": self.tick,
                                     "timeframes": {"levels": "4h", "breakout_retest": "15m"}})
        return out
