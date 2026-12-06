# OPT-003.1 görev listesi (kalıcı)

Kaynak: MEMOBOT-OPT-003.1 (02.12.2026). Durumlar: PENDING · IN_PROGRESS · IMPLEMENTED · IMPLEMENTED_NOT_VALIDATED ·
PARTIAL · NOT_CONNECTED · NOT_VERIFIED · NOT_IMPLEMENTED · BLOCKED · INSUFFICIENT_SAMPLE · COMPLETED.
COMPLETED yalnızca kabul kriteri ve testi karşılanınca verilir. Her oturum sonunda bu dosya ve OPT003_PROGRESS.md güncellenir.

**Değişmez kurallar**
- Emir gönderilmez.
- LIVE kilidi kalkmaz.
- Bot süreci onaysız yeniden başlatılmaz.
- Risk limitleri gevşetilmez.
- S01–S16 durumları ve parametreleri değişmez.
- Kullanıcı ayarlarının üzerine yazılmaz.
- Yeni her şey varsayılan kapalıdır.

| ID | Ref | Açıklama | Öncelik | Bağımlılık | Kabul kriteri | Dosyalar | Testler | Durum | Kalan iş | Güncelleme |
|---|---|---|---|---|---|---|---|---|---|---|
| T-A1 | A1 | Koruma gecikmesi: 11 zaman damgası, min/ort/medyan/P95/P99/max, korumasız süre, eksik damga sayısı | P0 | — | Gerçek kayıtlardan istatistik; ilk koruma zamanı kaybolmuyor | binance_link/protection_metrics.py, tools/protection_audit.py | test_opt003_protection, test_opt0031_protection_audit | IMPLEMENTED | 332 işlem ölçüldü (medyan 4165 ms, P95 4519 ms); tümü ACCEPTED_LEGACY: yeni zaman çizelgesi alanları restart sonrası dolacak | 05.12 |
| T-A2 | A2 | Stop girişten önce: 13 senaryo, yetim stop yok, kısmi dolumda doğru miktar | P0 | — | Mock senaryo testleri | binance_link/testnet_exec.py | test_opt0031_entry_scenarios | PARTIAL | Mevcut tasarım: MARKET giriş + dolumdan hemen sonra reduce-only STOP_MARKET (yetim stop imkânsız). Girişten ÖNCE stop tasarımı Demo emir testi gerektirdiği için BLOCKED | 05.12 |
| T-A3 | A3 | PROTECTION_FAILED: tick/step/minQty/minNotional, LONG/SHORT yuvarlama, geçersiz stopta güvenli hata | P0 | — | LONG ve SHORT ayrı testler; stop risk bütçesini aşacak şekilde uzaklaştırılmıyor | testnet_exec.py | test_opt0031_rounding | IMPLEMENTED | LONG/SHORT yuvarlama, mark üstüne düşen stop, minQty/minNotional testli (test_opt0031_entry_safety) | 05.12 |
| T-A4 | A4 | Stop değiştirme güvenliği (eski koruma kaybolmaz, çift kapanış yok, zaman aşımında mutabakat) | P0 | — | Mock testler | testnet_exec.py | test_opt0031_stop_replace | NOT_VERIFIED | OPT-003 kodu; OPT-003.1 kapsamında ayrıca test yazılmadı | 05.12 |
| T-A5 | A5 | Yeniden başlatma kurtarma (12 adım) | P0 | T-C* | Mock ve kayıtlı veri testi | binance_link/*, risk_agent/* | test_opt0031_restart | PARTIAL | Grup için restart uyuşmazlık testi var (group_engine test_13); tek bacak 12 adımlı kurtarma testi yazılmadı | 05.12 |
| T-B1 | B1 | CUTOFF: 1m/5m/15m/30m/1h/4h sınırları; kapanmamış mum kullanılmıyor | P1 | — | Sınır testleri | data_agent/pipeline.py, orchestrator.py | test_opt0031_cutoff_tf | IMPLEMENTED | | 05.12 |
| T-B2 | B2 | Snapshot: kalan 2 işlemin nedeni; snapshot alanlarının tamamı (model sürümleri, rejim, beklenen maliyet) | P1 | — | Alan listesi testli; değişmezlik | orchestrator/decision_snapshot.py | test_opt0031_snapshot | IMPLEMENTED | 354/354 kapalı döngü doğrulanmış snapshot ile kurtarılabilir; ek kayıtlar restart sonrası yazılır | 05.12 |
| T-B3 | B3 | Yaşam döngüsü durumları (SIGNAL_GENERATED…UNKNOWN), sembol durumu cache yenileme, mükerrer sinyal | P1 | — | ORDER_SUBMITTED açılmış işlem sayılmıyor | binance_link/lifecycle.py | test_opt0031_lifecycle | IMPLEMENTED | | 05.12 |
| T-B4 | B4 | Muhasebe eşitliği; Demo ve Live ayrımı | P1 | — | Eşitlik testi | binance_link/ledger.py | test_opt0031_accounting | IMPLEMENTED | 404/404 eşitlik; 50 MANUAL_UNASSIGNED döngüde risk/R yok | 05.12 |
| T-C1 | C1 | PAIR/BASKET sinyal şeması | P0 | — | Şema doğrulama | execution_agent/multileg.py | test_opt0031_multileg | IMPLEMENTED | | 05.12 |
| T-C2 | C2 | Atomik grup risk rezervasyonu (slot, marjin, risk; yarış durumu yok) | P0 | T-C1 | Eşzamanlı rezervasyon testi | multileg.py | idem | IMPLEMENTED | | 05.12 |
| T-C3 | C3 | Grup durum makinesi (14 durum), kalıcı geçiş kaydı | P0 | T-C1 | Geçiş testleri, kalıcılık | multileg.py | idem | IMPLEMENTED | | 05.12 |
| T-C4 | C4 | Legging riski, kurtarma akışı (mock borsa) | P0 | T-C3 | C8 senaryoları | multileg.py | idem | IMPLEMENTED | mock borsa | 05.12 |
| T-C5 | C5 | Her bacakta katastrofik stop; bacak stopunda grup durumu | P0 | T-C4 | Testler | multileg.py | idem | IMPLEMENTED | | 05.12 |
| T-C6 | C6 | Strateji ve grup bazında pozisyon sahipliği, çakışma engeli | P0 | T-C2 | Çakışma testi | multileg.py | idem | IMPLEMENTED | | 05.12 |
| T-C7 | C7 | Grup PnL, R, MFE/MAE, orantılı kısmi TP | P0 | T-C3 | Testler | multileg.py | idem | IMPLEMENTED | | 05.12 |
| T-C8 | C8 | 16 kabul senaryosu geçmeden PAIR/BASKET yürütme açılmaz | P0 | T-C1..7 | 16 test | multileg.py | idem | IMPLEMENTED | 16 senaryo geçti; gerçek Demo adaptörü bağlandı (binance_link/group_adapter.py + 8 odaklı test), başlangıçta bağlanıyor, kapı hâlâ KAPALI (multileg.enabled=false). Demo grup emir testi günlük koruma engeli nedeniyle bekliyor | 05.12 |
| T-D | D1–D13 | S17: keşif (korelasyon ön filtresi, FDR), EG + MacKinnon, half-life, z (önceki veriden), giriş modları, hedge oranı ve hata, risk, çıkışlar, grup trailing, puan, varsayılanlar, UI | P0 | T-C* | Algoritma testleri | strategy_agent/suite/s17_19.py, s17.py | test_opt0031_s17 | IMPLEMENTED | Algoritma tam ve testli (14 test); gerçek Demo adaptörüne bağlandı; backtest koştu ve SONUÇ NEGATİF (net −142,65 USDT, PF 0,228) → strateji KAPALI kalmalı | 05.12 |
| T-E | E1–E12 | S18: standartlaştırılmış çok ufuklu getiri, rejim (histerezis), momentum/reversal (setup + teyit durumu), stop/hedef, puan, alt mod raporu | P1 | — | Algoritma testleri | s18.py | test_opt0031_s18 | IMPLEMENTED_NOT_VALIDATED | Algoritma testli (8 test); S18 kapalı; backtest/OOS yok | 05.12 |
| T-F | F1–F14 | S19: çok ufuklu vol-normalize momentum, winsor/MAD, sıralama, 3 mod, ters-vol ağırlık, rebalance, histerezis, maliyet, puan | P0 | T-C* | Algoritma testleri | s19.py | test_opt0031_s19 | IMPLEMENTED | Algoritma testli (9 test); sepet yürütme gerçek Demo adaptörüne bağlandı; backtest 828 işlem, net −3101,91 USDT, PF 0,80 → KAPALI kalmalı | 05.12 |
| T-G1 | G1 | Model sayıları registry'den otomatik | P1 | — | Rapor sayıları hesaplanıyor | statlib/registry.py | test_opt003_statlib | IMPLEMENTED | | 05.12 |
| T-G4 | G4 | Üç ayrı durum alanı: implementation / runtime health / economic validation | P1 | — | Registry alanları | statlib/* | idem | IMPLEMENTED | | 05.12 |
| T-G5 | G5 | Global OFF/ENABLED + bağlantı modları (DISABLED…RISK_ASSIST), yetenek metadatası | P1 | T-G4 | Uyumsuz mod reddi | statlib/engine.py | idem | IMPLEMENTED | Karar modları bilinçli olarak NOT_CONNECTED | 05.12 |
| T-G6 | G6 | Ortak feature cache (anahtar alanları), optfilters → statlib | P2 | — | Cache testi | statlib/engine.py | idem | NOT_VERIFIED | OPT-003 cache; OPT-003.1 kapsamında değişmedi | 05.12 |
| T-G7 | G7 | Zorunlu model kapatma koruması | P1 | T-G5 | Test | statlib/engine.py | idem | IMPLEMENTED | | 05.12 |
| T-H1..H8 | H1–H8 | SM22, SM23, SM25, SM27, SM28, SM29, SM30, SM32 | P1 | — | Matematik testleri | statlib/core2.py | test_opt0031_models | IMPLEMENTED | 8 model NumPy ile yazıldı ve simülasyonla testli | 05.12 |
| T-H9 | H9 | Mevcut modellerin referans doğrulaması (Ledoit-Wolf adlandırması dahil) | P1 | — | Bilinen değerlerle test | statlib/core.py | idem | IMPLEMENTED | SM15/SM19 elle hesapla karşılaştırıldı | 05.12 |
| T-I | I1–I13 | Model kütüphanesi UI: kart, detay, parametre, matris, instance, tarihsel test, katkı, zamanlama, kaynak, profil, audit, Telegram | P2 | T-G* | UI testleri | ui/index.html, memobot/api.py | — | PARTIAL | Yalnızca durum etiketleri güncellendi; I1–I13 ekranlarının çoğu OPT-003 sürümünde | 05.12 |
| T-J | J1–J6 | S02/S06/S10/S11/S05/yapısal stratejilerin eksik filtreleri (retest, VWAP eğimi, likidite, HTF, S11 model filtreleri) | P2 | — | Testler | optfilters.py | — | PARTIAL | retest, vwap_slope, vwap_residual_z, htf_trend yapıldı (kapalı); likidite filtresi, S11 model filtreleri (J4) ve setup etiketleme (J6) yapılmadı | 05.12 |
| T-K | K1–K7 | Chandelier, swing, istatistiksel vol trailing; kısmi TP yürütmesi; maliyet dahil BE; trailing UI ve rapor | P2 | — | Testler | risk_agent/trailing.py, orchestrator/orchestrator.py, binance_link/testnet_exec.py, ui/index.html | test_opt003_trailing, test_opt0031_partial_tp_wiring | IMPLEMENTED | Üç yeni yöntem ortak trailing kuralında seçilebilir (yalnızca sıkılaştırır); kısmi TP emir yoluna bağlı (tek, reduce-only, fikir birliği dolumla); arayüz paneli ve /api/trailing alanları eklendi. Hepsi varsayılan KAPALI; Demo'da henüz dolum görülmedi | 05.12 |
| T-L | L1–L7 | Giriş korumaları denetimi: günlük stop ayarının kaynağı, sayaç anlamı, kalıcılık, gün sınırı, sembol yoğunlaşması | P1 | — | Testler | risk_agent/guards.py, data/entry_guards.json | test_opt0031_guards_enforced | COMPLETED | Ayar kaydedildi ve bot yeniden başlatıldı: runtime enabled=true, enforced=true. 05.12'de 11 stop / sınır 8 → günlük engel aktif, yeni giriş durdu. Sınırı değiştirmek kullanıcıya ait | 05.12 |
| T-M | M1–M6 | İstatistiksel bileşik puan, gölge mod, koşullu performans, küçültme, beklenen değer | P2 | T-G* | Gölge kararı değiştirmiyor | orchestrator/* | — | IMPLEMENTED | Gölge modda; kararı değiştirmiyor; karar akışına kayıt bağlantısı yok | 05.12 |
| T-N | N1–N4 | Risk: portföy volatilitesi, risk katkısı, korelasyon, vol bazlı boyut (varsayılan kapalı) | P2 | — | Testler | risk_agent/* | — | IMPLEMENTED | Yalnızca OBSERVE; boyut önerisi uygulanmıyor ve asla büyütmüyor | 05.12 |
| T-O | O1–O12 | Backtest: ortak kod, universe arşivi kullanımı, olay güdümlü, S17–S19, deneyler, walk-forward, bias, maliyetler, metrikler | P2 | T-D,E,F | Testler | backtest/multileg_bt.py | test_opt0031_multileg_backtest | IMPLEMENTED | Çok sembollü 1h backtest yazıldı ve koştu (180 gün, 40 sembol): gerçek S17/S19 kodunu çağırıyor, maliyet alıyor, sonraki mum açılışında dolduruyor, eksik mumu doldurmuyor. Funding dahil değil, spread 2 bps VARSAYIM, hayatta kalma yanlılığı var | 05.12 |
| T-P | P1–P5 | CPU/RAM/API/gecikme ölçümü, worker yönetimi | P3 | — | Ölçüm tablosu | tools/bench.py | — | PARTIAL | Model gecikmeleri ölçüldü; CPU/RAM karşılaştırması restart sonrası | 05.12 |
| T-Q | Q1–Q8 | Günlük rapor bölümleri (model durumları, multi-leg, korumalar, trailing, strateji) | P2 | — | Testler | reports/daily.py | — | PARTIAL | Yazılım bölümü version.py üzerinden güncel; yeni Q bölümleri eklenmedi | 05.12 |
| T-R | R1–R6 | Test protokolü ve test raporu | P1 | hepsi | OPT003_TEST_RESULTS.md | tests/* | — | IMPLEMENTED | 745 geçti, 1 atlandı, 0 başarısız | 05.12 |
| T-U | U1–U12 | Final raporu OPT003_1_FINAL_REPORT.md ve kabul matrisi | P1 | hepsi | 45 kriterin kanıtı | *.md | — | IMPLEMENTED | | 05.12 |
