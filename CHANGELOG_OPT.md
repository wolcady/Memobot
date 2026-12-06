# Memobot iyileştirme kayıtları (CHANGELOG_OPT)

Uygulama sürümü `memobot/version.py` içindedir (`APP_VERSION`, `CHANGES`, `COMPONENTS`). Günlük JSON/MD raporunun
"Yazılım" bölümü bu listeyi taşır, böylece her işlem ve sinyal onu üreten yazılım sürümüne bağlanabilir.

## MEMOBOT-OPT-003.1 eksikler paketi — 2026-12-05 (akşam)

Geri dönüş noktası: `CHECKPOINT_2026-12-05_OPT0031_sonrasi_eksikler_oncesi`. Kullanıcının bildirdiği dört eksik
kapatıldı. **Demo/LIVE'a hiç emir gönderilmedi**, LIVE kilidi duruyor, S01–S16 ve risk limitleri değişmedi, yeni her
şey varsayılan kapalı. Bot kullanıcının onayıyla yeni kodla yeniden başlatıldı (05.12 11:33).

| Eksik | Değişiklik | Dosyalar |
|---|---|---|
| S17/S19 borsaya bağlı değildi | Gerçek Binance Demo grup adaptörü: dört metotlu sözleşme mevcut `_place` / `_wait_filled` / `_protect` ilkelleri üzerine kuruldu; LIVE ve minimum altı miktar gönderilmeden reddediliyor; bilinmeyen POST istemci kimliğiyle mutabık kılınıyor. Motor başlangıçta bağlanıyor, kapı (`multileg.enabled`) KAPALI | `binance_link/group_adapter.py` (yeni), `binance_link/testnet_exec.py`, `data_agent/main.py`, `data_agent/config.py`, `strategy_agent/suite/agent.py`, `memobot/api.py` (`/api/multileg`) |
| Yeni trailing yöntemleri ve kısmi TP emir yolunda değildi | Chandelier / swing / istatistiksel volatilite ortak `decide()` kuralında seçilebilir (aday yalnızca sıkılaştırır, veri yetersizse aday yok); kısmi TP tek ve reduce-only MARKET, dolum onaylanmadan FILLED değil; arayüz paneli ve `/api/trailing` alanları | `risk_agent/trailing.py`, `orchestrator/orchestrator.py`, `binance_link/testnet_exec.py`, `execution_agent/demo.py`, `memobot/trailing_api.py`, `ui/index.html` |
| S17/S19 backtesti yoktu | Çok sembollü 1h backtest: gerçek strateji kodunu çağırıyor, maliyet alıyor, sonraki mum açılışında dolduruyor, eksik mumu doldurmuyor. **Sonuç olumsuz:** S17 net −142,65 USDT (PF 0,228), S19 net −3101,91 USDT (PF 0,80) → ikisi de kapalı kalmalı | `backtest/multileg_bt.py` (yeni), `data/backtests/multileg/ml-1796457600000.json` |
| Giriş korumaları runtime'da kapalıydı | Ayar gerçek doğrulayıcıdan geçirilerek kaydedildi ve açıldı: ardışık 3 stop / 120 dk, günlük sınır 8, kârsız sembol 6 işlem / 12 saat, kapsam GLOBAL, Europe/Istanbul. Runtime: `enabled: true`, `enforced: true` | `data/entry_guards.json` (yeni, üzerine yazılan dosya yok) |

### Eksikler paketi düzeltmeleri

- Grup kurtarması, günlükte bitmemiş grup yokken borsayı hiç okumuyor: başlangıçta bağlantı kontrolleri hazır olmadığı
  için okuma hata veriyor ve boş günlükte bile grup girişlerini gereksiz kilitliyordu.
- `RiskBook.guard_check` sözleşmesi `(strategy_id, symbols)` oldu ve gerçek giriş korumalarına bağlandı: grup girişi
  tek sembollü girişle aynı korumadan geçiyor.

### Eksikler paketi testleri

17 yeni test: grup adaptörü 8, kısmi TP emir yolu 2, koruma uygulaması 3, çok bacaklı backtest 4. Tam takımı
kullanıcı kendi makinesinde koşuyor (`python -m pytest -q tests`).

## MEMOBOT-OPT-003.1 — 2026-12-05

Geri dönüş noktası: `CHECKPOINT_2026-12-02_OPT003_sonrasi_OPT0031_oncesi`. Demo/Live'a emir gönderilmedi, LIVE kilidi
duruyor, bot yeniden başlatılmadı, S01–S16 ve risk limitleri değişmedi, yeni her şey varsayılan kapalı.
Ayrıntı: `OPT003_1_FINAL_REPORT.md`, `OPT003_ACCEPTANCE_MATRIX.md`.

| Bileşen | Sürüm |
|---|---|
| Uygulama | memobot 2026-12-05 (OPT-003.1) |
| İstatistik kütüphanesi | statlib-1.1.0 (35 model: 35 MATHEMATICALLY_VALIDATED, ekonomik 35 NOT_EVALUATED) |
| Opsiyonel filtreler | optfilters-1.1.0 |
| S17 / S18 / S19 | s17-1.0.0 (NOT_CONNECTED) / 1.0.0 (kapalı) / s19-1.0.0 (NOT_CONNECTED) |
| Gölge istatistik | stat-shadow-1.0.0 |

| Task | OPT-003 rapor bölümü | Değişiklik | Dosyalar |
|---|---|---|---|
| T-A1 | W2 | Koruma gecikmesi gerçek kayıtlardan ölçüldü (salt okunur) | tools/protection_audit.py |
| T-A2/A3 | W2 | Giriş güvenliği ve LONG/SHORT stop yuvarlama testleri | tests/test_opt0031_entry_safety.py |
| T-B1 | W2 | HTF bar yalnızca son 15m kapanışında | tests/test_opt0031_cutoff_tf.py |
| T-B2 | W2 | Snapshot'a kimlikler, config hash, model sürümleri, rejim, risk kararı, başlangıç stop/hedef/maliyet | orchestrator/decision_snapshot.py |
| T-B3 | W2 | Spec durumları, mükerrer sinyal listesi | binance_link/lifecycle.py |
| T-B4 | — | Muhasebe eşitliği denetimi (salt okunur) | tools/accounting_audit.py |
| T-C1..C8 | W6 | Grup yürütme motoru, atomik rezervasyon, kurtarma (mock, gerçek adaptöre bağlı değil) | execution_agent/group_engine.py |
| T-D | W6 | S17 kointegrasyon: MacKinnon p, BH FDR, half-life, hedge, grup trailing | suite/pairs_s17.py, s17_19.py |
| T-E | W6 | S18 ADAPTIVE_Z, rejim histerezisi, momentum/reversal, eski mod korunuyor | suite/s17_19.py, chart_spec.py |
| T-F | W6 | S19 çok ufuklu XS momentum, robust skor, 3 sepet modu, rebalance | suite/xs_s19.py, s17_19.py |
| T-G | W7 | Üç durum alanı, sayılar koddan, karar modları reddediliyor, REQUIRED koruması | statlib/registry.py, engine.py |
| T-H | W7 | SM22, 23, 25, 27, 28, 29, 30, 32; MacKinnon p | statlib/core2.py |
| T-I | W7 | Yeni model durum etiketleri | ui/index.html |
| T-J | W5 | retest, vwap_slope, vwap_residual_z, htf_trend (kapalı) | suite/optfilters.py |
| T-K | W4 | Chandelier, swing, istatistiksel vol, kısmi TP, maliyet dahil BE (bağlı değil) | risk_agent/trail_methods.py |
| T-L | W3 | Guard görünümüne `enforced` alanı | risk_agent/guards.py |
| T-M/N | W7–W8 | Gölge bileşik skor, portföy riski (yalnızca gözlem) | orchestrator/stat_shadow.py |

### Düzeltmeler

- OPT-003 raporundaki model sayısı 26/9 yazıyordu, gerçek 27/8 idi. Sayılar artık registry'den hesaplanıyor.
- "validated" sayacı yalnızca OOS_VALIDATED modelleri sayıyor.
## MEMOBOT-OPT-003 — 2026-12-02

Geri dönüş noktası: `CHECKPOINT_2026-12-02_oncesi_OPT003`. Canlı işlem kilitli kaldı. Bu geliştirme sırasında Demo veya
canlı ortama emir gönderilmedi. Risk limitleri gevşetilmedi, S01–S16'nın aktif parametreleri değişmedi ve kullanıcı ayar
dosyaları üzerine yazılmadı.

| Bileşen | Sürüm |
|---|---|
| Uygulama | memobot 2026-12-02 (OPT-003) |
| İstatistik kütüphanesi | statlib-1.0.0 (35 model: 26 IMPLEMENTED_NOT_VALIDATED, 9 NOT_IMPLEMENTED) |
| Opsiyonel strateji filtreleri | optfilters-1.0.0 |
| Sinyal puanı | signal-score-1.1 (formül değişmedi; ROC/ATR ve Aroon yalnızca gözlem detayı) |
| Trailing | trailing-2 + OPT-003 C (varsayılan değerlerle trailing-2 ile birebir aynı) |
| S01–S16 | değişmedi (strateji sürümleri aynı) |
| S17 / S18 / S19 | 0.1.0-research (varsayılan kapalı) |

Config hash: `coordinator.scoring.config_version` (zaman dilimi, parametreler, saatler). Hash'e opsiyonel filtreler
yalnızca biri açıkken girer. Tüm filtreler kapalıyken eski hash'ler değişmez.

### Düzeltmeler

**Koruma emri (U1)**
- Gecikme metrikleri ve zaman çizelgesi eklendi (`binance_link/protection_metrics.py`, `testnet_exec.py`).
- Stop artık dolumdan önce yerleşiyor ve yuvarlanmış stop önceden kontrol ediliyor (-2021).
- Eski ">60 sn" ölçümü, `verified_ms` üzerine yazılmasından kaynaklanan ölçüm hatasıydı. Gerçek medyan yaklaşık 4,2 sn.

**Karar snapshot (U2)**
- Hash, kanonik JSON üzerinden hesaplanıyor. Eski sayısal anahtarlı kayıtlar `LEGACY_NUMERIC_KEYS` olarak doğrulanıyor.
- Kapanmış 348 demo işleminin 346'sında strategy_version ve signal_score geri bağlandı.

**CUTOFF_IN_FUTURE (U3)**
- Strateji, paket alış zamanı yerine motor saatiyle değerlendiriliyor.
- Her ret ayrıntılı teşhis bilgisiyle kaydediliyor (`cutoff_diagnostic`).

**Emir yaşam döngüsü**
- Ortamda bulunmayan veya işlem görmeyen sembollere emir gönderilmiyor; böyle emirler `UNSUPPORTED_IN_ENVIRONMENT` olarak reddediliyor.
- Günlük rapora "Emir yaşam döngüsü" tablosu eklendi.

### Eklenenler

**Giriş korumaları**
- Kapsam: GLOBAL / SYMBOL / STRATEGY / STRATEGY_SYMBOL.
- Sayım seçenekleri: ilk stop, zararlı/kârlı trailing, manuel, koruma hatası, en az zarar eşiği.
- Kârlı işlem sayacı sıfırlar.
- Kârsızlık kuralına PF ve net eşiği eklendi.
- Coin günlük zarar sınırı eklendi.
- Blok başladığında tek Telegram bildirimi gidiyor.
- Tüm yeni alanlar arayüzde. Varsayılanlar eski davranışla aynı.

**İstatistik Model Kütüphanesi (`statlib/`)**
- Saf numpy ile yazıldı.
- OFF / OBSERVE / SHADOW modları var. ACTIVE reddediliyor.
- Bağımlılık kontrolü, strateji bağlama, profil kaydetme/yükleme ve denetim kaydı var.
- Arayüz: Ayarlar → İstatistiksel Model Kütüphanesi.

**Bayes küçültme**
- Puanlamada ham kazanma oranının yanında Beta(10,10) ile küçültülmüş oran ve Wilson aralığı gösteriliyor.
- Yalnızca gözlem amaçlı; puana girmiyor.

**Trailing**
- Breakeven tetik tipleri (net kâr / R / % / ATR) ve tampon.
- Kâr kilidi seviyeleri.
- PERCENT ve R_MULTIPLE yöntemleri.
- Asgari tick ve asgari güncelleme aralığı.
- Hepsi varsayılan kapalı. CHANDELIER, SWING ve STATISTICAL yöntemleri NOT_IMPLEMENTED. Kısmi TP NOT_CONNECTED.

**Strateji opsiyonel giriş filtreleri (`strategy_agent/suite/optfilters.py`)**
- Filtreler: ADX, RSI bandı, uzun EMA, regresyon eğimi + R², hacim z, fiyat z, ROC+ATR, Aroon, bekleme süresi.
- Hepsi varsayılan kapalı ve yalnızca yeni girişi engelleyebilir.
- Strateji kartından düzenlenebilir.
- Retest, VWAP eğimi, likidite ve gerçek HTF filtreleri NOT_IMPLEMENTED.

**Sinyal puanı momentum detayı**
- `orchestrator/signal_score.py`: ROC10/ATR14 ve Aroon25 teyidi gözlem detayı olarak eklendi; puana girmiyor.

**Yeni stratejiler (hepsi araştırma, varsayılan kapalı)**
- S18 Gün İçi Momentum/Dönüş: mum tabanlı motorda çalışıyor.
- S17 Eşbütünleşik Pariteler ve S19 Kesitsel Momentum: sinyal fonksiyonları var. Çok bacaklı veya kesitsel yürütme motora bağlı olmadığı için etkinleştirilemiyorlar (NOT_CONNECTED).
- PAIR ve BASKET planları `multileg.group_gate` kapısından geçmeden aday olamıyor.

**Kanıt Masası**
- Yeni kapılar:
  - WALK_FORWARD: 5 blok, sabit parametre
  - REGIME: girişten önceki mumlarla SM18 rejimi
  - OTHER_COINS
- Son kanıt sonucu strateji kartında gösteriliyor ve ayar sürümüyle eşleşip eşleşmediği belirtiliyor (`data/backtests/proof_results.json`).

**Universe arşivi**
- İlk 100 listesinin üyeliği değiştiğinde `data/universe_archive/YYYY-MM-DD.jsonl` dosyasına yazılıyor (survivorship).
- `universe_on(t)` ile geçmiş bir tarihin listesi okunabiliyor.

### Bilinen sınırlılıklar

W13'e bakın (`OPT003_RAPOR_W1-W14.md`).

## MEMOBOT-OPT-002 — 2026-12-02
- Giriş anlık görüntüsü Binance Demo kaydına taşındı.
- PROTECTION_FAILED kök nedeni (tick yuvarlamalı stop) ve kayma bps alanları eklendi.

## MEMOBOT-OPT-001 — 2026-11-30
- PnL mutabakatı, işlem defteri bölünme hatası (58R), gün sınırları, manuel ve bot ayrımı, veri saat tabanı.
