"""Strategy 20: Supertrend (Kıvanç Özbilgiç'in yaygın kullandığı klasik ayarlar: ATR(10) × 3).  Aynı sözleşme
(strategies.Base): yalnızca kapanmış 15m mumları okur, kendi çizgisini takip stopu olarak kullanır, ters sinyalde
pozisyonu çevirir (S01 AlphaTrend ile aynı aile - ATR bantlı yön/stop çizgisi, farklı formül).  Research candidate,
default OFF (S11-S19 ile aynı kural).
"""
from __future__ import annotations

from .ind import ATR
from .strategies import Base, P, cond


class S20Supertrend(Base):
    sid, name = "S20_SUPERTREND", "Supertrend"
    category, signal_type = "Trend Following", "SINGLE_SYMBOL"
    desc = "Kıvanç Özbilgiç'in klasik ayarlarıyla (ATR 10 × 3) Supertrend çizgisi; yön dönüşünde pozisyon tersine çevrilir."
    rules = ["ATR = RMA(TR, period). Orta nokta (yüksek+düşük)/2; temel üst bant = orta + çarpan×ATR, temel alt bant = orta − çarpan×ATR.",
             "Kesin üst bant: temel üst bant önceki kesin üst banttan küçükse ya da önceki kapanış önceki kesin üst bandın üstündeyse "
             "temel bant kullanılır, değilse önceki kesin bant korunur (yalnızca sıkılaşır/daha erken döner). Alt bant simetrik tersi.",
             "Yön YUKARI iken kapanış kesin alt bandın altına inerse yön AŞAĞI'ya döner (ve tersi); dönüş olmadıkça yön aynı kalır.",
             "AL: yön AŞAĞI'dan YUKARI'ya döner; SAT: YUKARI'dan AŞAĞI'ya döner. Ardışık aynı yönlü sinyaller tekrarlanmaz.",
             "AL: flat ise long; short varsa kapat ve Risk/Haber izin verirse long'a dön. SAT bunun tersi.",
             "Takip stopu Supertrend çizgisidir (yön YUKARI: alt bant, yön AŞAĞI: üst bant); yalnızca pozisyon lehine ilerler.",
             "Aynı yönde pozisyona ekleme yapılmaz. Hedef yoktur (çıkış: stop veya ters sinyal)."]
    PARAMS = {"period": P(10, "ATR periyodu", 2, 100, 1, "int"), "mult": P(3.0, "Çarpan", 0.1, 10, 0.1)}
    research = True
    version = "0.1.0"

    def reset(self):
        super().reset()
        self.atr = ATR(int(self.p["period"]))
        self.fu = self.fl = None             # kesin üst/alt bant (önceki bar)
        self.trend = None                    # "up" | "down" | None (ısınma)
        self.last = None                     # son tetiklenen sinyal (tekrar engeli, AlphaTrend ile aynı desen)

    def need_bars(self):
        return int(self.p["period"]) + 10

    def on_bar(self, b, ctx):
        atr = self.atr.update(b.h, b.l, b.c)
        pc = self.prev.c if self.prev else None
        if atr is None or pc is None:
            self.prev = b
            return self.res(b, result="HOLD", reason_codes=["WARMUP"])
        hl2 = (b.h + b.l) / 2.0
        m = self.p["mult"]
        basic_u, basic_l = hl2 + m * atr, hl2 - m * atr
        if self.fu is None:
            fu, fl = basic_u, basic_l
        else:
            fu = basic_u if (basic_u < self.fu or pc > self.fu) else self.fu
            fl = basic_l if (basic_l > self.fl or pc < self.fl) else self.fl
        prev_trend = self.trend
        if prev_trend is None:
            trend = "up" if b.c >= fl else "down"
        elif prev_trend == "up":
            trend = "down" if b.c < fl else "up"
        else:
            trend = "up" if b.c > fu else "down"
        st = fl if trend == "up" else fu
        self.fu, self.fl, self.prev = fu, fl, b
        if prev_trend is None:
            self.trend = trend
            return self.res(b, result="HOLD", reason_codes=["WARMUP"])
        buy = trend == "up" and prev_trend == "down" and self.last != "BUY"
        sell = trend == "down" and prev_trend == "up" and self.last != "SELL"
        if buy:
            self.last = "BUY"
        if sell:
            self.last = "SELL"
        self.trend = trend
        cs = [cond("supertrend", True, st, f"ST ({trend})"),
              cond("flip_up", buy, fl, "yön aşağıdan yukarı (yeni)"), cond("flip_down", sell, fu, "yön yukarıdan aşağı (yeni)")]
        out = self.res(b, conditions=cs)
        pos = ctx.get("pos")
        if pos is not None:
            if (pos["direction"] == "LONG" and sell) or (pos["direction"] == "SHORT" and buy):
                out.exit = {"reason": "SUPERTREND_OPPOSITE_SIGNAL"}
                d = "SHORT" if sell else "LONG"
                if self.side_ok(d, b.c, st):
                    out.result, out.reverse = d, True
                    out.plan = self.plan(d, b, st, stop_rule="Supertrend çizgisi (takip)", frozen={"supertrend": st})
                return out
            if pos["direction"] == "LONG" and st > pos["stop"] and st < b.c:
                out.stop_update = st
            elif pos["direction"] == "SHORT" and st < pos["stop"] and st > b.c:
                out.stop_update = st
            return out
        d = "LONG" if buy else "SHORT" if sell else None
        if d:
            if self.side_ok(d, b.c, st):
                out.result = d
                out.plan = self.plan(d, b, st, stop_rule="Supertrend çizgisi (takip)", frozen={"supertrend": st})
            else:
                out.reason_codes.append("STOP_WRONG_SIDE")
        return out
