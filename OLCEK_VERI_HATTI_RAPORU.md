# Ölçeklenme raporu: 50+ sembolde veri hataları

Tarih: 28.11.2026. Önceki raporların üzerine yazılmadı.

## Erişim durumu

Bu çalışma ortamından Binance'e **erişilemedi**. Hem REST hem WebSocket isteği ajan proxy'si tarafından reddedildi:

- aşama: `proxy_connect`
- proxy yanıtı: 403
- Binance HTTP yanıtı: yok

Bu yüzden canlı 10/25/50/75/100 ölçümü **yapılamadı**. Araç bu durumu olduğu gibi kaydetti; ayrıntı `OLCEK_YUK_OLCUMLERI/live_sandbox_kaynak_erisilemedi.json` dosyasında. Kayıtta her seviye "ölçülmedi" olarak duruyor; sonuç üretilmedi.

Aşağıdaki kanıtlar yerelde, **gerçek kod yolu** üzerinde ölçüldü. Girdi olarak sentetik test verisi kullanıldı ve dosyalarda `SYNTHETIC_TEST_FIXTURE` diye etiketli. Bu ölçümler Binance'in nasıl davrandığı hakkında bir şey söylemez.

Canlı ölçüm için kendi makinende şunu çalıştır (emir göndermez, anahtar kullanmaz):

```
python -m data_agent.loadtest live --duration 120
```

## 1. Gerçek nedenler (ölçümle kanıtlı)

| # | Neden | Kanıt | 10 sembol | 100 sembol |
|---|---|---|---|---|
| A | Taranan coinin **açık 15m kline mesajı** tam ajan yolundan geçiyordu. Her mesajda orkestratör TÜM sembollerin durumunu yeniden kuruyordu: sembol başına bir `kill_switch` SQLite okuması. Toplam maliyet O(N²). | cProfile, 102 sembol, 2000 mesaj: 206.000 SQLite sorgusu (mesaj başına 103), 3,1 sn | kline 125 µs/mesaj | kline **678 µs/mesaj** |
| B | Motor her mesajda tüm sembolleri dolaşıyordu (`advance_time`, `evicted/ingested` temizliği). Tüm mesaj türleri sembol sayısıyla yavaşladı. | Aynı profil: 2000 mesajda 204.000 `_check_missing_close` / `_check_funding_due` çağrısı | bookTicker 25 µs, döngü doyması 22.800 mesaj/sn | bookTicker 63 µs, döngü doyması **5.300 mesaj/sn** |
| C | Coin eklenirken ısınma (`ScanManager.apply`) tek döngüde, **araya hiç girmeden** yapılıyordu. Coin başına yaklaşık 75 ms. Bu süre boyunca hiçbir akış işlenmedi. Tazelik sınırı 5 sn olduğu için çekirdek dahil bütün semboller aynı anda STALE'e düştü. | Ölçülen tek blok süresi | 0,75 sn (5 sn sınırının altında) | **10,4 sn** (50 sembolde 4,4 sn, 75 sembolde 7,1 sn) |
| D | **Yeniden bağlanma REST fırtınası.** Bağlantı kısa süre kopup geri gelince sembol başına şu istekler gidiyordu: aggTrade onarımı (ağırlık 20), 1500 limitli kline (ağırlık 10, eksik mum 1 olsa bile), snapshot (ağırlık 5). Toplam 35 ağırlık. Bu sırada bütçe kuyruğu snapshot ve OI isteklerini de bekletiyordu. | Gerçek motorun ürettiği istekler sayıldı. Bütçe 1200/dk (2400 × 0,5). Proaktif yenileme jittersizdi; bütün gruplar aynı anda yenileniyordu. | 350 ağırlık ≈ 17 sn | **3500 ağırlık ≈ 2,9 dk** |
| E | fundingRate `limit=1000` ile isteniyordu. Belgeye göre limit 200'ü aşınca **100 istek/5 dk/IP** penceresi geçerli. Kod ise 500'lük gruba yazıyordu. Funding geçmişi her açılışta her sembol için yeniden isteniyor. | Belge + kod okuması. 100 sembolde açılış ≈ 38 sn içinde 102 istek. 49'dan fazla sembolle 5 dk içinde ikinci bir açılış da sınırı aşar. Aşım 429 demek; 429 da tüm IP'yi bekletir. | sınır aşılmıyor | **sınır aşılıyor** |
| F | REST çağrıları asyncio'nun varsayılan iş parçacığı havuzunda çalışıyordu (min(32, CPU+4)). Havuzda bekleme hiçbir metriğe girmiyordu. | Kod okuması. Bu bir neden değil, ölçüm boşluğuydu. | – | – |

### Neden olmadığı ölçülenler

- **15m kapanışında strateji değerlendirmesi darboğaz değil.** 100 sembolde toplam 120–220 ms sürdü.
- **WebSocket stream sayısı sınırın altında.** Bağlantı başına 1024 stream sınırına karşılık, 20 coinlik grupta en fazla 60 stream var.
- **SUBSCRIBE kontrol mesajı hiç gönderilmiyor.** Akışlar bağlantı adresinde veriliyor; bu yüzden saniyede 10 kontrol mesajı sınırına dokunulmuyor.
- **Testnet sembol kapsamı:** 50+ sembol sorunu bununla açıklanamaz. Ama Demo'da olmayan bir sembol genel "veri hatası" gibi görünüyordu. Bu da düzeltildi (bkz. bölüm 3).

Eldeki bulgular şunu destekliyor: "10 sembolde düzgün, 50+ sembolde hata sıklaşıyor" deseni A + B (CPU), C (tek blok) ve D/E (REST bütçesi) mekanizmalarının sembol sayısıyla büyümesiyle uyumlu. Gerçek mesaj hızları ve sunucu yanıtları ise yalnızca canlı ölçümle doğrulanabilir.

## 2. Veri hattı değişiklikleri

**CPU**

- Taranan coinin paket üretmeyen kline mesajı artık hafif yoldan geçiyor (A).
- Hesap geneli giriş kapıları (kill-switch dahil) bir durum görüntüsünde bir kez okunuyor (A). Sonuç aynı; kill-switch hâlâ her sembolü engelliyor.
- Motor bir akış veya REST kaydında yalnızca o sembolü ilerletiyor; diğer semboller tick'te (200 ms) ilerliyor (B). Paket içeriği değişmiyor; sistem kayıtları hâlâ tümünü ilerletiyor.
- Isınmada her coinden sonra olay döngüsü serbest bırakılıyor (C).

**Sonuç (ölçüm):**

| Sembol | Mesaj maliyeti | Döngü doyması | Isınma: en uzun kesinti |
|---|---|---|---|
| 10 | 15–30 µs | ≈ 50.000 mesaj/sn | 90 ms |
| 100 | 15–31 µs | ≈ 48.500 mesaj/sn | 0,55 sn |

Mesaj maliyeti artık sembol sayısından bağımsız. Isınmadaki kesinti 10,4 sn'den 0,55 sn'ye indi.

**REST**

- **Hata sınıfları:** her hata `RATE_LIMITED`, `SERVER_ERROR`, `NETWORK`, `INVALID_SYMBOL`, `AUTH`, `FORBIDDEN`, `BAD_REQUEST` veya `PROXY_REFUSED` olarak sınıflanıyor. Binance hata gövdesi `{code, msg}` ayrıştırılıyor.
- **Tekrar deneme kuralı:**
  - Yalnızca geçici hatalar tekrar deneniyor. En fazla `rest.max_retries` (5) kez; üst sınırlı üstel bekleme + jitter ile.
  - 429/418 geldiğinde varsa `Retry-After` değerine uyuluyor; tüm bütçe bekliyor.
  - 401/403, -1121 ve diğer 4XX için **tekrar deneme yok**.
  - Eskiden geçmiş yüklemesi sonsuza kadar deniyordu. Şimdi başarısız olursa hata o sembolde görünüyor. Geçici hatada yükleme 300 sn sonra yeniden kuyruğa giriyor.
- **İstekleri azaltma:**
  - Aynı sembolün onarımları birleştiriliyor (tek uçuşta istek, aralıklar birleşiyor).
  - Zaten dolmuş mumlar istenmiyor.
  - kline LIMIT değeri eksik mum sayısına göre seçiliyor (1 mum → ağırlık 1).
  - 15m doğrulama istekleri semboller arasında 20 sn'ye yayılıyor.
  - premiumIndex sembolsüz tek istekle alınıyor (ağırlık 10; eskiden N).
  - fundingRate `limit=200` ile 500/5dk penceresinde.
  - fundingInfo ve exchangeInfo süreli önbellekte (sembol başına tekrar yok).
  - aggTrade REST onarımı kapalı. Doldurduğu işlemler hiçbir özellikte kullanılmıyordu; boşluk yine sayılıyor ve gösteriliyor. `rest.agg_trade_repair` ile açılabilir.
- **Eşzamanlılık:** OI ve OI geçmişi yoklaması en fazla 4 paralel. Aynı anda en fazla 8 REST isteği; ayrı havuz ve havuz bekleme metriği var.
- **Sınırlar koda gömülü değil:**
  - Ağırlık bütçesi exchangeInfo `REQUEST_WEIGHT` değerinden ve `X-MBX-USED-WEIGHT-1M` başlığından geliyor. Kaynak arayüzde yazıyor.
  - Uç nokta pencereleri `config.yaml` içinde, `rest.endpoint_limits` altında.
- **Sonuç:** yeniden bağlanma talebi 100 sembolde 3500 → 600 ağırlık. Bütçeyle karşılanma süresi 2,9 dk → 0,5 dk.

**WebSocket**

- Okuyucu yalnızca çerçeveyi alıp zaman damgası ve sıra numarası veriyor, sonra sınırlı kuyruğa koyuyor. Kuyruk kapasitesi `ws.ingest_queue_max` = 20.000.
- Tek bir işleyici sırayla işliyor. Bağlantı açılma/kapanma kayıtları da aynı kuyruktan geçiyor, böylece sıra korunuyor.
- Kuyruk dolunca yalnızca o okuyucu bekliyor; **mesaj atılmıyor**. Dolma sayısı ve bekleme süresi ölçülüyor.
- Kuyrukta ölçülenler: uzunluk, en eski bekleyen mesajın yaşı, işleme gecikmesi (p95 ve en yüksek).
- 24 saatlik yenileme bağlantı başına `23 sa − [0..1 sa]` rastgele zamanda yapılıyor. Tarama grupları 1 sn arayla bağlanıyor.
- Yeniden bağlanma beklemesi jitter'lı.
- Kapanış kodu ve son mesaj zamanı kaydediliyor.
- Bağlantı geri gelince yalnızca eksik mum aralığı REST ile isteniyor.
- Mumlar `(sembol, aralık, open_time)` anahtarıyla tekilleştiriliyor (`dup_closed`).
- Açık mum hiçbir zaman kapanmış mum olarak kullanılmıyor (`x=false` mum yalnızca `open_bar` olur).
- Sıra dışı (eski) olaylar akış başına sayılıyor ve örneklenerek loglanıyor: `OUT_OF_ORDER`.

**Ortam**

- `market_data.source_environment: MAINNET_PUBLIC` ve `order_environment: BINANCE_DEMO` artık açıkça yazılı.
- REST/WS adresleri yazılan ortamla uyuşmazsa uygulama açılmıyor.
- Farklı ortam kullanımı `allow_cross_environment: true` ile açıkça onaylanmalı. Arayüzde etiket var.
- Demo exchangeInfo (halka açık, anahtarsız) saatte bir okunuyor ve kayda geçiyor (`sys.order_env_info`), böylece REPLAY'de de aynı kapsam görülüyor.

## 3. Sembol başına kalite durumu nasıl üretiliyor

`data_agent/quality.py` → `data_status()`. Kural sırası ilk eşleşmede durur:

1. **UNSUPPORTED_IN_ENVIRONMENT:** aşağıdakilerden biri geçerliyse.
   - Sembol veri ortamının exchangeInfo listesinde yok (`NOT_IN_ENVIRONMENT`).
   - TRADING değil (`CONTRACT_STATUS:...`).
   - USDT perpetual değil (`MARKET_TYPE:...`).
   - Bu sembol için Binance -1121 döndü.
   - Demo listesinde yok veya TRADING değil (`ORDER_ENV_...`).
2. **SOURCE_UNAVAILABLE:** sembolün kendi WS bağlantısı kopuk ya da kendi REST kaynağı hata veriyor.
3. **INSUFFICIENT_HISTORY:** geçmiş yükleniyor, yükleme başarısız oldu (`BACKFILL_FAILED:<sınıf>:<HTTP>:<kod>`), yeterli mum yok ya da funding geçmişi bekleniyor.
4. **STALE:** zorunlu bir canlı özellik tazelik sınırını aşmış.
5. **READY:** tüm zorunlu özellikler geçerli ve taze.
6. **DEGRADED:** diğer her durum. Örneğin boşluk var, defter eşitleniyor ya da geçersiz mesaj geldi. Neden kodları listelenir.

Demo kapsamı okunamazsa durum UNKNOWN olarak gösterilir; sembol desteklenir **varsayılmaz**.

Bu kod mevcut kalite durumunun (`state`) **yerine geçmez**. Risk kuralları değişmedi:

- Kötü veri yine yalnızca o sembolde yeni girişi engelliyor. Demo'da olmayan sembol zaten `SYMBOL_NOT_ON_TESTNET` ile engelleniyordu.
- Açık pozisyon yönetimi, stop ve kapama etkilenmiyor.

Durumun göründüğü yerler:

- Sağlık ve bar paketleri: `quality.data_status`
- Orkestratör kaydı: `data.data_status`, `data_status_why`, `data_env`
- Strateji kaydı: `data_status`
- Log: `DATA_STATUS`, `BACKFILL_FAILED`
- **Veri / Ajan Durumu** sayfası

Sentetik mum veya son fiyatla doldurma yapılmıyor. Geçmiş yüklemesinin kaynağı ve aralığı sembolde gösteriliyor.

## 4. 10 / 25 / 50 / 75 / 100 sonuçları

### Yerel ölçüm

Gerçek kod, sentetik girdi. 2 çekirdekli sandbox. Dosyalar: `OLCEK_YUK_OLCUMLERI/offline_1_*` (değişiklik öncesi) ve `offline_2_*` (sonrası).

| Sembol | Isınma kesintisi eski → yeni | kline µs/mesaj eski → yeni | Döngü doyması (mesaj/sn) eski → yeni | Yeniden bağlanma ağırlığı eski → yeni | Bütçeyle süre eski → yeni |
|---|---|---|---|---|---|
| 10 | 0,75 sn → 0,09 sn | 125 → 29 | 22.831 → 50.813 | 350 → 60 | 0,29 → 0,05 dk |
| 25 | 1,96 sn → 0,16 sn | 205 → 30 | 14.723 → 51.072 | 875 → 150 | 0,73 → 0,12 dk |
| 50 | 4,39 sn → 0,27 sn | 330 → 32 | 10.030 → 45.537 | 1750 → 300 | 1,46 → 0,25 dk |
| 75 | 7,11 sn → 0,40 sn | 544 → 30 | 6.375 → 51.020 | 2625 → 450 | 2,19 → 0,38 dk |
| 100 | 10,4 sn → 0,55 sn | 678 → 31 | 5.294 → 48.543 | 3500 → 600 | 2,92 → 0,50 dk |

Tablodaki "eski" sütunların kaynağı:

- **Mesaj maliyeti:** değişiklik öncesi kodun gerçek çalıştırmasından.
- **Isınma:** coin başına ölçülen sürelerin toplamı. Eski döngü araya girmiyordu, bu yüzden toplam tek kesintiye eşit.
- **Yeniden bağlanma:** motorun ürettiği gerçek istekler eski kurallarla ağırlıklandırıldı.

Sembol başına satırlar da dosyalarda. Ağ yokken ölçülemeyen alanlar (eksik mum, tekrar deneme, kaynak hatası) sembol başına "N/A" olarak yazılı.

### Canlı ölçüm

**Yapılamadı: kaynağa erişilemedi.** Proxy CONNECT 403 döndü; Binance'ten HTTP yanıtı yok. Hiçbir seviye ölçülmedi.

Kendi makinende `live` modu çalıştırınca her sembol için şunlar kaydedilir:

- REST başarısı, gecikme (p50/p95), tekrar deneme sayısı
- HTTP durumu ve Binance kodu/mesajı, `X-MBX-USED-WEIGHT-1M` ve `Retry-After`
- eksik mum, geç kapanan mum, aggTrade id boşluğu
- akış başına mesaj hızı, en büyük boşluk, olay gecikmesi
- bağlantı kapanış kodları
- Demo kapsamı
- veri durumu

Sonuçlar Veri / Ajan Durumu sayfasında karşılaştırmalı tabloda görünür.

## Testler

- `tests/test_scaling.py` içinde 23 yeni test var. Hepsi sahte ağ kullanıyor ve hepsi geçti.
- Tüm paket: 478 geçti, 1 atlandı.
- Sayfa sentetik fixture ile render edildi; JS hatası yok.

## Korunanlar

- Strateji giriş/çıkış kuralları, risk kuralları ve emir davranışı değişmedi.
- Demo/Testnet ayarı değişmedi.
- Mainnet'e emir yok.
- Sembol sayısı azaltılmadı.
- Veritabanından hiçbir kayıt silinmedi.
- Hiçbir kayıtta API anahtarı veya istek URL'si saklanmıyor. Uç nokta istatistiklerinde yalnızca yol ve oran başlıkları tutuluyor.

## Kaynaklar

- [General Info (USDⓈ-M)](https://developers.binance.com/docs/derivatives/usds-margined-futures/general-info): IP ağırlığı başlıkları, 429/418, 4XX/5XX, -1121, Demo adresleri.
- [WebSocket Market Streams / Connect](https://developers.binance.com/docs/derivatives/usds-margined-futures/websocket-market-streams/Connect): 24 sa ömür, 3 dk ping / 10 dk pong, 10 kontrol mesajı/sn, bağlantı başına 1024 stream.
- [Important WebSocket Change Notice](https://developers.binance.com/docs/derivatives/usds-margined-futures/websocket-market-streams/Important-WebSocket-Change-Notice): `/public` ve `/market` ayrımı.
- [Market data REST API](https://developers.binance.com/docs/derivatives/usds-margined-futures/market-data/rest-api): klines, aggTrades (20), openInterest (1), premiumIndex (1/10), fundingRate pencereleri.
- [Order Book](https://developers.binance.com/docs/derivatives/usds-margined-futures/market-data/rest-api/Order-Book): depth ağırlıkları.
