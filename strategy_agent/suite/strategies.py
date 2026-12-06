"""The ten suite strategies (paper simulation starting definitions).

Every strategy evaluates ONLY closed bars of its own time frame (built from verified 15m
candles), returns a raw technical result LONG / SHORT / NONE / HOLD with each condition's
pass/fail, and - for a position it owns - optional actions: exit, stop update (only in the
position's favour) or reverse (AlphaTrend).  It never looks at news, never sizes, never
fills.  All thresholds are configurable starting assumptions, NOT optimised or proven values.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from .ind import ADX, ATR, EMA, MFI, RSI, SMA, Window
from .tf import IV, TF_MS

DAY = 86_400_000


def cond(name, passed, value=None, rule=None):
    return {"name": name, "passed": bool(passed), "value": None if value is None else round(float(value), 8)
            if isinstance(value, (int, float)) else value, "rule": rule}


@dataclass
class Res:
    sid: str
    result: str = "NONE"                     # LONG | SHORT | NONE | HOLD
    conditions: list = field(default_factory=list)
    reason_codes: list = field(default_factory=list)
    plan: dict | None = None
    exit: dict | None = None                 # {"reason": ...} for the owned position
    stop_update: float | None = None         # tighter stop for the owned position
    reverse: bool = False                    # close the owned position and enter the other way
    status: str = "EVALUATED"
    tf: str = "15m"
    bar_open_ms: int | None = None

    def to_dict(self):
        return {"strategy_id": self.sid, "strategy_version": VERSION.get(self.sid), "status": self.status,
                "timeframe": self.tf, "tf_bar_open_ms": self.bar_open_ms, "result": self.result,
                "conditions": self.conditions, "reason_codes": self.reason_codes, "plan": self.plan,
                "exit": self.exit, "stop_update": self.stop_update, "reverse": self.reverse}


def P(default, label, lo=None, hi=None, step=None, kind="float", choices=None):
    return {"default": default, "label": label, "min": lo, "max": hi, "step": step, "type": kind, "choices": choices}


class Base:
    sid = ""
    name = ""
    desc = ""
    rules: list[str] = []
    default_tf = "15m"
    tfs = ("15m", "30m", "1h", "2h", "4h")
    htf = None                               # extra time frame read by the strategy (fixed)
    PARAMS: dict = {}
    data_needs: list[str] = ["ohlc"]
    research = False                         # 11-15: research / backtest candidates (default OFF)
    available = True                         # False: cannot run in this build (reason below), cannot be activated
    bar_driven = True                        # False: not evaluated on 15m-built bars (S11: own 10-minute clock)
    unavailable_reason = None
    methodology = None                       # fixed methodology time frames [{timeframe, role}] (None: tf + htf)
    tick = None                              # symbol tickSize (exchangeInfo), set by the agent before each bar

    def __init__(self, symbol, params, tf):
        self.symbol, self.tf, self.tf_ms = symbol, tf, TF_MS[tf]
        self.p = {k: params.get(k, v["default"]) for k, v in self.PARAMS.items()}
        self.i = 0
        self.prev = None
        self.reset()

    def reset(self):
        self.i, self.prev = 0, None

    def need_bars(self) -> int:
        return 50

    def need_15m(self) -> int:
        n = self.need_bars() * (self.tf_ms // IV)
        if self.htf:
            n = max(n, self.need_htf() * (TF_MS[self.htf] // IV))
        return n + self.tf_ms // IV

    def need_htf(self) -> int:
        return 0

    def on_htf(self, b):
        pass

    def res(self, b, **kw) -> Res:
        r = Res(self.sid, tf=self.tf, bar_open_ms=b.open_ms)
        for k, v in kw.items():
            setattr(r, k, v)
        return r

    def plan(self, d, b, stop, target_r=None, target_price=None, setup=None, frozen=None, stop_rule=""):
        return {"direction": d, "entry_ref": b.c, "stop": stop, "target_r": target_r or None,
                "target_price": target_price, "setup_id": f"{self.sid}:{self.symbol}:{setup or b.open_ms}",
                "frozen": frozen or {}, "stop_rule": stop_rule, "timeframe": self.tf, "tf_bar_open_ms": b.open_ms}

    @staticmethod
    def side_ok(d, entry, stop):
        return stop < entry if d == "LONG" else stop > entry

    def on_bar(self, b, ctx) -> Res:
        raise NotImplementedError


# ------------------------------------------------------------------------------ 1
class S01AlphaTrend(Base):
    sid, name = "S01_ALPHATREND", "AlphaTrend"
    desc = "Kıvanç Özbilgiç AlphaTrend çizgisinin AlphaTrend[2] ile kesişimi; takip stopu AlphaTrend çizgisi."
    rules = ["ATR = SMA(TR, AP); upT = low − ATR×coeff; downT = high + ATR×coeff.",
             "MFI(hlc3, AP) ≥ 50 ise (hacim yoksa RSI(close, AP) ≥ 50) AT = max(upT, AT[1]) mantığı; değilse AT = min(downT, AT[1]).",
             "AL: AT, AT[2]'yi yukarı keser; SAT: aşağı keser. Ardışık aynı yönlü sinyaller tekrarlanmaz.",
             "AL: flat ise long; short varsa kapat ve Risk/Haber izin verirse long'a dön. SAT bunun tersi.",
             "Takip stopu AlphaTrend çizgisidir; yalnızca pozisyon lehine ilerler. Stop pozisyonu kapatır, ters işlem açmaz.",
             "Aynı yönde pozisyona ekleme yapılmaz. Hedef yoktur (çıkış: stop veya ters sinyal)."]
    PARAMS = {"ap": P(14, "Periyot (AP)", 2, 100, 1, "int"), "coeff": P(1.0, "Çarpan (coeff)", 0.1, 5, 0.1),
              "use_mfi": P(True, "Hacim varsa MFI kullan", kind="bool")}

    def reset(self):
        super().reset()
        n = int(self.p["ap"])
        self.atr, self.mfi, self.rsi = ATR(n, "SMA"), MFI(n), RSI(n)
        self.at = deque(maxlen=4)
        self.last = None

    def need_bars(self):
        return int(self.p["ap"]) + 10

    def on_bar(self, b, ctx):
        atr = self.atr.update(b.h, b.l, b.c)
        m = self.mfi.update(b.h, b.l, b.c, b.v) if b.v is not None else None
        r = self.rsi.update(b.c)
        osc = m if (self.p["use_mfi"] and b.v is not None and m is not None) else r
        src = "MFI" if osc is m and m is not None else "RSI"
        if atr is None or osc is None:
            return self.res(b, result="HOLD", reason_codes=["WARMUP"])
        prev = self.at[-1] if self.at else 0.0
        up, dn = b.l - atr * self.p["coeff"], b.h + atr * self.p["coeff"]
        at = (prev if up < prev else up) if osc >= 50 else (prev if dn > prev else dn)
        self.at.append(at)
        if len(self.at) < 4:
            return self.res(b, result="HOLD", reason_codes=["WARMUP"])
        a = list(self.at)
        buy = a[3] > a[1] and a[2] <= a[0]
        sell = a[3] < a[1] and a[2] >= a[0]
        buy = buy and self.last != "BUY"
        sell = sell and self.last != "SELL"
        if buy:
            self.last = "BUY"
        if sell:
            self.last = "SELL"
        cs = [cond("alphatrend", True, at, f"AT ({src} {osc:.1f})"),
              cond("cross_up_AT2", buy, a[1], "AT > AT[2] (yeni)"), cond("cross_down_AT2", sell, a[1], "AT < AT[2] (yeni)")]
        out = self.res(b, conditions=cs)
        pos = ctx.get("pos")
        if pos is not None:
            if (pos["direction"] == "LONG" and sell) or (pos["direction"] == "SHORT" and buy):
                out.exit = {"reason": "ALPHATREND_OPPOSITE_SIGNAL"}
                d = "SHORT" if sell else "LONG"
                if self.side_ok(d, b.c, at):
                    out.result, out.reverse = d, True
                    out.plan = self.plan(d, b, at, stop_rule="AlphaTrend çizgisi (takip)", frozen={"alphatrend": at})
                return out
            if pos["direction"] == "LONG" and at > pos["stop"] and at < b.c:
                out.stop_update = at
            elif pos["direction"] == "SHORT" and at < pos["stop"] and at > b.c:
                out.stop_update = at
            return out
        d = "LONG" if buy else "SHORT" if sell else None
        if d:
            if self.side_ok(d, b.c, at):
                out.result = d
                out.plan = self.plan(d, b, at, stop_rule="AlphaTrend çizgisi (takip)", frozen={"alphatrend": at})
            else:
                out.reason_codes.append("STOP_WRONG_SIDE")
        return out


# ------------------------------------------------------------------------------ 2
class S02EmaTrend(Base):
    sid, name = "S02_EMA_TREND", "EMA Trend Kırılımı"
    desc = "EMA50/EMA200 yön filtresiyle uyumlu EMA20 kesişimi."
    rules = ["EMA50 > EMA200 ise yalnızca long, EMA50 < EMA200 ise yalnızca short; veri yetersizse yeni pozisyon yok.",
             "Long: kapanış EMA20'yi aşağıdan yukarı keser. Short: yukarıdan aşağı keser.",
             "Stop: giriş referansı ∓ ATR(14) × çarpan; hedef: gerçekleşen girişe göre R (0 = hedef yok).",
             "Trend filtresi açık pozisyonun tersine dönerse pozisyon kapatılır; ters yöne otomatik dönülmez.",
             "Aynı yönde pozisyona ekleme yapılmaz."]
    PARAMS = {"ema_fast": P(20, "Tetik EMA", 5, 100, 1, "int"), "ema_mid": P(50, "Filtre EMA (hızlı)", 10, 200, 1, "int"),
              "ema_slow": P(200, "Filtre EMA (yavaş)", 50, 400, 1, "int"),
              "stop_atr": P(1.5, "Stop (ATR çarpanı)", 0.25, 10, 0.25), "target_r": P(2.0, "Hedef (R)", 0, 10, 0.25)}

    def reset(self):
        super().reset()
        self.ef, self.em, self.es = EMA(int(self.p["ema_fast"])), EMA(int(self.p["ema_mid"])), EMA(int(self.p["ema_slow"]))
        self.atr = ATR(14)
        self.pf = None

    def need_bars(self):
        return int(self.p["ema_slow"]) + 5

    def on_bar(self, b, ctx):
        f, m, s, atr = self.ef.update(b.c), self.em.update(b.c), self.es.update(b.c), self.atr.update(b.h, b.l, b.c)
        pf, pc = self.pf, self.prev.c if self.prev else None
        self.pf, self.prev = f, b
        if None in (f, m, s, atr, pf, pc):
            return self.res(b, result="HOLD", reason_codes=["WARMUP"])
        up, dn = m > s, m < s
        xu, xd = pc <= pf and b.c > f, pc >= pf and b.c < f
        cs = [cond("trend_up_ema50_gt_ema200", up, m - s), cond("trend_down_ema50_lt_ema200", dn, m - s),
              cond("close_cross_up_ema20", xu, b.c - f), cond("close_cross_down_ema20", xd, b.c - f)]
        out = self.res(b, conditions=cs)
        pos = ctx.get("pos")
        if pos is not None:
            if (pos["direction"] == "LONG" and dn) or (pos["direction"] == "SHORT" and up):
                out.exit = {"reason": "TREND_FILTER_FLIPPED"}
            return out
        d = "LONG" if (up and xu) else "SHORT" if (dn and xd) else None
        if d:
            stop = b.c - self.p["stop_atr"] * atr if d == "LONG" else b.c + self.p["stop_atr"] * atr
            out.result = d
            out.plan = self.plan(d, b, stop, self.p["target_r"], stop_rule=f"giriş ∓ {self.p['stop_atr']}×ATR14",
                                 frozen={"ema20": f, "atr14": atr})
        elif (xu and not up) or (xd and not dn):
            out.reason_codes.append("TREND_FILTER_MISMATCH")
        return out


# ------------------------------------------------------------------------------ 3
class S03Fvg(Base):
    sid, name = "S03_FVG", "Swing Imbalance / FVG"
    desc = "EMA200 yönünde oluşan fiyat boşluğuna (FVG) ilk geri dönüşte giriş."
    default_tf = "4h"
    rules = ["Boğa FVG: 1. mumun tepesi < 3. mumun dibi; ayı FVG tersi. Orta mum gövdesi ≥ 0,5×ATR14, FVG genişliği ≥ 0,1×ATR14.",
             "Kapanış EMA200 üstünde ve EMA200 son 5 mumda yükseliyorsa yalnızca long; altında ve düşüyorsa yalnızca short.",
             "FVG oluştuktan sonra ilk geri dönüş beklenir; FVG en fazla 20 mum geçerlidir.",
             "Long: fiyat FVG'ye girer, alt sınırı tamamen aşmaz, orta seviyenin üzerinde yeşil kapanır (short tersi).",
             "Stop: FVG'nin uzak sınırı ∓ 0,25×ATR14; hedef gerçekleşen girişe göre 2R.",
             "EMA200 filtresi pozisyonun tersine dönerse kapatılır; otomatik ters işlem yok. Giriş sonraki mumda simüle edilir."]
    PARAMS = {"body_atr_min": P(0.5, "Orta mum gövdesi (ATR)", 0, 5, 0.05), "gap_atr_min": P(0.1, "FVG genişliği (ATR)", 0, 5, 0.05),
              "ema_len": P(200, "EMA", 20, 400, 1, "int"), "slope_bars": P(5, "EMA eğim penceresi", 1, 50, 1, "int"),
              "valid_bars": P(20, "FVG geçerlilik (mum)", 1, 200, 1, "int"),
              "stop_atr_buffer": P(0.25, "Stop tamponu (ATR)", 0, 5, 0.05), "target_r": P(2.0, "Hedef (R)", 0, 10, 0.25)}

    def reset(self):
        super().reset()
        self.ema, self.atr = EMA(int(self.p["ema_len"])), ATR(14)
        self.eh = deque(maxlen=int(self.p["slope_bars"]) + 1)
        self.bars = deque(maxlen=3)
        self.fvgs = []

    def need_bars(self):
        return int(self.p["ema_len"]) + int(self.p["slope_bars"]) + 3

    def on_bar(self, b, ctx):
        e, atr = self.ema.update(b.c), self.atr.update(b.h, b.l, b.c)
        self.i += 1
        self.bars.append(b)
        if e is not None:
            self.eh.append(e)
        if e is None or atr is None or len(self.eh) <= int(self.p["slope_bars"]):
            return self.res(b, result="HOLD", reason_codes=["WARMUP"])
        long_ok = b.c > e and e > self.eh[0]
        short_ok = b.c < e and e < self.eh[0]
        cs = [cond("long_filter_close_gt_ema200_rising", long_ok, b.c - e), cond("short_filter_close_lt_ema200_falling", short_ok, b.c - e)]
        out = self.res(b, conditions=cs)
        # returns to earlier FVGs (formation bar excluded)
        sig = None
        for g in self.fvgs:
            if g["consumed"] or self.i - g["i"] > int(self.p["valid_bars"]) or self.i == g["i"]:
                continue
            if g["dir"] == "LONG" and b.l <= g["top"]:
                g["consumed"] = True
                ok = b.l > g["bottom"] and b.c > g["mid"] and b.c > b.o
                cs.append(cond("bull_fvg_first_return", ok, b.c, f"FVG {g['bottom']:.2f}-{g['top']:.2f}: dip > alt, kapanış > orta, yeşil"))
                if ok and sig is None:
                    sig = g
            elif g["dir"] == "SHORT" and b.h >= g["bottom"]:
                g["consumed"] = True
                ok = b.h < g["top"] and b.c < g["mid"] and b.c < b.o
                cs.append(cond("bear_fvg_first_return", ok, b.c, f"FVG {g['bottom']:.2f}-{g['top']:.2f}: tepe < üst, kapanış < orta, kırmızı"))
                if ok and sig is None:
                    sig = g
        self.fvgs = [g for g in self.fvgs if not g["consumed"] and self.i - g["i"] <= int(self.p["valid_bars"])]
        if len(self.bars) == 3:                      # new FVG formed by this bar (3rd bar)
            b0, b1, b2 = self.bars
            body = abs(b1.c - b1.o)
            for d, lo, hi in (("LONG", b0.h, b2.l), ("SHORT", b2.h, b0.l)):
                if hi > lo and body >= self.p["body_atr_min"] * atr and hi - lo >= self.p["gap_atr_min"] * atr:
                    self.fvgs.append({"dir": d, "bottom": lo, "top": hi, "mid": (lo + hi) / 2, "i": self.i,
                                      "formed_ms": b.open_ms, "consumed": False})
        pos = ctx.get("pos")
        if pos is not None:
            if (pos["direction"] == "LONG" and short_ok) or (pos["direction"] == "SHORT" and long_ok):
                out.exit = {"reason": "EMA200_FILTER_FLIPPED"}
            return out
        if sig is not None:
            d = sig["dir"]
            if (d == "LONG" and long_ok) or (d == "SHORT" and short_ok):
                buf = self.p["stop_atr_buffer"] * atr
                stop = sig["bottom"] - buf if d == "LONG" else sig["top"] + buf
                out.result = d
                out.plan = self.plan(d, b, stop, self.p["target_r"], setup=f"fvg{sig['formed_ms']}",
                                     stop_rule="FVG uzak sınırı ∓ 0,25×ATR14",
                                     frozen={"fvg_bottom": sig["bottom"], "fvg_top": sig["top"], "atr14": atr})
            else:
                out.reason_codes.append("TREND_FILTER_MISMATCH")
        return out


# ------------------------------------------------------------------------------ 4
class S04Donchian(Base):
    sid, name = "S04_DONCHIAN", "Donchian Kanal Kırılımı"
    desc = "Önceki N mumun en yüksek / en düşük seviyesinin kapanışla kırılması."
    default_tf = "1h"
    rules = ["Long: kapanış, önceki 20 tamamlanmış mumun en yüksek seviyesinin üzerinde. Short: en düşüğün altında.",
             "Sinyal mumu kanal hesabına dahil edilmez.",
             "Stop: giriş referansı ∓ ATR(14) × çarpan; hedef R (0 = hedef yok). Aynı yönde ekleme yapılmaz."]
    PARAMS = {"length": P(20, "Kanal uzunluğu", 5, 200, 1, "int"), "stop_atr": P(2.0, "Stop (ATR çarpanı)", 0.25, 10, 0.25),
              "target_r": P(2.0, "Hedef (R)", 0, 10, 0.25)}

    def reset(self):
        super().reset()
        n = int(self.p["length"])
        self.hi, self.lo, self.atr = Window(n), Window(n), ATR(14)

    def need_bars(self):
        return int(self.p["length"]) + 16

    def on_bar(self, b, ctx):
        atr = self.atr.update(b.h, b.l, b.c)
        hh, ll = self.hi.max(), self.lo.min()
        self.hi.add(b.h)
        self.lo.add(b.l)
        if hh is None or atr is None:
            return self.res(b, result="HOLD", reason_codes=["WARMUP"])
        lu, sd = b.c > hh, b.c < ll
        out = self.res(b, conditions=[cond("close_gt_prev_high", lu, hh), cond("close_lt_prev_low", sd, ll)])
        if ctx.get("pos") is not None:
            return out
        d = "LONG" if lu else "SHORT" if sd else None
        if d:
            stop = b.c - self.p["stop_atr"] * atr if d == "LONG" else b.c + self.p["stop_atr"] * atr
            out.result = d
            out.plan = self.plan(d, b, stop, self.p["target_r"], stop_rule=f"giriş ∓ {self.p['stop_atr']}×ATR14",
                                 frozen={"channel_high": hh, "channel_low": ll, "atr14": atr})
        return out


# ------------------------------------------------------------------------------ 5
class S05MeanRev(Base):
    sid, name = "S05_RANGE_MEANREV", "Yatay Piyasa Ortalamaya Dönüş"
    desc = "Yatay rejimde (1s ADX düşük) Bollinger dışına taşıp geri dönen fiyatla orta banda dönüş."
    htf = "1h"
    rules = ["Rejim filtresi: 1 saatlik ADX(14) < 20 (yalnızca yatay rejim). Güçlü trendde yeni işlem açılmaz.",
             "Long: önceki kapanış alt Bollinger(20,2) bandının altında, mevcut kapanış bandın içinde ve RSI(7) 30 altından toparlanıyor.",
             "Short: önceki kapanış üst bandın üzerinde, mevcut kapanış içeride ve RSI(7) 70 üstünden geriliyor.",
             "Hedef: sinyal anındaki orta Bollinger bandı; stop: giriş ∓ ATR(14) × çarpan."]
    PARAMS = {"bb_len": P(20, "Bollinger uzunluğu", 5, 100, 1, "int"), "bb_k": P(2.0, "Bollinger sapma", 0.5, 5, 0.1),
              "rsi_len": P(7, "RSI uzunluğu", 2, 50, 1, "int"), "rsi_low": P(30, "RSI alt", 5, 50, 1),
              "rsi_high": P(70, "RSI üst", 50, 95, 1), "adx_len": P(14, "ADX uzunluğu (1s)", 5, 50, 1, "int"),
              "adx_max": P(20, "ADX üst sınırı", 5, 60, 1), "stop_atr": P(1.5, "Stop (ATR çarpanı)", 0.25, 10, 0.25)}

    def reset(self):
        super().reset()
        self.bb, self.rsi, self.atr = SMA(int(self.p["bb_len"])), RSI(int(self.p["rsi_len"])), ATR(14)
        self.adx = ADX(int(self.p["adx_len"]))
        self.adx_v = None
        self.pb = None

    def need_bars(self):
        return int(self.p["bb_len"]) + int(self.p["rsi_len"]) + 16

    def need_htf(self):
        return 2 * int(self.p["adx_len"]) + 2

    def on_htf(self, b):
        self.adx_v = self.adx.update(b.h, b.l, b.c)

    def on_bar(self, b, ctx):
        mid, r, atr = self.bb.update(b.c), self.rsi.update(b.c), self.atr.update(b.h, b.l, b.c)
        sd = self.bb.stdev
        pb, self.pb = self.pb, None
        if mid is None or r is None or atr is None:
            return self.res(b, result="HOLD", reason_codes=["WARMUP"])
        up, lo = mid + self.p["bb_k"] * sd, mid - self.p["bb_k"] * sd
        self.pb = {"c": b.c, "up": up, "lo": lo, "rsi": r}
        if self.adx_v is None:
            return self.res(b, result="HOLD", reason_codes=["HTF_WARMUP"])
        if pb is None:
            return self.res(b, result="HOLD", reason_codes=["WARMUP"])
        rng = self.adx_v < self.p["adx_max"]
        lg = pb["c"] < pb["lo"] and b.c > lo and pb["rsi"] < self.p["rsi_low"] and r > pb["rsi"]
        sh = pb["c"] > pb["up"] and b.c < up and pb["rsi"] > self.p["rsi_high"] and r < pb["rsi"]
        cs = [cond("range_regime_adx1h_lt_max", rng, self.adx_v), cond("long_reentry_lower_band_rsi_recover", lg, r),
              cond("short_reentry_upper_band_rsi_fall", sh, r)]
        out = self.res(b, conditions=cs)
        if ctx.get("pos") is not None:
            return out
        if not rng:
            if lg or sh:
                out.reason_codes.append("STRONG_TREND_ADX")
            return out
        d = "LONG" if lg else "SHORT" if sh else None
        if d:
            stop = b.c - self.p["stop_atr"] * atr if d == "LONG" else b.c + self.p["stop_atr"] * atr
            if (d == "LONG" and mid > b.c) or (d == "SHORT" and mid < b.c):
                out.result = d
                out.plan = self.plan(d, b, stop, target_price=mid, stop_rule=f"giriş ∓ {self.p['stop_atr']}×ATR14",
                                     frozen={"bb_mid": mid, "bb_up": up, "bb_lo": lo, "rsi": r, "adx_1h": self.adx_v})
            else:
                out.reason_codes.append("TARGET_NOT_BEYOND_ENTRY")
        return out


# ------------------------------------------------------------------------------ 6
class S06Vwap(Base):
    sid, name = "S06_VWAP_RECLAIM", "Günlük VWAP Geri Kazanımı"
    desc = "UTC 00:00'da sıfırlanan günlük VWAP'a geri çekilme ve VWAP üzerinde (altında) kapanış."
    rules = ["Günlük VWAP UTC 00:00'da sıfırlanır; mum VWAP'ı = kotasyon hacmi / baz hacim (Binance kline alanları).",
             "Long: önceki kapanış VWAP üstünde; mum VWAP'a geri çekilir (dip ≤ VWAP) ve VWAP üstünde kapanır.",
             "Short: önceki kapanış VWAP altında; mum VWAP'a yükselir ve VWAP altında kapanır.",
             "Sinyal kapanışta kesinleşir, giriş sonraki mumda. VWAP veya hacim eksik/geçersizse sinyal yok.",
             "Stop: sinyal mumunun dibi/tepesi ∓ 0,25×ATR14; hedef R."]
    PARAMS = {"min_bars": P(4, "Gün başından en az mum", 1, 48, 1, "int"),
              "stop_atr_buffer": P(0.25, "Stop tamponu (ATR)", 0, 5, 0.05), "target_r": P(2.0, "Hedef (R)", 0, 10, 0.25)}

    def reset(self):
        super().reset()
        self.day, self.cq, self.cv, self.nb, self.bad = None, 0.0, 0.0, 0, False
        self.atr, self.pv = ATR(14), None

    def need_bars(self):
        return 40

    def on_bar(self, b, ctx):
        atr = self.atr.update(b.h, b.l, b.c)
        day = b.open_ms // DAY
        if day != self.day:
            self.day, self.cq, self.cv, self.nb, self.bad, self.pv = day, 0.0, 0.0, 0, False, None
        if not b.v or b.q is None or b.v <= 0:
            self.bad = True
        else:
            self.cq, self.cv, self.nb = self.cq + b.q, self.cv + b.v, self.nb + 1
        prev, pv = self.prev, self.pv
        self.prev = b
        if self.bad:
            self.pv = None
            return self.res(b, result="HOLD", reason_codes=["VWAP_VOLUME_DATA_MISSING"])
        vw = self.cq / self.cv
        self.pv = vw
        if atr is None or prev is None or pv is None or self.nb < int(self.p["min_bars"]):
            return self.res(b, result="HOLD", reason_codes=["WARMUP"])
        lg = prev.c > pv and b.l <= vw and b.c > vw
        sh = prev.c < pv and b.h >= vw and b.c < vw
        out = self.res(b, conditions=[cond("vwap", True, vw, "günlük VWAP"), cond("long_pullback_reclaim", lg, b.c - vw),
                                      cond("short_rally_reject", sh, b.c - vw)])
        if ctx.get("pos") is not None:
            return out
        d = "LONG" if lg else "SHORT" if sh else None
        if d:
            buf = self.p["stop_atr_buffer"] * atr
            stop = b.l - buf if d == "LONG" else b.h + buf
            out.result = d
            out.plan = self.plan(d, b, stop, self.p["target_r"], stop_rule="sinyal mumu dibi/tepesi ∓ 0,25×ATR14",
                                 frozen={"vwap": vw, "atr14": atr})
        return out


# ------------------------------------------------------------------------------ 7
class S07Squeeze(Base):
    sid, name = "S07_SQUEEZE", "Volatilite Sıkışması ve Açılımı"
    desc = "Bollinger bantları Keltner kanalı içindeyken sıkışma; hacimli kanal dışı kapanışla açılım."
    rules = ["Sıkışma: Bollinger(20,2) bantları Keltner(EMA20 ± 1,5×ATR20) kanalının içinde.",
             "Son 3 mum içinde sıkışma varsa ve kapanış Keltner kanalının dışına çıkarsa, açılım yönünde sinyal.",
             "Hacim, önceki 20 mumun medyan hacmini aşmalı (mevcut mum hariç).",
             "Stop: giriş ∓ ATR(14) × çarpan; hedef R. Yalnızca kapanmış mumla."]
    PARAMS = {"bb_len": P(20, "Bollinger uzunluğu", 5, 100, 1, "int"), "bb_k": P(2.0, "Bollinger sapma", 0.5, 5, 0.1),
              "kc_len": P(20, "Keltner uzunluğu", 5, 100, 1, "int"), "kc_mult": P(1.5, "Keltner ATR çarpanı", 0.5, 5, 0.1),
              "lookback": P(3, "Sıkışma geriye bakış (mum)", 1, 20, 1, "int"), "vol_len": P(20, "Hacim medyanı (mum)", 5, 200, 1, "int"),
              "stop_atr": P(1.5, "Stop (ATR çarpanı)", 0.25, 10, 0.25), "target_r": P(2.0, "Hedef (R)", 0, 10, 0.25)}

    def reset(self):
        super().reset()
        self.bb, self.kce, self.kca = SMA(int(self.p["bb_len"])), EMA(int(self.p["kc_len"])), ATR(int(self.p["kc_len"]))
        self.atr, self.vol = ATR(14), Window(int(self.p["vol_len"]))
        self.sq = deque(maxlen=int(self.p["lookback"]))

    def need_bars(self):
        return max(int(self.p["bb_len"]), int(self.p["kc_len"]), int(self.p["vol_len"])) + 20

    def on_bar(self, b, ctx):
        mid, e, ka, atr = self.bb.update(b.c), self.kce.update(b.c), self.kca.update(b.h, b.l, b.c), self.atr.update(b.h, b.l, b.c)
        sd = self.bb.stdev
        med = self.vol.median()
        if b.v is not None:
            self.vol.add(b.v)
        if None in (mid, e, ka, atr, med) or b.v is None:
            if mid is not None and e is not None and ka is not None:
                self.sq.append(mid + self.p["bb_k"] * sd < e + self.p["kc_mult"] * ka and mid - self.p["bb_k"] * sd > e - self.p["kc_mult"] * ka)
            return self.res(b, result="HOLD", reason_codes=["WARMUP" if b.v is not None else "VOLUME_DATA_MISSING"])
        bu, bl = mid + self.p["bb_k"] * sd, mid - self.p["bb_k"] * sd
        ku, kl = e + self.p["kc_mult"] * ka, e - self.p["kc_mult"] * ka
        was = any(self.sq)
        self.sq.append(bu < ku and bl > kl)
        vol_ok = b.v > med
        lg, sh = was and b.c > ku and vol_ok, was and b.c < kl and vol_ok
        out = self.res(b, conditions=[cond("recent_squeeze", was), cond("close_above_keltner", b.c > ku, b.c - ku),
                                      cond("close_below_keltner", b.c < kl, b.c - kl), cond("volume_gt_median", vol_ok, b.v / med if med else None)])
        if ctx.get("pos") is not None:
            return out
        d = "LONG" if lg else "SHORT" if sh else None
        if d:
            stop = b.c - self.p["stop_atr"] * atr if d == "LONG" else b.c + self.p["stop_atr"] * atr
            out.result = d
            out.plan = self.plan(d, b, stop, self.p["target_r"], stop_rule=f"giriş ∓ {self.p['stop_atr']}×ATR14",
                                 frozen={"keltner_up": ku, "keltner_lo": kl, "atr14": atr})
        return out


# ------------------------------------------------------------------------------ 8
def _pct_rank(values, x):
    if not values:
        return None
    return 100.0 * sum(1 for v in values if v <= x) / len(values)


class S08FundingOi(Base):
    sid, name = "S08_FUNDING_OI", "Fonlama ve Açık Pozisyon Aşırılığı Dönüşü"
    desc = "Aşırı fonlama + açık pozisyon birikimi + fiyat dönüş teyidi birlikte gerektiğinde ters yönde."
    default_tf = "1h"
    data_needs = ["ohlc", "funding", "open_interest"]
    rules = ["Fonlama oranı son 90 fonlama kaydının dağılımıyla karşılaştırılır: ≥ %95 yüzdelik ve pozitif = aşırı pozitif; ≤ %5 ve negatif = aşırı negatif.",
             "Açık pozisyon (Binance openInterestHist, sumOpenInterest = baz varlık adedi) 24 saatlik değişimi, son 30 günün 24 saatlik değişim dağılımında ≥ %80 yüzdelik olmalı (birikim).",
             "Tek başına aşırı fonlama yeterli değildir. Short: aşırı pozitif fonlama + birikim + son 12 mumun tepesi son 3 mumda ve kapanış önceki mumun dibinin altında. Long tersi.",
             "Fonlama veya açık pozisyon verisi eksik, bayat ya da birimi doğrulanmamışsa sinyal yok.",
             "Stop: son 12 mumun uç seviyesi ∓ 0,25×ATR14; hedef R. Eşikler başlangıç varsayımıdır, kârlılığı kanıtlanmış değildir."]
    PARAMS = {"funding_lookback": P(90, "Fonlama dağılımı (kayıt)", 20, 1000, 1, "int"),
              "funding_pct_hi": P(95, "Aşırı pozitif yüzdelik", 50, 100, 1), "funding_pct_lo": P(5, "Aşırı negatif yüzdelik", 0, 50, 1),
              "oi_change_h": P(24, "OI değişim penceresi (saat)", 1, 72, 1, "int"),
              "oi_pct": P(80, "OI birikim yüzdeliği", 50, 100, 1), "oi_min_days": P(7, "En az OI geçmişi (gün)", 1, 30, 1, "int"),
              "swing_bars": P(12, "Salınım penceresi (mum)", 3, 100, 1, "int"),
              "max_funding_age_h": P(9, "Fonlama en fazla yaş (saat)", 1, 48, 1),
              "max_oi_age_min": P(60, "OI en fazla yaş (dk)", 15, 600, 5),
              "stop_atr_buffer": P(0.25, "Stop tamponu (ATR)", 0, 5, 0.05), "target_r": P(2.0, "Hedef (R)", 0, 10, 0.25)}

    def reset(self):
        super().reset()
        n = int(self.p["swing_bars"])
        self.atr, self.hi, self.lo = ATR(14), deque(maxlen=n), deque(maxlen=n)

    def need_bars(self):
        return int(self.p["swing_bars"]) + 16

    def _funding(self, mk, b, t):
        hist = (mk or {}).get("funding") or {}
        pts = sorted((int(k), v) for k, v in hist.items()
                     if int(k) <= b.close_ms and (v.get("recv_ms") is None or v["recv_ms"] <= t) and v.get("rate") is not None)
        pts = pts[-int(self.p["funding_lookback"]):]
        if len(pts) < 30:
            return None, "FUNDING_HISTORY_INSUFFICIENT"
        if b.close_ms - pts[-1][0] > self.p["max_funding_age_h"] * 3600_000:
            return None, "FUNDING_STALE"
        rates = [float(v["rate"]) for _, v in pts]
        return {"rate": rates[-1], "pct": _pct_rank(rates, rates[-1])}, None

    def _oi(self, mk, b, t):
        hist = (mk or {}).get("oi") or {}
        cut = b.close_ms - IV                              # snapshot timestamps up to the last completed 15m period
        pts = sorted((int(k), float(v["sum_oi"])) for k, v in hist.items()
                     if v.get("sum_oi") is not None and int(k) <= cut and (v.get("recv_ms") is None or v["recv_ms"] <= t))
        if not pts:
            return None, "OI_DATA_MISSING"
        if b.close_ms - pts[-1][0] > self.p["max_oi_age_min"] * 60_000:
            return None, "OI_STALE"
        if pts[-1][0] - pts[0][0] < self.p["oi_min_days"] * DAY:
            return None, "OI_HISTORY_INSUFFICIENT"
        by = dict(pts)
        w = int(self.p["oi_change_h"]) * 3600_000
        hourly = [ts for ts, _ in pts if ts % 3600_000 == 0]
        ch = [by[ts] / by[ts - w] - 1 for ts in hourly if (ts - w) in by and by[ts - w] > 0]
        now_ts = pts[-1][0]
        if (now_ts - w) not in by or by[now_ts - w] <= 0 or len(ch) < 24:
            return None, "OI_HISTORY_INSUFFICIENT"
        cur = by[now_ts] / by[now_ts - w] - 1
        return {"change": cur, "pct": _pct_rank(ch, cur)}, None

    def on_bar(self, b, ctx):
        atr = self.atr.update(b.h, b.l, b.c)
        prev = self.prev
        self.prev = b
        self.hi.append((b.h, self.i))
        self.lo.append((b.l, self.i))
        self.i += 1
        if atr is None or prev is None or len(self.hi) < self.hi.maxlen:
            return self.res(b, result="HOLD", reason_codes=["WARMUP"])
        fu, why_f = self._funding(ctx.get("market"), b, ctx["t"])
        oi, why_o = self._oi(ctx.get("market"), b, ctx["t"])
        if fu is None or oi is None:
            return self.res(b, result="HOLD", reason_codes=[x for x in (why_f, why_o) if x])
        top = max(self.hi)
        bot = min(self.lo)
        fresh_top, fresh_bot = self.i - 1 - top[1] <= 2, self.i - 1 - bot[1] <= 2
        f_hi = fu["pct"] >= self.p["funding_pct_hi"] and fu["rate"] > 0
        f_lo = fu["pct"] <= self.p["funding_pct_lo"] and fu["rate"] < 0
        accum = oi["pct"] >= self.p["oi_pct"] and oi["change"] > 0
        sh = f_hi and accum and fresh_top and b.c < prev.l
        lg = f_lo and accum and fresh_bot and b.c > prev.h
        out = self.res(b, conditions=[cond("funding_extreme_positive", f_hi, fu["pct"], f"rate {fu['rate']:.6f}"),
                                      cond("funding_extreme_negative", f_lo, fu["pct"]),
                                      cond("oi_accumulation", accum, oi["pct"], f"24s değişim {oi['change'] * 100:.2f}%"),
                                      cond("short_reversal_confirm", fresh_top and b.c < prev.l, b.c),
                                      cond("long_reversal_confirm", fresh_bot and b.c > prev.h, b.c)])
        if ctx.get("pos") is not None:
            return out
        d = "LONG" if lg else "SHORT" if sh else None
        if d:
            buf = self.p["stop_atr_buffer"] * atr
            stop = bot[0] - buf if d == "LONG" else top[0] + buf
            out.result = d
            out.plan = self.plan(d, b, stop, self.p["target_r"], stop_rule="salınım ucu ∓ 0,25×ATR14",
                                 frozen={"funding_rate": fu["rate"], "funding_pct": fu["pct"], "oi_change": oi["change"],
                                         "oi_pct": oi["pct"], "atr14": atr})
        return out


# ------------------------------------------------------------------------------ 9
class S09PrevDay(Base):
    sid, name = "S09_PREV_DAY_FAIL", "Önceki Gün Seviyesi Kırılım Başarısızlığı"
    desc = "Önceki UTC gününün tepe/dibinin fitille aşılıp tekrar içeride kapanması."
    rules = ["Referans: önceki UTC gününün tepesi (PDH) ve dibi (PDL); önceki gün eksiksiz olmalı.",
             "Short: fitil PDH'yi aşar, kapanış PDH altında. Long: fitil PDL'nin altına iner, kapanış PDL üstünde.",
             "Sinyal kapanışta kesinleşir, giriş sonraki mumda. Aynı seviyeden ikinci sinyal yok.",
             "Stop: taşma ucu ∓ 0,25×ATR14. Hedef: günlük VWAP kâr yönündeyse VWAP, değilse R."]
    PARAMS = {"stop_atr_buffer": P(0.25, "Stop tamponu (ATR)", 0, 5, 0.05),
              "target_mode": P("VWAP", "Hedef türü", kind="choice", choices=["VWAP", "R"]),
              "target_r": P(2.0, "Hedef (R)", 0.25, 10, 0.25)}

    def reset(self):
        super().reset()
        self.atr = ATR(14)
        self.day = None
        self.cur = None                 # {hi, lo, n}
        self.pd = None                  # {hi, lo, day}
        self.cq = self.cv = 0.0
        self.vbad = False
        self.used = set()

    def need_bars(self):
        return 2 * (DAY // self.tf_ms) + 2

    def on_bar(self, b, ctx):
        atr = self.atr.update(b.h, b.l, b.c)
        day = b.open_ms // DAY
        if day != self.day:
            full = DAY // self.tf_ms
            self.pd = ({"hi": self.cur["hi"], "lo": self.cur["lo"], "day": self.day}
                       if self.cur and self.cur["n"] == full and self.day == day - 1 else None)
            self.day, self.cur, self.cq, self.cv, self.vbad = day, None, 0.0, 0.0, False
        self.cur = {"hi": b.h, "lo": b.l, "n": 1} if self.cur is None else \
            {"hi": max(self.cur["hi"], b.h), "lo": min(self.cur["lo"], b.l), "n": self.cur["n"] + 1}
        if b.v and b.q is not None and b.v > 0:
            self.cq, self.cv = self.cq + b.q, self.cv + b.v
        else:
            self.vbad = True
        if atr is None or self.pd is None:
            return self.res(b, result="HOLD", reason_codes=["WARMUP" if atr is None else "PREV_DAY_INCOMPLETE"])
        pdh, pdl = self.pd["hi"], self.pd["lo"]
        sh = b.h > pdh and b.c < pdh and (day, "PDH") not in self.used
        lg = b.l < pdl and b.c > pdl and (day, "PDL") not in self.used
        vw = None if self.vbad or not self.cv else self.cq / self.cv
        out = self.res(b, conditions=[cond("pdh_sweep_close_back_below", sh, pdh), cond("pdl_sweep_close_back_above", lg, pdl)])
        if ctx.get("pos") is not None:
            return out
        d = "LONG" if lg else "SHORT" if sh else None
        if d:
            self.used.add((day, "PDL" if d == "LONG" else "PDH"))
            buf = self.p["stop_atr_buffer"] * atr
            stop = b.l - buf if d == "LONG" else b.h + buf
            tp, tr, note = None, self.p["target_r"], "R hedefi"
            if self.p["target_mode"] == "VWAP" and vw is not None and ((d == "LONG" and vw > b.c) or (d == "SHORT" and vw < b.c)):
                tp, tr, note = vw, None, "günlük VWAP"
            out.result = d
            out.plan = self.plan(d, b, stop, tr, target_price=tp, setup=f"{day}{'L' if d == 'LONG' else 'H'}",
                                 stop_rule="taşma ucu ∓ 0,25×ATR14",
                                 frozen={"pdh": pdh, "pdl": pdl, "vwap": vw, "target_note": note, "atr14": atr})
        return out


# ----------------------------------------------------------------------------- 10
class S10Cvd(Base):
    sid, name = "S10_CVD_DIVERGENCE", "CVD Uyumsuzluğu ve Fiyat Teyidi"
    desc = "Fiyat ile kümülatif hacim deltası (CVD) arasındaki pivot uyumsuzluğu + kapanış teyidi."
    data_needs = ["ohlc", "taker_buy_volume"]
    rules = ["Mum deltası = taker alış baz hacmi − taker satış baz hacmi (= 2×takerBuyBase − hacim; Binance kline alanları); CVD bunun toplamı.",
             "Pivotlar yalnızca sağındaki 3 mum kapandıktan sonra onaylanır; gelecekteki veri geçmiş sinyale sızmaz.",
             "Long: fiyat daha düşük onaylı dip, CVD daha yüksek dip; ardından mum önceki mumun tepesinin üzerinde kapanır.",
             "Short: fiyat daha yüksek onaylı tepe, CVD daha düşük tepe; ardından mum önceki mumun dibinin altında kapanır.",
             "Uyumsuzluk tek başına yeterli değildir; kapanış teyidi şarttır (en fazla 12 mum içinde).",
             "Taker hacmi eksik/doğrulanmamışsa sinyal yok; order book CVD yerine kullanılmaz. Stop: pivot ∓ 0,25×ATR14; hedef 2R."]
    PARAMS = {"left": P(3, "Pivot sol (mum)", 1, 20, 1, "int"), "right": P(3, "Pivot sağ (mum)", 1, 20, 1, "int"),
              "valid_bars": P(12, "Teyit penceresi (mum)", 1, 100, 1, "int"),
              "stop_atr_buffer": P(0.25, "Stop tamponu (ATR)", 0, 5, 0.05), "target_r": P(2.0, "Hedef (R)", 0, 10, 0.25)}

    def reset(self):
        super().reset()
        self.atr = ATR(14)
        self.cvd = 0.0
        self.win = deque(maxlen=int(self.p["left"]) + int(self.p["right"]) + 1)
        self.pl, self.ph = [], []
        self.arm = {"LONG": None, "SHORT": None}

    def need_bars(self):
        return int(self.p["left"]) + int(self.p["right"]) + 20

    def on_bar(self, b, ctx):
        atr = self.atr.update(b.h, b.l, b.c)
        prev = self.prev
        self.prev = b
        if b.delta is None:                     # CVD continuity broken: start over
            self.cvd, self.pl, self.ph, self.arm = 0.0, [], [], {"LONG": None, "SHORT": None}
            self.win.clear()
            return self.res(b, result="HOLD", reason_codes=["CVD_DATA_MISSING"])
        self.cvd += b.delta
        self.i += 1
        self.win.append((self.i, b.l, b.h, self.cvd))
        L = int(self.p["left"])
        if len(self.win) == self.win.maxlen:
            c = self.win[L]
            others = [w for k, w in enumerate(self.win) if k != L]
            if all(c[1] < w[1] for w in others):
                self.pl = (self.pl + [c])[-2:]
                if len(self.pl) == 2 and self.pl[1][1] < self.pl[0][1] and self.pl[1][3] > self.pl[0][3]:
                    self.arm["LONG"] = {"until": self.i + int(self.p["valid_bars"]), "ref": self.pl[1][1], "pivot_i": c[0]}
            if all(c[2] > w[2] for w in others):
                self.ph = (self.ph + [c])[-2:]
                if len(self.ph) == 2 and self.ph[1][2] > self.ph[0][2] and self.ph[1][3] < self.ph[0][3]:
                    self.arm["SHORT"] = {"until": self.i + int(self.p["valid_bars"]), "ref": self.ph[1][2], "pivot_i": c[0]}
        for d in ("LONG", "SHORT"):
            if self.arm[d] and self.i > self.arm[d]["until"]:
                self.arm[d] = None
        if atr is None or prev is None:
            return self.res(b, result="HOLD", reason_codes=["WARMUP"])
        lg = self.arm["LONG"] is not None and b.c > prev.h
        sh = self.arm["SHORT"] is not None and b.c < prev.l
        out = self.res(b, conditions=[cond("bullish_divergence_armed", self.arm["LONG"] is not None),
                                      cond("bearish_divergence_armed", self.arm["SHORT"] is not None),
                                      cond("close_above_prev_high", b.c > prev.h, b.c), cond("close_below_prev_low", b.c < prev.l, b.c)])
        if ctx.get("pos") is not None:
            return out
        d = "LONG" if lg else "SHORT" if sh else None
        if d:
            a = self.arm[d]
            self.arm[d] = None
            buf = self.p["stop_atr_buffer"] * atr
            stop = a["ref"] - buf if d == "LONG" else a["ref"] + buf
            if self.side_ok(d, b.c, stop):
                out.result = d
                out.plan = self.plan(d, b, stop, self.p["target_r"], setup=f"piv{a['pivot_i']}",
                                     stop_rule="pivot ∓ 0,25×ATR14", frozen={"pivot_price": a["ref"], "cvd": self.cvd, "atr14": atr})
            else:
                out.reason_codes.append("STOP_WRONG_SIDE")
        return out


CLASSES = {c.sid: c for c in (S01AlphaTrend, S02EmaTrend, S03Fvg, S04Donchian, S05MeanRev, S06Vwap, S07Squeeze,
                              S08FundingOi, S09PrevDay, S10Cvd)}
CORE_IDS = tuple(CLASSES)                    # strategies 1-10 (unchanged definitions)
VERSION = {sid: "1.0.0" for sid in CLASSES}

# 11-15: research candidates, default OFF (strategy_agent/suite/structural.py, strategy_agent/leadlag.py)
from .structural import S12FibPullback, S13OrderBlock, S14SupplyDemand, S15PivotSR  # noqa: E402
from .s11 import S11LeadLag  # noqa: E402
from .smc import S16SmartMoney  # noqa: E402  (16: SMC sweep -> MSS -> FVG/OB retest, research, default OFF)

from .s17_19 import S17CointPairs, S18IntradayMomentum, S19CrossSectionalMomentum  # noqa: E402  (OPT-003, default OFF)
from .s20_supertrend import S20Supertrend  # noqa: E402  (20: Supertrend, research, default OFF)
from .s21_elliott_wave import S21ElliottWave  # noqa: E402  (21: Elliott Wave, research, default OFF)

for _c in (S11LeadLag, S12FibPullback, S13OrderBlock, S14SupplyDemand, S15PivotSR, S16SmartMoney,
           S17CointPairs, S18IntradayMomentum, S19CrossSectionalMomentum, S20Supertrend, S21ElliottWave):
    CLASSES[_c.sid] = _c
    VERSION[_c.sid] = _c.version
ORDER = list(CLASSES)
