# MEMOBOT-OPT-001/002/003 — Sonuç raporu (W1–W14)

Tarih: 02.12.2026 · Sürüm: memobot 2026-12-02 (OPT-003) · Geri dönüş: `CHECKPOINT_2026-12-02_oncesi_OPT003`

**Uyulan kesin kurallar**
- Canlı işlem kilitli.
- Geliştirme ve test için Demo veya canlıya **hiç emir gönderilmedi**.
- Risk limitleri gevşetilmedi.
- S01–S16 kaldırılmadı veya kapatılmadı; aktif parametreleri değişmedi.
- Kullanıcı ayar dosyaları (`data/trailing_stop.json`, `data/strategy_settings…`) korundu.
- Yeni filtreler, S17–S19 ve tüm istatistik modeller varsayılan kapalı veya yalnızca gözlem modunda.

**Önemli:** Çalışan bot süreci eski kodla çalışıyor. Yeni kodun devreye girmesi için botun yeniden başlatılması gerekiyor.

---

## W1. Yönetici özeti

**Düzeltilen kritik hatalar**

| Hata | Kök neden | Düzeltme |
|---|---|---|
| Koruma gecikmesi ">60 sn" | Ölçüm hatası: `verified_ms` üzerine yazılıyordu. Gerçek medyan yaklaşık 4,2 sn. | Metrik ve zaman çizelgesi düzeltildi. |
| 2 işlemde PROTECTION_FAILED | Tick'e yuvarlanan stop yanlış tarafa düşüyordu (-2021). | Stop dolumdan önce yerleşiyor; yuvarlanmış stop önceden kontrol ediliyor. |
| Snapshot hash uyuşmazlığı (635 kayıt) | Sayısal anahtarlar JSON'da metne dönüşüyordu. | Kanonik hash ve eski kayıtlar için legacy doğrulama. |
| strategy_version / signal_score boş | Yukarıdaki hash uyuşmazlığı. | Kapanmış 348 demo işleminin 346'sında değerler geri bağlandı. |
| CUTOFF_IN_FUTURE (129 koşu, hepsi 15 dk) | Paket alış zamanı motor saatinin 1–2000 ms gerisinde kalıyordu (medyan 147 ms). | Karar artık motor saatiyle veriliyor. Her rette teşhis kaydı. |
| S11'in 01.12'deki 52 emrinin 52'si reddedildi | EVAAUSDT Demo ortamında PENDING_TRADING durumundaydı. | Bu tür emirler gönderilmeden `UNSUPPORTED_IN_ENVIRONMENT` ile reddediliyor; günlük raporda yaşam döngüsü tablosu. |

**Eklenenler**
- Giriş korumalarına kapsam ve sayım seçenekleri, Telegram bildirimi.
- 35 modelli İstatistiksel Model Kütüphanesi ve arayüz sekmesi.
- Trailing seçenekleri.
- 9 opsiyonel strateji filtresi.
- S17, S18 ve S19.
- Walk-forward, rejim ve diğer coin kapıları.
- Kanıt sonucunun strateji kartına bağlanması.
- Universe arşivi.

**Performansa etkisi**
- Varsayılan ayarlarla strateji kararları değişmiyor (regresyon testleri bunu doğruluyor).
- Kâr etkisi ölçülmedi. Yeni hiçbir şey açılmadığı için ölçülecek bir etki de yok.

## W2. Teknik hata tablosu

| Hata | Öncelik | Doğrulama kanıtı | Test | Durum |
|---|---|---|---|---|
| Koruma gecikmesi ölçüm hatası | Yüksek | tn_trade zaman damgaları: medyan yaklaşık 4,2 sn | test_opt003_protection (12) | COMPLETED |
| PROTECTION_FAILED (-2021) | Kritik | 2 işlemin borsa yanıtı | test_opt003_protection | IMPLEMENTED_NOT_VALIDATED (canlı akışta yeni işlem yok) |
| Snapshot hash | Yüksek | 635 kaydın yeniden doğrulanması | test_opt003_snapshot_backfill (4) | COMPLETED |
| CUTOFF_IN_FUTURE | Yüksek | 129 koşunun teşhisi | test_opt003_cutoff (3) | IMPLEMENTED_NOT_VALIDATED (yeniden başlatma sonrası izlenecek) |
| Desteklenmeyen sembol emirleri | Orta | 52/52 S11 reddi | test_opt003_protection | IMPLEMENTED_NOT_VALIDATED |
| WLFI komisyonu sıfır | Düşük | Borsa kaydında gerçekten sıfır | — | COMPLETED (hata değil) |

## W3. Giriş korumaları

**Önceden mevcut olanlar**
- Art arda stop ve bekleme süresi
- Günlük stop sınırı
- Kârsız coin dışlama

**Tespit edilen eksikler**
- Korumalar şu an **kapalı**: ne `data/entry_guards.json` ne de config'te bir ayar var.
- Kapsam seçilemiyordu.
- Sayılan çıkış türleri ayarlanamıyordu.
- Tekrarlı sayım koruması yoktu.
- Bildirim yoktu.

**Yeni eklenenler**
- Kapsam: GLOBAL / SYMBOL / STRATEGY / STRATEGY_SYMBOL. Günlük sınır ve art arda kuralı için ayrı ayrı seçilir.
- Sayım seçenekleri: ilk stop, zararlı trailing, kârlı trailing, manuel, koruma hatası.
- En az zarar eşiği (USDT veya R).
- Kârlı işlem sayacı sıfırlar.
- Yalnızca stop çıkışları seçeneği.
- Kârsızlık kuralına en az örneklem, net eşiği ve PF eşiği.
- Coin günlük zarar sınırı ve coin bekleme süresi.
- Aynı kapanışın iki kez sayılmasını önleyen kontrol.
- Blok başladığında tek bir Telegram bildirimi ("risk" kategorisi).
- Tüm alanlar Risk panelindeki "Giriş korumaları" kutusunun "Ayarlar" düğmesi altında.

**Varsayılanlar**
- Eski üç kuralın davranışı birebir aynı.
- Yeni kurallar 0 veya false (kapalı).

**Kullanıcı ayarları**
- Hiçbir dosya üzerine yazılmadı.
- Korumalar kullanıcı açana kadar kapalı kalıyor.

## W4. Trailing stop

**Önceki mekanizma (trailing-2)**
- Masraf dahil başabaş.
- activation_r sonrası ATR trailing.
- Stop asla gevşemez; tick'e yuvarlanır.

**Tespit edilen sorunlar**
- Yalnızca tek yöntem vardı.
- Breakeven tetiği sabitti.
- Kâr kilidi yoktu.
- Asgari güncelleme aralığı yoktu.

**Yeni seçenekler (hepsi varsayılan kapalı veya eski değerinde)**
- `breakeven_trigger_type`: NET_PROFIT / R / PERCENT / ATR, tetik değerleri ve `breakeven_buffer_bps`.
- `profit_lock_enabled` ve seviyeler. Varsayılan seviyeler: 0,5R→BE, 1R→+0,25R, 1,5R→+0,75R, 2R→+1,25R.
- `trailing_method`: ATR / PERCENT / R_MULTIPLE, `trailing_distance_pct` ve `trailing_r_distance`.
- `minimum_stop_update_ticks` ve `minimum_stop_update_interval_ms`.

**Güvenlik**
- Stop asla gevşemez; LONG ve SHORT aynalı test edildi.
- Kilit seviyesi aktivasyon seviyesinin üstünde olamaz.
- CHANDELIER, SWING_STRUCTURE ve STATISTICAL_VOLATILITY NOT_IMPLEMENTED; seçilemiyorlar.
- Kısmi TP NOT_CONNECTED; açılamıyor.

**Korunan kullanıcı ayarları:** activation 0,1, atr_mult 0,5 ve S01/S02 özel ayarları.

**Backtest:** Yeni seçeneklerle backtest koşulmadı (INSUFFICIENT_SAMPLE). Backtest Laboratuvarı'ndaki trailing karşılaştırması bu ayarlarla çalıştırılabilir.

## W5. Mevcut stratejiler

**Ortak davranış**
- Her strateji kartında "Opsiyonel giriş filtreleri (varsayılan KAPALI)" bölümü var.
- Filtre yalnızca yeni girişi engelleyebilir. Çıkışlara, stop ve hedeflere ve açık pozisyonlara dokunmaz.
- Her filtre değerlendirmeye `opt:<id>` koşulu ekler.
- Veri eksikse filtre geçmez (DATA_MISSING); hiçbir değer tahmin edilmez.
- Tüm filtreler kapalıyken strateji sonucu ve config hash eskisiyle birebir aynı (test edildi).

| Strateji | Önerilen yeni seçenekler | Model bağlantısı | Önceki davranış |
|---|---|---|---|
| S01 AlphaTrend | adx_min, regression, roc_atr | SM06 | korundu |
| S02 EMA Trend | adx_min, rsi_band, regression, aroon (retest ve gerçek HTF: NOT_IMPLEMENTED) | SM06 | korundu |
| S04 Donchian | adx_min, volume_z, roc_atr | SM02 | korundu |
| S05 Mean Rev | price_z, adx_min | SM02 | korundu |
| S06 VWAP | volume_z, price_z (VWAP eğimi ve retest: NOT_IMPLEMENTED) | SM02 | korundu |
| S07 Squeeze | volume_z, roc_atr, aroon | SM02 | korundu |
| S10 CVD | price_z, volume_z (likidite: NOT_IMPLEMENTED) | SM02 | korundu |
| S11 Lead-Lag | Filtre katmanı bağlı değil (mum tabanlı değil): NOT_CONNECTED | — | korundu |
| S13 Order Block | volume_z, regression | SM02, SM06 | korundu |
| Diğer mum tabanlı stratejiler (S03, S08, S09, S12, S14–S16) | Aynı 9 filtre kullanılabilir | — | korundu |

**Sinyal puanı:** `orchestrator/signal_score.py` içine ROC10/ATR14 ve Aroon25 teyidi eklendi. Yalnızca `detail.momentum_observe` olarak görünüyor (`used_in_score: false`). Puan formülünün değişmesi kullanıcı onayı gerektirir.

## W6. Yeni stratejiler

| | S17 Eşbütünleşik Pariteler | S18 Gün İçi Momentum/Dönüş | S19 Kesitsel Momentum |
|---|---|---|---|
| Algoritma | log(y) = a + b·log(x) (OLS); artıklarda ADF. Eşbütünleşikse spread z ≥ giriş eşiği olduğunda y SHORT / x LONG (β ağırlıklı); z ≤ −eşik ise tersi. Çıkış \|z\| ≤ 0,5; stop \|z\| ≥ 4 veya azami süre. | UTC gün açılışından itibaren ilk N mumda r = (kapanış − açılış)/ATR14. \|r\| ≥ eşik ise MOMENTUM modunda aynı yöne, REVERSAL modunda ters yöne giriş. Günde tek giriş; gün sonunda çıkış. | Geriye bakış getirisi (son mum atlanır) → SM24 kesitsel sıra. Üst k long, alt k short. |
| Matematik | Engle-Granger, MacKinnon 2010 kritik değerleri (p değeri uydurulmaz) | ATR normalize hareket | Medyan/MAD z ve yüzdelik |
| Dosya | `strategy_agent/suite/s17_19.py` (`pair_signal`) | aynı dosya (`S18IntradayMomentum`) | aynı dosya (`xs_momentum`) |
| Varsayılan | kapalı, **etkinleştirilemez** | kapalı (araştırma) | kapalı, **etkinleştirilemez** |
| Veri | İki sembolün hizalı 1 s kapanışları | Kapanmış 15 dk mumlar | Tüm sembollerin eşzamanlı 4 s kapanışları |
| Risk | multileg grup kapısı; tek bacak yasak | Normal Risk Ajanı akışı; stop ATR×1,5 | Sepet yürütmesi gerekir |
| Model | SM10, SM11, SM02 | — | SM24 |
| Backtest | koşulmadı | koşulmadı (INSUFFICIENT_SAMPLE) | koşulmadı |
| Sınırlılık | Çok bacaklı yürütme motora bağlı değil: **PARTIAL / NOT_CONNECTED** | Gün sınırı yalnızca UTC | Kesitsel veri motora bağlı değil: **PARTIAL / NOT_CONNECTED** |

PAIR ve BASKET planları `multileg.group_gate` kapısından geçmeden aday olamıyor (`agent.build_candidate`). Bu kapı bu sürümde her zaman kapalı.

## W7. İstatistiksel Model Kütüphanesi

**Genel durum**
- Sürüm: statlib-1.0.0.
- Bütün modeller varsayılan **OFF**. OBSERVE ve SHADOW modları seçilebiliyor; ACTIVE reddediliyor.
- Matematiksel testler sentetik veride geçti (test_opt003_statlib, 11 test).
- **Hiçbir modelin kârlılık katkısı kanıtlanmadı.** Bu yüzden "IMPLEMENTED_NOT_VALIDATED" olan hiçbir model READY olarak gösterilmiyor.
- CPU ve RAM sınıfı tabloda. HIGH maliyetli modeller ayrı bir politikayla sınırlı.

| ID | Model | Durum | Mod (varsayılan) | Uyumlu stratejiler | Parametreler | Akademik dayanak | Maliyet |
|---|---|---|---|---|---|---|---|
| SM01 | Rolling Mean & Standard Deviation | IMPLEMENTED_NOT_VALIDATED | OFF | S05, S17, S18 | window | - | LOW |
| SM02 | Standard Z-score | IMPLEMENTED_NOT_VALIDATED | OFF | S05, S17, S18 | window | - | LOW |
| SM03 | Robust Z-score & MAD | IMPLEMENTED_NOT_VALIDATED | OFF | S05, S19 | window | - | LOW |
| SM04 | Percentile Analysis | IMPLEMENTED_NOT_VALIDATED | OFF | genel | window | - | LOW |
| SM05 | OLS Rolling Regression | IMPLEMENTED_NOT_VALIDATED | OFF | S11, S17 | window | - | LOW |
| SM06 | Regression Slope & R² | IMPLEMENTED_NOT_VALIDATED | OFF | S01, S02, S04, S18 | window | - | LOW |
| SM07 | Pearson Correlation | IMPLEMENTED_NOT_VALIDATED | OFF | S11, S17 | window | - | LOW |
| SM08 | Spearman Correlation | IMPLEMENTED_NOT_VALIDATED | OFF | genel | window | - | LOW |
| SM09 | Cross-Correlation & Lead-Lag | IMPLEMENTED_NOT_VALIDATED | OFF | S11 | max_lag | - | MEDIUM |
| SM10 | Engle-Granger Cointegration | IMPLEMENTED_NOT_VALIDATED | OFF | S17 | lags | Engle & Granger (1987); MacKinnon (2010) | MEDIUM |
| SM11 | ADF Stationarity Test | IMPLEMENTED_NOT_VALIDATED | OFF | S17 | lags | Dickey & Fuller (1979); MacKinnon (2010) | LOW |
| SM12 | AR(1) & Half-life | IMPLEMENTED_NOT_VALIDATED | OFF | S05, S17 | - | - | LOW |
| SM13 | Historical Volatility | IMPLEMENTED_NOT_VALIDATED | OFF | genel | window | - | LOW |
| SM14 | EWMA Volatility | IMPLEMENTED_NOT_VALIDATED | OFF | genel | lambda | J.P. Morgan RiskMetrics (1996) | LOW |
| SM15 | Covariance Matrix | IMPLEMENTED_NOT_VALIDATED | OFF | genel | window | - | MEDIUM |
| SM16 | Ledoit-Wolf Covariance | IMPLEMENTED_NOT_VALIDATED | OFF | genel | window | Ledoit & Wolf (2004) | MEDIUM |
| SM17 | BTC Beta | IMPLEMENTED_NOT_VALIDATED | OFF | S11, S19 | window | - | LOW |
| SM18 | Market Regime Detection | IMPLEMENTED_NOT_VALIDATED | OFF | S18, S19 (Kanıt Masası rejim kapısında kullanılıyor) | window, trend_r2 | - | MEDIUM |
| SM19 | Conditional Probability | IMPLEMENTED_NOT_VALIDATED | OFF | genel | - | - | LOW |
| SM20 | Bayesian Shrinkage | IMPLEMENTED_NOT_VALIDATED | OFF (puanlamada gözlem olarak gösteriliyor) | ALL | prior_strength | Efron & Morris (1975) | LOW |
| SM21 | Confidence Interval Estimation | IMPLEMENTED_NOT_VALIDATED | OFF (puanlamada gözlem olarak gösteriliyor) | genel | - | Wilson (1927) | LOW |
| SM22 | Logistic Probability Calibration | NOT_IMPLEMENTED | OFF | genel | - | Platt (1999) | LOW |
| SM23 | Isotonic Probability Calibration | NOT_IMPLEMENTED | OFF | genel | - | Zadrozny & Elkan (2002) | LOW |
| SM24 | Cross-Sectional Ranking | IMPLEMENTED_NOT_VALIDATED | OFF | S19 | - | - | LOW |
| SM25 | Monte Carlo Risk Simulation | NOT_IMPLEMENTED (kütüphanede; Kanıt Masası'nda ayrı Monte Carlo var) | OFF | genel | - | - | LOW |
| SM26 | Block Bootstrap | IMPLEMENTED_NOT_VALIDATED | OFF | genel | n_boot, block | Künsch (1989) | HIGH |
| SM27 | GARCH Volatility | NOT_IMPLEMENTED | OFF | genel | - | - | HIGH |
| SM28 | Hidden Markov Model | NOT_IMPLEMENTED | OFF | genel | - | - | HIGH |
| SM29 | VAR | NOT_IMPLEMENTED | OFF | genel | - | - | HIGH |
| SM30 | Granger Causality | NOT_IMPLEMENTED | OFF | genel | - | - | MEDIUM |
| SM31 | Deflated Sharpe Ratio | IMPLEMENTED_NOT_VALIDATED | OFF | genel | n_trials | Bailey & López de Prado (2014) | LOW |
| SM32 | Probability of Backtest Overfitting | NOT_IMPLEMENTED | OFF | genel | - | - | HIGH |
| SM33 | CUSUM / Change Point Detection | IMPLEMENTED_NOT_VALIDATED | OFF | genel | k, h | Page (1954) | LOW |
| SM34 | Mahalanobis Distance / Anomaly Detection | IMPLEMENTED_NOT_VALIDATED | OFF | genel | - | - | MEDIUM |
| SM35 | Portfolio Risk Contribution | IMPLEMENTED_NOT_VALIDATED | OFF | genel | - | - | LOW |

**Matematiksel olarak çalışan ama kârlılık katkısı kanıtlanmamış modeller:** NOT_IMPLEMENTED olmayan 26 modelin tamamı.

## W8. Model performans katkısı

**Veri yetersiz (INSUFFICIENT_SAMPLE).**
- Hiçbir model OBSERVE veya SHADOW modunda çalıştırılmadı; hepsi varsayılan OFF.
- Bu nedenle model açık sonuç, gölge sonuç, expectancy/PF/drawdown farkı, güven aralığı ve örneklem dışı sonuç yok.
- Ölçüm için önce bir modeli SHADOW modunda açıp gerçek akışta yeterli işlem birikmesini beklemek gerekiyor.

## W9. Test raporu

**Bu çalışmada eklenen test dosyaları**

| Dosya | Test sayısı |
|---|---|
| test_opt003_protection | 12 |
| test_opt003_multileg | 5 |
| test_opt003_snapshot_backfill | 4 |
| test_opt003_cutoff | 3 |
| test_opt003_guards | 7 |
| test_opt003_guard_notify | 1 |
| test_opt003_statlib | 11 |
| test_opt003_trailing | 6 |
| test_opt003_optfilters | 7 |
| test_opt003_s17_19 | 4 |
| test_opt003_proof_ext | 5 |

**Tam koşu (unit + integration + regression):** 649 test: **648 başarılı, 0 başarısız, 1 atlandı** (atlanan test bu çalışmadan önce de atlanıyordu). Süre 2 dk 11 sn.

**Strateji sayısına bağlı eski testler:** S17–S19 eklendiği için 16'dan 19'a güncellendi:
- test_memobot
- test_trailing_stop
- test_new_strategies
- test_smc
- test_scan

Kanıt Masası kapı kümesi de güncellendi (test_proof_desk). Test mantığı değiştirilmedi; yalnızca beklenen sayı ve küme güncellendi.

**Çözülemeyen sorun:** yok.

## W10. Kaynak performansı

Önceki ve yeni sürüm için CPU, RAM, API, tarama gecikmesi ve UI ölçümü **yapılmadı**. Bot hâlâ eski kodla çalışıyor ve bunun için yeniden başlatma gerekiyor.

Yapısal etki:
- Opsiyonel filtreler ve modeller kapalıyken hiçbir ek hesaplama yapılmıyor. Filtre nesnesi, bir filtre açılana kadar oluşturulmuyor.
- Rejim nesnesine mum başına sabit maliyetli iki hesap eklendi (ROC ve Aroon25).
- Kanıt Masası'na trade düzeyinde üç kapı eklendi. Rejim kapısı işlem başına bisect ve SM18 kullanıyor; ek borsa çağrısı yok.
- Universe arşivi yalnızca üyelik değiştiğinde dosyaya yazıyor.
- Tam test süresi yaklaşık 2 dk 10 sn, öncekiyle aynı düzeyde.

## W11. Değiştirilen dosyalar

| Dosya | Değişiklik |
|---|---|
| binance_link/testnet_exec.py | Zaman çizelgesi, stop dolumdan önce, yuvarlanmış stop ön kontrolü, kayma, saat farkı, `symbol_unavailable` |
| binance_link/protection_metrics.py (yeni) | Koruma gecikme metrikleri |
| binance_link/lifecycle.py (yeni) | Emir yaşam döngüsü sınıflandırması |
| binance_link/ledger.py | Snapshot doğrulama, karar ekleri |
| execution_agent/demo.py | Giriş snapshot alanları, desteklenmeyen sembolün gönderilmeden reddi |
| execution_agent/constants.py | UNSUPPORTED_IN_ENVIRONMENT |
| execution_agent/multileg.py (yeni) | Çok bacaklı grup durum makinesi ve kapı |
| orchestrator/decision_snapshot.py | Kanonik hash ve legacy doğrulama |
| orchestrator/orchestrator.py | Cutoff teşhis kaydı |
| orchestrator/signal_score.py | ROC/ATR ve Aroon gözlem detayı |
| data_agent/pipeline.py | Motor saatiyle değerlendirme |
| data_agent/main.py | Saat farkı, guard seed, StatEngine, guard Telegram kaynağı |
| memobot/decision.py | Snapshot doğrulama |
| memobot/api.py | `/api/stats/*`, `opt_filters` alanı, `proof_latest` |
| memobot/version.py (yeni) | Sürüm, değişiklik ve bileşen listesi |
| memobot/backtest_service.py | Kanıt sonucunu stratejiye bağlama (`proof_results.json`) |
| memobot/market.py | Universe arşivi ve `universe_on` |
| reports/daily.py | Koruma, yazılım sürümü ve emir yaşam döngüsü bölümleri |
| risk_agent/guards.py | Kapsamlar, sayım seçenekleri, coin günlük zarar, olaylar |
| risk_agent/manager.py | Strateji ve risk bilgisini korumalara geçirme |
| risk_agent/trailing.py | OPT-003 C seçenekleri |
| coordinator/scoring.py | Bayes küçültme gözlemi; config hash'e açık filtreler |
| statlib/* (yeni) | core, registry, engine |
| strategy_agent/suite/optfilters.py (yeni) | Opsiyonel giriş filtreleri |
| strategy_agent/suite/s17_19.py (yeni) | S17, S18, S19 |
| strategy_agent/suite/strategies.py | S17–S19 kaydı |
| strategy_agent/suite/settings.py | `opt_filters` doğrulama, birleştirme ve açıklama |
| strategy_agent/suite/agent.py | Filtre uygulama, örnek anahtarı, multileg kapısı |
| strategy_agent/suite/regime.py | roc10_atr14 ve aroon25 |
| strategy_agent/suite/chart_spec.py | S18 grafiği; S17/S19 desteklenmiyor |
| notify/service.py | Guard blok başlangıç bildirimi |
| backtest/proof.py | WALK_FORWARD, REGIME ve OTHER_COINS kapıları |
| ui/index.html | İstatistik sekmesi, strateji kartında filtreler ve son kanıt, guard alanları |
| CHANGELOG_OPT.md (yeni) | Sürüm kaydı |
| tests/* | Yeni testler ve sayı güncellemeleri |

## W12. Kullanıcı kullanım kılavuzu

**Ön koşul:** Botu yeniden başlatın. Yeni kod ancak yeniden başlatmadan sonra devreye girer.

- **Yeni stratejiler:** Stratejiler sayfasında 17, 18 ve 19 numaralı kartlar.
  - S18 kartın anahtarıyla açılabilir.
  - S17 ve S19 "etkinleştirilemez (NOT_CONNECTED)" olarak görünür.
- **Strateji ayarları:** Stratejiler → strateji kartı → ayar formu.
  - "Opsiyonel giriş filtreleri" bölümünde kutuyu işaretleyin, parametreleri girin ve "Ayarları Kaydet"e basın.
  - Kaydedilen ayar bir sonraki kapanan mumdan itibaren geçerli olur.
- **İstatistiksel Model Kütüphanesi:** Araştırma bölümü → İstatistiksel Model Kütüphanesi sekmesi.
- **Model etkinleştirme ve kapatma:** Satırdaki mod seçicisini OFF, OBSERVE veya SHADOW yapın. ACTIVE yoktur. NOT_IMPLEMENTED modeller seçilemez.
- **Parametre değiştirme:** Satırdaki parametre kutularını düzenleyip "Kaydet"e basın.
- **Stratejiye bağlama ve stratejiye özel ayar:** Aynı sekmedeki model–strateji matrisini kullanın (API: `POST /api/stats/models`, alan `links`: strateji → model → {mode, params}; strateji bağlantısındaki params stratejiye özel ayardır).
- **Gölge (shadow) mod:** Mod seçicide SHADOW. Model hesaplanır ve kaydedilir ama karar vermez.
- **Model testi:** Satırdaki "Test" düğmesi. Sentetik veride matematiksel doğrulama yapar.
- **Performans karşılaştırması:** Henüz veri yok (W8). SHADOW kayıtları birikince yapılabilir.
- **Model profili:** "Profili kaydet" ile kaydedilir, "Profili yükle" ile geri yüklenir.
- **Önceki ayarlara dönüş:**
  - Profil yükleyerek, ya da filtreleri ve modelleri kapatarak.
  - Kodun tamamını geri almak için `CHECKPOINT_2026-12-02_oncesi_OPT003`.
- **Giriş korumaları:** Risk panelindeki "Giriş korumaları" kutusu → Ayarlar. Yeni alanlar burada; 0 veya false kuralı kapatır. Korumalar şu an kapalı.
- **Trailing seçenekleri:** Trailing ayar sayfası (genel veya strateji bazında). Yeni alanlar API ve ayar dosyasında kabul ediliyor.
- **Kanıt Masası:** Araştırma → Backtest → "Kanıt Masası" seçeneği. Yeni kapılar kartta, son sonuç da strateji kartının başında görünür.

## W13. Tamamlanamayan işler

| İş | Durum | Neden |
|---|---|---|
| Koruma metrikleri, snapshot düzeltmesi, emir yaşam döngüsü | COMPLETED | — |
| CUTOFF düzeltmesi, desteklenmeyen sembol reddi | IMPLEMENTED_NOT_VALIDATED | Yeniden başlatma sonrası canlı akışta izlenecek |
| Giriş koruma seçenekleri ve Telegram | IMPLEMENTED_NOT_VALIDATED | Korumalar kapalı; gerçek akışta tetiklenmedi |
| İstatistik kütüphanesi: 26 model | IMPLEMENTED_NOT_VALIDATED | Ekonomik katkı ölçülmedi |
| İstatistik kütüphanesi: SM22, SM23, SM25, SM27, SM28, SM29, SM30, SM32 | NOT_IMPLEMENTED | numpy dışı bağımlılık veya kapsam |
| Model performans katkısı (W8) | INSUFFICIENT_SAMPLE | Shadow verisi yok |
| Trailing: CHANDELIER / SWING / STATISTICAL | NOT_IMPLEMENTED | — |
| Kısmi TP | NOT_IMPLEMENTED (NOT_CONNECTED) | Yürütmede kısmi kapanış bağlı değil |
| Opsiyonel filtreler (9 adet) | IMPLEMENTED_NOT_VALIDATED | Backtest yok |
| Filtreler: retest, VWAP eğimi, likidite, gerçek HTF | NOT_IMPLEMENTED | — |
| S11 filtreleri | NOT_IMPLEMENTED (NOT_CONNECTED) | S11 mum tabanlı değil |
| S18 | IMPLEMENTED_NOT_VALIDATED | Backtest koşulmadı |
| S17, S19 | PARTIAL | Sinyal fonksiyonu var; çok bacaklı veya kesitsel yürütme bağlı değil |
| Multileg kapısı | COMPLETED (kapı) / BLOCKED (yürütme) | Grup yürütücüsü yok |
| Walk-forward, rejim ve diğer coin kapıları | IMPLEMENTED_NOT_VALIDATED | Gerçek bir backtest işinde koşulmadı |
| Universe arşivi | IMPLEMENTED_NOT_VALIDATED | Yeniden başlatmadan sonra dolmaya başlar. Backtest henüz arşivden üyelik okumuyor (PARTIAL) |
| Kaynak ölçümü (W10) | NOT_IMPLEMENTED | Ölçüm yapılmadı |
| Çekirdek / worker artırımı | Değişiklik yapılmadı | Backtest havuzu zaten ayarlanabilir; veri gecikmesi riskini yeniden yaratmamak için dokunulmadı |
| Strateji ayar formunda trailing yeni alanlarının görsel düzenleyicisi | PARTIAL | Alanlar API ve dosyada kabul ediliyor |

## W14. Sürüm kaydı

- `CHANGELOG_OPT.md` tüm OPT-001/002/003 değişikliklerini içeriyor.
- `memobot/version.py`: `APP_VERSION`, `CHANGES` ve `COMPONENTS` (statlib-1.0.0, optfilters-1.0.0, signal-score-1.1, trailing).
- Günlük JSON ve MD raporlarının "software" bölümü bu bilgiyi taşıyor.
- Her işlem ve sinyal karar snapshot'ında `strategy_version`, `config_hash` (config_version) ve `signal_score.version` ile kayıtlı.
- Opsiyonel filtre açılırsa config hash değişir. Böylece hangi işlemin hangi filtre ayarıyla üretildiği ayırt edilebilir.
