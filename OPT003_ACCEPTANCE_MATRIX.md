# OPT-003.1 kabul matrisi (Bölüm T, 45 kriter)

Tarih: 05.12.2026 · Sürüm: memobot 2026-12-05 (OPT-003.1) · Tam test: 745 geçti, 1 atlandı, 0 başarısız

**Durum anahtarı:**
- **COMPLETED**: kod ve test tamam.
- **IMPLEMENTED**: kod ve test var, ancak runtime kanıtı restart bekliyor.
- **PARTIAL**: bir kısmı yapıldı.
- **NOT_CONNECTED**: hesap doğru ve testli, ama karar ya da emir yoluna bağlı değil.
- **NOT_IMPLEMENTED**: yapılmadı.
- **BLOCKED**: kural ya da veri nedeniyle yapılamıyor.
- **NOT_VERIFIED**: OPT-003'te yapıldı, bu pakette yeniden doğrulanmadı.

**Runtime kanıtı hakkında:** Bot 05.12.2026 11:33'te kullanıcının onayıyla yeni kodla yeniden başlatıldı. "Runtime" sütunu artık çalışan sürecin GET okumalarını gösteriyor. Hiçbir emir gönderilmedi; Demo grup emir testi hâlâ bekliyor (bkz. kriter 7).

**Eksikler paketi (05.12.2026):** Kullanıcının bildirdiği dört eksik tamamlandı: (1) S17/S19 gerçek Binance Demo adaptörüne bağlandı, (2) yeni trailing yöntemleri ve kısmi TP emir yoluna bağlandı, (3) S17/S19 çok sembollü backtest yazıldı ve koştu, (4) giriş korumaları kaydedildi ve çalışma anında uygulanıyor.

**Backtest sonucu dürüst biçimde olumsuz:** S17 net −142,65 USDT (avg_r −0,867), S19 net −3101,91 USDT (PF 0,80). İkisi de ekonomik olarak doğrulanmadı ve KAPALI kalmalı.

**Ekonomik doğrulama:** Hiçbir yeni strateji veya model için ekonomik doğrulama yapılmadı (NOT_EVALUATED). Spec gereği bu durum teknik başarısızlık sayılmıyor.

| # | Kriter | Durum | Uygulama dosyaları | Test kanıtı | Runtime kanıtı | Kalan sınırlılık |
|---|---|---|---|---|---|---|
| 1 | 19 strateji kayıtlı | COMPLETED | strategy_agent/suite/strategies.py, s17_19.py | test_opt003_s17_19 | UI strateji listesi (OPT-003) | — |
| 2 | S01–S16 silinmedi/askıya alınmadı | COMPLETED | — (dokunulmadı) | mevcut strateji testleri geçiyor | Durumlar değiştirilmedi | — |
| 3 | S17 algoritmaya uygun | IMPLEMENTED | suite/pairs_s17.py, backtest/multileg_bt.py | test_opt0031_s17 (14), test_opt0031_multileg_backtest | Strateji KAPALI; `/api/multileg` motor bağlı | Backtest 180 gün/40 sembol: net −142,65 USDT, PF 0,228 → ekonomik doğrulama YOK, kapalı kalmalı |
| 4 | S18 algoritmaya uygun | IMPLEMENTED | suite/s17_19.py (S18) | test_opt0031_s18 (8) | yok (kapalı) | Backtest/OOS yok |
| 5 | S19 algoritmaya uygun | IMPLEMENTED | suite/xs_s19.py, backtest/multileg_bt.py | test_opt0031_s19 (9), test_opt0031_multileg_backtest | Strateji KAPALI; `/api/multileg` motor bağlı | Backtest: 828 işlem, net −3101,91 USDT, PF 0,80 → ekonomik doğrulama YOK, kapalı kalmalı |
| 6 | Yeni stratejiler ajanlarla bütünleşik | PARTIAL | s17_19.py, chart_spec.py | test_opt003_s17_19 | — | S18 tek bacaklı akışa uyumlu; S17/S19 `available=False` (NOT_CONNECTED) |
| 7 | Multi-leg execution tamamlandı | IMPLEMENTED | group_engine.py, multileg.py, **binance_link/group_adapter.py**, testnet_exec.py (group_engine/_do_group/group_recover), data_agent/main.py (`_attach_group_engine`) | test_opt0031_group_engine (19), **test_opt0031_group_adapter (8)** | `/api/multileg`: `attached: true`, `executor_attached: true`, kapı KAPALI | Gerçek adaptör bağlı ama Demo'da **henüz emir gönderilmedi**: 05.12 günlük koruma engeli aktif olduğu için grup girişi reddediliyor; test kullanıcının kararını bekliyor |
| 8 | Grup risk rezervasyonu | IMPLEMENTED | group_engine.py, main.py (limitler Risk Yöneticisi ile kesişiyor) | test_08 (thread yarışı), test_09, test_10 | `/api/multileg` rezervasyon defteri boş (grup yok) | Limitler asla gevşetilmiyor (`min(...)`); gerçek rezervasyon Demo testiyle görülecek |
| 9 | Grup kurtarma | IMPLEMENTED | group_engine.py, testnet_exec.group_recover | test_03, 04, 05, 07, 12, 14 | Başlangıçta koştu: `blocked_new_entries: false` | Günlük boşken borsa hiç okunmuyor (başlangıç yanlış kilidi düzeltildi) |
| 10 | Restart recovery doğrulandı | PARTIAL | group_engine.py, testnet_exec.py | test_13 (grup) | **Gerçek restart yapıldı** (05.12 11:33); grup kurtarması ve pozisyon mutabakatı hatasız koştu | Tek bacak 12 adımlı kurtarma senaryo testi hâlâ yok |
| 11 | Koruyucu emir güvenliği | PARTIAL | binance_link/testnet_exec.py | test_opt0031_entry_safety (8) | 2 PROTECTION_FAILED (WLFI, XRP) geçmiş kayıtta | Girişten önce stop BLOCKED (Demo testi gerekir); A4 yeniden test edilmedi |
| 12 | Koruma gecikmesi ölçümleri doğru | IMPLEMENTED | protection_metrics.py, tools/protection_audit.py | test_opt003_protection | 332 işlem: medyan 4165 ms, P95 4519 ms | Tümü ACCEPTED_LEGACY; yeni zaman çizelgesi restart sonrası |
| 13 | Günlük stop koruması persistence | COMPLETED | risk_agent/guards.py, **data/entry_guards.json** | test_opt003_guards, **test_opt0031_guards_enforced (3)** | `enabled: true`, `enforced: true`, kaynak `data/entry_guards.json`; 05.12: 11 stop / sınır 8 → `daily_block: true`, yeni giriş durdu | Sınırı değiştirmek kullanıcıya ait; kod sınırı kendi başına gevşetmiyor |
| 14 | Günlük ve ardışık sayaçlar ayrı | IMPLEMENTED | guards.py | test_opt003_guards (consecutive) | `stops_today: 11`, `stops_today_by_scope` ayrı; ardışık kapsam SYMBOL, günlük kapsam GLOBAL | Ardışık blok 05.12'de tetiklenmedi (sembol bazlı 3 arka arkaya yok) |
| 15 | Sembol risk koruması | PARTIAL | guards.py | test_symbol_daily_loss_has_its_own_switch | `symbol_daily_loss_enabled: false` (kullanıcı limit girmemiş) | Kural kodda ve testli; kendi anahtarı kullanıcı kararıyla kapalı, biz açmıyoruz |
| 16 | Kârsız sembol recovery | IMPLEMENTED | guards.py | test_low_profit_needs_minimum_sample_and_never_blocks_forever | Korumalar AÇIK: `low_profit_lookback: 6`, `low_profit_block_h: 12` artık uygulanıyor | Eşikler 0 olduğu için pratikte yalnızca örneklem şartı çalışıyor; eşik girmek kullanıcıya ait |
| 17 | Chandelier trailing | COMPLETED | risk_agent/trail_methods.py, **trailing.py (`_bar_method`, BAR_METHODS)** | test_chandelier_and_never_loosen, test_bar_methods_in_the_common_rule_only_tighten | `/api/trailing` `methods` listesinde seçilebilir | Veri yetersizse aday üretilmez (uydurma volatilite yok); canlı dolum örneği henüz yok |
| 18 | Swing structure trailing | COMPLETED | trail_methods.py, trailing.py | test_swing_pivot_needs_closed_right_bars | `/api/trailing` `methods` | Sağ taraf mumları kapanmadan pivot kabul edilmiyor |
| 19 | İstatistiksel volatilite trailing | COMPLETED | trail_methods.py, trailing.py | test_statistical_volatility_and_no_fake_vol | `/api/trailing` `methods` | En az 30 log getiri gerekiyor; yoksa aday yok |
| 20 | Partial TP yürütmesi | IMPLEMENTED | trail_methods.py (plan/confirm), **orchestrator/orchestrator.py (`_partial_tp`)**, **testnet_exec.py (`_do_partial`)**, execution_agent/demo.py | test_partial_tp_idempotent_min_rules_and_confirmation, **test_opt0031_partial_tp_wiring (2)** | Varsayılan KAPALI (`partial_tp_enabled: false`) | Emir yolu bağlı ama Demo'da henüz bir kısmi kapanış gerçekleşmedi; dolum onaylanmadan asla FILLED işaretlenmiyor |
| 21 | Yeni trailing ayarları UI'dan | COMPLETED | ui/index.html (`tsAdv`, `TSX_DEF`), memobot/trailing_api.py | — (arayüz) | `/api/trailing` artık `methods`, `ext_fields`, `ext_defaults` yayınlıyor | Arayüz testi yok (el ile doğrulandı) |
| 22 | Mevcut strateji filtreleri | PARTIAL | suite/optfilters.py (1.1.0) | test_opt0031_filters (4) | Hepsi kapalı | Likidite filtresi ve J6 setup etiketleme yok |
| 23 | S11 model tabanlı filtreler | NOT_IMPLEMENTED | — | — | — | J4 yapılmadı |
| 24 | Model registry doğru | COMPLETED | statlib/registry.py | test_opt0031_registry | GET /statlib (eski kod: 27/8) | — |
| 25 | Model sayısı tutarsızlığı giderildi | COMPLETED | registry.counts() | test_counts_are_derived... | — | OPT-003 raporu 26/9 diyordu, gerçek 27/8 idi; artık 35/35, sayılar koddan |
| 26 | Eksik modeller geliştirildi | COMPLETED | statlib/core2.py | test_opt0031_models (9) | — | 8 model NumPy ile, ek bağımlılık yok |
| 27 | Matematiksel model testleri | COMPLETED | statlib/* | test_opt003_statlib, test_opt0031_models, test_opt0031_registry | — | Ekonomik doğrulama ayrı (NOT_EVALUATED) |
| 28 | Global enable/disable | COMPLETED | statlib/engine.py | test_engine_defaults_off_modes_dependencies... | — | — |
| 29 | Strateji bazlı model bağlantısı | PARTIAL | engine.py | test_decision_modes_are_refused_observe_shadow_allowed | — | Yalnızca OBSERVE/SHADOW; karar modları bilinçli olarak NOT_CONNECTED |
| 30 | Strateji özel override | COMPLETED | engine.py | test_engine_defaults_off_modes_dependencies_overrides_persistence | — | — |
| 31 | Dependency koruması | COMPLETED | engine.py `_dependency_errors` | test_required_model_cannot_be_disabled | — | — |
| 32 | Model instance yönetimi | NOT_IMPLEMENTED | — | — | — | Aynı modelin birden çok parametre seti tutulamıyor |
| 33 | Tarihsel test ekranı | IMPLEMENTED | engine.py, ui/index.html | test_profiles_and_model_test_screen | Ölçülen gecikme: SM28 83 ms en yavaş | Yeni modeller restart sonrası UI'da |
| 34 | Model performans karşılaştırması | NOT_IMPLEMENTED | — | — | — | OOS verisi yok |
| 35 | Model profilleri | COMPLETED | engine.py save/load_profile | test_profiles_and_model_test_screen | — | — |
| 36 | Persistence ve rollback | PARTIAL | engine.py | test_..._persistence | — | Rollback yalnızca kayıtlı profil yükleyerek; sürüm geçmişi yok |
| 37 | İstatistiksel bileşik skor | IMPLEMENTED | orchestrator/stat_shadow.py | test_composite_shadow_and_missing | yok | Karar akışına kayıt bağlantısı yok |
| 38 | Gölge skor kararı değiştirmiyor | COMPLETED | stat_shadow.py (`applied_to_decision: False`) | test_composite_shadow_and_missing | — | — |
| 39 | İstatistiksel risk entegrasyonu | PARTIAL | stat_shadow.py (N1–N4) | test_portfolio_stats_and_correlation_observe_only | yok | Yalnızca OBSERVE; Risk Manager'a bağlı değil |
| 40 | S17–S19 backtest motoruna bağlı | COMPLETED | **backtest/multileg_bt.py** | **test_opt0031_multileg_backtest (4)**: ileriye bakış yok, maliyet alınıyor, sonraki mum açılışında dolum, eksik mum doldurulmuyor | Koşturuldu: 180 gün, 40 sembol, 46,6 s → `data/backtests/multileg/ml-1796457600000.json` | Funding dahil değil (sıfır varsayılmadı, eksik sayıldı); spread 2 bps VARSAYIM; hayatta kalma yanlılığı; parametre araması yok |
| 41 | Historical universe backtestte | PARTIAL | backtest/multileg_bt.py, universe arşivi (OPT-003) | test_universe_archive_only_on_membership_change | S19 backtesti koştu (828 işlem) | Çok bacaklı backtest bugünün sembol listesini kullanıyor; tarihsel üyelik arşivi bu motora bağlanmadı → hayatta kalma yanlılığı |
| 42 | Günlük JSON/MD raporları güncellendi | PARTIAL | memobot/version.py | — | — | Yazılım bölümü güncel; Q yeni bölümleri eklenmedi |
| 43 | CPU/RAM ve gecikme karşılaştırması | PARTIAL | — | — | Yeni kodla ilk ölçüm: RAM 617,6 MB, 35 iş parçacığı, başlangıçtan itibaren 101,5 s CPU | OPT-003.1 öncesi aynı koşulda ölçüm alınmadığı için önce/sonra karşılaştırması yapılamıyor (tahmin yazılmadı) |
| 44 | Unit, integration, regression testleri | COMPLETED | tests/* | 746+17 test (OPT-003.1 eksikler paketinde 17 yeni test: adaptör 8, kısmi TP 2, korumalar 3, backtest 4) | Tam takımı kullanıcı kendi makinesinde koşuyor | Gerçek adaptörle Demo entegrasyon testi hâlâ yapılmadı |
| 45 | Kullanıcı ayarları, risk limitleri, Live kilidi korundu | COMPLETED | — | Varsayılan kapalı testleri | Hiç emir gönderilmedi; LIVE kilidi duruyor; `multileg.enabled` false; grup limitleri Risk Yöneticisi limitleriyle `min(...)` | Giriş korumaları açıldı — bu bir sınır gevşetmesi değil, kullanıcının isteğiyle sıkılaştırma |

## Özet

Sayılar dosyadaki satırlardan sayıldı (45 kriter), el ile yazılmadı.

| Durum | Sayı | Eksikler paketi öncesi (05.12 sabah) |
|---|---|---|
| COMPLETED | 19 | 13 |
| IMPLEMENTED | 12 | 8 |
| PARTIAL | 11 | 11 |
| NOT_IMPLEMENTED | 3 | 4 |
| NOT_CONNECTED | 0 | 5 |
| NOT_VERIFIED | 0 | 3 |
| BLOCKED | 0 | 1 |

Kalan NOT_IMPLEMENTED üç madde: 23 (S11 model tabanlı filtreler / J4), 32 (model instance yönetimi), 34 (model performans karşılaştırması — OOS verisi yok).

**IMPLEMENTED ile COMPLETED farkı:** IMPLEMENTED olan maddelerde kod ve test tam, ancak gerçek Demo emriyle görülmüş bir dolum kanıtı yok (kriter 7, 8, 20 dâhil). Hiçbiri READY olarak sunulmuyor.
