"""Strategy 16: Smart Money Concepts (SMC) - liquidity sweep -> market structure shift (MSS) with
displacement -> first FVG / order-block retest, in the direction of the last confirmed 1h structure break.

What "SMC" means here
  The SMC words (liquidity, sweep, MSS, displacement, FVG, order block) are names for RULES computed from
  closed OHLC bars only.  The bot does NOT observe institutional order flow or "smart money"; nothing here
  claims that it does, and nothing here claims the strategy is profitable.  Every default below is a
  starting assumption that can be changed - none is a proven optimum.

Contract (same as strategies 1-15, strategies.Base)
  * reads ONLY closed bars: 15m entry bars and closed 1h bars (the 1h bar that closes together with a 15m
    bar is fed BEFORE that 15m bar is evaluated, so "last closed 1h bar" is exact; no open 1h bar is used);
  * produces a raw technical result + a frozen decision record; it never sizes, never chooses leverage,
    never sends orders, never sets a target or its own trailing stop - exits are the common Risk Manager
    trailing stop / Risk / Execution rules.  An opposite signal never reverses an open position;
  * causality: a pivot exists only after its right-hand bars have CLOSED (Pivots); a zone (FVG / OB) is
    stored with the time it became known (``active_ms``) and only bars that OPEN at/after that time can
    retest it; zones are never added retroactively; "body >= k x ATR" uses the ATR known BEFORE that bar.

Sequence (fixed order, each step only after the previous one)
  1h direction  ->  15m liquidity sweep  ->  MSS + displacement  ->  FVG / OB retest  ->  signal
"""
from __future__ import annotations

from collections import deque

from .ind import ATR
from .strategies import P, cond
from .structural import Pivots, _Struct, bx, to_tick

DATA_OK = ("READY", "DEGRADED")
DISCLAIMER = ("SMC terimleri (likidite, sweep, MSS, displacement, FVG, order block) yalnızca kapanmış mum "
              "fiyatlarından türetilen kurallardır; bot kurumsal emir akışını veya 'akıllı para' hareketini gözlemlemez.")


def _f(x):
    return None if x is None else float(x)


class S16SmartMoney(_Struct):
    sid, name = "S16_SMC_SWEEP_MSS_RETEST", "SMC Likidite Sweep → MSS → FVG/OB Retest"
    desc = ("1 saatlik son teyitli yapı kırılımı yönünde: 15 dk likidite sweep'i, ardından displacement'lı MSS ve "
            "oluşan FVG / order block'a ilk geçerli retest.")
    version = "0.1.0"
    default_tf, tfs, htf = "15m", ("15m",), "1h"
    methodology = [{"timeframe": "1h", "role": "yön filtresi: teyitli pivotlar (vars. 3/3), son yapı kırılımı (BOS)"},
                   {"timeframe": "15m", "role": "likidite pivotları (3/3), sweep, internal pivot (2/2), MSS, displacement "
                                                "(ATR14), FVG / order block, retest, stop tamponu"}]
    rules = [
        "Yalnızca kapanmış mumlar. 1s yön: teyitli 1s pivot high'ın (vars. 3 sol / 3 sağ) üzerinde 1s kapanış = yukarı "
        "kırılım → yalnızca LONG; teyitli pivot low'un altında kapanış = aşağı kırılım → yalnızca SHORT. Yön ters kırılım "
        "olana kadar korunur. Kırılım yoksa, aynı 1s mumda iki yön birden kırıldıysa, veri yetersizse veya veri kalitesi "
        "bozuksa sinyal yok.",
        "Likidite: yalnızca karar anında teyitli 15 dk pivotlar (vars. 3/3). LONG sweep: kapanmış 15 dk mum önceki teyitli "
        "bir low'un altına iner ve aynı mumda o low'un üzerinde kapanır (SHORT tersi). Süpürülen seviye, pivot zamanı ve "
        "sweep mumu kaydedilir. Bir seviye bir kez kullanılır.",
        "MSS: sweep anında bilinen son internal pivot high (vars. 2/2) — LONG için — sweep'ten sonraki en fazla 8 mum "
        "içinde (ayarlanabilir) kapanışla yukarı kırılır; MSS mumu yön renginde ve gövdesi ≥ 1,0 × ATR14 (15 dk, MSS "
        "mumundan önce bilinen; ayarlanabilir). Seviyeyi ilk kapanışla geçen mum karar verir: displacement yetersizse "
        "setup iptal. Sweep → MSS sırası zorunludur; MSS'den önce sweep mumu low'unun altında kapanış setup'ı iptal eder.",
        "FVG: displacement (MSS) mumu ortadaki mumdur — LONG: 3. mum low > 1. mum high, alan [1. high, 3. low]; SHORT "
        "tersi. 3. mum kapanınca bilinir. OB: MSS mumundan önceki son 3 (ayarlanabilir) mum içindeki son ters renkli mum, "
        "alan mumun low–high aralığı; MSS kapanınca bilinir. FVG ve OB ayrı saklanır; geriye dönük alan eklenmez.",
        "Retest: alan bilindikten sonra açılan bir mumun aralığı alanla kesişir ve mum strateji yönünde kapanır (LONG: "
        "kapanış > açılış). İlk geçerli retest kullanılır; aynı mum iki alana da değerse FVG önceliklidir. Sinyal retest "
        "mumu kapandıktan sonra; backtest girişi sonraki 15 dk mumun açılışı (ortak dolum modeli). MSS'den sonra 12 mum "
        "(ayarlanabilir) içinde retest yoksa setup sona erer. Her setup en fazla bir sinyal; 1s yönünün tersine asla.",
        "Stop: LONG sweep mumu low'unun altı, SHORT sweep mumu high'ının üstü; tampon max(1 tick, 0,1 × ATR14 15 dk) "
        "(ayarlanabilir, optimum değildir), tick'e korumacı yuvarlanır. Geçersizlik seviyesi = sweep mumu low/high. "
        "Kaldıraç, risk yüzdesi, sabit hedef veya kendi takip eden stopu yoktur: boyut ve onay Risk Ajanı'nda, çıkışlar "
        "ortak takip eden stop kurallarında. Ters sinyal açık pozisyonu çevirmez.",
        DISCLAIMER + " Kârlılık iddiası yoktur; varsayılanlar kanıtlanmış optimum değildir."]
    PARAMS = {"htf_left": P(3, "1s pivot sol mum", 1, 10, 1, "int"),
              "htf_right": P(3, "1s pivot sağ mum (teyit)", 1, 10, 1, "int"),
              "liq_left": P(3, "15 dk likidite pivotu sol mum", 1, 10, 1, "int"),
              "liq_right": P(3, "15 dk likidite pivotu sağ mum (teyit)", 1, 10, 1, "int"),
              "int_left": P(2, "15 dk internal pivot sol mum", 1, 10, 1, "int"),
              "int_right": P(2, "15 dk internal pivot sağ mum (teyit)", 1, 10, 1, "int"),
              "mss_max_bars": P(8, "Sweep → MSS en fazla mum", 1, 50, 1, "int"),
              "disp_atr": P(1.0, "Displacement: MSS gövdesi ≥ k × ATR14", 0.1, 5.0, 0.1),
              "ob_lookback": P(3, "Order block arama (MSS öncesi mum)", 1, 10, 1, "int"),
              "retest_max_bars": P(12, "MSS → retest en fazla mum (süre)", 1, 100, 1, "int"),
              "stop_buf_atr": P(0.10, "Stop tamponu (ATR14 15 dk çarpanı; en az 1 tick)", 0.0, 2.0, 0.05)}
    LIQ_KEEP = 20

    def reset(self):
        super().reset()
        p = self.p
        self.atr = ATR(14)
        self.atr_v = None
        self.n = 0
        self.hpiv = Pivots(int(p["htf_left"]), int(p["htf_right"]))
        self.hn = 0
        self.h_sh = self.h_sl = None                 # latest confirmed, not yet broken 1h swing high / low
        self.h_dir = None                            # "LONG" | "SHORT" | None
        self.h_break = None                          # the break that set h_dir
        self.h_conflict = None                       # both sides broken by the same 1h bar
        self.h_last = None                           # last closed 1h bar seen
        self.lpiv = Pivots(int(p["liq_left"]), int(p["liq_right"]))
        self.ipiv = Pivots(int(p["int_left"]), int(p["int_right"]))
        self.liq = {"H": deque(maxlen=self.LIQ_KEEP), "L": deque(maxlen=self.LIQ_KEEP)}
        self.int_h = self.int_l = None
        self.bars = deque(maxlen=max(12, int(p["ob_lookback"]) + 2))
        self.wait_mss = {"LONG": None, "SHORT": None}     # sweep seen, waiting for MSS
        self.wait_fvg = {"LONG": None, "SHORT": None}     # MSS seen, FVG decided by the next bar
        self.wait_retest = {"LONG": None, "SHORT": None}  # zones known, waiting for the first valid retest

    def need_bars(self):
        p = self.p
        return 14 + int(p["liq_left"]) + int(p["liq_right"]) + int(p["mss_max_bars"]) + int(p["retest_max_bars"]) + 4

    def need_htf(self):
        return 2 * (int(self.p["htf_left"]) + int(self.p["htf_right"]) + 1) + 2

    # ------------------------------------------------------------------ 1h direction
    def on_htf(self, hb):
        self.hn += 1
        self.h_last = bx(hb)
        up = self.h_sh is not None and hb.c > self.h_sh["price"]
        dn = self.h_sl is not None and hb.c < self.h_sl["price"]
        if up and dn:
            self.h_dir, self.h_break = None, None
            self.h_conflict = {"bar": bx(hb), "high_pivot": self.h_sh, "low_pivot": self.h_sl}
            self.h_sh = self.h_sl = None
        elif up or dn:
            d, lvl = ("LONG", self.h_sh) if up else ("SHORT", self.h_sl)
            self.h_dir, self.h_conflict = d, None
            self.h_break = {"direction": "up" if up else "down", "pivot": lvl, "bar": bx(hb), "close": hb.c,
                            "known_ms": hb.close_ms}
            if up:
                self.h_sh = None
            else:
                self.h_sl = None
        for pv in self.hpiv.update(hb):              # confirmed by this bar -> usable from the next 1h bar
            if pv["kind"] == "H":
                self.h_sh = pv
            else:
                self.h_sl = pv

    def _htf_view(self):
        return {"direction": self.h_dir, "break": self.h_break, "conflict": self.h_conflict,
                "last_closed_1h": self.h_last, "pivot": f"{int(self.p['htf_left'])}/{int(self.p['htf_right'])}"}

    # ------------------------------------------------------------------ 15m
    def on_bar(self, b, ctx):
        atr_prev = self.atr_v
        self.atr_v = atr = self.atr.update(b.h, b.l, b.c)
        self.n += 1
        p = self.p
        out = self.res(b)
        cs, why = out.conditions, out.reason_codes
        hd = self.h_dir
        q = (ctx or {}).get("quality")
        cs.append(cond("htf_1h_structure_direction", hd is not None, None,
                       f"1s yön: {hd or ('iki yön aynı mumda kırıldı' if self.h_conflict else 'kırılım yok')}"))
        sig = None

        # 1) FVG of a fresh MSS: decided by THIS bar = the bar after the displacement bar (3-bar pattern, MSS in the
        #    middle).  The FVG becomes known at this bar's close; the OB (known at the MSS close) can be retested now
        for d in ("LONG", "SHORT"):
            s = self.wait_fvg[d]
            if s is None:
                continue
            self.wait_fvg[d] = None
            first = s["pre_mss_bar"]
            if first is not None:
                gap = b.l > first["h"] if d == "LONG" else b.h < first["l"]
                if gap:
                    lo, hi = (first["h"], b.l) if d == "LONG" else (b.h, first["l"])
                    s["fvg"] = {"type": "FVG", "low": lo, "high": hi, "bars": [first, s["mss_bar"], bx(b)],
                                "active_ms": b.close_ms}
            if s["fvg"] is None:
                s["fvg_reason"] = "NO_FVG_GAP" if first is not None else "NO_BAR_BEFORE_MSS"
            if s["fvg"] is None and s["ob"] is None:
                why.append("NO_FVG_NO_OB")
                continue
            self.wait_retest[d] = s

        # 2) retest of zones that are already known (active_ms <= this bar's open)
        for d in ("LONG", "SHORT"):
            s = self.wait_retest[d]
            if s is None:
                continue
            if self.n - s["mss_n"] > int(p["retest_max_bars"]):
                why.append("RETEST_EXPIRED")
                self.wait_retest[d] = None
                continue
            if hd != d:
                why.append("SETUP_CANCELLED_HTF_FLIP")
                self.wait_retest[d] = None
                continue
            inv = s["invalidation_level"]
            if (d == "LONG" and b.c < inv) or (d == "SHORT" and b.c > inv):
                why.append("SETUP_INVALIDATED_CLOSE_BEYOND_SWEEP")
                self.wait_retest[d] = None
                continue
            zones = [z for z in (s["fvg"], s["ob"]) if z is not None and b.open_ms >= z["active_ms"]]
            hit = [z for z in zones if b.l <= z["high"] and b.h >= z["low"]]
            if not hit:
                continue
            dir_close = b.c > b.o if d == "LONG" else b.c < b.o
            z = next((x for x in hit if x["type"] == "FVG"), hit[0])     # FVG has priority
            cs.append(cond(f"{d.lower()}_retest_{z['type'].lower()}_direction_close", dir_close, b.c,
                           f"{z['type']} {z['low']:.6g}–{z['high']:.6g}; kapanış yön renginde olmalı"))
            if not dir_close:
                why.append("RETEST_CLOSE_NOT_IN_DIRECTION")
                continue                             # not a valid retest: keep waiting for the first valid one
            if q not in DATA_OK:
                why.append(f"DATA_QUALITY_{q or 'UNKNOWN'}")
                continue                             # bad data is never a valid retest: setup keeps waiting
            sig = {**s, "zone": z, "retest_bar": bx(b), "touched": [x["type"] for x in hit]}
            self.wait_retest[d] = None               # one signal per setup

        # 3) MSS for sweeps waiting (sweep bar closed before this bar)
        for d in ("LONG", "SHORT"):
            s = self.wait_mss[d]
            if s is None:
                continue
            if self.n - s["sweep_n"] > int(p["mss_max_bars"]):
                why.append("MSS_TIMEOUT")
                self.wait_mss[d] = None
                continue
            if hd != d:
                why.append("SETUP_CANCELLED_HTF_FLIP")
                self.wait_mss[d] = None
                continue
            inv = s["invalidation_level"]
            if (d == "LONG" and b.c < inv) or (d == "SHORT" and b.c > inv):
                why.append("SWEEP_EXTREME_BROKEN_BEFORE_MSS")
                self.wait_mss[d] = None
                continue
            lvl = s["mss_pivot"]["price"]
            brk = b.c > lvl if d == "LONG" else b.c < lvl
            if not brk:
                continue
            self.wait_mss[d] = None
            body = abs(b.c - b.o)
            colour = b.c > b.o if d == "LONG" else b.c < b.o
            ok = atr_prev is not None and colour and body >= p["disp_atr"] * atr_prev
            cs.append(cond(f"{d.lower()}_mss_displacement", ok, body / atr_prev if atr_prev else None,
                           f"MSS seviyesi {lvl:.6g}; gövde/ATR14 ≥ {p['disp_atr']}"))
            if not ok:
                why.append("MSS_WEAK_DISPLACEMENT" if colour else "MSS_BAR_WRONG_COLOUR")
                continue
            prior = list(self.bars)                  # bars BEFORE the MSS bar (this bar not appended yet)
            k = int(p["ob_lookback"])
            ob_c = next((x for x in reversed(prior[-k:]) if (x.c < x.o if d == "LONG" else x.c > x.o)), None)
            ob = None if ob_c is None else {"type": "OB", "low": ob_c.l, "high": ob_c.h, "bar": bx(ob_c),
                                            "active_ms": b.close_ms}
            self.wait_fvg[d] = {**s, "mss_bar": bx(b), "mss_n": self.n, "mss_ms": b.close_ms,
                                "displacement": {"body": body, "atr14_before": atr_prev, "ratio": body / atr_prev,
                                                 "min_ratio": p["disp_atr"]},
                                "pre_mss_bar": bx(prior[-1]) if prior else None, "fvg": None, "fvg_reason": None,
                                "ob": ob, "ob_reason": None if ob else f"NO_OPPOSITE_CANDLE_IN_{k}"}

        # 4) new liquidity sweeps on this bar (pivots confirmed BEFORE this bar)
        pending = {}
        for d, kind in (("LONG", "L"), ("SHORT", "H")):
            levels = self.liq[kind]
            swept, keep = None, deque(maxlen=self.LIQ_KEEP)
            for pv in levels:
                pr = pv["price"]
                if d == "LONG":
                    through, back = b.l < pr, b.c > pr
                else:
                    through, back = b.h > pr, b.c < pr
                if through and back:
                    if swept is None or pv["confirmed_ms"] > swept["confirmed_ms"]:
                        swept = pv                   # the most recent swept level is recorded
                    continue                         # every swept level is used up (used once)
                if through and not back:
                    continue                         # closed beyond: broken, not a sweep -> dropped
                keep.append(pv)
            self.liq[kind] = keep
            if swept is None:
                continue
            cs.append(cond(f"{d.lower()}_liquidity_sweep", True, swept["price"],
                           f"teyitli {'low' if kind == 'L' else 'high'} {swept['price']:.6g} süpürüldü, geri kapanış"))
            if hd != d:
                why.append("SWEEP_AGAINST_HTF")
                continue
            pending[d] = {"dir": d, "swept_pivot": swept, "sweep_bar": bx(b), "sweep_n": self.n,
                                      "sweep_ms": b.close_ms,
                                      "invalidation_level": b.l if d == "LONG" else b.h,
                                      "htf": self._htf_view(), "id": f"smc{b.open_ms}{d[0]}"}

        # 5) pivots confirmed by this bar (usable from the next bar); the MSS level of a new sweep is the
        #    latest internal pivot known at the sweep bar's close
        for pv in self.lpiv.update(b):
            self.liq[pv["kind"]].append(pv)
        for pv in self.ipiv.update(b):
            if pv["kind"] == "H":
                self.int_h = pv
            else:
                self.int_l = pv
        for d, s in pending.items():
            lvl = self.int_h if d == "LONG" else self.int_l
            valid = lvl is not None and (lvl["price"] > b.c if d == "LONG" else lvl["price"] < b.c)
            if not valid:
                why.append("NO_INTERNAL_PIVOT_FOR_MSS")
                continue
            self.wait_mss[d] = {**s, "mss_pivot": lvl}            # a newer sweep replaces one still waiting for MSS
        self.bars.append(b)

        # ------------------------------------------------------------------ decision
        if atr is None or self.hn < self.need_htf():
            out.result = "HOLD"
            why.append("WARMUP")
            return out
        if hd is None:
            why.append("HTF_BOTH_SIDES_BROKEN_SAME_BAR" if self.h_conflict else "HTF_NO_STRUCTURE_BREAK")
        if sig is None:
            if not why:
                why.append("NO_SETUP")
            return out
        d = sig["dir"]
        if hd != d:                                  # never against the 1h filter (re-checked at the signal)
            why.append("SIGNAL_AGAINST_HTF")
            return out
        if ctx.get("pos") is not None:
            why.append("OWN_POSITION_OPEN")          # an opposite signal never reverses an open position
            return out
        if self.tick is None:
            why.append("TICK_SIZE_UNKNOWN")
            return out
        ext = sig["sweep_bar"]["l"] if d == "LONG" else sig["sweep_bar"]["h"]
        stop, buf = self._stop(d, ext, atr, p["stop_buf_atr"])
        if not self.side_ok(d, b.c, stop):
            why.append("STOP_WRONG_SIDE")
            return out
        out.result = d
        z = sig["zone"]
        expl = (f"1s yön {'yukarı' if d == 'LONG' else 'aşağı'} (son teyitli kırılım {fmt_ms(self.h_break)}); "
                f"15 dk {'low' if d == 'LONG' else 'high'} {sig['swept_pivot']['price']:.6g} süpürüldü, "
                f"internal {'high' if d == 'LONG' else 'low'} {sig['mss_pivot']['price']:.6g} "
                f"{sig['displacement']['ratio']:.2f}×ATR14 gövdeyle kırıldı (MSS); "
                f"{z['type']} {z['low']:.6g}–{z['high']:.6g} ilk geçerli retest; "
                f"stop sweep mumu {'low' if d == 'LONG' else 'high'} ötesi ({stop:.6g}). "
                "Kurallar fiyat verisinden türetilmiştir; kurumsal akış gözlenmez.")
        out.plan = self.plan(
            d, b, stop, setup=sig["id"],
            stop_rule="sweep mumu low/high ∓ max(1 tick, k×ATR14 15 dk), tick'e korumacı yuvarlı",
            frozen={"smc_version": self.version, "symbol": self.symbol, "direction": d, "timeframes": {"entry": "15m",
                    "direction_filter": "1h"},
                    "htf_1h": {**self._htf_view(), "at_sweep": sig["htf"]},
                    "sweep": {"swept_pivot": sig["swept_pivot"], "sweep_bar": sig["sweep_bar"], "sweep_ms": sig["sweep_ms"]},
                    "mss": {"level_pivot": sig["mss_pivot"], "bar": sig["mss_bar"], "mss_ms": sig["mss_ms"],
                            "bars_after_sweep": sig["mss_n"] - sig["sweep_n"], "displacement": sig["displacement"]},
                    "fvg": sig["fvg"], "fvg_reason": sig["fvg_reason"], "order_block": sig["ob"], "ob_reason": sig["ob_reason"],
                    "chosen_zone": {"type": z["type"], "low": z["low"], "high": z["high"]}, "zones_touched": sig["touched"],
                    "retest_bar": sig["retest_bar"], "retest_ms": sig["retest_bar"]["close_ms"],
                    "bars_after_mss": self.n - sig["mss_n"],
                    "atr14_15m": atr, "entry_ref": b.c, "stop": stop, "invalidation_level": sig["invalidation_level"],
                    "stop_buffer": buf, "tick_size": self.tick, "data_quality": q,
                    "params": {k: self.p[k] for k in self.PARAMS}, "explanation_tr": expl, "disclaimer": DISCLAIMER})
        return out


def fmt_ms(brk):
    if not brk:
        return "—"
    import datetime as _dt
    t = _dt.datetime.fromtimestamp(brk["known_ms"] / 1000, _dt.timezone(_dt.timedelta(hours=3)))
    return t.strftime("%d.%m %H:%M") + " TSİ"
