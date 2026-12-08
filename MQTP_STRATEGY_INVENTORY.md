# MQTP AUD-003 — Strateji, parametre ve karar kuralları envanteri (08.12.2026, `mqtp` dalı)

Kaynak: `python tools/strategy_inventory.py` → `MQTP_STRATEGY_INVENTORY.json` (her strateji için tüm parametreler
varsayılan/alt/üst sınırla, kurallar, veri ihtiyacı, zaman dilimleri; puan, koordinatör, filtre ve repo config bölümleri).
**Görülmedi:** laptoptaki `data/strategy_settings.json` (hangi stratejiyi açtığın, kendi parametrelerin),
`coordinator_policy.json`, `risk_limits.json`, `entry_guards.json`. "Varsayılan" = kod/repo config.

## Stratejiler (21; 10 çekirdek, 11 araştırma; 177 parametre)
| # | Strateji | Grup | Varsayılan | Mum (üst filtre) | Param. | Puan ailesi |
|---|---|---|---|---|---|---|
| 1 | S01_ALPHATREND | çekirdek | AÇIK | 15m | 3 | TREND |
| 2 | S02_EMA_TREND | çekirdek | AÇIK | 15m | 5 | TREND |
| 3 | S03_FVG | çekirdek | AÇIK | 4h | 7 | TREND |
| 4 | S04_DONCHIAN | çekirdek | AÇIK | 1h | 3 | TREND |
| 5 | S05_RANGE_MEANREV | çekirdek | AÇIK | 15m / üst 1h | 8 | REVERSAL |
| 6 | S06_VWAP_RECLAIM | çekirdek | AÇIK | 15m | 3 | NEUTRAL |
| 7 | S07_SQUEEZE | çekirdek | AÇIK | 15m | 8 | TREND |
| 8 | S08_FUNDING_OI | çekirdek | AÇIK | 1h | 11 | REVERSAL |
| 9 | S09_PREV_DAY_FAIL | çekirdek | AÇIK | 15m | 3 | REVERSAL |
| 10 | S10_CVD_DIVERGENCE | çekirdek | AÇIK | 15m | 5 | REVERSAL |
| 11 | S11_CROSS_CRYPTO_LEAD_LAG | araştırma | kapalı | 1m | 10 | NEUTRAL · mum dışı |
| 12 | S12_FIBONACCI_TREND_PULLBACK | araştırma | kapalı | 4h | 1 | TREND |
| 13 | S13_ORDER_BLOCK_BOS_RETEST | araştırma | kapalı | 1h / üst 4h | 1 | TREND |
| 14 | S14_SUPPLY_DEMAND_RETEST | araştırma | kapalı | 15m / üst 4h | 0 | TREND |
| 15 | S15_PIVOT_SR_BREAKOUT_RETEST | araştırma | kapalı | 15m / üst 4h | 0 | TREND |
| 16 | S16_SMC_SWEEP_MSS_RETEST | araştırma | kapalı | 15m / üst 1h | 11 | TREND |
| 17 | S17_COINTEGRATION_PAIRS | araştırma | kapalı | 1h | 24 | NEUTRAL · mum dışı |
| 18 | S18_INTRADAY_MOMENTUM | araştırma | kapalı | 15m / üst 4h | 45 | NEUTRAL |
| 19 | S19_CROSS_SECTIONAL_MOMENTUM | araştırma | kapalı | 1h | 25 | NEUTRAL · mum dışı |
| 20 | S20_SUPERTREND | araştırma | kapalı | 15m | 2 | NEUTRAL |
| 21 | S21_ELLIOTT_WAVE | araştırma | kapalı | 4h | 2 | NEUTRAL |

- Motor `SUITE10` (`strategy_agent/suite/`). Araştırma stratejileri (S11–S21) varsayılan kapalı, kullanıcı tek tek açar.
- Mum dışı çalışanlar: S11 (kendi 1m beslemesi, 10 dk saat), S17/S19 (grup/çok bacak; `multileg.enabled: false`).
- Strateji filtreleri (`optfilters` 1.3.0, 16 filtre: adx_min, htf_trend, volume_z, regression, price_z …): hepsi varsayılan OFF.

## Karar zinciri (her kapanan mum)
1. **Orkestratör adımları:** WAITING_FOR_DATA → WAITING_FOR_NEWS → EVALUATING_STRATEGY → COORDINATING →
   (BLOCKED) → RANKING → USER_PRIORITY → WAITING_FOR_RISK → READY_FOR_BINANCE_DEMO. Ayrıca REVERSE_ENTRY_AFTER_FLAT.
   Zaman aşımları: veri 2 sn, haber 5 sn, strateji 2 sn, risk/yürütme/koordinatör 1 sn; ajan hatasında 60 sn bekleme.
   Sıralama penceresi 1,5 sn (aynı anda gelen adaylar).
2. **Sinyal puanı (0–100, sabit ağırlık):** kurulum 0,40 · rejim uyumu 0,20 · teyit 0,15 · giriş kalitesi 0,15 · haber 0,10.
   Yalnız eşzamanlı adayları sıralar; Risk/Haber engelini aşamaz, emri değiştirmez.
3. **Koordinatör politikası:** HOLD_EXISTING (açık pozisyona karşıt sinyal pozisyonu değiştirmez); karşıt sinyallerde
   asgari puan farkı 10; aynı yöne ekleme yok; sinyal en fazla 120 sn yaşlı; UNRATED tek sinyale izin.
   Strateji puanı backtest kaynaklı: beklenen R 0,30 · maliyet dayanımı 0,15 · düşüş 0,20 · kuyruk 0,10 · tutarlılık 0,15 · örneklem 0,10.
4. **Risk (repo varsayılanı):** işlem başı %0,25 risk, toplam ayrılmış %0,5; %3 düşüşte azaltılmış mod (%0,125 / %0,25),
   %2 altında çıkış; günlük kayıp %1,5 (İstanbul günü); %6 düşüşte kilit (elle sıfırlama); en fazla 2 pozisyon, sembol başı 1;
   brüt notional ≤ 1× sermaye; ISOLATED, kaldıraç 3× (üst sınır 20×); stop tetiği MARK_PRICE.
5. **Takip eden stop:** 0,5R'de devreye girer, ATR(14)×0,75, 15m yönetim.
6. **Yürütme:** taker ücreti %0,05, giriş kayması ≤ 10 bps, dolum penceresi 2 sn, tetik fiyatı MARK_PRICE.

## Bulgular → karar adayları
- **Puan ailesi eksik (GELİŞTİR, ORCH-002):** S06, S11, S17, S18, S19, S20, S21 `signal_score` TREND/REVERSAL listesinde yok →
  rejim uyumu hep 50 (nötr). S20 Supertrend açıkça trend stratejisi; S18 momentum/dönüş alt modlu. Puan ağırlığı
  %20'si bu 7 stratejide ayrıştırmıyor.
- **İki ayrı puan sistemi:** sinyal puanı (sabit, anlık) + koordinatör strateji puanı (backtest geçmişi). ORCH-001'de
  birleştirme/ayrım kararı verilecek; kalibre olasılık/EV (PROB) ikisinin yerine geçmeye aday.
- **Eski (LEGACY) motor kalıntısı (SİL/DEĞİŞTİR adayı, AUD-005):** `config.yaml`'da `strategy.strategies/owner_priority/s1/s2/s4`
  (S1_EMA_PULLBACK …) yalnız `engine: LEGACY` için; canlı `SUITE10`. Ama `strategy_agent/strategies.py` (S1/S2/S4) hâlâ
  modül başında yükleniyor: SUITE10 ajanı `strategy_agent/agent.py`'deki eski `StrategyAgent`'tan türüyor. Silmek için
  önce bu bağ ayrılmalı; testler (`test_strategy.py`) de bağlı.
- **Parametreler elle ve backtest/Optuna ile ayarlanıyor;** varsayılan değerler kodda "başlangıç varsayımı". Ekonomik
  doğrulama (VAL kapıları) strateji bazında yok → VAL/RES fazına girdi.
- Kullanıcının hangi stratejileri açtığı ve parametreleri laptop dosyasında; AUD-005 (referans sabitleme) için
  `data/strategy_settings.json` + `risk_limits.json` kopyası gerekecek (anahtar içermez).
