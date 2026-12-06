"""Strategy 21: Elliott Wave (klasik 5 dalgalı itki + üç temel kural).  Aynı sözleşme (strategies.Base /
structural._Struct): yalnızca kapanmış mumları okur, pivotlar yalnızca 3 sağ mum kapanınca teyitlidir
(bakış-ileri yok), stop yapısaldır (sabit), takip eden stop ortak Risk Ajanı'ndadır.

Neden 4 saatlik: Elliott dalga sayımı, 3 sol/3 sağ pivot teyidiyle güvenilir olması için yeterince büyük
swing'ler ister; 15 dk'da aynı pencere gürültüden anlamsız sayımlar üretir (S12 Fibonacci Trend
Geri Çekilmesi'nde de aynı gerekçeyle 4 saat kullanılır).

Kapsam ve sınırlama (dürüstçe söylenmeli): bu, GitHub'daki "ElliottWaveAnalyzer" (drstevendev) deposuna
erişilemediği için (arama/erişim denendi, bulunamadı) o depodan değil, Elliott Wave teorisinin standart üç
temel kuralından elle yazıldı - S01/S20'nin Kıvanç Özbilgiç formüllerini kaynaktan değil tarif/yaygın
bilgiden elle yazması gibi. Yalnızca İTKİ (1-2-3-4-5) dalgaları tanınır; düzeltme (A-B-C: zigzag/flat/
üçgen) alt tiplerinin kendisi AYRI tanınmaz - itki tamamlanınca beklenen A-B-C düzeltmesine karşı pozisyon
açılır (klasik, en çok işlem gören Elliott kurulumu: "5. dalga bitti -> düzeltmeyi al").
"""
from __future__ import annotations

from collections import deque

from .ind import ATR
from .structural import Pivots, _Struct, bx, to_tick
from .strategies import P, cond


class S21ElliottWave(_Struct):
    sid, name = "S21_ELLIOTT_WAVE", "Elliott Dalga Teorisi"
    desc = "4 saatlik, 3 sol/3 sağ teyitli pivotlarla klasik 5 dalgalı itki (1-2-3-4-5) tespiti; itki tamamlanınca beklenen A-B-C düzeltmesi yönünde giriş."
    default_tf, tfs = "4h", ("4h",)
    methodology = [{"timeframe": "4h", "role": "analiz: 3 sol / 3 sağ pivot, 6 noktalı itki sayımı (0-1-2-3-4-5), üç temel kural, Fibonacci düzeltme hedefi"}]
    rules = ["Pivot (3 sol / 3 sağ) üç sağ mum kapanınca teyitlidir (bakış-ileri yok). Son 6 teyitli pivot alçak/yüksek "
             "sırasıyla değişmeli (YUKARI itki: D-Y-D-Y-D-Y; AŞAĞI itki: Y-D-Y-D-Y-D); değilse sayım geçersiz.",
             "Kural 1 (dalga 2): dalga 2, dalga 1'in başlangıcının (p0) ötesine geçemez (YUKARI: p2 > p0).",
             "Kural 2 (dalga 3): dalga 3 (|p3-p2|), dalga 1 (|p1-p0|) ve dalga 5 (|p5-p4|) içinde en kısası olamaz.",
             "Kural 3 (dalga 4): dalga 4, dalga 1'in fiyat bölgesiyle çakışamaz (YUKARI: p4 > p1).",
             "İlerleme: p1>p0, p3>p1, p5>p4, p5>p3 (YUKARI; AŞAĞI tam tersi) - aksi halde sayım reddedilir.",
             "Üç kural ve ilerleme geçerse itki TAMAMLANMIŞ sayılır: YUKARI itki -> beklenen A-B-C düzeltmesi için SHORT, "
             "AŞAĞI itki -> LONG. Bir itki (aynı p0..p5) en fazla bir sinyal üretir.",
             "Stop: p5'in ötesi, tampon max(1 tick, k × ATR14 4s) (k ayarlanabilir, vars. 0,10), tick'e yuvarlı. "
             "Hedef: itki aralığının (p0->p5) seçilen Fibonacci düzeltme oranı kadar geri çekilmesi (vars. %50)."]
    PARAMS = {"stop_buf_atr": P(0.10, "Stop tamponu (ATR14 çarpanı; en az 1 tick)", 0.0, 2.0, 0.05),
              "target_fib": P(0.5, "Düzeltme hedefi (itki aralığının oranı)", 0.236, 0.786, 0.001, "float",
                               choices=[0.382, 0.5, 0.618])}
    research = True
    version = "0.1.0"

    def reset(self):
        super().reset()
        self.atr, self.piv = ATR(14), Pivots()
        self.n = 0
        self.hist = deque(maxlen=400)
        self.pivots = deque(maxlen=8)          # confirmed pivots, oldest first, alternating H/L in practice

    def need_bars(self):
        return 60

    @staticmethod
    def _impulse(six):
        """six = last 6 confirmed pivots (oldest..newest). Returns ('LONG'|'SHORT' correction direction, p) or None.
        p = {p0..p5: price}. Direction names are the CORRECTION trade direction, not the impulse's own direction."""
        kinds = [x["kind"] for x in six]
        prices = [x["price"] for x in six]
        p0, p1, p2, p3, p4, p5 = prices
        if kinds == ["L", "H", "L", "H", "L", "H"]:                  # YUKARI itki tamamlandı -> düzeltme SHORT
            len1, len3, len5 = p1 - p0, p3 - p2, p5 - p4
            if p1 > p0 and p3 > p1 and p5 > p4 and p5 > p3 \
                    and p2 > p0 and p4 > p1 \
                    and not (len3 < len1 and len3 < len5):
                return "SHORT", {"p0": p0, "p1": p1, "p2": p2, "p3": p3, "p4": p4, "p5": p5,
                                  "impulse_dir": "UP", "wave1": len1, "wave3": len3, "wave5": len5}
        elif kinds == ["H", "L", "H", "L", "H", "L"]:                # AŞAĞI itki tamamlandı -> düzeltme LONG
            len1, len3, len5 = p0 - p1, p2 - p3, p4 - p5
            if p1 < p0 and p3 < p1 and p5 < p4 and p5 < p3 \
                    and p2 < p0 and p4 < p1 \
                    and not (len3 < len1 and len3 < len5):
                return "LONG", {"p0": p0, "p1": p1, "p2": p2, "p3": p3, "p4": p4, "p5": p5,
                                 "impulse_dir": "DOWN", "wave1": len1, "wave3": len3, "wave5": len5}
        return None

    def on_bar(self, b, ctx):
        atr = self.atr.update(b.h, b.l, b.c)
        self.n += 1
        self.hist.append((self.n, b))
        out = self.res(b)
        cs, why = out.conditions, out.reason_codes
        sig = None
        for pv in self.piv.update(b):
            self.pivots.append(pv)
            if len(self.pivots) >= 6:
                found = self._impulse(list(self.pivots)[-6:])
                if found:
                    sig = found
        cs.append(cond("5_dalga_itki_tamamlandi", sig is not None, None if sig is None else sig[1]["p5"],
                       "0-1-2-3-4-5: üç kural + ilerleme geçerse itki tamamlanmış sayılır"))
        if atr is None:
            out.result = "HOLD"
            why.append("WARMUP")
            return out
        if sig is None:
            why.append("NO_CONFIRMED_IMPULSE")
            return out
        d, w = sig
        if ctx.get("pos") is not None:
            why.append("OWN_POSITION_OPEN")
            return out
        if self.tick is None:
            why.append("TICK_SIZE_UNKNOWN")
            return out
        stop, buf = self._stop(d, w["p5"], atr, self.p["stop_buf_atr"])
        if not self.side_ok(d, b.c, stop):
            why.append("STOP_WRONG_SIDE")
            return out
        rng = abs(w["p5"] - w["p0"])
        fib = self.p["target_fib"]
        target = (w["p5"] - fib * rng) if d == "SHORT" else (w["p5"] + fib * rng)
        out.result = d
        out.plan = self.plan(d, b, stop, target_price=to_tick(target, self.tick, d),
                             stop_rule="dalga 5 ucu ∓ max(1 tick, k×ATR14 4s), tick'e yuvarlı",
                             frozen={"wave_points": w, "target_fib": fib, "impulse_range": rng,
                                     "signal_bar": bx(b), "atr14_4h": atr, "stop_buffer": buf, "tick_size": self.tick,
                                     "timeframes": {"analysis": "4h"}})
        return out
