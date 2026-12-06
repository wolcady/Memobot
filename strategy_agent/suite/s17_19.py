"""MEMOBOT-OPT-003 - strategies 17-19 (research candidates, default OFF).

S17 Cointegration Pairs      - OPT-003.1: full algorithm in pairs_s17.py, executed by execution_agent/group_engine.py
                               (mock-tested); the signal logic (Engle-Granger + spread z-score, SM10/SM02) is implemented as a pure
                               function; running it needs two legs at once (execution_agent/multileg.py).  The
                               per-symbol bar engine cannot emit a two-leg order, so S17 is NOT available
                               (cannot be activated) until multi-leg execution is connected: NOT_CONNECTED.
S18 Intraday Momentum/Reversal - single symbol, bar driven: runs in the normal engine (default OFF).
S19 Cross-Sectional Momentum - the ranking (SM24) is implemented as a pure function; it needs the synchronous
                               returns of every symbol in one evaluation, which the per-symbol engine does not
                               provide, so S19 is NOT available (cannot be activated): NOT_CONNECTED.

No parameter is optimised; every number is a starting assumption the user can change.
"""
from __future__ import annotations

import math
from collections import deque

from .ind import ADX, ATR, EMA, RSI, SMA
from .strategies import DAY, Base, P, cond


# ------------------------------------------------------------------------------ 17
class S17CointPairs(Base):
    sid, name = "S17_COINTEGRATION_PAIRS", "Cointegration Pairs Trading (Eşbütünleşik Parite)"
    category, signal_type = "Statistical Arbitrage", "PAIR"
    desc = ("En likit coinlerden aday çiftler; korelasyon ön filtresi, Engle-Granger + MacKinnon p-değeri, BH-FDR, "
            "yarı ömür 2–72 mum; yayılım z-skoru ±2'yi geçince iki bacaklı (β ağırlıklı) grup pozisyonu.")
    rules = ["Evren: en likit N coin (varsayılan 30) → N(N−1)/2 aday; ortak geçmiş (ileri doldurma YOK), işlem durumu, "
             "likidite, spread, veri kalitesi ve log getiri korelasyonu ≥ 0,70 ön filtresi (korelasyon kanıt değildir).",
             "ln A = α + β·ln B (OLS); artıkta ADF (sabit terimli, sabit gecikme); Engle-Granger p-değeri MacKinnon (1994, "
             "N=2) - sıradan ADF p-değeri değil. Tüm test edilen çiftlere Benjamini-Hochberg FDR. β ∈ [0,20; 5,00], negatif β elenir.",
             "Yarı ömür: S_t = C + Φ·S_(t−1); 0<Φ<1 ise −ln2/lnΦ, 2–72 mum dışı elenir.",
             "Z = (S_t − ort) / std, referans karar mumundan ÖNCEKİ 120 yayılım. α, β yeniden eğitime kadar sabit; açık çift "
             "giriş anındaki model anlık görüntüsüyle yönetilir.",
             "Giriş (THRESHOLD_CROSS veya REENTRY_CONFIRMATION): z −2'yi aşağı keser → A LONG / B SHORT; +2'yi yukarı keser → "
             "A SHORT / B LONG. |z| > 3,25 ise giriş yok (stop bölgesine yakın).",
             "Bacak ağırlıkları 1/(1+|β|) ve |β|/(1+|β|); adım yuvarlamasından sonra hedge hatası ≤ %5.",
             "Çıkış: z −0,5 / +0,5'e ulaşır veya sıfırı geçer; stop |z| ≥ 3,5; azami 48 mum (veya yarı ömür katı); "
             "eşbütünleşme bozulması, β istikrarsızlığı, hedge kayması, grup riski, funding, bacak kapanışı, manuel.",
             "Trailing grup PnL seviyesinde (başabaş, kâr kilidi, PnL / R trailing); bacak başına fiziksel felaket stopu."]
    reference = ("Copula-based trading of cointegrated cryptocurrency pairs, Financial Innovation, "
                 "https://doi.org/10.1186/s40854-024-00702-7 - bu sürüm copula UYGULAMAZ, tam replikasyon değildir")
    research = True
    available = False
    bar_driven = False
    unavailable_reason = ("algoritma ve çok bacaklı yürütme motoru (mock borsa ile test edildi) hazır; gerçek Binance "
                          "adaptörüne ve canlı veri akışına bağlantı kullanıcı onayı bekliyor (NOT_CONNECTED). "
                          "Bağlantı tamamlanmadan etkinleştirilemez.")
    methodology = [{"timeframe": "1h", "role": "keşif (24 saatte bir), eğitim, z-skoru ve sinyal (iki sembol)"}]
    tfs = ("1h",)
    default_tf = "1h"
    version = "1.0.0"
    PARAMS = {"universe_size": P(30, "Coin evreni", 10, 100, 1, "int"),
              "training_days": P(30, "Eğitim penceresi (gün; alternatif 60)", 10, 180, 1, "int"),
              "discovery_interval_h": P(24, "Çift keşfi aralığı (saat)", 1, 168, 1, "int"),
              "refit_interval_h": P(24, "Model yeniden eğitimi (saat)", 1, 168, 1, "int"),
              "min_correlation": P(0.70, "En az getiri korelasyonu", 0.0, 0.99, 0.01),
              "cointegration_pvalue": P(0.05, "Eşbütünleşme p-değeri", 0.001, 0.2, 0.001),
              "fdr_enabled": P(True, "FDR (Benjamini-Hochberg)", kind="bool"),
              "fdr_threshold": P(0.05, "FDR eşiği", 0.001, 0.2, 0.001),
              "min_beta": P(0.20, "En az β", 0.01, 5, 0.01), "max_beta": P(5.0, "En fazla β", 0.2, 20, 0.1),
              "z_lookback": P(120, "Z-skor penceresi (mum)", 20, 1000, 10, "int"),
              "entry_mode": P("THRESHOLD_CROSS", "Giriş modu", kind="choice",
                              choices=["THRESHOLD_CROSS", "REENTRY_CONFIRMATION"]),
              "entry_z": P(2.0, "Giriş |z|", 0.5, 6, 0.05), "max_entry_z": P(3.25, "En fazla giriş |z|", 1, 8, 0.05),
              "exit_z": P(0.5, "Çıkış |z|", 0, 3, 0.05), "stop_z": P(3.5, "Stop |z| (v0 deneyi: 4,0)", 1, 10, 0.05),
              "min_half_life": P(2.0, "En az yarı ömür (mum)", 1, 100, 0.5),
              "max_half_life": P(72.0, "En fazla yarı ömür (mum)", 2, 500, 1),
              "max_holding_bars": P(48, "Azami süre (mum)", 1, 2000, 1, "int"),
              "holding_mode": P("FIXED", "Süre modu", kind="choice", choices=["FIXED", "HALF_LIFE"]),
              "half_life_holding_mult": P(3.0, "Yarı ömür katı", 0.5, 20, 0.5),
              "max_hedge_error_pct": P(5.0, "En fazla hedge hatası %", 0.5, 25, 0.5),
              "max_active_pairs": P(2, "En fazla aktif çift", 1, 10, 1, "int"),
              "beta_instability_pct": P(25.0, "β istikrarsızlık eşiği %", 1, 200, 1)}

    def on_bar(self, b, ctx):                     # never called: not bar driven / not available
        return self.res(b, result="HOLD", status="UNAVAILABLE", reason_codes=["NOT_CONNECTED"])

def pair_signal(y, x, p: dict) -> dict:
    """OPT-003 v0 research function (kept for comparison; the OPT-003.1 algorithm is strategy_agent/suite/pairs_s17.py).  y, x: aligned closed prices (oldest first).  Returns the decision with every number."""
    from statlib.core import engle_granger, zscore
    import numpy as np
    p = {"train_bars": 500, "z_window": p.get("z_lookback", 100), "z_stop": p.get("stop_z", 4.0), **p}
    n = int(p["train_bars"])
    if len(y) != len(x) or len(y) < n:
        return {"status": "INSUFFICIENT_DATA", "signal": None}
    ly, lx = np.log(np.asarray(y[-n:], float)), np.log(np.asarray(x[-n:], float))
    eg = engle_granger(ly, lx)
    if eg.get("status") != "OK":
        return {"status": eg.get("status"), "signal": None}
    spread = ly - (eg["alpha"] + eg["beta"] * lx)
    z = zscore(spread, int(p["z_window"]))
    out = {"status": "OK", "beta": eg["beta"], "adf_stat": eg["adf_stat"], "cointegrated_5pct": eg["cointegrated_5pct"],
           "z": z.get("z"), "signal": None}
    if not eg["cointegrated_5pct"] or z.get("status") != "OK":
        out["reason"] = "NOT_COINTEGRATED" if not eg["cointegrated_5pct"] else "Z_UNAVAILABLE"
        return out
    zz = z["z"]
    if abs(zz) >= p["z_stop"]:
        out["reason"] = "Z_BEYOND_STOP"
    elif zz >= p["z_entry"]:
        out["signal"] = {"type": "PAIR", "legs": [{"leg": "y", "direction": "SHORT"}, {"leg": "x", "direction": "LONG"}],
                         "beta": eg["beta"]}
    elif zz <= -p["z_entry"]:
        out["signal"] = {"type": "PAIR", "legs": [{"leg": "y", "direction": "LONG"}, {"leg": "x", "direction": "SHORT"}],
                         "beta": eg["beta"]}
    return out


# ------------------------------------------------------------------------------ 18
class S18IntradayMomentum(Base):
    """OPT-003.1 Bölüm E.  Default algorithm ADAPTIVE_Z (standardised multi-horizon returns + regime with hysteresis);
    the OPT-003 day-open/ATR method is kept as the alternative research algorithm LEGACY_DAY_OPEN_ATR.
    Sub-modes S18_MOMENTUM / S18_REVERSAL are reported separately (no new strategy number)."""
    sid, name = "S18_INTRADAY_MOMENTUM", "Intraday Momentum & Reversal"
    signal_type = "SINGLE_SYMBOL"
    desc = ("Standartlaştırılmış çok ufuklu log getiri (1s/4s/8s) ve histerezisli rejim (TREND_MOMENTUM / RANGE_REVERSAL / "
            "NEUTRAL): trendde momentum, yatayda iki aşamalı (kurulum + teyit) dönüş. Eski gün-açılışı/ATR yöntemi alternatif mod.")
    rules = ["R_H = ln(C_t / C_(t−H)), H = 1s/4s/8s (15m: 4/16/32 mum). Z_H = (R_H − ort) / std; ort/std karar mumundan "
             "ÖNCEKİ 96 R_H değerinden. Sıfır varyans / yetersiz örnek → sinyal yok.",
             "Rejim: TREND_MOMENTUM = ADX ≥ 25, EMA50/EMA200 yönü ve EMA20 eğimi uyumlu, likidite uygun; RANGE_REVERSAL = "
             "ADX ≤ 20, güçlü trend yok, |Z| sapması var, likidite uygun; aksi / veri eksik / aşırı volatilite → NEUTRAL "
             "(yeni giriş yok). Rejim değişimi histerezis bandı ve en az N mum kalıcılık ister.",
             "Momentum LONG: TREND, EMA50 > EMA200, EMA20 eğimi > 0, 1 ≤ Z ≤ 2,5 (SHORT simetrik).",
             "Dönüş LONG: kurulum (RANGE, Z ≤ −2, RSI ≤ 30) ayrı durumdur; teyit SONRAKİ mumlarda pencere içinde: önceki "
             "tepe üstü kapanış / RSI 30 üstüne dönüş / alt Bollinger içine dönüş / yutan mum / kombine (≥2). SHORT simetrik. "
             "İsteğe bağlı: 4s EMA50 trendine karşı dönüş engeli.",
             "Momentum: stop 1,5 ATR, hedef 2R, en fazla 240 dk. Dönüş: stop 1,25 ATR, hedef 1,5R (veya VWAP / Bollinger orta / "
             "EMA20 / Z ortalaması), en fazla 120 dk; |Z| ≤ 0,5 olunca çıkış. Hedef yönü ve maliyet sonrası geçerliliği kontrol edilir.",
             "Günde tek giriş ve gün sonu kapanışı varsayılan değildir (yalnızca LEGACY modunda)."]
    references = ["Intraday return predictability in the cryptocurrency markets: Momentum, reversal, or both",
                  "Up or down? Short-term reversal, momentum, and liquidity effects in cryptocurrency markets",
                  "Uygulama Memobot için test edilebilir bir hipotezdir; makalelerin replikasyonu değildir."]
    research = True
    tfs = ("15m", "30m", "1h")
    default_tf = "15m"
    htf = "4h"
    version = "1.0.0"
    PARAMS = {"algorithm": P("ADAPTIVE_Z", "Algoritma", kind="choice", choices=["ADAPTIVE_Z", "LEGACY_DAY_OPEN_ATR"]),
              "momentum_enabled": P(True, "Momentum açık", kind="bool"),
              "reversal_enabled": P(True, "Dönüş açık", kind="bool"),
              "return_horizon_h": P(4, "Getiri ufku (saat)", kind="choice", choices=[1, 4, 8]),
              "z_lookback": P(96, "Standartlaştırma penceresi (mum)", 30, 1000, 1, "int"),
              "adx_period": P(14, "ADX periyodu", 5, 50, 1, "int"),
              "momentum_adx": P(25.0, "Momentum ADX ≥", 10, 60, 1), "reversal_adx": P(20.0, "Dönüş ADX ≤", 5, 40, 1),
              "regime_hysteresis": P(3.0, "Rejim histerezis bandı (ADX)", 0, 10, 0.5),
              "regime_persistence": P(2, "Rejim kalıcılığı (mum)", 1, 20, 1, "int"),
              "ema_fast": P(20, "EMA hızlı", 5, 100, 1, "int"), "ema_medium": P(50, "EMA orta", 10, 200, 1, "int"),
              "ema_slow": P(200, "EMA yavaş", 50, 400, 1, "int"),
              "max_trend_gap_atr": P(1.0, "Yatay rejim: |EMA50−EMA200| ≤ ATR katı", 0.1, 10, 0.1),
              "max_atr_pct_ratio": P(2.5, "Aşırı volatilite: ATR% / medyan ATR% ≥", 1.2, 10, 0.1),
              "momentum_entry_z": P(1.0, "Momentum giriş Z", 0.1, 5, 0.05),
              "momentum_max_z": P(2.5, "Momentum azami Z", 0.5, 8, 0.05),
              "reversal_entry_z": P(2.0, "Dönüş giriş |Z|", 0.5, 8, 0.05),
              "reversal_exit_z": P(0.5, "Dönüş çıkış |Z|", 0, 3, 0.05),
              "rsi_period": P(14, "RSI periyodu", 2, 50, 1, "int"),
              "rsi_oversold": P(30.0, "RSI aşırı satım", 5, 50, 1), "rsi_overbought": P(70.0, "RSI aşırı alım", 50, 95, 1),
              "confirmation": P("COMBINED", "Dönüş teyidi", kind="choice",
                                choices=["PREV_EXTREME_CLOSE", "RSI_RETURN", "BOLLINGER_REENTRY", "ENGULFING", "COMBINED"]),
              "confirmation_window": P(3, "Teyit penceresi (mum)", 1, 20, 1, "int"),
              "bb_period": P(20, "Bollinger periyodu", 5, 100, 1, "int"), "bb_k": P(2.0, "Bollinger k", 0.5, 5, 0.1),
              "atr_period": P(14, "ATR periyodu", 5, 50, 1, "int"),
              "momentum_stop_atr": P(1.5, "Momentum stop ATR", 0.25, 10, 0.05),
              "reversal_stop_atr": P(1.25, "Dönüş stop ATR", 0.25, 10, 0.05),
              "momentum_target_r": P(2.0, "Momentum hedef R", 0.25, 10, 0.05),
              "reversal_target": P("FIXED_R", "Dönüş hedefi", kind="choice",
                                   choices=["FIXED_R", "VWAP", "BOLLINGER_MIDDLE", "EMA20", "ZSCORE_MEAN"]),
              "reversal_target_r": P(1.5, "Dönüş hedef R", 0.25, 10, 0.05),
              "momentum_holding_min": P(240, "Momentum azami süre (dk)", 15, 2880, 15, "int"),
              "reversal_holding_min": P(120, "Dönüş azami süre (dk)", 15, 2880, 15, "int"),
              "volume_filter": P(True, "Hacim / likidite filtresi", kind="bool"),
              "min_volume_ratio": P(0.5, "En az hacim / SMA20 hacim", 0.0, 5, 0.05),
              "retest_filter": P(False, "Momentum: EMA20 retest şartı", kind="bool"),
              "retest_bars": P(4, "Retest penceresi (mum)", 1, 20, 1, "int"),
              "htf_filter": P(False, "Dönüş: 4s EMA50 trendine karşı engel", kind="bool"),
              "cost_bps": P(12.0, "Gidiş-dönüş maliyet (bps)", 0, 100, 0.5),
              # LEGACY_DAY_OPEN_ATR (OPT-003 v0) parameters
              "legacy_mode": P("MOMENTUM", "Eski mod", kind="choice", choices=["MOMENTUM", "REVERSAL"]),
              "formation_bars": P(6, "Eski: oluşum mumu", 1, 48, 1, "int"),
              "min_move_atr": P(1.5, "Eski: en az hareket (ATR)", 0.1, 10, 0.1),
              "stop_atr": P(1.5, "Eski: stop ATR", 0.25, 10, 0.25), "target_r": P(0.0, "Eski: hedef R", 0, 10, 0.25)}
    SCORE_WEIGHTS = {"regime_confidence": 25, "return_signal_strength": 25, "confirmation": 20,
                     "volume_liquidity": 15, "cost_efficiency": 15}

    def reset(self):
        super().reset()
        p = self.p
        self.atr = ATR(int(p["atr_period"]))
        self.adx = ADX(int(p["adx_period"]))
        self.rsi = RSI(int(p["rsi_period"]))
        self.e_f, self.e_m, self.e_s = EMA(int(p["ema_fast"])), EMA(int(p["ema_medium"])), EMA(int(p["ema_slow"]))
        self.bb = SMA(int(p["bb_period"]))
        self.vol = SMA(20)
        self.atrp = deque(maxlen=200)                       # ATR % history (previous bars) for the volatility check
        self.closes = deque(maxlen=4000)
        self.rh = {h: deque(maxlen=int(p["z_lookback"])) for h in (1, 4, 8)}
        self.prev_bar = None
        self.prev_rsi = None
        self.prev_ef = None
        self.ef_hist = deque(maxlen=int(p["retest_bars"]) + 1)
        self.lows, self.highs = deque(maxlen=int(p["retest_bars"])), deque(maxlen=int(p["retest_bars"]))
        self.regime, self.cand, self.cand_n = "NEUTRAL", None, 0
        self.setup = None                                   # reversal setup state {side, bar, z, rsi}
        self.pos_sub = None
        self.last_sub = None
        self.vwap_day, self.vwap_pv, self.vwap_v = None, 0.0, 0.0
        self.htf_ema, self.htf_prev = EMA(50), None
        # legacy
        self.day = self.day_open = None
        self.k = 0
        self.done = False

    def need_bars(self):
        if self.p["algorithm"] == "LEGACY_DAY_OPEN_ATR":
            return 30
        hb = self._hbars(8)
        return int(self.p["ema_slow"]) + int(self.p["z_lookback"]) + hb + 5

    def need_htf(self):
        return 55 if self.p["htf_filter"] else 0

    def on_htf(self, b):
        v = self.htf_ema.update(b.c)
        self.htf_prev, self.htf_last = getattr(self, "htf_last", None), v

    def _hbars(self, hours):
        return max(1, int(hours * 3_600_000 // self.tf_ms))

    # ------------------------------------------------------------------ features
    def _zret(self, h):
        """Z of the current H-hour log return vs the previous z_lookback H-returns (cutoff: before this bar)."""
        n = self._hbars(h)
        c = self.closes
        if len(c) < n + 1 or c[-1 - n] <= 0:
            return None, None
        r = math.log(c[-1] / c[-1 - n])
        hist = self.rh[h]
        z = None
        why = None
        if len(hist) < hist.maxlen:
            why = "INSUFFICIENT_SAMPLE"
        else:
            m = sum(hist) / len(hist)
            sd = math.sqrt(sum((x - m) ** 2 for x in hist) / (len(hist) - 1))
            if sd <= 0:
                why = "ZERO_VARIANCE"
            else:
                z = (r - m) / sd
        hist.append(r)                                       # appended AFTER use: never in its own reference
        return z, {"r": r, "bars": n, "why": why, "mean": None if why else m, "std": None if why else sd}

    def _regime(self, adx, ef, em, es, slope, atr, z, liq_ok, vol_ok):
        p, hy = self.p, self.p["regime_hysteresis"]
        if None in (adx, ef, em, es, slope, atr) or z is None or not liq_ok or not vol_ok:
            raw = "NEUTRAL"
        else:
            up, dn = em > es and slope > 0, em < es and slope < 0
            trend_thr = p["momentum_adx"] - (hy if self.regime == "TREND_MOMENTUM" else 0)
            range_thr = p["reversal_adx"] + (hy if self.regime == "RANGE_REVERSAL" else 0)
            if adx >= trend_thr and (up or dn):
                raw = "TREND_MOMENTUM"
            elif adx <= range_thr and abs(em - es) <= p["max_trend_gap_atr"] * atr and abs(z) >= 1.0:
                raw = "RANGE_REVERSAL"
            else:
                raw = "NEUTRAL"
        if raw == self.regime:
            self.cand, self.cand_n = None, 0
        elif raw == "NEUTRAL" and (None in (adx, ef, em, es, slope, atr) or z is None or not liq_ok or not vol_ok):
            self.regime, self.cand, self.cand_n = "NEUTRAL", None, 0      # data / liquidity / risk: immediate
        else:
            self.cand_n = self.cand_n + 1 if raw == self.cand else 1
            self.cand = raw
            if self.cand_n >= int(p["regime_persistence"]):
                self.regime, self.cand, self.cand_n = raw, None, 0
        return raw

    # ------------------------------------------------------------------ bar
    def on_bar(self, b, ctx):
        if self.p["algorithm"] == "LEGACY_DAY_OPEN_ATR":
            return self._legacy(b, ctx)
        p = self.p
        atr = self.atr.update(b.h, b.l, b.c)
        adx = self.adx.update(b.h, b.l, b.c)
        rsi = self.rsi.update(b.c)
        ef, em, es = self.e_f.update(b.c), self.e_m.update(b.c), self.e_s.update(b.c)
        slope = None if (ef is None or self.prev_ef is None) else ef - self.prev_ef
        self.bb.update(b.c)
        mid, sd = self.bb.value, self.bb.stdev
        vma_prev = self.vol.value
        if b.v is not None:
            self.vol.update(b.v)
        day = b.open_ms // DAY
        if day != self.vwap_day:
            self.vwap_day, self.vwap_pv, self.vwap_v = day, 0.0, 0.0
        if b.v is not None:
            self.vwap_pv += (b.h + b.l + b.c) / 3 * b.v
            self.vwap_v += b.v
        vwap = self.vwap_pv / self.vwap_v if self.vwap_v > 0 else None
        self.closes.append(b.c)
        zs = {h: self._zret(h) for h in (1, 4, 8)}
        H = int(p["return_horizon_h"])
        z, zinfo = zs[H]
        self._zinfo_now = zinfo
        atr_pct = atr / b.c if atr else None
        med = sorted(self.atrp)[len(self.atrp) // 2] if len(self.atrp) >= 50 else None
        vol_ok = atr_pct is not None and (med is None or atr_pct / med < p["max_atr_pct_ratio"])
        if atr_pct is not None:
            self.atrp.append(atr_pct)
        vr = (b.v / vma_prev) if (b.v is not None and vma_prev) else None
        liq_ok = (not p["volume_filter"]) or (vr is not None and vr >= p["min_volume_ratio"])
        raw = self._regime(adx, ef, em, es, slope, atr, z, liq_ok, vol_ok)
        prev_b, prev_rsi = self.prev_bar, self.prev_rsi
        self.prev_bar, self.prev_rsi, self.prev_ef = b, rsi, ef
        touched_up = any(lo <= e for lo, e in zip(self.lows, self.ef_hist)) if self.ef_hist else False
        touched_dn = any(hi >= e for hi, e in zip(self.highs, self.ef_hist)) if self.ef_hist else False
        if ef is not None:
            self.lows.append(b.l), self.highs.append(b.h), self.ef_hist.append(ef)
        feats = {"z_1h": zs[1][0], "z_4h": zs[4][0], "z_8h": zs[8][0], "z": z, "horizon_h": H, "adx": adx, "rsi": rsi,
                 "ema20": ef, "ema50": em, "ema200": es, "ema20_slope": slope, "atr": atr, "volume_ratio": vr,
                 "regime": self.regime, "regime_raw": raw, "bb_mid": mid, "vwap": vwap,
                 "z_why": None if zinfo is None else zinfo["why"]}
        pos = ctx.get("pos")
        if pos is not None:
            return self._manage(b, pos, z, feats)
        self.pos_sub = None
        cs = [cond("regime", self.regime != "NEUTRAL", self.regime, "NEUTRAL rejimde yeni giriş yok"),
              cond("z_available", z is not None, z, f"Z_{H}s (önceki {int(p['z_lookback'])} değer)"),
              cond("liquidity", liq_ok, vr, f"hacim oranı ≥ {p['min_volume_ratio']}" if p["volume_filter"] else "kapalı"),
              cond("volatility", vol_ok, atr_pct, f"ATR% / medyan < {p['max_atr_pct_ratio']}")]
        out = self.res(b, conditions=cs)
        if atr is None or z is None or None in (adx, ef, em, es, slope, rsi, mid, sd):
            out.result, out.reason_codes = "HOLD", ["WARMUP" if z is None and zinfo is None else (feats["z_why"] or "WARMUP")]
            self.setup = None
            return out
        # --- momentum
        if self.regime == "TREND_MOMENTUM" and p["momentum_enabled"]:
            self.setup = None
            for d, ok in (("LONG", em > es and slope > 0 and z > 0), ("SHORT", em < es and slope < 0 and z < 0)):
                band = p["momentum_entry_z"] <= abs(z) <= p["momentum_max_z"]
                ret = (not p["retest_filter"]) or (touched_up if d == "LONG" else touched_dn)
                out.conditions += [cond(f"momentum_{d.lower()}_trend", ok, slope, "EMA50/200 + EMA20 eğimi + Z yönü"),
                                   cond(f"momentum_{d.lower()}_z_band", ok and band, z,
                                        f"{p['momentum_entry_z']} ≤ |Z| ≤ {p['momentum_max_z']}"),
                                   cond(f"momentum_{d.lower()}_retest", ret, None, "EMA20 retest" if p["retest_filter"] else "kapalı")]
                if ok and band and ret:
                    return self._enter(out, b, d, "S18_MOMENTUM", atr, z, feats, confirm=1.0)
            return out
        # --- reversal: setup and confirmation are separate states (never the same bar)
        if self.regime == "RANGE_REVERSAL" and p["reversal_enabled"]:
            if self.setup and self.i_bar(b) - self.setup["bar"] > int(p["confirmation_window"]):
                out.reason_codes.append("SETUP_EXPIRED")
                self.setup = None
            if self.setup is None:
                if z <= -p["reversal_entry_z"] and rsi <= p["rsi_oversold"]:
                    self.setup = {"side": "LONG", "bar": self.i_bar(b), "z": z, "rsi": rsi}
                elif z >= p["reversal_entry_z"] and rsi >= p["rsi_overbought"]:
                    self.setup = {"side": "SHORT", "bar": self.i_bar(b), "z": z, "rsi": rsi}
                out.conditions.append(cond("reversal_setup", self.setup is not None, z,
                                           f"|Z| ≥ {p['reversal_entry_z']} ve RSI uç bölgede"))
                return out                                    # confirmation can only come on a LATER bar
            d = self.setup["side"]
            if p["htf_filter"] and getattr(self, "htf_last", None) is not None and self.htf_prev is not None:
                htf_up = self.htf_last > self.htf_prev
                if (d == "SHORT" and htf_up) or (d == "LONG" and not htf_up):
                    out.conditions.append(cond("htf_trend", False, self.htf_last, "4s EMA50 trendine karşı dönüş engeli"))
                    return out
            chk = self._confirm(d, b, prev_b, rsi, prev_rsi, mid, sd)
            ok = (sum(chk.values()) >= 2) if p["confirmation"] == "COMBINED" else chk[p["confirmation"]]
            out.conditions.append(cond("reversal_confirmation", ok, sum(chk.values()), f"{p['confirmation']}: {chk}"))
            if ok:
                setup = self.setup
                self.setup = None
                return self._enter(out, b, d, "S18_REVERSAL", atr, z, {**feats, "setup": setup, "confirm": chk},
                                   confirm=sum(chk.values()) / 4)
            return out
        self.setup = None
        return out

    def i_bar(self, b):
        return b.open_ms // self.tf_ms

    def _confirm(self, d, b, prev_b, rsi, prev_rsi, mid, sd):
        k = self.p["bb_k"]
        if d == "LONG":
            return {"PREV_EXTREME_CLOSE": prev_b is not None and b.c > prev_b.h,
                    "RSI_RETURN": prev_rsi is not None and prev_rsi <= self.p["rsi_oversold"] < rsi,
                    "BOLLINGER_REENTRY": prev_b is not None and prev_b.c < mid - k * sd <= b.c,
                    "ENGULFING": prev_b is not None and prev_b.c < prev_b.o and b.c > b.o and b.c >= prev_b.o and b.o <= prev_b.c}
        return {"PREV_EXTREME_CLOSE": prev_b is not None and b.c < prev_b.l,
                "RSI_RETURN": prev_rsi is not None and prev_rsi >= self.p["rsi_overbought"] > rsi,
                "BOLLINGER_REENTRY": prev_b is not None and prev_b.c > mid + k * sd >= b.c,
                "ENGULFING": prev_b is not None and prev_b.c > prev_b.o and b.c < b.o and b.c <= prev_b.o and b.o >= prev_b.c}

    def _target(self, d, b, stop, sub, feats):
        p = self.p
        risk = abs(b.c - stop)
        if sub == "S18_MOMENTUM":
            return b.c + (1 if d == "LONG" else -1) * p["momentum_target_r"] * risk, "FIXED_R"
        mode = p["reversal_target"]
        if mode == "FIXED_R":
            return b.c + (1 if d == "LONG" else -1) * p["reversal_target_r"] * risk, mode
        if mode == "VWAP":
            return feats["vwap"], mode
        if mode == "BOLLINGER_MIDDLE":
            return feats["bb_mid"], mode
        if mode == "EMA20":
            return feats["ema20"], mode
        info = self._zinfo_now
        if not info or info.get("mean") is None:
            return None, mode
        # price at which the H-return z equals +/- exit_z (anchor C_(t-H) fixed at entry; approximation)
        anchor = self.closes[-1 - info["bars"]]
        zt = -p["reversal_exit_z"] if d == "LONG" else p["reversal_exit_z"]
        return anchor * math.exp(info["mean"] + zt * info["std"]), mode

    def _enter(self, out, b, d, sub, atr, z, feats, confirm):
        p = self.p
        k = p["momentum_stop_atr"] if sub == "S18_MOMENTUM" else p["reversal_stop_atr"]
        stop = b.c - k * atr if d == "LONG" else b.c + k * atr
        tgt, tmode = self._target(d, b, stop, sub, feats)
        cost = b.c * p["cost_bps"] / 1e4
        valid = tgt is not None and ((tgt - b.c) if d == "LONG" else (b.c - tgt)) > cost
        out.conditions.append(cond("target_valid", valid, tgt, f"{tmode}: hedef giriş yönünde ve maliyetten büyük"))
        if not valid or not self.side_ok(d, b.c, stop):
            out.reason_codes.append("TARGET_INVALID" if not valid else "STOP_WRONG_SIDE")
            return out
        sc = self._score(sub, z, feats, confirm, abs(tgt - b.c), cost)
        out.result = d
        self.last_sub = sub
        out.plan = self.plan(d, b, stop, None, target_price=tgt, setup=f"{sub}:{b.open_ms}",
                             stop_rule=f"giriş ∓ {k}×ATR{int(p['atr_period'])}",
                             frozen={**{kk: v for kk, v in feats.items() if not isinstance(v, dict)}, "sub_mode": sub,
                                     "target_mode": tmode, "score": sc, "setup": feats.get("setup"),
                                     "confirm": feats.get("confirm"),
                                     "max_holding_min": p["momentum_holding_min"] if sub == "S18_MOMENTUM"
                                     else p["reversal_holding_min"]})
        return out

    def _score(self, sub, z, feats, confirm, reward, cost):
        """E10: separate calibration per sub-mode (momentum strength inside [entry, max]; reversal from entry to 2x)."""
        p, w = self.p, self.SCORE_WEIGHTS
        adx = feats["adx"] or 0
        if sub == "S18_MOMENTUM":
            reg = min(1.0, max(0.0, (adx - p["momentum_adx"]) / 15 + 0.5))
            pos = (abs(z) - p["momentum_entry_z"]) / max(p["momentum_max_z"] - p["momentum_entry_z"], 1e-9)
            strength = max(0.0, 1 - abs(pos - 0.4) / 0.6)
        else:
            reg = min(1.0, max(0.0, (p["reversal_adx"] - adx) / 10 + 0.5))
            strength = min(1.0, max(0.0, (abs(z) - p["reversal_entry_z"]) / p["reversal_entry_z"] + 0.5))
        vr = feats["volume_ratio"]
        liq = 0.0 if vr is None else min(1.0, vr / 1.5)
        ce = max(0.0, 1 - cost / reward) if reward > 0 else 0.0
        parts = {"regime_confidence": reg, "return_signal_strength": strength, "confirmation": min(1.0, confirm),
                 "volume_liquidity": liq, "cost_efficiency": ce}
        pts = {k: round(w[k] * v, 2) for k, v in parts.items()}
        return {"score": round(sum(pts.values()), 2), "points": pts, "sub_mode": sub}

    def _manage(self, b, pos, z, feats):
        p = self.p
        if self.pos_sub is None:
            self.pos_sub = self.last_sub or "S18_MOMENTUM"
        sub = self.pos_sub
        held_min = (b.open_ms + self.tf_ms - pos["opened_ms"]) / 60_000
        lim = p["momentum_holding_min"] if sub == "S18_MOMENTUM" else p["reversal_holding_min"]
        cs = [cond("max_holding", held_min >= lim, held_min, f"{sub}: en fazla {lim} dk")]
        out = self.res(b, conditions=cs)
        if held_min >= lim:
            out.exit = {"reason": "MAX_HOLDING", "sub_mode": sub}
        elif sub == "S18_REVERSAL" and z is not None and abs(z) <= p["reversal_exit_z"]:
            out.exit = {"reason": "ZSCORE_NORMALIZED", "sub_mode": sub, "z": z}
        return out

    # ------------------------------------------------------------------ legacy (OPT-003 v0)
    def _legacy(self, b, ctx):
        atr = self.atr.update(b.h, b.l, b.c)
        day = b.open_ms // DAY
        if day != self.day:
            self.day, self.day_open, self.k, self.done = day, b.o, 0, False
        self.k += 1
        last_of_day = (b.open_ms + self.tf_ms) % DAY == 0
        pos = ctx.get("pos")
        if pos is not None:
            out = self.res(b, conditions=[cond("session_end", last_of_day, None, "gün sonu (UTC)")])
            if last_of_day:
                out.exit = {"reason": "SESSION_END"}
            return out
        if atr is None:
            return self.res(b, result="HOLD", reason_codes=["WARMUP"])
        r = (b.c - self.day_open) / atr if atr > 0 else 0.0
        at = self.k == int(self.p["formation_bars"])
        big = abs(r) >= self.p["min_move_atr"]
        cs = [cond("formation_bar", at, self.k, f"günün {int(self.p['formation_bars'])}. mumu"),
              cond("move_atr", big, r, f"|r| ≥ {self.p['min_move_atr']}")]
        out = self.res(b, conditions=cs)
        if at and big and not self.done and not last_of_day:
            d = "LONG" if r > 0 else "SHORT"
            if self.p["legacy_mode"] == "REVERSAL":
                d = "SHORT" if d == "LONG" else "LONG"
            stop = b.c - self.p["stop_atr"] * atr if d == "LONG" else b.c + self.p["stop_atr"] * atr
            self.done = True
            out.result = d
            self.last_sub = "S18_LEGACY"
            out.plan = self.plan(d, b, stop, self.p["target_r"], stop_rule=f"giriş ∓ {self.p['stop_atr']}×ATR14",
                                 frozen={"r_atr": r, "atr14": atr, "day_open": self.day_open, "sub_mode": "S18_LEGACY"})
        return out


def s18_submode_report(trades: list) -> dict:
    """E12: S18_MOMENTUM and S18_REVERSAL (and S18_LEGACY) reported separately.  trades: closed S18 trades with
    {sub_mode, net_pnl, r, mfe_r, mae_r, holding_ms, direction, regime}.  Missing values are skipped, never 0-filled."""
    out = {}
    for sub in ("S18_MOMENTUM", "S18_REVERSAL", "S18_LEGACY"):
        t = [x for x in trades if x.get("sub_mode") == sub and x.get("net_pnl") is not None]
        if not t:
            out[sub] = {"trade_count": 0}
            continue
        pn = [x["net_pnl"] for x in t]
        eq, peak, dd = 0.0, 0.0, 0.0
        for v in pn:
            eq += v
            peak = max(peak, eq)
            dd = min(dd, eq - peak)
        gp, gl = sum(v for v in pn if v > 0), -sum(v for v in pn if v < 0)

        def _avg(k, rows=t):
            v = [x[k] for x in rows if x.get(k) is not None]
            return sum(v) / len(v) if v else None

        def _grp(key):
            g = {}
            for x in t:
                g.setdefault(x.get(key) or "UNKNOWN", []).append(x["net_pnl"])
            return {k: {"n": len(v), "net_pnl": sum(v), "win_rate": sum(1 for y in v if y > 0) / len(v)} for k, v in g.items()}
        out[sub] = {"trade_count": len(t), "win_rate": sum(1 for v in pn if v > 0) / len(t), "net_pnl": sum(pn),
                    "expectancy": sum(pn) / len(t), "profit_factor": (gp / gl) if gl > 0 else None,
                    "max_drawdown": dd, "avg_mfe_r": _avg("mfe_r"), "avg_mae_r": _avg("mae_r"),
                    "avg_holding_min": None if _avg("holding_ms") is None else _avg("holding_ms") / 60_000,
                    "by_regime": _grp("regime"), "by_direction": _grp("direction")}
    return out

# ------------------------------------------------------------------------------ 19
class S19CrossSectionalMomentum(Base):
    sid, name = "S19_CROSS_SECTIONAL_MOMENTUM", "Cross-Sectional Momentum"
    signal_type = "BASKET"
    desc = ("Coin evreninde 4s/12s/24s log getirileri volatiliteye göre normalize edilip (0,5/0,3/0,2) sıralanır; en "
            "güçlü %10 LONG, en zayıf %10 SHORT; piyasa-nötr, beta-nötr veya yönlü sepet, ters-volatilite ağırlıkları.")
    rules = ["Evren: karar anındaki tarihsel üyelik, işlem durumu, en az geçmiş, hacim, spread, tamlık; tüm coinler AYNI "
             "kapanmış karar mumunda (eski mum karıştırılmaz). En az 20 coin.",
             "R_h = ln(P_t/P_(t−h)), h = 4/12/24 saat; σ = son 48 saatlik log getirinin std'si (taban uygulanır); "
             "M_h = R_h / (σ·√h + ε); bileşik = 0,5·M4 + 0,3·M12 + 0,2·M24 (toplam 1).",
             "Bozuk veri dışlanır (etiketli); gerçek aykırı hareket %2,5/%97,5 winsorize, medyan/MAD z, kırpma.",
             "Giriş: en güçlü %10 LONG / en zayıf %10 SHORT, sıra kalıcılığı 2 değerlendirme; çıkış: %25 bölgesinin dışı "
             "(histerezis). Tüm adaylarda otomatik pozisyon açılmaz: en fazla 3 LONG / 3 SHORT.",
             "Modlar: MARKET_NEUTRAL (eşit brüt, tek taraflı sepet yok), BETA_NEUTRAL (Σ w·β_BTC ≈ 0, tolerans; çözüm yoksa "
             "giriş yok), DIRECTIONAL (rejim yönü).",
             "Yeniden dengeleme 240 dk (1/2/4/8 s): yalnızca gerekli değişiklikler, azami devir, maliyet filtresi; sepet "
             "her seferinde kapatılıp açılmaz.",
             "Stop 2 ATR, hedef 2R, sıra tabanlı çıkış; maliyet = komisyon + spread + kayma + beklenen ters funding."]
    reference = ("Liu, Tsyvinski & Wu, Common Risk Factors in Cryptocurrency, Journal of Finance, "
                 "https://doi.org/10.1111/jofi.13119 - Memobot hipotezi, replikasyon değildir")
    research = True
    available = False
    bar_driven = False
    unavailable_reason = ("algoritma (xs_s19.py) ve sepet yürütme motoru (mock borsa ile test edildi) hazır; tüm "
                          "sembollerin eşzamanlı canlı verisi ve gerçek Binance adaptörü bağlantısı kullanıcı onayı "
                          "bekliyor (NOT_CONNECTED). Bağlantı tamamlanmadan etkinleştirilemez.")
    methodology = [{"timeframe": "1h", "role": "sıralama; yeniden dengeleme 240 dk"}]
    tfs = ("1h",)
    default_tf = "1h"
    version = "1.0.0"
    PARAMS = {"universe_size": P(100, "Coin evreni", 20, 300, 1, "int"),
              "min_universe": P(20, "En az evren", 10, 200, 1, "int"),
              "mode": P("MARKET_NEUTRAL_BASKET", "Mod", kind="choice",
                        choices=["MARKET_NEUTRAL_BASKET", "BETA_NEUTRAL_BASKET", "DIRECTIONAL_RANKING"]),
              "short_lookback": P(4, "Kısa ufuk (saat)", 1, 48, 1, "int"),
              "medium_lookback": P(12, "Orta ufuk (saat)", 2, 96, 1, "int"),
              "long_lookback": P(24, "Uzun ufuk (saat)", 4, 336, 1, "int"),
              "short_weight": P(0.50, "Kısa ağırlık", 0, 1, 0.05), "medium_weight": P(0.30, "Orta ağırlık", 0, 1, 0.05),
              "long_weight": P(0.20, "Uzun ağırlık", 0, 1, 0.05),
              "vol_lookback": P(48, "Volatilite penceresi (saat)", 12, 500, 1, "int"),
              "vol_method": P("SQRT_SCALING", "Volatilite yöntemi", kind="choice", choices=["SQRT_SCALING", "REALIZED_HORIZON"]),
              "entry_percentile": P(10.0, "Giriş yüzdeliği %", 1, 40, 1), "exit_percentile": P(25.0, "Çıkış yüzdeliği %", 2, 49, 1),
              "rebalance_minutes": P(240, "Yeniden dengeleme (dk)", kind="choice", choices=[60, 120, 240, 480]),
              "max_long": P(3, "En fazla LONG", 0, 20, 1, "int"), "max_short": P(3, "En fazla SHORT", 0, 20, 1, "int"),
              "rank_persistence": P(2, "Sıra kalıcılığı", 1, 10, 1, "int"),
              "stop_atr": P(2.0, "Stop ATR", 0.5, 10, 0.25), "target_r": P(2.0, "Hedef R", 0.5, 10, 0.25),
              "inverse_volatility": P(True, "Ters volatilite ağırlığı", kind="bool"),
              "beta_tolerance": P(0.05, "Beta tolerans", 0.0, 1.0, 0.01),
              "max_turnover_per_rebalance": P(2, "Azami devir / dengeleme", 1, 20, 1, "int"),
              "rebalance_cost_filter_enabled": P(True, "Maliyet filtresi", kind="bool"),
              "min_holding_minutes": P(240, "En az tutma (dk)", 0, 10080, 60, "int"),
              "max_holding_minutes": P(5760, "En fazla tutma (dk)", 60, 43200, 60, "int")}

    def on_bar(self, b, ctx):
        return self.res(b, result="HOLD", status="UNAVAILABLE", reason_codes=["NOT_CONNECTED"])

def xs_momentum(closes: dict, p: dict) -> dict:
    """OPT-003 v0 single-lookback research function (kept for comparison; OPT-003.1 algorithm: xs_s19.py).  closes: {symbol: [closed prices oldest first]} on the same bar grid."""
    from statlib.core import cross_sectional_rank
    lb, sk, k = int(p["lookback_bars"]), int(p["skip_bars"]), int(p["top_k"])
    rets = {}
    for s, c in closes.items():
        if len(c) < lb + sk + 1 or c[-1 - sk - lb] <= 0:
            rets[s] = None                                         # missing data stays null
        else:
            rets[s] = c[-1 - sk] / c[-1 - sk - lb] - 1.0
    r = cross_sectional_rank(rets)
    if r.get("status") != "OK":
        return {"status": r.get("status"), "returns": rets, "long": [], "short": []}
    order = sorted(r["ranks"], key=lambda s: r["ranks"][s]["value"])
    k = min(k, len(order) // 2)
    return {"status": "OK", "returns": rets, "ranks": r["ranks"], "long": order[::-1][:k], "short": order[:k],
            "excluded_missing": sorted(s for s, v in rets.items() if v is None)}
