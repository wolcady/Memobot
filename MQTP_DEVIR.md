# MQTP devir dizini (otomatik: `python -m tools.mqtp_devir`; elle düzenleme)

Bir görevde ertelenen ya da başka göreve atılan işler, **hedef göreve** göre. Her görev başında o görevin
bölümü okunur; iş yapılınca ya da reddedilince hedef görevin kaydına yazılır (kaynak satır kalır = iz).
Açık devir için kaynak görevin kaydına `deferred_to: [{task, item}]` eklenir.

## AUD-002 — 35 istatistiksel modelin formül, girdi, çıktı, test ve gölge mod envanteri.  ·  durum: Tamamlandı
- `MQTP_AUD005_REFERANS.md:58` (belge): | T4 | 23 istatistik modeli çalışma zamanında kullanılmıyor (yalnız motor + test) | AUD-002 | VOL/REG/PROB fazları |

## AUD-005 — Referans performansı ve Git commit’ini sabitleme; hata ve teknik borç listesi. listesi.  ·  durum: Tamamlandı
- `AUD-001` (kayıt (result)): modül başı 2 paket çevrimi (data_agent.minute->strategy_agent.leadlag, memobot.tuner<->optimizer) -> AUD-005 teknik borç;
- `AUD-002` (kayıt (result)): backtest/proof.py'de SM25/SM31 mükerrer kopyaları -> AUD-005.
- `AUD-003` (kayıt (result)): (3) LEGACY motor kalıntısı (config s1/s2/s4, strategy_agent/strategies.py) SUITE10 temel sınıfı üzerinden hâlâ yükleniyor -> AUD-005;
- `AUD-004` (kayıt (result)): AUD-005'e: BTC/ETH RISK_REJECTED ACCOUNT_STATE_UNKNOWN+DATA_NOT_READY, openInterestHist HTTP 400 (-1130), tarayıcı demo'da işlemsiz coin seçiyor, news.db 1,5 GB, CI'da Python 3.12 yok, bilinmeyen 2 python süreci.
- `RES-001` (kayıt (result)): Sonradan eklendi (19.12, kullanıcı sorusu üzerine yapılan devir taraması): AUD-005 T2 memobot.tuner <-> optimizer paket döngüsü RES-001'e atanmıştı, ilk turda atlanmıştı;
- `RES-006` (kayıt (existing)): envanterde 23 model çalışma zamanında kullanılmıyor (AUD-005 T4).
- `MQTP_AUD005_REFERANS.md:69` (belge): | T15 | Giriş korumaları kapalı (kullanıcı bilerek kapattı) | AUD-005 | — |
- `MQTP_DEVAM.md:42` (belge): - AUD-001 tamam (YENİ): `tools/system_map.py` -> `MQTP_SYSTEM_MAP.json` + `MQTP_SYSTEM_MAP.md`. Teknik borç (AUD-005'e):
- `MQTP_MODEL_FAMILIES.md:23` (belge): | risk_simulation | SM25, SM26 | need_target | hedef gerekli | Monte Carlo (sermaye yolu) ve blok bootstrap (ortalama GA): farklı soru; backtest/proof.py kopyaları (AUD-005 T3) VAL-004/005'te -> VAL-005 |
- `MQTP_MODEL_INVENTORY.md:32` (belge): ## Mükerrer kod (teknik borç → AUD-005 / VAL-004–005)
- `MQTP_SYSTEM_MAP.md:54` (belge): - `data_agent.minute → strategy_agent.leadlag` (veri katmanı strateji koduna bağlı) — teknik borç (AUD-005).
- `MQTP_SYSTEM_MAP.md:55` (belge): - `memobot.tuner → optimizer` ↔ `optimizer.runner → memobot.backtest_service` — teknik borç (AUD-005).

## DATA-001 — REST/WebSocket altyapısı ve BTC/ETH hatalarının incelenmesi.  ·  durum: Tamamlandı (kabul ölçümü taşınmada)
- `AUD-004` (kayıt (result)): Rapor: MQTP_AUD004_OLCUM.md (mevcut ölçümler, eksikler hedef görev kodlarıyla: INFRA-005, DATA-006, DATA-012/DATA-001, INFRA-002, INFRA-001, DATA-003).
- `AUD-005` (kayıt (result)): risk reddi mekanizması DATA-001/RISK-005;
- `DATA-002` (kayıt (result)): SONUÇ: çerçeve kütüphanesine (ccxt/cryptofeed/SDK) geçiş yok: hiçbiri hızlı değil, ccxt 5 kat yavaş, SDK defter tutmuyor, hepsi kendi veri modeline bağlıyor ve kopma/tanı mantığımızı (DATA-001) kaybettirir.
- `DATA-003` (kayıt (existing)): Sorun (DATA-001): coin seti değişince grubun iki bağlantısı da kapatılıp açılıyordu -> 19 coinin defteri yeniden senkron;
- `DATA-008` (kayıt (existing)): SORUN (DATA-001): geri çekilme her başarılı bağlanışta 1 sn'ye dönüyordu -> 1-10 sn ayakta kalan bağlantılar hızlı döngüde art arda kopuyordu;
- `DATA-012` (kayıt (result)): memobot/health.py + GET /api/health + Sistem sekmesinde 'Sistem sağlığı' tablosu: saat (Binance sapması, tek ölçümün ±RTT/2 belirsizliğiyle), çekirdek/tarama WebSocket, karar gecikmesi (DATA-001 kabul eşikleri), olay döngüsü + GC, sembol h…
- `MQTP_AUD004_OLCUM.md:23` (belge): | Uçtan uca **mum kapanışı → karar** gecikmesi (P95) | DATA kabul kriteri "kapalı mum gecikmesi P95 < 1 sn" bugün tek sayı olarak yok; parçaları (WS gecikmesi, ajan süreleri) ayrı ölçülüyor | `DATA-012` (sağlık paneli) — `DATA-001`'de bu ö…
- `MQTP_AUD004_OLCUM.md:74` (belge): | Eylem kuyruğu bekleme (onarım/REST eylemleri) | ort. 11,4 sn, p95 22,7 sn | `not_before` ertelemesi dahil olabilir — DATA-001'de ayrıştırılacak |
- `MQTP_AUD004_OLCUM.md:92` (belge): döngü duraklamaları giderilmeden güvenilir değil. Uçtan uca mum→karar ölçüsü yok → `DATA-001/DATA-012`.
- `MQTP_AUD005_REFERANS.md:62` (belge): | T8 | Uçtan uca mum kapanışı → karar gecikmesi ölçülmüyor | AUD-004 | DATA-001/012 |
- `MQTP_AUD005_REFERANS.md:67` (belge): | T13 | Tek bayat fiyat tüm girişleri durduruyor (`ACCOUNT_STATE_UNKNOWN`) — 7 günde 2 red, düşük öncelik | AUD-005 | DATA-001 (BTC/ETH hataları) + RISK-005 |
- `MQTP_AUD005_REFERANS.md:78` (belge): WLFIUSDT + HYPEUSDT (açık pozisyonlar). Mekanizma doğrulandı ama etkisi küçük → T13 düşük öncelik (DATA-001'de ele alınır).
- `MQTP_DONANIM.md:54` (belge): | WS olay→işlenme p95 713 ms, en uzun 16,8 sn | Büyük kısmı GC/sayfa dosyası kaynaklı → düşmeli | DATA-001 referansı taşınmadan sonra yeniden alınır |
- `MQTP_DONANIM.md:77` (belge): | DATA-007 / 008 | Donanımdan bağımsız mantık; DATA-001 kopma geçmişi girdisi. |

## DATA-002 — Native Binance WebSocket, CCXT Pro, CryptoFeed ve Binance SDK benchmark. benchmark.  ·  durum: Tamamlandı (kesin sayılar hedef PC'de tekrar)
- `DATA-003` (kayıt (result)): Ağ süreci sayısı (en çok 3) ve orjson/picows kararı hedef PC'de 100+ coin mesaj hızı ölçülünce (DATA-002 eşiği).
- `MQTP_DEVAM.md:65` (belge): P95 < 1 sn, close->karar P95 < 3 sn), DATA-002 kesin sayıları (--raw), DATA-003..012 kabul ölçütleri. Veri doğru

## DATA-003 — 100+ coin için asenkron bağlantı havuzu ve abonelik yönetimi.  ·  durum: Geliştirildi (doğrulama hedef PC'de)
- `AUD-004` (kayıt (result)): Rapor: MQTP_AUD004_OLCUM.md (mevcut ölçümler, eksikler hedef görev kodlarıyla: INFRA-005, DATA-006, DATA-012/DATA-001, INFRA-002, INFRA-001, DATA-003).
- `DATA-001` (kayıt (result)): Yeniden bağlanma/backoff ayrıntısı DATA-008, abonelik havuzu DATA-003.
- `DATA-002` (kayıt (result)): Adaylar (DATA-003, 100+ coin ~15-20k msg/sn olunca ölçülerek): orjson (isteğe bağlı, yoksa json;
- `DATA-002` (kayıt (decision)): TUT (native istemci) + aday iyileştirmeler DATA-003'e
- `MQTP_AUD004_OLCUM.md:26` (belge): | Ağ bayt sayacı (gelen MB/sn) | 100+ coin abonelik maliyeti | `DATA-003` |
- `MQTP_DEVAM.md:65` (belge): P95 < 1 sn, close->karar P95 < 3 sn), DATA-002 kesin sayıları (--raw), DATA-003..012 kabul ölçütleri. Veri doğru
- `MQTP_DONANIM.md:78` (belge): | DATA-009 / 010 | aggTrades + CVD + derinlik 100+ coin için en ağır akış: DATA-003 süreç bölmesine dahil, açılmadan önce RAM/CPU ölçülür (kural 3). Ham tick kaydı önce SSD; eskiyen kısmı WD Green'e taşınırken yedeği harici diskte de olmal…

## DATA-006 — RAM cache, ring buffer, Parquet ve DuckDB.  ·  durum: Geliştirildi (disk yolları ve ölçüm hedef PC'de)
- `AUD-004` (kayıt (result)): Rapor: MQTP_AUD004_OLCUM.md (mevcut ölçümler, eksikler hedef görev kodlarıyla: INFRA-005, DATA-006, DATA-012/DATA-001, INFRA-002, INFRA-001, DATA-003).
- `AUD-005` (kayıt (result)): news.db budama DATA-006).
- `DATA-002` (kayıt (result)): asıl yük GC (çok sayıda Decimal/dict nesnesi) ve RAM (DATA-006/INFRA).
- `DATA-005` (kayıt (result)): 1m tabanlı canlı akış ihtiyacı DATA-006/010 ile birlikte değerlendirilecek.
- `MQTP_AUD004_OLCUM.md:22` (belge): | `data\` disk kullanımı (klasör / .db kırılımı, ~70 GB) | Parquet/DuckDB geçişi ve saklama kararı | **Şimdi:** probe · kalıcı → `DATA-006` |
- `MQTP_AUD004_OLCUM.md:101` (belge): - `news.db` 1,5 GB (haber için büyük) → saklama politikası `DATA-006`.
- `MQTP_AUD005_REFERANS.md:66` (belge): | T12 | `news.retention_days` uygulanmıyor | AUD-005 | DATA-006 |
- `MQTP_AUD005_REFERANS.md:71` (belge): | T17 | `news.db contexts` satır başı ~103 KB, günde ~150 MB | AUD-005 DB | DATA-006 / NEWS |
- `MQTP_AUD005_REFERANS.md:72` (belge): | T18 | Ham veri tek klasörde (52 GB, büyüyor); hedef PC'de sıcak veri ≤ 200 GB SSD → soğuk katman HDD/Drive | DONANIM | DATA-006 |
- `MQTP_AUD005_REFERANS.md:87` (belge): kopyalanıyor olabilir) → DATA-006 + NEWS fazı.
- `MQTP_DONANIM.md:57` (belge): | `data\` 56,7 GB (raw 51,9 GB, `news.db` ~150 MB/gün) tek klasörde (T12, T17) | Sıcak veri ≤ 200 GB (464 GB SATA SSD, hisse botuyla paylaşımlı); 1,8 TB HDD arşiv, 931 GB harici soğuk yedek | DATA-006: ham veri katmanı (sıcak SSD → soğuk H…
- `MQTP_DONANIM.md:89` (belge): | **G:** WD20EZRX 2 TB (WD Green) | İki botun arşivi: Binance Public Data zip'leri (DATA-004 `archive.cache_dir`), türetilmiş eski Parquet (göl), 14 günü geçen ham kayıt (`storage.raw_cold_dir`) | Canlı yol ASLA burada değil. Yeri doldurul…

## DATA-007 — Eksik, gecikmiş, tekrarlanmış ve hatalı veri tespiti.  ·  durum: Geliştirildi (gerçek veriyle ölçüm hedef PC'de)
- `DATA-010` (kayıt (existing)): aggTrade akışı + kline ile birebir mutabakat (DATA-007), quote + bar spread'i (spread_bar, kapsama >= %90), defter bantları 10/25 bps ve bant başına book_imbalance (book_bands), kline'dan taker_imbalance;
- `MQTP_MODEL_FAMILIES.md:65` (belge): | SM34 | Mahalanobis Distance / Anomaly Detection | MEDIUM | — | DATA-007 |
- `MQTP_MODEL_INVENTORY.md:77` (belge): | SM34 | Mahalanobis Distance / Anomaly Detection | bar | — | 1 | DATA-007 |

## DATA-008 — Reconnect, backfill, exponential backoff, rate-limit, REST fallback.  ·  durum: Geliştirildi (gerçek kopmalarla doğrulama hedef PC'de)
- `DATA-001` (kayıt (result)): Yeniden bağlanma/backoff ayrıntısı DATA-008, abonelik havuzu DATA-003.

## DATA-011 — EventBus ile tek veri alımı ve bütün ajanlara dağıtım.  ·  durum: Geliştiriliyor (1. dilim: mqtp-data011 dalı; 24 saatlik hedef PC referansı bitince mqtp'ye)
- `MQTP_AUD004_OLCUM.md:33` (belge): - Motorun ayrı sürece bölünmesi yapılmadı (`engine.syms` 13 modülde 75 noktada okunuyor) → DATA-011 / INFRA-002 adayı.
- `MQTP_AUD004_OLCUM.md:90` (belge): `strategy.on_news` (93 ms/çağrı). → `INFRA-002`, `DATA-011`.
- `MQTP_AUD005_REFERANS.md:55` (belge): | T1 | `data_agent.minute → strategy_agent.leadlag` modül başı bağımlılık (veri katmanı strateji koduna bağlı) | AUD-001 | DATA-011 (EventBus) |

## DATA-012 — Sağlık paneli, zaman senkronizasyonu, kesinti ve geçiş testleri.  ·  durum: Geliştiriliyor (1. dilim: mqtp-data011 dalı; hedef PC kesinti/geçiş testleri sonra)
- `AUD-004` (kayıt (result)): Rapor: MQTP_AUD004_OLCUM.md (mevcut ölçümler, eksikler hedef görev kodlarıyla: INFRA-005, DATA-006, DATA-012/DATA-001, INFRA-002, INFRA-001, DATA-003).
- `MQTP_AUD004_OLCUM.md:23` (belge): | Uçtan uca **mum kapanışı → karar** gecikmesi (P95) | DATA kabul kriteri "kapalı mum gecikmesi P95 < 1 sn" bugün tek sayı olarak yok; parçaları (WS gecikmesi, ajan süreleri) ayrı ölçülüyor | `DATA-012` (sağlık paneli) — `DATA-001`'de bu ö…
- `MQTP_AUD004_OLCUM.md:92` (belge): döngü duraklamaları giderilmeden güvenilir değil. Uçtan uca mum→karar ölçüsü yok → `DATA-001/DATA-012`.

## RES-001 — 35 model için standart arayüz ve merkezi envanter.  ·  durum: Tamamlandı (mqtp-res dalı, CI yeşil; mqtp'ye alınmadı)
- `RES-004` (kayıt (existing)): (4) RES-001/002 devri: gölge model çağrıları motor üzerinden olmalı.
- `MQTP_AUD005_REFERANS.md:56` (belge): | T2 | `memobot.tuner ↔ optimizer` karşılıklı import | AUD-001 | RES-001 |
- `MQTP_SYSTEM_MAP.md:57` (belge): strategy_agent S17/regime/optfilters); kendisi hiçbir iç pakete bağlı değil → RES-001 için iyi temel.

## RES-003 — Champion–Challenger karşılaştırma altyapısı.  ·  durum: Tamamlandı (mqtp-res dalı, CI yeşil; mqtp'ye alınmadı)
- `RES-004` (kayıt (result)): compare_policies(): politika başına ve birlikte RES-003 compare (SPA/StepM).
- `RES-005` (kayıt (result)): daily_returns_keyed (UTC gün anahtarlı günlük getiri) ile eşleme ve RES-003 compare (SPA/StepM);
- `RES-006` (kayıt (result)): covariance: SM15/SM16, Gauss NLL) - kayan başlangıç, yalnız geçmiş veri (ileriye bakma testi), Model Confidence Set (arch MCS, %10) + şampiyona karşı eşli kayıp karşılaştırması (RES-003);
- `RES-007` (kayıt (existing)): Araştırma çıktıları (RES-003/004/005/006 hükümleri) için terfi akışı yok (promotion: NONE).
- `RES-007` (kayıt (result)): CHALLENGER için kanıt şart (RES-003/005/006 çıktısından evidence_from: status OK + CHALLENGER_BETTER + comparison_id/experiment_id);
- `RES-008` (kayıt (existing)): RES-003..007 çıktıları (gölge, aile, A/B, yaşam döngüsü, motor sürümleri) yalnız dosyada/programatik;

## RES-004 — Gölge mod alternatif sinyal, boyut ve risk kararları.  ·  durum: Tamamlandı (mqtp-res dalı, CI yeşil; mqtp'ye alınmadı)
- `RES-001` (kayıt (açık)): Motoru atlayan doğrudan çağıranlar (coordinator/scoring canlı; S17/S19/optfilters kapalı; orchestrator/stat_shadow kullanılmıyor) StatEngine.run sözleşmesine ve çalıştırma kaydına geçmiyor. Gölge çağrıları motor üzerinden; canlı çağıranın geçişi kullanıcı onayıyla. (Düzeltme 19.12, RES-004 incelemesi: orchestrator/stat_shadow.py hiçbir yerden çağrılmıyor, yalnız testlerde; canlı yolda doğrudan çağıran yalnız coordinator/scoring (SM20/SM21).)
- `RES-002` (kayıt (açık)): Aynı iş (RES-001'den): doğrudan çağıranlar çalıştırma kaydına düşmüyor; karar snapshot'ındaki model_versions/model_config_hashes alanları boş kalıyor. (Düzeltme 19.12, RES-004 incelemesi: orchestrator/stat_shadow.py hiçbir yerden çağrılmıyor, yalnız testlerde; canlı yolda doğrudan çağıran yalnız coordinator/scoring (SM20/SM21).)
- `RES-008` (kayıt (existing)): Devir: RES-004 (düzenli gölge koşusu + rapor), RES-005 (A/B gerçek veriyle başlatma + arayüz), RES-007 (sürüm/geri alma/emeklilik/yaşam döngüsü arayüzü).
- `MQTP_MODEL_INVENTORY.md:92` (belge): (kapılarla kapalı); sözleşme onlara uygulanmaz -> RES-004 (MQTP_DEVIR.md).
- `MQTP_MODEL_INVENTORY.md:109` (belge): `orchestrator/stat_shadow` hiçbir yerden çağrılmıyor - 19.12 düzeltmesi) kaydedilmez. Canlı koda dokunulmadı (araştırma kodu canlıyı değiştiremez) -> RES-004 gölge mod çağrıları

## RES-005 — Aynı veri ve koşullarda kontrollü A/B deneyleri.  ·  durum: Tamamlandı (mqtp-res dalı, CI yeşil; mqtp'ye alınmadı)
- `RES-003` (kayıt (açık)): A/B deneyleri karşılaştırmayı research.champion.compare ile yapacak (aynı veri kuralı: alignment/min_coverage).
- `RES-008` (kayıt (existing)): Devir: RES-004 (düzenli gölge koşusu + rapor), RES-005 (A/B gerçek veriyle başlatma + arayüz), RES-007 (sürüm/geri alma/emeklilik/yaşam döngüsü arayüzü).

## RES-007 — Aktivasyon, devre dışı bırakma, sürüm ve rollback.  ·  durum: Tamamlandı (mqtp-res dalı, CI yeşil; mqtp'ye alınmadı)
- `RES-003` (kayıt (açık)): compare() 'promotion: NONE' döner; terfi / devreden çıkarma / geri alma akışı ve kullanıcı onayı RES-007'de.
- `RES-006` (kayıt (açık)): RES-006 önerileri (CANDIDATE_REDUNDANT / CANDIDATE_DOMINATED) gerçek veri kanıtıyla kullanıcıya sunulur; model kapatma / 'araştırma dışı' işaretleme / geri alma RES-007 akışında ve kullanıcı onayıyla. Gerçek veri koşusu 20.12 hatırlatmasında (tools/res_families.py).
- `RES-008` (kayıt (existing)): Devir: RES-004 (düzenli gölge koşusu + rapor), RES-005 (A/B gerçek veriyle başlatma + arayüz), RES-007 (sürüm/geri alma/emeklilik/yaşam döngüsü arayüzü).
- `RES-008` (kayıt (result)): retire motor+kayıt birlikte (RES-007 retire_model), unretire kaydı 'reopen' eder.

## RES-008 — Araştırma paneli ve otomatik rapor.  ·  durum: Tamamlandı (mqtp-res dalı, CI yeşil; mqtp'ye alınmadı; bayraklar kapalı)
- `RES-004` (kayıt (açık)): tools/res_shadow.py elle çalışıyor; düzenli koşu (ör. günlük, düşük öncelik) ve günlük rapora gölge bölümü (politika başına eşli sayı, hüküm, ortalama R farkı) RES-008'de.
- `RES-005` (kayıt (açık)): A/B bugün yalnız programatik (run_ab). Gerçek veriyle başlatma: BacktestService.load_for_optimizer + validate_params(overrides) ile kol başına ayar, optimizer_service gibi arka plan işi + arayüz/rapor (deney listesi, hüküm). Uzun deneyler bulutta (GitHub Actions) koşabilir.
- `RES-007` (kayıt (açık)): StatEngine versions/rollback/retire ve lifecycle view için API + arayüz (yerel, onaylı) ve rapor bölümü; bugün yalnız programatik.

## VAL-004 — PBO, DSR, PSR ve çoklu hipotez düzeltmeleri.  ·  durum: Planlandı
- `RES-003` (kayıt (açık)): optimizer/gates.py 'beats_baseline' ve holdout kontrolleri nokta tahmini (Sharpe farkı); research.champion.compare ile aynı günlerde eşli test + çoklu aday düzeltmesi kapı olarak eklenebilir. Önce optimizer/perf daily_returns'a gün anahtarı eklenmeli (bugün tarihsiz liste). Kapılar canlı ayar önerisini etkilediği için kullanıcı onayıyla.
- `RES-005` (kayıt (açık)): research.ab.daily_returns_keyed gün anahtarlı günlük getiri üretiyor; optimizer kapılarında eşli test için perf.daily_returns yerine bu kullanılabilir (RES-003 devrine ek).
- `RES-006` (kayıt (existing)): Mükerrerlik için tek bilinen bulgu backtest/proof.py SM25/SM31 kopyaları (T3 -> VAL-004/005).
- `MQTP_AUD005_REFERANS.md:57` (belge): | T3 | `backtest/proof.py` Monte Carlo + Deflated Sharpe kopyaları (SM25/SM31'in eşi) | AUD-002 | VAL-004/005 |
- `MQTP_MODEL_FAMILIES.md:23` (belge): | risk_simulation | SM25, SM26 | need_target | hedef gerekli | Monte Carlo (sermaye yolu) ve blok bootstrap (ortalama GA): farklı soru; backtest/proof.py kopyaları (AUD-005 T3) VAL-004/005'te -> VAL-005 |
- `MQTP_MODEL_FAMILIES.md:62` (belge): | SM31 | Deflated Sharpe Ratio | LOW | optimizer/validate.py | VAL-004 |
- `MQTP_MODEL_FAMILIES.md:63` (belge): | SM32 | Probability of Backtest Overfitting | HIGH | optimizer/validate.py | VAL-004 |
- `MQTP_MODEL_INVENTORY.md:32` (belge): ## Mükerrer kod (teknik borç → AUD-005 / VAL-004–005)
- `MQTP_MODEL_INVENTORY.md:74` (belge): | SM31 | Deflated Sharpe Ratio | bar | validate | 1 | VAL-004 |
- `MQTP_MODEL_INVENTORY.md:75` (belge): | SM32 | Probability of Backtest Overfitting | çevrimdışı | validate | 2 | VAL-004 |

## VAL-005 — Monte Carlo, Block Bootstrap ve güven aralıkları.  ·  durum: Planlandı
- `RES-006` (kayıt (result)): need_target (lead_lag->STAT-002, regime->REG-001, calibration->PROB-002, risk_simulation->VAL-005).
- `MQTP_MODEL_FAMILIES.md:23` (belge): | risk_simulation | SM25, SM26 | need_target | hedef gerekli | Monte Carlo (sermaye yolu) ve blok bootstrap (ortalama GA): farklı soru; backtest/proof.py kopyaları (AUD-005 T3) VAL-004/005'te -> VAL-005 |
- `MQTP_MODEL_FAMILIES.md:61` (belge): | SM26 | Block Bootstrap | HIGH | — | VAL-005 |
- `MQTP_MODEL_INVENTORY.md:69` (belge): | SM26 | Block Bootstrap | bar | — | 1 | VAL-005 |

## VOL-002 — ATR, EWMA, GARCH, EGARCH, GJR-GARCH karşılaştırması.  ·  durum: Planlandı
- `RES-004` (kayıt (açık)): orchestrator/stat_shadow.vol_scaled_size_suggestion kullanılmıyor; anlık/hedef oynaklık karar kaydında yok. Boyut gölge politikası olarak bağlanmalı (Ctx.model üzerinden SM13/SM14/SM27).
- `MQTP_MODEL_FAMILIES.md:47` (belge): | SM13 | Historical Volatility | LOW | — | VOL-002 |
- `MQTP_MODEL_FAMILIES.md:48` (belge): | SM14 | EWMA Volatility | LOW | — | VOL-002 |
- `MQTP_MODEL_FAMILIES.md:49` (belge): | SM27 | GARCH Volatility | HIGH | — | VOL-002 |
- `MQTP_MODEL_INVENTORY.md:56` (belge): | SM13 | Historical Volatility | bar | — | 4 | VOL-002 |
- `MQTP_MODEL_INVENTORY.md:57` (belge): | SM14 | EWMA Volatility | bar | — | 1 | VOL-002 |
- `MQTP_MODEL_INVENTORY.md:70` (belge): | SM27 | GARCH Volatility | bar | — | 2 | VOL-002 |

## REG-001 — Mevcut HMM’nin matematiksel ve ekonomik performansı.  ·  durum: Planlandı
- `RES-006` (kayıt (result)): need_target (lead_lag->STAT-002, regime->REG-001, calibration->PROB-002, risk_simulation->VAL-005).
- `MQTP_MODEL_FAMILIES.md:19` (belge): | regime | SM18, SM28 | need_target | hedef gerekli | kural tabanlı rejim (etiket) ve HMM (gizli durum olasılığı): çıktılar aynı türde değil; rejimin faydası strateji sonucuyla ölçülür -> REG-001 |
- `MQTP_MODEL_FAMILIES.md:52` (belge): | SM18 | Market Regime Detection | MEDIUM | backtest/proof.py | REG-001 |
- `MQTP_MODEL_FAMILIES.md:53` (belge): | SM28 | Hidden Markov Model | HIGH | — | REG-001 |
- `MQTP_MODEL_INVENTORY.md:61` (belge): | SM18 | Market Regime Detection | bar | proof | 2 | REG-001 |
- `MQTP_MODEL_INVENTORY.md:71` (belge): | SM28 | Hidden Markov Model | bar | — | 1 | REG-001 |

## REG-002 — HMM, GMM, Markov Switching ve kural tabanlı modeller.  ·  durum: Planlandı
- `MQTP_MODEL_FAMILIES.md:37` (belge): | SM06 | Regression Slope & R² | LOW | strategy_agent/suite/optfilters.py | REG-002 |
- `MQTP_MODEL_INVENTORY.md:49` (belge): | SM06 | Regression Slope & R² | bar | optfilters | 1 | REG-002 |

## PROB-001 — Sinyal, piyasa koşulu ve işlem sonucunun standardizasyonu.  ·  durum: Planlandı
- `MQTP_MODEL_FAMILIES.md:54` (belge): | SM19 | Conditional Probability | LOW | — | PROB-001 |
- `MQTP_MODEL_INVENTORY.md:62` (belge): | SM19 | Conditional Probability | bar | — | 1 | PROB-001 |

## PROB-002 — Logistic ve Isotonic Calibration karşılaştırması.  ·  durum: Planlandı
- `RES-006` (kayıt (açık)): SM22/SM23 eşli karşılaştırma için test dönemindeki gözlem başı olasılık tahminleri gerekir (bugün yalnız toplu Brier dönüyor); hedef: işlem sonucu etiketi.
- `MQTP_MODEL_FAMILIES.md:21` (belge): | calibration | SM22, SM23 | need_target | hedef gerekli | lojistik ve izotonik kalibrasyon; hedef işlem sonucu (kâr/zarar) etiketi; SM23 zaten lojistikle test Brier karşılaştırması verir -> PROB-002 |
- `MQTP_MODEL_FAMILIES.md:57` (belge): | SM22 | Logistic Probability Calibration | LOW | — | PROB-002 |
- `MQTP_MODEL_FAMILIES.md:58` (belge): | SM23 | Isotonic Probability Calibration | LOW | — | PROB-002 |
- `MQTP_MODEL_INVENTORY.md:65` (belge): | SM22 | Logistic Probability Calibration | bar | — | 1 | PROB-002 |
- `MQTP_MODEL_INVENTORY.md:66` (belge): | SM23 | Isotonic Probability Calibration | bar | — | 1 | PROB-002 |

## PROB-005 — Bayesian Probability ve belirsizlik aralıkları.  ·  durum: Planlandı
- `RES-004` (kayıt (açık)): orchestrator/stat_shadow.composite_shadow + conditional_performance kullanılmıyor; koşullu geçmiş performans girdisi karar kaydında yok. Gölge politika olarak bağlanacaksa geçmiş işlem defterinden koşul (strateji x rejim x yön) serisi gerekir.
- `MQTP_MODEL_FAMILIES.md:55` (belge): | SM20 | Bayesian Shrinkage | LOW | coordinator/scoring.py, orchestrator/stat_shadow.py | PROB-005 |
- `MQTP_MODEL_FAMILIES.md:56` (belge): | SM21 | Confidence Interval Estimation | LOW | coordinator/scoring.py, orchestrator/stat_shadow.py | PROB-005 |
- `MQTP_MODEL_INVENTORY.md:63` (belge): | SM20 | Bayesian Shrinkage | bar | scoring, stat_shadow | 1 | PROB-005 |
- `MQTP_MODEL_INVENTORY.md:64` (belge): | SM21 | Confidence Interval Estimation | bar | scoring, stat_shadow | 1 | PROB-005 |

## RISK-001 — Ledoit-Wolf, EWMA ve klasik kovaryans.  ·  durum: Planlandı
- `MQTP_MODEL_FAMILIES.md:50` (belge): | SM15 | Covariance Matrix | MEDIUM | — | RISK-001 |
- `MQTP_MODEL_FAMILIES.md:51` (belge): | SM16 | Ledoit-Wolf Covariance | MEDIUM | orchestrator/stat_shadow.py | RISK-001 |
- `MQTP_MODEL_INVENTORY.md:58` (belge): | SM15 | Covariance Matrix | bar | — | 1 | RISK-001 |
- `MQTP_MODEL_INVENTORY.md:59` (belge): | SM16 | Ledoit-Wolf Covariance | bar | stat_shadow | 2 | RISK-001 |

## RISK-002 — Dinamik korelasyon, kümeler ve yoğunlaşma riski.  ·  durum: Planlandı
- `RES-004` (kayıt (açık)): orchestrator/stat_shadow.portfolio_stats (Ledoit-Wolf + risk katkısı) kullanılmıyor; sembol getiri serileri karar kaydında yok. Risk gölge politikası olarak bağlanmalı (Ctx.model üzerinden SM16/SM35).
- `MQTP_MODEL_FAMILIES.md:39` (belge): | SM07 | Pearson Correlation | LOW | — | RISK-002 |
- `MQTP_MODEL_FAMILIES.md:66` (belge): | SM35 | Portfolio Risk Contribution | LOW | orchestrator/stat_shadow.py | RISK-002 |
- `MQTP_MODEL_INVENTORY.md:50` (belge): | SM07 | Pearson Correlation | bar | — | 1 | RISK-002 |
- `MQTP_MODEL_INVENTORY.md:78` (belge): | SM35 | Portfolio Risk Contribution | bar | stat_shadow | 1 | RISK-002 |

## RISK-004 — Monte Carlo ve Block Bootstrap sermaye riski.  ·  durum: Planlandı
- `MQTP_MODEL_FAMILIES.md:60` (belge): | SM25 | Monte Carlo Risk Simulation | HIGH | — | RISK-004 |
- `MQTP_MODEL_INVENTORY.md:68` (belge): | SM25 | Monte Carlo Risk Simulation | çevrimdışı | — | 1 | RISK-004 |

## RISK-005 — Fractional Kelly, risk bütçesi ve toplam pozisyon limitleri.  ·  durum: Planlandı
- `AUD-005` (kayıt (result)): risk reddi mekanizması DATA-001/RISK-005;
- `DATA-001` (kayıt (result)): T13 kural değişikliği RISK-005'te (kanıtla).
- `MQTP_AUD005_REFERANS.md:67` (belge): | T13 | Tek bayat fiyat tüm girişleri durduruyor (`ACCOUNT_STATE_UNKNOWN`) — 7 günde 2 red, düşük öncelik | AUD-005 | DATA-001 (BTC/ETH hataları) + RISK-005 |
- `MQTP_AUD005_REFERANS.md:68` (belge): | T14 | Toplam risk %1 / işlem %0,25 → `max_positions: 20` fiilen 4 | AUD-005 | RISK-005 (kullanıcıyla) |
- `MQTP_AUD005_REFERANS.md:70` (belge): | T16 | Azaltılmış risk bütçesi asgari miktarın altında: 7 günde 186 sinyal emre dönüşemedi | AUD-005 DB | RISK-005 |
- `MQTP_AUD005_REFERANS.md:82` (belge): altında kalıyor → sinyal var, emir açılamıyor. → RISK-005 (risk bütçesi / asgari miktar).
- `MQTP_AUD005_REFERANS.md:83` (belge): - `TOTAL_RISK_LIMIT` 115 red + 394 küçültme: %1 toplam risk sınırı dolu. → RISK-005.

## RISK-006 — BTC/ETH beta, funding, liquidation distance ve stres.  ·  durum: Planlandı
- `MQTP_MODEL_FAMILIES.md:38` (belge): | SM17 | BTC Beta | LOW | — | RISK-006 |
- `MQTP_MODEL_INVENTORY.md:60` (belge): | SM17 | BTC Beta | bar | — | 1 | RISK-006 |

## RISK-007 — CUSUM, drawdown, drift ve otomatik risk azaltma.  ·  durum: Planlandı
- `MQTP_MODEL_FAMILIES.md:64` (belge): | SM33 | CUSUM / Change Point Detection | LOW | — | RISK-007 |
- `MQTP_MODEL_INVENTORY.md:76` (belge): | SM33 | CUSUM / Change Point Detection | bar | — | 1 | RISK-007 |

## ALPHA-004 — Standardizasyon, winsorization, neutralization ve korelasyon.  ·  durum: Planlandı
- `MQTP_MODEL_FAMILIES.md:32` (belge): | SM01 | Rolling Mean & Standard Deviation | LOW | — | ALPHA-004 |
- `MQTP_MODEL_FAMILIES.md:34` (belge): | SM03 | Robust Z-score & MAD | LOW | — | ALPHA-004 |
- `MQTP_MODEL_FAMILIES.md:35` (belge): | SM04 | Percentile Analysis | LOW | — | ALPHA-004 |
- `MQTP_MODEL_INVENTORY.md:44` (belge): | SM01 | Rolling Mean & Standard Deviation | bar | — | 1 | ALPHA-004 |
- `MQTP_MODEL_INVENTORY.md:46` (belge): | SM03 | Robust Z-score & MAD | bar | — | 1 | ALPHA-004 |
- `MQTP_MODEL_INVENTORY.md:47` (belge): | SM04 | Percentile Analysis | bar | — | 1 | ALPHA-004 |

## ALPHA-005 — IC, Rank IC, ICIR, decay, turnover.  ·  durum: Planlandı
- `MQTP_MODEL_FAMILIES.md:40` (belge): | SM08 | Spearman Correlation | LOW | — | ALPHA-005 |
- `MQTP_MODEL_INVENTORY.md:51` (belge): | SM08 | Spearman Correlation | bar | — | 1 | ALPHA-005 |

## ALPHA-007 — Multi-Factor Alpha Score ve SM24 karşılaştırması.  ·  durum: Planlandı
- `MQTP_MODEL_FAMILIES.md:59` (belge): | SM24 | Cross-Sectional Ranking | LOW | strategy_agent/suite/s17_19.py | ALPHA-007 |
- `MQTP_MODEL_INVENTORY.md:67` (belge): | SM24 | Cross-Sectional Ranking | bar | s17_19 | 1 | ALPHA-007 |

## STAT-001 — S17 ve S19 matematiksel ve ekonomik denetimi.  ·  durum: Planlandı
- `MQTP_MODEL_FAMILIES.md:33` (belge): | SM02 | Standard Z-score | LOW | strategy_agent/suite/optfilters.py, strategy_agent/suite/s17_19.py | STAT-001 |
- `MQTP_MODEL_FAMILIES.md:44` (belge): | SM10 | Engle-Granger Cointegration | MEDIUM | strategy_agent/suite/pairs_s17.py, strategy_agent/suite/s17_19.py | STAT-001 |
- `MQTP_MODEL_INVENTORY.md:45` (belge): | SM02 | Standard Z-score | bar | optfilters, s17_19 | 1 | STAT-001 |
- `MQTP_MODEL_INVENTORY.md:53` (belge): | SM10 | Engle-Granger Cointegration | bar | pairs_s17, s17_19 | 2 | STAT-001 |

## STAT-002 — Engle-Granger, Johansen, ADF, KPSS, half-life ile çift seçimi.  ·  durum: Planlandı
- `RES-006` (kayıt (result)): need_target (lead_lag->STAT-002, regime->REG-001, calibration->PROB-002, risk_simulation->VAL-005).
- `MQTP_MODEL_FAMILIES.md:15` (belge): | lead_lag | SM09, SM29, SM30 | need_target | hedef gerekli | çapraz korelasyon, VAR, Granger: öncü-gecikmeli ilişki; değerlendirme hedefi S11 araştırmasında -> STAT-002 |
- `MQTP_MODEL_FAMILIES.md:41` (belge): | SM09 | Cross-Correlation & Lead-Lag | MEDIUM | — | STAT-002 |
- `MQTP_MODEL_FAMILIES.md:42` (belge): | SM29 | VAR | HIGH | — | STAT-002 |
- `MQTP_MODEL_FAMILIES.md:43` (belge): | SM30 | Granger Causality | MEDIUM | — | STAT-002 |
- `MQTP_MODEL_FAMILIES.md:45` (belge): | SM11 | ADF Stationarity Test | LOW | — | STAT-002 |
- `MQTP_MODEL_FAMILIES.md:46` (belge): | SM12 | AR(1) & Half-life | LOW | strategy_agent/suite/pairs_s17.py | STAT-002 |
- `MQTP_MODEL_INVENTORY.md:52` (belge): | SM09 | Cross-Correlation & Lead-Lag | bar | — | 1 | STAT-002 |
- `MQTP_MODEL_INVENTORY.md:54` (belge): | SM11 | ADF Stationarity Test | bar | — | 1 | STAT-002 |
- `MQTP_MODEL_INVENTORY.md:55` (belge): | SM12 | AR(1) & Half-life | bar | pairs_s17 | 1 | STAT-002 |
- `MQTP_MODEL_INVENTORY.md:72` (belge): | SM29 | VAR | çevrimdışı | — | 1 | STAT-002 |
- `MQTP_MODEL_INVENTORY.md:73` (belge): | SM30 | Granger Causality | çevrimdışı | — | 1 | STAT-002 |

## STAT-003 — Kalman Filter ve Rolling OLS ile dinamik hedge ratio.  ·  durum: Planlandı
- `MQTP_MODEL_FAMILIES.md:36` (belge): | SM05 | OLS Rolling Regression | LOW | — | STAT-003 |
- `MQTP_MODEL_INVENTORY.md:48` (belge): | SM05 | OLS Rolling Regression | bar | — | 1 | STAT-003 |

## ORCH-001 — Mevcut ve Quant orkestratör karşılaştırması.  ·  durum: Planlandı
- `AUD-003` (kayıt (result)): (2) iki ayrı puan sistemi (sinyal puanı + koordinatör strateji puanı) -> ORCH-001;
- `RES-004` (kayıt (açık)): coordinator/scoring SM20/SM21'i (beta_binomial_shrink, wilson_interval) doğrudan çağırıyor - canlı karar yolunda; StatEngine sözleşmesine/çalıştırma kaydına geçişi canlı kodu değiştirir -> kullanıcı onayıyla.
- `MQTP_AUD005_REFERANS.md:60` (belge): | T6 | İki ayrı puan sistemi (sinyal puanı + koordinatör puanı) | AUD-003 | ORCH-001 |
- `MQTP_AUD005_REFERANS.md:61` (belge): | T7 | LEGACY motor kalıntısı (`strategy_agent/strategies.py`, config s1/s2/s4) SUITE10 temel sınıfıyla bağlı | AUD-003 | ORCH-001 öncesi temizlik |

## ORCH-002 — Teknik sinyal, faktör, rejim, olasılık, EV, haber, likidite birleştirme.  ·  durum: Planlandı
- `AUD-003` (kayıt (result)): Bulgular: (1) S06, S11, S17–S21 signal_score rejim ailesinde yok -> rejim uyumu hep 50 (GELİŞTİR, ORCH-002);
- `MQTP_AUD005_REFERANS.md:59` (belge): | T5 | 7 strateji sinyal puanı rejim ailesinde yok (rejim uyumu hep 50) | AUD-003 | ORCH-002 |

## ORCH-006 — Karar açıklaması, veto, model katkısı ve fallback.  ·  durum: Planlandı
- `RES-004` (kayıt (açık)): decision_snapshot.statistics.model_versions / model_config_hashes canlıda boş: bugün karar yolunda model yok, boş olması doğru. Bir model karara girdiğinde (karar modu) bu alanlar code_hash + config_hash ile doldurulmalı (RES-002).

## INFRA-001 — Yerel sunucu ve GitHub görev dağılımı.  ·  durum: Planlandı
- `AUD-004` (kayıt (result)): Rapor: MQTP_AUD004_OLCUM.md (mevcut ölçümler, eksikler hedef görev kodlarıyla: INFRA-005, DATA-006, DATA-012/DATA-001, INFRA-002, INFRA-001, DATA-003).
- `MQTP_AUD004_OLCUM.md:25` (belge): | Backtest / optimizer koşu süresi ve tepe RAM'i | Laptopu çökerten Otomatik Backtest; neyin bulutta koşacağı | `INFRA-001` |

## INFRA-002 — NumPy, Numba, Polars, multiprocessing, async benchmark.  ·  durum: Planlandı
- `AUD-004` (kayıt (result)): Rapor: MQTP_AUD004_OLCUM.md (mevcut ölçümler, eksikler hedef görev kodlarıyla: INFRA-005, DATA-006, DATA-012/DATA-001, INFRA-002, INFRA-001, DATA-003).
- `MQTP_AUD004_OLCUM.md:24` (belge): | Strateji başına / istatistik modeli başına hesap süresi kırılımı | Hangi strateji/model CPU yiyor; INFRA-002 hızlandırma önceliği | `INFRA-002` |
- `MQTP_AUD004_OLCUM.md:33` (belge): - Motorun ayrı sürece bölünmesi yapılmadı (`engine.syms` 13 modülde 75 noktada okunuyor) → DATA-011 / INFRA-002 adayı.
- `MQTP_AUD004_OLCUM.md:90` (belge): `strategy.on_news` (93 ms/çağrı). → `INFRA-002`, `DATA-011`.
- `MQTP_AUD005_REFERANS.md:45` (belge): ## 4. RAM planı → `INFRA-005`, `INFRA-002` (güncellendi 08.12: hedef masaüstü PC)
- `MQTP_AUD005_REFERANS.md:64` (belge): | T10 | `strategy.on_news` 93 ms/çağrı; BTC/ETH bookTicker duvar saatinin %17,6'sı | AUD-004 | INFRA-002 |
- `MQTP_AUD005_REFERANS.md:65` (belge): | T11 | `/api/strategies` 1,1 sn | AUD-004 | INFRA-002 |
- `MQTP_DONANIM.md:51` (belge): | RAM %90, sayfa dosyasına taşma, tam GC 610 ms (T9) | 32 GB, canlı bütçe ≤ 4 GB → taşma beklenmez; GC ~200 ms'ye inmeli (30.11 değeri). GC süresi nesne sayısıyla da büyür → hâlâ izlenir | RAM azaltma artık "birinci iş" **değil**; INFRA-00…
- `MQTP_DONANIM.md:53` (belge): | Ana döngü tepe %100, ort. %55–65; bookTicker BTC/ETH %17,6; `on_news` 93 ms (T10) | i7-14700F P çekirdeği laptoptan belirgin hızlı (Zen 2 → Raptor Cove, 5,4 GHz) → yük düşer, ama kod maliyeti aynı | INFRA-002 kalır (öncelik orta); **taşı…
- `MQTP_DONANIM.md:59` (belge): | Hibrit çekirdek (P/E): canlı ana döngü E çekirdeğine düşerse gecikme artar | Yeni donanımla geldi | Ağır işçiler `BELOW_NORMAL` (Windows zaten ağır işi E çekirdeğe yöneltir); canlı süreç yüksek öncelik. Taşınınca p95 gecikme ölçülür (INF…

## INFRA-004 — GitHub Actions CI/CD, test, dependency pinning, model artifact.  ·  durum: Geliştiriliyor
- `MQTP_AUD004_OLCUM.md:102` (belge): - CI Windows Python 3.15, laptop 3.12.10 → CI'ya 3.12 eklenmeli (`INFRA-004`).

## INFRA-005 — Watchdog, secrets, yedekleme, rollback, kaynak limitleri ve kesinti.  ·  durum: Planlandı
- `AUD-004` (kayıt (result)): Rapor: MQTP_AUD004_OLCUM.md (mevcut ölçümler, eksikler hedef görev kodlarıyla: INFRA-005, DATA-006, DATA-012/DATA-001, INFRA-002, INFRA-001, DATA-003).
- `AUD-005` (kayıt (result)): RAM planı INFRA-005/002;
- `DATA-001` (kayıt (result)): Karar: kök neden RAM -> INFRA-005/002 öncelik;
- `MQTP_AUD004_OLCUM.md:21` (belge): | Süreç RAM'i (working set), makine RAM'i | 8 GB laptop; GARCH/HMM/ML yükü buna göre yerel/bulut ayrılacak | **Şimdi:** `tools/aud004_probe.py` (dışarıdan ölçer) · kalıcı panel → `INFRA-005` |
- `MQTP_AUD005_REFERANS.md:45` (belge): ## 4. RAM planı → `INFRA-005`, `INFRA-002` (güncellendi 08.12: hedef masaüstü PC)
- `MQTP_AUD005_REFERANS.md:63` (belge): | T9 | RAM %90, GC 610 ms, döngü tepe %100 (laptop; hedef PC'de yeniden ölçülecek) | AUD-004 | INFRA-005/002 |
- `MQTP_AUD005_REFERANS.md:74` (belge): | T20 | İki bot aynı makinede: port ve zamanlanmış iş çakışma tablosu yok | DONANIM | INFRA-005 |
- `MQTP_DONANIM.md:51` (belge): | RAM %90, sayfa dosyasına taşma, tam GC 610 ms (T9) | 32 GB, canlı bütçe ≤ 4 GB → taşma beklenmez; GC ~200 ms'ye inmeli (30.11 değeri). GC süresi nesne sayısıyla da büyür → hâlâ izlenir | RAM azaltma artık "birinci iş" **değil**; INFRA-00…
- `MQTP_DONANIM.md:55` (belge): | `backtest_workers: "auto"` = çekirdek−1 (hedef PC'de 27) | Kural 1 ile çelişir (iki bot + günlük kullanım) | **Düzeltildi:** `auto` en çok 4 (`AUTO_WORKER_CAP`); elle sayı korunur. 28 iş parçacığı limiti gevşetebilir ama **ölçmeden artır…
- `MQTP_DONANIM.md:58` (belge): | `aud004_probe` python süreçlerini ayıramıyordu (PID 20096/22988 belirsiz) | İki bot aynı makinede → ayrım şart | **Düzeltildi:** probe 1.1 python.exe yolunu yazar; her bot kendi venv'inde çalışmalı (INFRA-005) |
- `MQTP_DONANIM.md:60` (belge): | Port 8787, bulut senk. 01:17 UTC, günlük rapor/e-posta saatleri | Hisse botuyla çakışmamalı (kural 5) | INFRA-005: iki botun port + zamanlanmış iş tablosu |

## REP-002 — Champion–Challenger, equity curve, risk ve ekonomik fayda.  ·  durum: Planlandı
- `RES-008` (kayıt (açık)): A/B'yi gerçek veriyle arayüzden başlatma (RES-005 devri): BacktestService.load_for_optimizer + validate_params(overrides) ile kol başına ayar, optimizer_service gibi ayrı süreç/arka plan işi (canlıyla yarışmaz; uzun deneyler bulutta), sonuç data/research/ab/ab_*.jsonl (research.ab.record) -> panel zaten okuyor; kolların özsermaye eğrileri grafiği.

## LIVE-001 — Champion ve risk parametrelerini sabitleme.  ·  durum: Planlandı
- `RES-007` (kayıt (açık)): tuner sürümleri (strategy_params) lifecycle kaydına otomatik bağlanmıyor; şampiyon sabitlenirken tuner PENDING/APPROVED = lifecycle PROMOTION_PENDING/APPROVED eşlenmeli (tek doğrulanmamış değişiklik kuralı tuner'a da uygulanmalı).

## LIVE-002 — Tarihsel replay, gölge mod ve alternatif portföy simülasyonu.  ·  durum: Planlandı
- `RES-004` (kayıt (açık)): Gölge değerlendirmede reddedilen / alınmayan sinyallerin karşı-olgusal sonucu yok (yalnız alınan işlemler eşleniyor; 'daha çok al' türü politikalar ölçülemiyor). Mum yolundan stop/hedef replay simülasyonu ile tamamlanmalı (RES-005 A/B ile aynı altyapı).

## LIVE-004 — Açık onayla sınırlı sermaye ve yetkide Canary.  ·  durum: Planlandı
- `RES-007` (kayıt (açık)): lifecycle validate_live canlı kanıt referansı ister (evidence.ref): canary raporu kimliği burada üretilmeli.

## LIVE-005 — Sürekli performans, risk, emir takibi, kill switch, rollback.  ·  durum: Planlandı
- `RES-007` (kayıt (açık)): Canlı strateji parametresi geri alma: tuner.approve canlı ayarı yazıyor ama geri alma yok. Kaynak strategy_settings_history.jsonl (hash zincirli, ayar anlık görüntülü). Lifecycle 'rollback' kaydı ile birlikte, kullanıcı onayıyla. Canlı kodu değiştirir.
