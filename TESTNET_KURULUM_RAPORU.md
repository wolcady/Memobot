# Binance USDⓈ-M Futures TESTNET/DEMO — kurulum raporu

> **Durum:** Kod hazır ve sahte (fixture) bir demo borsasına karşı test edildi. **Gerçek Binance demo hesabıyla bağlantı bu ortamdan denenemedi** (geliştirme ortamının ağ erişimi Binance'e kapalı). Sizin demo API anahtarınızla "Bağlantıyı Kontrol Et" ve "Test emri gönder" adımları başarıyla geçmeden bu bağlantı **çalışıyor sayılmamalıdır**.

## 1. Kullanılan resmi uç noktalar
Binance geliştirici belgeleri, 2026-11-25'te kontrol edildi.

| Amaç | Uç nokta | Kaynak |
|---|---|---|
| Demo/Testnet REST tabanı | `https://demo-fapi.binance.com` | [USDⓈ-M General Info](https://developers.binance.com/docs/derivatives/usds-margined-futures/general-info) |
| Demo/Testnet WS tabanı | `wss://demo-fstream.binance.com` | aynı sayfa |
| Sunucu erişimi / zaman | `GET /fapi/v1/ping`, `GET /fapi/v1/time` | |
| Hesap (salt okunur) | `GET /fapi/v1/accountConfig`, `GET /fapi/v3/account`, `GET /fapi/v3/balance`, `GET /fapi/v3/positionRisk`, `GET /fapi/v1/openOrders` | |
| Sembol kaldıraç / marjin tipi | `GET /fapi/v1/symbolConfig` | [Symbol Configuration](https://developers.binance.com/docs/derivatives/usds-margined-futures/account/rest-api/Symbol-Config) |
| Filtreler, mark fiyatı | `GET /fapi/v1/exchangeInfo`, `GET /fapi/v1/premiumIndex` | |
| Giriş / çıkış / test emri | `POST`, `GET`, `DELETE /fapi/v1/order` (MARKET, LIMIT, `reduceOnly`) | |
| Dolum ve komisyon | `GET /fapi/v1/userTrades` | |
| Koruyucu stop / hedef | `POST`, `GET`, `DELETE /fapi/v1/algoOrder` (`algoType=CONDITIONAL`, `STOP_MARKET` / `TAKE_PROFIT_MARKET`, `reduceOnly`, `workingType`) | [New Algo Order](https://developers.binance.com/docs/derivatives/usds-margined-futures/trade/rest-api/New-Algo-Order), [Query/Cancel Algo Order](https://developers.binance.com/docs/derivatives/usds-margined-futures/trade/rest-api/Query-Algo-Order) |
| Kullanıcı veri akışı | `POST` / `PUT /fapi/v1/listenKey` + WS | [User Data Streams](https://developers.binance.com/docs/derivatives/usds-margined-futures/user-data-streams) |
| Onaylı hizalama (isteğe bağlı) | `POST /fapi/v1/marginType`, `POST /fapi/v1/leverage` | |

**Belgelerden çıkan önemli notlar:**
- **Koşullu emirler:** [Change Log](https://developers.binance.com/docs/derivatives/change-log)'a göre 2025-12-09'dan beri `STOP_MARKET`, `TAKE_PROFIT_MARKET` vb. `/fapi/v1/order` ile gönderilemez (hata `-4120`). Bu yüzden algo uç noktası kullanıldı.
- **Algo emir sorgulama/iptal:** yalnızca `algoId` veya `clientAlgoId` alır; sembol parametresi gönderilmez.
- **Özel akış yolu (ana ağ):** Mart 2026'da `/private/ws?listenKey=…&events=…` oldu; eski `/ws` yolları 2026-04-23'te kapatıldı ([WebSocket değişiklik notu](https://developers.binance.com/docs/derivatives/usds-margined-futures/websocket-market-streams/Important-WebSocket-Change-Notice)).
- **Özel akış yolu (demo):** belgede yazmıyor. Uygulama **aynı demo sunucusunda** sırayla `/private/ws?listenKey=…&events=…`, `/private/ws?listenKey=…` ve `/ws/<listenKey>` yollarını dener ve hangisinin bağlandığını gösterir. Ana ağa geçiş yoktur.
- **REST adresi çelişkisi:** User Data Streams sayfası testnet REST için hâlâ `testnet.binancefuture.com` gösteriyor. Bu adres de yalnızca TESTNET için izin listesinde; birincil adres `demo-fapi.binance.com`.

## 2. API anahtarı nasıl girilir
1. Binance'te **Futures Demo Trading / Testnet** için ayrı bir API anahtarı oluşturun. Ana ağ anahtarı kullanmayın; uygulama bu aşamada kabul etmez.
2. Anahtarda para çekme ve transfer izinleri kapalı olsun. Memobot'ta bu izinleri kullanan hiçbir çağrı yoktur.
3. **Windows'ta** Memobot'u kendi kullanıcınızla çalıştırın: anahtar DPAPI ile şifrelenir. **Diğer sistemlerde** `pip install cryptography` yapın ve 32 baytlık ana anahtarı `MEMOBOT_SECRET_KEY` ortam değişkenine koyun. Güvenli saklama yoksa anahtar diske yazılmaz.
4. Binance Bağlantısı → **TESTNET-DEMO** seçin → API Key / Secret → **Güvenli Kaydet** → **Bağlantıyı Kontrol Et**.
   - Secret maskeli gösterilir, hiçbir yanıtta veya kayıtta döndürülmez.
   - Anahtar config, kaynak kod veya Git'e yazılmaz.
   - Kimlik uç noktaları yalnızca 127.0.0.1'den çalışır.

## 3. Bağlantı kontrolü
Kontrol emir oluşturmaz, iptal etmez, pozisyon kapatmaz. Ekranda ayrı ayrı gösterilenler:
1. Demo sunucusuna erişim ve sunucu saati farkı.
2. İmzalı, salt okunur hesap okuması: bakiye, pozisyon sayısı, pozisyon modu.
3. Kullanıcı veri akışı. Kontrol başarılıysa salt okunur olarak başlar. Gösterilenler: bağlantı, yeniden bağlanma, listenKey yenileme sayısı (30 dakikada bir), son olay ve kullanılan yol.
4. Son başarılı kontrol zamanı ve son hatanın anlaşılır nedeni.

## 4. Emir akışı (TESTNET/DEMO)
- **Ne zaman emir gider:** Çalışma ortamı **TESTNET-DEMO** olmalı ve ayrı **TESTNET otomatik işlem** anahtarı açık olmalı (onaylı; varsayılan ve her açılışta KAPALI). Ayrıca son 6 saatte başarılı kontrol, bağlı kullanıcı akışı, one-way mod, tek varlık marjini ve `canTrade` gerekir. Bunlardan biri eksikse emir gitmez; neden ekranda yazar.
- **Aynı karar:** PAPER'daki Koordinatör + Risk onayı (aynı miktar, stop, hedef) demo hesabına da yönlendirilir. PAPER değişmeden sürer.
- **Giriş öncesi:**
  - kaldıraç ve marjin tipi Risk ayarıyla (3x, ISOLATED) aynı olmalı;
  - exchangeInfo filtreleri uygulanır;
  - demo bakiyesi yeterli olmalı;
  - stop demo fiyatının doğru tarafında olmalı (demo fiyatları ana ağdan farklıdır).

  Uyuşmazlıkta emir gönderilmez. Kaldıraç ve marjin yalnızca kullanıcı onayıyla, "Kaldıraç/marjini hizala…" ile değiştirilir.
- **Emirler:**
  - Giriş MARKET emridir; koruyucu stop ve hedef reduce-only algo emirleridir (tetik: `MARK_PRICE`).
  - Stop girişe doğru, tick'e yuvarlanır.
  - Stop yerleştirilemezse pozisyon reduce-only ile kapatılır.
  - Takip stopu ve strateji stopunda önce yeni stop doğrulanır, sonra eskisi iptal edilir; gevşetilmez.
  - Strateji çıkışı ve manuel kapatma, güncel demo pozisyonu kadar reduce-only MARKET emridir; ters pozisyon açılmaz.
  - Pozisyon sıfırlanınca kalan koruyucu emirler iptal edilir. Borsada tetiklenen stop/hedef 10 saniyede bir (ve akış olayında hemen) algılanır.
- **Belirsiz yanıt (zaman aşımı / -1007 / -1006):**
  - Emir körlemesine yeniden gönderilmez; önce client ID ile sorgulanır.
  - Giriş hiçbir zaman yeniden gönderilmez.
  - Koruyucu emir, yokluğu doğrulanırsa aynı client ID ile bir kez yeniden gönderilir (aynı ID ikinci emri engeller).
- **Kayıt:** istek (imzasız parametreler), yanıt, Binance orderId/algoId, gerçekleşen miktar ve ortalama fiyat, komisyon ve durum `data/testnet_exec.db` içine yazılır. PAPER kayıtlarından ayrıdır. API key, secret ve imza kayda geçmez.

## 5. Kontrollü deneme
"Test emri gönder…" yalnızca TESTNET-DEMO'da çalışır; otomatik işlem açık olmasa da kullanılabilir. Önce plan gösterilir (sembol, yön, tür, miktar, fiyat), açık onay istenir. Plan 2 dakika geçerlidir ve bir kez kullanılır.
- **LIMIT:** oluştur → sorgula → iptal → iptali doğrula. Fiyat piyasanın %5 altındadır, dolması beklenmez.
- **Tam tur:** MARKET ile küçük LONG → dolum → reduce-only algo stop → sorgula → iptal → reduce-only kapat → pozisyon 0. Demo ücreti oluşur.

## 6. Doğrulananlar (yalnızca sahte demo borsasıyla)
- `tests/test_testnet_exec.py`: 15 test. Tam takım: **302 geçti, 1 atlandı**.
- PAPER davranışı değişmedi: orkestratör testleri ve aynalama varken / yokken aynı sonuç.
- Tüm çağrılar yalnızca `demo-fapi.binance.com` hostuna gitti. Yanlış yapılandırılmış ana ağ adresi engellendi ve hiçbir istek gönderilmedi.
- Bağlantı kontrolü emir uç noktası çağırmaz. Onaysız test emri ve otomatik emir gönderilmez.
- Uzlaştırma çalışıyor: zaman aşımında mükerrer emir oluşmadı, giriş yeniden gönderilmedi.
- Koruyucu emir sırası (önce yeni), reduce-only kapanış, borsa tetiklemesi algılama ve kardeş emri iptali çalışıyor.
- Arayüz 1300 ve 400 piksel genişlikte kontrol edildi; JavaScript hatası ve yatay taşma yok.

## 7. Doğrulanamayanlar (sizin demo anahtarınızla denenmeli)
1. **Gerçek demo erişimi:** `demo-fapi.binance.com` erişimi, imza ve hesap okuması. Hesabınız veya bölgeniz nedeniyle demo kapalıysa kontrol "başarısız" gösterir; ana ağa geçilmez.
2. **Demo kullanıcı veri akışının WS yolu:** hangi yolun bağlandığı Bağlantı sayfasında görünecek.
3. **Algo uç noktaları demo ortamında:** `/fapi/v1/algoOrder` ve `symbolConfig`'in demo'daki davranışı ve hata kodları. "Tam tur" denemesi bunu doğrular.
4. **algoStatus değerleri:** tetiklenen koruyucu emir için gelen değer (belgede TRIGGERED/FINISHED); çıkış nedeni buna göre belirlenir.
5. **Demo fiyat farkı:** demo fiyatları ana ağdan farklı olduğundan bazı sinyallerde stop yanlış tarafta kalabilir. Bu durumda emir gönderilmez ve neden kaydedilir.
6. **Yeniden başlatma:** otomatik işlem kapalı açıldığı için açık demo işlemlerinin izlenmesi otomatik işlem yeniden açılınca sürer. O arada borsadaki stop/hedef emirleri pozisyonu korumaya devam eder.

## 8. Değişen davranışlar
- **LIVE kilidi:** ana ağ anahtarı kaydetme, LIVE bağlantı testi ve LIVE senkronu bu aşamada kapalı (`binance_link.live_keys_accepted: false`). Eski LIVE testleri yalnızca test içinde kilit açılarak çalışır.
- **Kaldırılan panel:** eski "TESTNET emir kabul testi" (`/fapi/v1/order/test`) paneli kaldırıldı; yerine gerçek oluştur/sorgula/iptal adımlarını yapan kontrollü deneme geldi. Arka uç rotası yerinde duruyor.


---

## Yama 2 (26.11.2026) — gece demo emirlerinin atlanması

**Gözlenen (kullanıcının 26.11.2026 07:20 ekranı):** 7 sinyal demo hesabına gönderilmedi (SKIPPED).
- `MARGIN_TYPE_MISMATCH:CROSSED≠ISOLATED`, `LEVERAGE_MISMATCH:20≠3.0` — demo hesabında semboller Binance varsayılanı
  (CROSSED, 20x); Risk Yöneticisi ISOLATED / 3x ile boyutlandırıyor. Her yeni sembolde tekrar eder.
- 03:15 sonrası `CONNECTION_CHECK_REQUIRED` — son başarılı bağlantı kontrolü 21:18'deydi; 6 saatlik geçerlilik doldu ve
  otomatik işlem tamamen durdu.
- `SYMBOL_NOT_TRADING:PENDING_TRADING` (EVAAUSDT) — doğru atlama; değişmedi.

**Düzeltmeler**
1. *Demo kaldıraç/marjini otomatik hizala* (yeni onay kutusu, varsayılan KAPALI, açmak için onay penceresi):
   açıkken giriş anında yalnızca engeller kaldıraç/marjin farkıysa ve o sembolde demo pozisyonu yoksa
   `POST /fapi/v1/marginType` + `POST /fapi/v1/leverage` (yalnızca demo host) çağrılır, ayar yeniden okunur, kalan engel
   yoksa emir gönderilir. Başarısızsa giriş atlanır ve nedeni kaydedilir (`AUTO_ALIGN`). Onay `data/testnet_prefs.json`
   içinde yalnızca `{"auto_align": true/false}` olarak saklanır; kutu kaldırılarak geri alınır. Otomatik işlem anahtarı
   yine her açılışta KAPALI başlar.
2. *Otomatik salt okunur bağlantı kontrolü*: otomatik işlem açıkken kontrol 30 dakikada bir (başarısızsa 5 dakikada bir)
   kayıtlı anahtarla yenilenir; otomatik işlem açıldığında eski/eksik kontrol hemen yenilenir; akış durmuşsa başarılı
   kontrolden sonra yeniden başlatılır. Emir/iptal/kapatma yapmaz. Başarısızlık `AUTO_CHECK_FAILED` olarak kayda düşer.
3. *Futures işlem izni*: demo hesabı bu anahtarla bir emri kabul ettiyse ve canTrade=True ise "başarılı" gösterilir.
4. *Ortalama dolum fiyatı*: yanıtta `avgPrice` yoksa emir bir kez sorgulanır, yine yoksa dolumlardan (userTrades)
   hacim ağırlıklı ortalama hesaplanır (R ile hesaplanan hedef bu fiyata bağlı).
5. Özel akış yolu, bağlantı kurulduysa "(bağlandı: …)" olarak gösterilir.

**Testler:** tests/test_testnet_exec.py +9 test (sahte demo borsası, TEST FIXTURE). Tüm paket: 313 geçti, 1 atlandı.
**Gerçek demo hesabında henüz doğrulanmadı:** otomatik hizalama ve 30 dakikalık kontrol — kullanıcının bir sonraki
çalıştırmasında doğrulanacak.
