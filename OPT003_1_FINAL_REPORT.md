# MEMOBOT-OPT-003.1 final raporu

| Tarih | Sürüm | Geri dönüş noktası |
|---|---|---|
| 05.12.2026 (eksikler paketiyle güncellendi) | memobot 2026-12-05 (OPT-003.1) | `CHECKPOINT_2026-12-05_OPT0031_sonrasi_eksikler_oncesi` |

**Ayrıntılı belgeler:**
- [OPT003_ACCEPTANCE_MATRIX.md](OPT003_ACCEPTANCE_MATRIX.md): 45 kriter.
- [OPT003_TEST_RESULTS.md](OPT003_TEST_RESULTS.md)
- [OPT003_MODEL_REGISTRY.md](OPT003_MODEL_REGISTRY.md): SM01–SM35, registry'den üretildi.
- [OPT003_TASKS.md](OPT003_TASKS.md)
- [OPT003_TECHNICAL_DECISIONS.md](OPT003_TECHNICAL_DECISIONS.md)

**Bu geliştirmede ihlal edilmeyen kurallar:**
- Binance Demo'ya veya Live ortamına hiç emir gönderilmedi.
- LIVE kilidi duruyor.
- S01–S16 ve risk limitlerine dokunulmadı; risk limitleri gevşetilmedi.
- Kullanıcı ayar dosyalarının üzerine yazılmadı (`data/entry_guards.json` daha önce hiç yoktu).
- Bot yalnızca kullanıcının açık onayıyla yeniden başlatıldı (05.12.2026 11:33).

> **05.12.2026 akşam eki — eksikler paketi.** Kullanıcının bildirdiği dört eksik kapatıldı: S17/S19 gerçek Demo
> adaptörüne bağlandı, yeni trailing yöntemleri ve kısmi TP emir yoluna bağlandı, S17/S19 çok sembollü backtesti
> yazıldı ve koştu, giriş korumaları kaydedilip uygulanmaya başladı. Değişen bölümler: U1, U4, U6, U8, U9, U10, U11,
> U12, U14, U15, U16. Backtest sonucu **olumsuz** ve olduğu gibi raporlanıyor.

---

## U1. Yönetici özeti

**Tamamlananlar**
- 8 eksik istatistik modeli yazıldı: SM22, 23, 25, 27, 28, 29, 30 ve 32. Böylece 35 modelin hepsi matematiksel testten geçti (35/35).
- Registry'de üç ayrı durum alanı var: uygulama, runtime sağlığı ve ekonomik doğrulama. Model sayıları artık koddan hesaplanıyor.
- Engle-Granger testi için MacKinnon p değeri hesaplanıyor. Çoklu çift taramasında Benjamini-Hochberg FDR uygulanıyor.
- Üç strateji spec'teki algoritmaya göre yeniden yazıldı:
  - **S17:** kointegrasyonlu çift işlemi.
  - **S18:** adaptif z skorlu momentum ve reversal. Eski algoritma da seçilebilir halde duruyor.
  - **S19:** çok ufuklu cross-sectional momentum.
- Çok bacaklı grup motoru yazıldı ve mock borsa ile 19 testten geçti. Bu testler C8'in 16 senaryosunu kapsıyor.
- Strateji filtrelerine dört yeni filtre eklendi: retest, VWAP eğimi, VWAP rezidü z ve HTF trend. Hepsi kapalı başlıyor.
- Trailing hesapları yazıldı: chandelier, swing, istatistiksel volatilite, kısmi TP planlayıcı ve maliyet dahil başabaş.
- İki salt gözlem bileşeni eklendi: istatistiksel gölge skor ve portföy risk istatistikleri.
- Karar snapshot'ına yeni alanlar eklendi. Yaşam döngüsü durumları ve muhasebe denetimi tamamlandı.

**Düzeltilen kritik hatalar**
- **Model sayısı:** OPT-003 raporunda 26 uygulanmış, 9 uygulanmamış model yazıyordu. Gerçekte 27/8 idi. Artık 35/35 ve sayılar elle yazılmıyor, koddan hesaplanıyor.
- **"Doğrulandı" etiketi:** Bu etiket artık yalnızca OOS (örneklem dışı) doğrulamaya veriliyor. Matematik testi tek başına ekonomik doğrulama sayılmıyor.
- **HTF filtresi:** Yalnızca tamamlanmış barları kullanıyor, kapanmamış bar kullanılmıyor. Hacim verisi eksik olduğunda VWAP durumu sıfırlanıyor.
- **Giriş korumaları:** Kök neden, kullanıcının ayarının hiç kaydedilmemiş olmasıydı; uygulama kodu doğruydu. Ayar kaydedildi, bot yeniden başlatıldı ve korumalar artık gerçekten uyguluyor (`enforced: true`). Arayüz de bunu nforced alanıyla görüyor.

**Eksikler paketinde kapatılanlar (05.12 akşam)**
- S17/S19 ve grup motoru gerçek Binance Demo adaptörüne bağlandı (`binance_link/group_adapter.py`). Kapı hâlâ kapalı.
- Üç yeni trailing yöntemi ve kısmi TP emir yoluna bağlandı; arayüz paneli ve API alanları eklendi. Varsayılan kapalı.
- S17/S19 çok sembollü 1h backtesti yazıldı ve koştu. **Sonuç olumsuz** (U10).
- Giriş korumaları kaydedildi ve uygulanmaya başladı: runtime `enabled: true`, `enforced: true` (U8).

**Kalan eksikler** (ayrıntı U14'te)
- Demo'da grup emir testi yapılmadı: korumalar açıldıktan sonra günlük engel aktif olduğu için grup girişi reddediliyor.
- Model tabanlı S11 filtreleri (J4) ve setup etiketleme (J6) yok.
- Model instance yönetimi ve model karşılaştırma ekranı yok.
- Girişten önce stop tasarımı BLOCKED.
- Çok bacaklı backtest tarihsel universe arşivini kullanmıyor (hayatta kalma yanlılığı) ve funding içermiyor.

**Kullanılabilir yeni strateji:** Yalnızca S18. Varsayılan kapalı; kullanıcı açabilir ama ekonomik kanıtı yok.
**S17 ve S19 artık teknik olarak çalıştırılabilir durumda, ancak backtest ikisini de olumsuz buldu; bu nedenle KAPALI
kalmaları öneriliyor ve kapı (`multileg.enabled`) kapalı bırakıldı.**

**Kullanılabilir yeni modeller:** 35 modelin hepsi OBSERVE veya SHADOW modunda çalıştırılabilir. Hiçbiri işlem kararını etkilemiyor.

---

## U2. OPT-003 karşılaştırması

| Gereksinim | OPT-003 | OPT-003.1 | Kanıt | Kalan |
|---|---|---|---|---|
| A1 koruma gecikmesi | Metrik alanları | 332 işlem ölçüldü | tools/protection_audit.py | Yeni zaman damgaları restart sonrası |
| A2 stop sırası | Önce-stop iddiası | Denetlendi: MARKET → dolum → reduce-only STOP_MARKET, yetim stop yok | test_opt0031_entry_safety | Girişten önce stop BLOCKED |
| A3 yuvarlama | Tick yuvarlama | LONG ve SHORT ayrı, minQty/minNotional | idem | — |
| B2 snapshot | Hash düzeltmesi | 354/354 kurtarılabilir; yeni alanlar | test_opt0031_snapshot_fields | Ek kayıtlar restart sonrası yazılır |
| B4 muhasebe | PnL alanları | 404/404 eşitlik | tools/accounting_audit.py | 50 manuel döngüde R yok |
| C çok bacaklı | Şema iskeleti | Grup motoru, 16 senaryo (mock) | test_opt0031_group_engine | Gerçek adaptör |
| D S17 | v0 araştırma | Tam algoritma | test_opt0031_s17 | Adaptör, backtest |
| E S18 | Gün açılışı + ATR | Adaptif z, rejim, iki alt mod | test_opt0031_s18 | Backtest/OOS |
| F S19 | Tek ufuk | Çok ufuk, robust skor, 3 sepet modu | test_opt0031_s19 | Adaptör, backtest |
| G registry | 26/9 (hatalı) | 35/35, 3 durum alanı | test_opt0031_registry | — |
| H modeller | 8 eksik | 8 eklendi | test_opt0031_models | — |
| I arayüz | Model ekranı | Yeni durum etiketleri + **trailing/kısmi TP paneli** | ui/index.html, memobot/trailing_api.py | Instance, karşılaştırma |
| J filtreler | 4 filtre NOT_IMPLEMENTED | 4 eklendi | test_opt0031_filters | Likidite, J4, J6 |
| K trailing | 3 yöntem NOT_IMPLEMENTED | Hesaplar testli, **ortak kurala ve emir yoluna bağlandı**, arayüz eklendi | test_opt0031_trail_methods, test_opt003_trailing, test_opt0031_partial_tp_wiring | Demo'da dolum örneği |
| L korumalar | Sayaçlar | Kök neden bulundu (kayıtlı ayar yoktu), ayar kaydedildi ve **uygulanmaya başladı** | guards.py, test_opt0031_guards_enforced | Sınırları ayarlamak kullanıcı kararı |
| M/N istatistik | — | Gölge skor ve portföy riski | test_opt0031_stat_shadow | Karar akışına kayıt bağlantısı |
| O backtest | Walk-forward ve kapılar | **Çok sembollü 1h motor yazıldı ve koştu** | test_opt0031_multileg_backtest | Funding, tarihsel universe |
| P performans | — | Model gecikmeleri ölçüldü; restart sonrası RAM/CPU ölçüldü | test ekranı | Önce/sonra karşılaştırması yapılamaz |
| Q rapor | Yazılım bölümü | version.py güncellendi | — | Yeni bölümler |

---

## U3. Strateji durumu

| Strateji | Kayıtlı | Açık mı | Yürütülebilir | Model bağımlılığı | Algoritma | Backtest | Ekonomik |
|---|---|---|---|---|---|---|---|
| S01–S16 | Evet | Kullanıcı ayarı; değiştirilmedi | Evet | Yok (modeller OBSERVE) | Değişmedi | OPT-003 kanıt masası | Mevcut kanıt masası |
| S17 | Evet | Kapalı | Evet (grup motoru + Demo adaptörü bağlı; kapı `multileg.enabled` kapalı) | Registry modeline bağımlı değil (EG, half-life, z hesapları pairs_s17 içinde) | IMPLEMENTED | Koştu: net −142,65 USDT, PF 0,228 | NOT_EVALUATED (olumsuz) |
| S18 | Evet | Kapalı | Evet (tek bacak) | Registry modeline bağımlı değil | IMPLEMENTED | Tek sembol motoruyla çalıştırılabilir, sonuç üretilmedi | NOT_EVALUATED |
| S19 | Evet | Kapalı | Evet (grup motoru + Demo adaptörü bağlı; kapı kapalı) | Yok | IMPLEMENTED | Koştu: net −3101,91 USDT, PF 0,80 | NOT_EVALUATED (olumsuz) |

---

## U4. S17

- **Kointegrasyon:**
  - Engle-Granger testi ve MacKinnon (1994) p değeri. Referans kontrolü: τ=−3.34 için p=0.0495.
  - Korelasyon ön filtresi: ≥0.7.
  - Hizalamada ileri doldurma (forward fill) yok.
- **Half-life:** AR(1) ile hesaplanıyor. 2–72 bar dışındaki çiftler reddediliyor.
- **FDR:** Benjamini-Hochberg. Rastgele çiftlerde testli.
- **Hedge oranı:**
  - β 0.2–5 aralığında olmalı; negatif β reddediliyor.
  - Bacaklar step büyüklüğüne yuvarlanıyor ve hedge hatası ölçülüyor.
- **z skoru:** Yalnızca önceki barlardan hesaplanıyor.
- **Giriş modları:** THRESHOLD_CROSS ve REENTRY_CONFIRMATION. max_entry_z koruması var.
- **Risk:** Stop genişlerse işlem büyüklüğü (notional) küçülüyor.
- **Çıkışlar:** Sıfır geçişi, stop, tutma süresi ve kointegrasyon kırılması. Grup trailing grup PnL'i üzerinden çalışıyor ve stopu yalnızca sıkılaştırıyor.
- **Grup yürütme, grup riski ve grup kurtarma:** `execution_agent/group_engine.py`, mock borsa ile 19 test.
  - **Gerçek Binance Demo adaptörüne bağlandı** (`binance_link/group_adapter.py`, 8 odaklı test): dört metotlu
    sözleşme mevcut `_place` / `_wait_filled` / `_protect` ilkelleri üzerinde, yani tek emir yolu.
  - Grup girişi tek sembollü girişle **aynı** giriş korumalarından geçiyor (`guard_check(strategy_id, symbols)`).
  - `multileg.enabled` kapısı hâlâ kapalı; PAIR sinyali reddediliyor.
  - Demo'da henüz emir gönderilmedi (günlük koruma engeli; bkz. U14).
- **Backtest:** Koştu (180 gün, 40 sembol, 1h). **18 işlem, net −142,65 USDT, avg_r −0,867, PF 0,228, kazanma oranı
  %27,8.** 150 keşif turunun 121'inde hiç çift seçilmedi. Çıkış dağılımı: STOP_Z 6, CATASTROPHIC_LEG_STOP 4,
  EXIT_Z_CROSSED_ZERO 2, MAX_HOLDING 2, EXIT_Z 2, COINTEGRATION_BROKEN 2. İki zaman diliminin ikisi de negatif.
  **Tasarım bulgusu:** 4 işlemin felaket bacak stopundan çıkması, bacak başına 1,5× tamponun bağımsız sürüklenen
  bacaklar için fazla sıkı olduğunu gösteriyor.
- **Sonuç:** Ekonomik doğrulama YOK. S17 kapalı kalmalı.
- **Testler:** 14 S17 testi, 19 grup motoru testi, 8 adaptör testi, 4 backtest testi; hepsi geçti.

## U5. S18

- **Eski algoritma:** `LEGACY_DAY_OPEN_ATR` (gün açılışı + ATR). Hâlâ seçilebilir.
- **Yeni algoritma:** `ADAPTIVE_Z` (varsayılan).
  - 1, 4 ve 8 saatlik ufuklarda standartlaştırılmış getiri.
  - z referansı son 96 barlık pencere. Mevcut bar pencereye eklenmeden önce hesaplanıyor.
- **Momentum modu:** LONG/SHORT simetrik, 1.5 ATR stop, 2R hedef.
- **Reversal modu:**
  - Setup ve teyit ayrı barlarda gerçekleşmek zorunda.
  - Teyit yöntemleri: PREV_EXTREME_CLOSE, RSI_RETURN, BOLLINGER_REENTRY, ENGULFING ve COMBINED (en az 2).
  - 1.25 ATR stop. Hedef seçenekleri: FIXED_R, VWAP, BB orta bandı, EMA20 veya z ortalaması.
  - |z| ≤ 0.5 olunca çıkış.
- **Rejim motoru:** ADX ve EMA eğimi, histerezis ve kalıcılık şartı. Nötr rejimde giriş yok.
- **Stop ve hedef:** Hedefin geçerliliği maliyetler düşüldükten sonra kontrol ediliyor. Tutma süresi momentum için 240 dk, reversal için 120 dk.
- **Backtest:** Üretilmedi.
- **Testler:** 8 test geçti. Alt mod raporu: `s18_submode_report`.

## U6. S19

- **Çok ufuklu momentum:** M_h = R_h / (σ√h + ε). İstenirse gerçekleşmiş ufuk (REALIZED_HORIZON) kullanılabiliyor.
- **Universe:** Üyelik, bayat bar, likidite ve veri tamlığı kontrol ediliyor. En az 20 sembol gerekiyor. Kötü veri dışlanıyor.
- **Sıralama:**
  - Winsorize ve MAD ile robust z, ardından kırpma.
  - Histerezis ve kalıcılık şartı.
- **Ağırlıklandırma:** Sınırlı ters volatilite.
- **Sepet modları:**
  - MARKET_NEUTRAL: tek taraflı sepet kurulmuyor.
  - BETA_NEUTRAL: BTC betası tolerans içinde tutuluyor.
  - DIRECTIONAL.
- **Rebalance:**
  - Pozisyonlar tut, çık ve gir olarak ayrılıyor.
  - Turnover sınırı ve maliyet filtresi var. Maliyete yalnızca aleyhte funding ekleniyor.
  - Minimum ve maksimum tutma süresi uygulanıyor.
- **Grup yürütme:** Grup motoru gerçek Binance Demo adaptörüne bağlı; kapı kapalı, Demo'da emir gönderilmedi.
- **Backtest:** Koştu (180 gün, 40 sembol, 1h). **828 işlem, net −3101,91 USDT, brüt −2220,93, maliyet 880,98,
  avg_r −0,043, PF 0,80, kazanma oranı %38,3, azami düşüş 3862,72.** Çıkışlar: RANK_EXIT 527, STOP 198, TARGET 100,
  END_OF_DATA 3. 1017 değerlendirmenin hepsi OK. İki zaman diliminin ikisi de negatif.
- **Sonuç:** Maliyetler brüt zararın üçte birinden fazlasını oluşturuyor; sık rebalance bu stratejide kendini
  amorti etmiyor. Ekonomik doğrulama YOK, S19 kapalı kalmalı.
- **Testler:** 9 strateji testi + backtest testleri geçti.

## U7. İstatistiksel modeller

Tam tablo: [OPT003_MODEL_REGISTRY.md](OPT003_MODEL_REGISTRY.md).

| Alan | Durum |
|---|---|
| Uygulama | 35/35 MATHEMATICALLY_VALIDATED |
| Entegrasyon | Karar entegrasyonu yok. Bağlantı modlarından yalnızca OFF, OBSERVE ve SHADOW kabul ediliyor |
| Ekonomik doğrulama | 35/35 NOT_EVALUATED |
| Runtime modu | Hepsi varsayılan OFF. Bot yeniden başlatıldı; 35 model artık çalışan süreçte kayıtlı ve arayüzde görünüyor |
| Kaynak | En yavaşları SM28 HMM (83 ms), SM27 GARCH (67 ms) ve SM25 Monte Carlo (58 ms). Diğerleri 4 ms'nin altında |

## U8. Giriş korumaları

- **Kök neden:** Uygulama kodu baştan doğruydu (`risk_agent/manager.py:790`). Tek eksik, kullanıcının hiçbir ayarı
  kaydetmemiş olmasıydı: `data/entry_guards.json` yoktu ve config.yaml'da `entry_guards` bölümü yok. Bu yüzden
  bloklar sayılıyor ama uygulanmıyordu.
- **Yapılan:** Ayar, gerçek doğrulayıcıdan (`risk_agent.guards.validate`) geçirilerek `data/entry_guards.json`
  dosyasına yazıldı ve `enabled: true` yapıldı. Üzerine yazılan bir dosya yok. Bot yeniden başlatıldı.
- **Çalışma anı doğrulaması (05.12.2026, bot çalışırken):** `enabled: true`, `enforced: true`,
  `enforcement_note: null`, kaynak `data/entry_guards.json (Risk sayfası)`.
- **Etkin kurallar:** ardışık 3 stop → 120 dk bekleme (kapsam SYMBOL), günlük stop sınırı 8 (kapsam GLOBAL),
  kârsız sembol 6 işlemde → 12 saat blok, gün sıfırlaması Europe/Istanbul 00:00.
- **İlk gözlenen etki:** 05.12'de günün stop sayısı 11, sınır 8 → `daily_block: true`, `stops_remaining: 0`.
  Yani koruma devreye girdi ve **bot o gün yeni pozisyon açmadı.** Bu beklenen davranış; sınırı değiştirmek kullanıcıya
  ait, kod sınırı kendi başına gevşetmiyor.
- **Açılmayan kural:** `symbol_daily_loss_enabled` kapalı bırakıldı, çünkü kullanıcı bir sembol zarar limiti
  girmemiş. Olmayan bir limiti uydurulmuş bir sayıyla açmak kullanıcı ayarı icat etmek olurdu.
- **Testler:** test_opt003_guards (7) + test_opt0031_guards_enforced (3): kaydedilen gerçek dosya doğrulanıyor,
  açık korumanın kural/kapsam/bekleme bazında engellediği ve kapalı korumanın yalnızca saydığı test ediliyor.

## U9. Trailing stop

- **Mevcut yöntemler:** trailing-2 ATR (activation 0.1R, çarpan 0.5), başabaş, kâr kilidi ve yüzde/R yöntemleri. Değişmedi.
- **Yeni yöntemler:** Chandelier, swing structure (yalnızca onaylı pivotlar) ve istatistiksel volatilite
  (log→fiyat dönüşümü tam; sahte volatilite yok).
  - Artık **ortak kuralın içinde seçilebilir**: `risk_agent/trailing.py` `BAR_METHODS` + `_bar_method`.
    `TRAIL_METHODS` altı yöntem, `NOT_IMPLEMENTED_METHODS` boş.
  - Aynı `decide()` kuralını kullandıkları için aday stop **yalnızca sıkılaşıyor**; Binance Demo ve backtest aynı
    kuralı paylaşıyor.
  - Veri yetersizse (ör. 30'dan az log getiri, kapanmamış sağ taraf pivot barları) aday **üretilmiyor** ve sebep
    `status` alanında yazıyor. Eksik veri tahminle doldurulmuyor.
  - Parametreler ve varsayılanlar: `chandelier_lookback` 22 / `chandelier_atr_mult` 3,0; `swing_left` 2 /
    `swing_right` 2 / `swing_buffer_atr` 0,2; `statvol_mult` 2,0 / `statvol_horizon_bars` 4 ve %0,2–%10 sınırı.
- **Kısmi TP:**
  - **Emir yoluna bağlandı:** `orchestrator/orchestrator.py` `_partial_tp` planlıyor,
    `binance_link/testnet_exec.py` `_do_partial` tek bir reduce-only MARKET emri gönderiyor.
  - İşlem başına en fazla bir kısmi kapanış: istemci emir kimliği işlem kimliğinden türetiliyor, bilinmeyen sonuç bu
    kimlikle mutabık kılınıyor, yeniden başlatmada var olan kayıt benimseniyor — asla kör bir tekrar gönderim yok.
  - minQty / minNotional altı miktar gönderilmeden reddediliyor; ters yön veya pozisyon yoksa reddediliyor.
  - **Yalnızca onaylanmış dolumla** FILLED işaretleniyor; 180 saniyede sonuç gelmezse NOT_FILLED.
  - Varsayılan **kapalı** (`partial_tp_enabled: false`). Demo'da henüz bir kısmi kapanış gerçekleşmedi.
- **Arayüz:** Risk sayfasındaki takip stopu bölümünde yöntem listesi, yöntem parametreleri ve kısmi TP alanları
  (tetik R, kapanacak yüzde) var. `/api/trailing` artık `methods`, `ext_fields` ve `ext_defaults` yayınlıyor.
- **Başabaş:** Maliyet dahil iki seviye hesaplanıyor: kalan pozisyon ve işlem grubu. Sıfır zarar garantisi değil.
- **Kâr kilidi:** OPT-003'teki haliyle duruyor.
- **Mevcut kullanıcı ayarları:** Dokunulmadı.
- **Testler:** 7 trailing testi (ikisi yeni: yöntem seçimi/doğrulama ve ortak kuralda yalnızca sıkılaşma) + 2 kısmi TP emir yolu testi.

## U10. Backtest

`backtest/multileg_bt.py` yazıldı ve koştu. Sonuç dosyası: `data/backtests/multileg/ml-1796457600000.json`.

| Konu | Durum |
|---|---|
| Veri | Binance genel `GET /fapi/v1/klines`, 1 saatlik, yalnızca kapanmış mumlar, disk önbellekli. Anahtar kullanılmadı, emir gönderilmedi |
| Dönem ve universe | 180 gün, 40 sembol, koşma süresi 46,6 s |
| Yöntem | Gerçek strateji kodu çağrılıyor (`pairs_s17.discover_pairs/entry_decision/exit_decision`, `xs_s19.evaluate`); dolumlar **sonraki mumun açılışında**; bar içi felaket bacak stopu ve stop/hedef kontrol ediliyor |
| S17 sonucu | 18 işlem, net **−142,65 USDT**, PF 0,228, avg_r −0,867. İki zaman dilimi de negatif (−61,82 / −80,83) |
| S19 sonucu | 828 işlem, net **−3101,91 USDT**, PF 0,80, maliyet 880,98. İki zaman dilimi de negatif (−1934,10 / −1167,81) |
| Yorum | **İkisi de bu pencerede ekonomik olarak doğrulanmadı. Açılmamaları öneriliyor.** Sonuçlar iyileştirilmedi, parametre araması yapılmadı |
| Maliyet varsayımları | Komisyon gerçek oran; **funding dahil değil** (sıfır varsayılmadı, eksik olarak raporlanıyor); spread sabit 2 bps ve bu **VARSAYIM** etiketiyle veriliyor |
| Bilinen sınırlılıklar | Hayatta kalma yanlılığı (bugünün sembol listesi), eksik mumlar doldurulmuyor (boşluk boşluk kalıyor), tarihsel universe arşivi bu motora bağlı değil |
| İleriye bakış koruması | Test: 40 gelecek bar eklenmesi geçmiş kararları değiştirmiyor |
| Walk-forward ve OOS | OPT-003 kanıt masasının kapıları duruyor (test_opt003_proof_ext); bu backtest OOS doğrulaması değil |

## U11. Kaynak performansı

| Kalem | Durum |
|---|---|
| CPU ve RAM | Yeni kodla ilk ölçüm (05.12, başlatmadan ~1 saat sonra): RAM 617,6 MB, 35 iş parçacığı, toplam 101,5 s CPU. **Önce/sonra karşılaştırması yapılamıyor**, çünkü OPT-003.1 öncesi aynı koşulda ölçüm alınmamıştı; tahmini bir "önce" değeri yazılmadı |
| API | Çok bacaklı motor kapalı olduğu için ek çağrı yapmıyor. Grup adaptörü yalnızca grup gönderilirken borsayı okuyor; grup kurtarması boş günlükte borsayı hiç okumuyor |
| Tarama gecikmesi | Ölçülmedi |
| Model gecikmesi | U7'deki ölçümler |
| Risk gecikmesi | Giriş korumaları artık uygulanıyor; ek maliyeti sözlük okuması düzeyinde (ölçülebilir bir fark gözlenmedi) |
| UI tepki süresi | Ölçülmedi |
| Backtest maliyeti | 180 gün × 40 sembol = 46,6 s, çoğu ağ indirmesi; önbellek sayesinde ikinci koşu ağ kullanmıyor |

## U12. Testler

| Toplam | Geçti | Başarısız | Atlandı |
|---|---|---|---|
| 746 | 745 | 0 | 1 |

- Bunlardan 97 test OPT-003.1 ile eklendi.
- Atlanan test, isteğe bağlı `cryptography` paketiyle ilgili.
- **Eksikler paketinde 17 test daha eklendi:** grup adaptörü 8 (`test_opt0031_group_adapter.py`: LIVE reddi,
  minimum altı reddi, aşağı yuvarlama, reduce-only, bilinmeyen POST → TIMEOUT, bilinmeyen kimlik → None,
  okunamayan → TIMEOUT, kapı kapalı), kısmi TP emir yolu 2, koruma uygulaması 3, çok bacaklı backtest 4.
- Tam takımı bundan sonra **kullanıcı kendi makinesinde koşuyor** (`python -m pytest -q tests`); bu paketin kendi
  testleri burada koşturuldu ve geçti.
- **Çözülemeyenler:**
  - Demo'da gerçek emirle entegrasyon testi hâlâ yapılmadı (günlük koruma engeli; U14).
  - Tek bacaklı restart kurtarma senaryo testi yok.
  - A4 yeniden test edilmedi.
  - Arayüz (trailing paneli) için otomatik test yok.

## U13. Kullanım kılavuzu

- **S17 / S19:** Teknik olarak bağlı ama **kapalı tutulması öneriliyor**: backtest ikisini de olumsuz buldu (U10). Açmak için hem strateji anahtarı hem `multileg.enabled` açılmalı ve Demo'da grup emir testi yapılmalı.
- **S18:** Strateji panelinden açın. Varsayılan algoritma ADAPTIVE_Z; eski davranış için `algorithm=LEGACY_DAY_OPEN_ATR` seçin.
- **Model açma, kapatma ve parametre:** Model Kütüphanesi → model kartı. Global anahtar, parametreler ve onay kutusuyla kaydedin. REQUIRED bağlantısı olan model kapatılamaz.
- **Modeli stratejiye bağlama ve gölge mod:**
  - Model kartı → strateji matrisi. OBSERVE seçerseniz yalnızca kayıt tutulur; SHADOW seçerseniz gölge skor hesaplanır.
  - Diğer modlar NOT_CONNECTED olarak reddedilir.
- **Modeli test etme:** Model kartı → "Tarihsel test" ekranı.
- **Profil:** Model Kütüphanesi → profil kaydet. Önceki duruma dönmek için kayıtlı profili yükleyin.
- **Kısmi TP ve yeni trailing yöntemleri:** Risk sayfası → takip stopu bölümü → gelişmiş panel. Yöntemi seçin, parametreleri girin, kısmi TP için tetik R ve kapanacak yüzdeyi yazıp kaydedin. Hepsi kapalı başlar ve değişiklik yalnızca bundan sonra açılan pozisyonlara uygulanır.
- **Giriş korumaları:** Artık AÇIK ve uygulanıyor. Sınırları değiştirmek için Risk sayfası → giriş korumaları bölümünden kaydedin. Günlük sınır 8; bir günde bu kadar stop olursa bot o gün yeni pozisyon açmaz (00:00 Europe/Istanbul'da sıfırlanır).
- **Backtest:** Kanıt masası (OPT-003). S17/S19 için: `python -m backtest.multileg_bt 180 40` (gün sayısı, sembol sayısı); sonuç `data/backtests/multileg/` altına JSON olarak yazılır.
- **Önceki konfigürasyona dönmek:** `CHECKPOINT_2026-12-05_OPT0031_sonrasi_eksikler_oncesi` (eksikler paketi öncesi) veya `CHECKPOINT_2026-12-02_OPT003_sonrasi_OPT0031_oncesi` klasörünü geri kopyalayın.

## U14. Tamamlanamayan işler ve gerçek engeller

| İş | Engel |
|---|---|
| **Demo'da grup emir testi** | Giriş korumaları açıldıktan sonra 05.12'de günlük engel aktif oldu (11 stop / sınır 8) ve grup girişi de aynı korumadan geçtiği için reddediliyor. Korumayı kendi başımıza gevşetmek yasak. Test, gün sıfırlandıktan sonra ya da kullanıcı sınırı yükseltirse yapılabilir. |
| Girişten önce stop | Yeni emir sırası ancak Demo'da doğrulanabilir; mevcut sırada yetim stop oluşamadığı için tasarım değişikliği zorunlu değil. BLOCKED olarak kalıyor. |
| J4 S11 model filtreleri, J6 setup etiketleme, likidite filtresi | Zaman. Kullanıcının "gereksiz iş yapma" talebiyle önceliklendirildi. |
| Model instance yönetimi ve performans karşılaştırması | Karşılaştırma için OOS verisi yok; instance yönetimi yapılmadı |
| Çok bacaklı backtestte tarihsel universe | Arşiv var ama bu motora bağlanmadı; şu an bugünün sembol listesi kullanılıyor (hayatta kalma yanlılığı açıkça raporlanıyor) |
| Backtestte funding | Tarihsel funding verisi bu motora bağlanmadı. Sıfır varsayılmadı; eksik olarak raporlanıyor. |
| Q yeni rapor bölümleri | Yapılmadı; günlük raporun yazılım bölümü güncel |
| CPU/RAM önce-sonra karşılaştırması | OPT-003.1 öncesi ölçüm alınmamıştı; geriye dönük üretilemez (tahmin yazılmadı) |
| Tek bacaklı 12 adımlı restart kurtarma senaryo testi | Yapılmadı |

## U15. Deployment readiness

| Kontrol | Durum |
|---|---|
| Açık pozisyonlar ve koruyucu emirler | **Yapıldı:** bot 05.12 11:33'te yeniden başlatıldı, pozisyon ve koruyucu emir mutabakatı hatasız koştu |
| Konfigürasyon migrasyonu | Gerekmedi. Yeni `multileg` ve trailing anahtarlarının hepsi varsayılan kapalı; eski ayar dosyaları doğrulanıyor |
| Veritabanı migrasyonu | Yok |
| Restart kurtarma | Tek bacak: OPT-003 kodu, gerçek restartta çalıştı. Grup: `group_recover` koştu, günlük boş olduğu için borsa okunmadı ve giriş kilidi açık kalmadı |
| Model cache | Bellekte; restart'ta yeniden oluştu |
| Risk sayaçları | Giriş korumaları artık kalıcı (`data/entry_guards.json`) ve restart sonrası son 2 günün 149 kapanmış işlemiyle yeniden kuruldu |
| Geri dönüş noktası | `CHECKPOINT_2026-12-05_OPT0031_sonrasi_eksikler_oncesi` |
| Çalıştırma biçimi | Bot şu an doğrudan `python -m data_agent.main --config config.yaml` ile çalışıyor; `MEMOBOT_BASLAT.bat` etkileşimsiz çağrıldığında takıldığı için otomatik yeniden başlatma bekçisi devrede değil |

**Sonuç:** Restart yapıldı ve bot yeni kodla sorunsuz çalışıyor. Yeni yetenekler (çok bacaklı yürütme, yeni trailing yöntemleri, kısmi TP) **kapalı** durumda; açmak kullanıcı kararı. S17/S19 için backtest olumsuz olduğundan açılmaları önerilmiyor.

## U16. Changelog

`CHANGELOG_OPT.md` dosyasına MEMOBOT-OPT-003.1 ve `MEMOBOT-OPT-003.1 eksikler paketi` kayıtları eklendi. `memobot/version.py` dosyasında `APP_VERSION`, `CHANGES` (yeni `MEMOBOT-OPT-003.1-eksikler` kaydı) ve `COMPONENTS` (s17/s19 1.0.1, `multileg`, `multileg_backtest`, `entry_guards`, `trailing-3`) güncellendi. Teknik kararlar 11–18 `OPT003_TECHNICAL_DECISIONS.md` dosyasına eklendi ve 3, 4, 8, 9, 10 numaralı kararların değiştirildiği orada yazıyor.
