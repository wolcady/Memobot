# Strateji Performansı · Haberin karara etkisi · Kapanış kaynakları — 28.11.2026

Yeni rapor dosyası; önceki raporlar değiştirilmedi.

**Önceki işlerle ilişkisi.** İsteğin bir bölümü önceki iki çalışmada zaten yapılmıştı:
- `PORTFOY_PUAN_HABER_RAPORU.md`: işlem defteri, uzlaştırma, Portföy, Haber Merkezi.
- `OLCEK_VERI_HATTI_RAPORU.md`: 50+ sembolde veri hatası.

Bu çalışmada kod incelenip yalnızca **eksik kalan** kısımlar eklendi. İkinci bir işlem, risk, haber veya puan sistemi kurulmadı.

## 1. Veri akışı kapasite sorunu (10/25/50/75/100 sembol)

Ayrıntılar `OLCEK_VERI_HATTI_RAPORU.md` dosyasında, ham ölçümler `OLCEK_YUK_OLCUMLERI/` klasöründe. Gerçek kod üzerinde ölçülen kök nedenler:

- **Mesaj başı işlem maliyeti sembol sayısıyla birlikte artıyordu (O(N²)).** Taranan coinlerin açık kline mesajları her seferinde tüm sembollerin durumunu ve kill-switch kaydını SQLite'tan yeniden okuyordu.
  - kline: 10 sembolde 125 µs/mesaj, 100 sembolde 678 µs/mesaj.
  - Saniyede işlenebilen mesaj: 22.800'den 5.300'e düşüyordu.
- **Coin ısınması olay döngüsünü kilitliyordu.** 100 sembolde 10,4 sn tek blok oluşuyordu. Tazelik sınırı 5 sn olduğu için tüm semboller birlikte STALE'e düşüyordu.
- **Yeniden bağlanma REST fırtınası.** 100 sembolde 3500 ağırlık, yani bütçenin yaklaşık 2,9 dakikası.
- **fundingRate limit=1000 kullanımı.** Bu limit 100 istek / 5 dk penceresine giriyor; 100 sembolde sınır aşılıyordu.

Düzeltmeden sonra:
- Mesaj maliyeti 15–31 µs ve sembol sayısından bağımsız.
- En uzun ısınma kesintisi 0,55 sn.
- Yeniden bağlanma maliyeti 600 ağırlık.

**Canlı ölçüm yapılamadı.** Bu ortamdan Binance'e erişilemiyor (proxy 403). Kaynağa erişilemediği açıkça kaydedildi; sonuç uydurulmadı. Kendi bilgisayarında `python -m data_agent.loadtest live --duration 120` ile canlı ölçüm alınabilir.

## 2. Bu çalışmada eklenen / değişenler

**Strateji Performansı sayfası** (yeni: `memobot/strategy_perf.py`, `/api/strategy-performance`, arayüzde "Strateji Performansı" sekmesi)
- **Kartlar:** Kayıtlı 16 stratejinin hepsi strateji kayıt listesinden otomatik gelir. Kodda sabit ad yok.
- **Grup ayrımı:** Gruplar strateji + sürüm (kod sürümü + ayar hash'i: mum aralığı, parametreler, saatler) + piyasa üzerinden ayrılır. Farklı ayarlar tek skorda birleşmez. Eski gruplar "Ayar grubu" seçicisinden görülebilir.
- **Kartta gösterilenler:**
  - açılan, hâlen açık, kapanmış ve puanlanabilir işlem sayıları;
  - performans skoru (aritmetik ortalama) ve güven skoru;
  - net PnL, ortalama R, kâr faktörü, K/Z/B sayıları;
  - piyasa, mum aralığı, semboller, parametreler ve ayarın kaynağı.
- **20 işlem eşiği:** Puanlanabilir kapanmış işlem sayısı 20'nin altındaysa gerçek bir sayaç gösterilir ("7 / 20 kapanmış işlem · 13 kapanmış işlem daha gerekli") ve skorlar gizlenir. 20'ye ulaşınca sayaç kalkar, skorlar görünür. Bir düzeltmeyle sayı tekrar 20'nin altına düşerse sayaç geri gelir.
- **Sayaca katılmayanlar:**
  - açık işlemler;
  - `UNRATED_MISSING_RISK` ve `UNRATED_INCOMPLETE_RECONCILIATION` işlemleri (nedenleriyle listelenir);
  - MANUAL/UNASSIGNED pozisyonlar.
- **Filtreler ve sıralama:** piyasa, sembol, mum aralığı, tarih ve sürüm filtreleri; performans, güven veya net PnL'ye göre sıralama.
- **Açıklama:** Güven skorunun kazanma olasılığı olmadığı sayfada açıkça yazılı.
- **Giriş anı ayar kaydı:** Yeni işlemlerde piyasa, mum aralığı, parametreler, ayar hash'i ve kod sürümü girişte kaydedilir (`strategy_config`, `testnet_exec` → `entry_snapshots`).
  - Bu kayıt olmayan eski işlemlerde ayar yalnızca sürüm anahtarı güncel ayarla eşleşirse gösterilir; yoksa "kaydedilmemiş" yazılır.

**Haber bağlamı ve sinyal puanı** (`orchestrator/signal_score.py`, sürüm `signal-score-1.1`)
- **Haber puan ölçeği** artık istekteki gibi:

  | Puan | Anlamı |
  |---|---|
  | 100 | doğrulanmış güçlü destek |
  | 75 | destek |
  | 50 | tarama başarılı, haber yok |
  | 25 | çelişen haber |
  | 0 | yöne karşı doğrulanmış kritik olay |

  Birden fazla haber varsa en olumsuz olanı belirler.
- **Önceki davranıştan farklar:**
  - Doğrulanmamış destekleyici haber eskiden 50 alıyordu, şimdi 75 alıyor.
  - Kaynak çalışmadığında eskiden haber bileşeni 50 sayılıyordu. Artık bileşen **bilinmiyor** kaydediliyor, puan **KISMİ** gösteriliyor (en fazla 90) ve eksik bileşen yazılıyor.
  - `CONFLICTING_REPORTS` da aynı şekilde işleniyor.
- **Sıralama:** Eş zamanlı adaylar sıralanırken kısmi puanların bilinen kısmı kullanılır; eksik bileşene iyimser değer verilmez. Bu, sıralamada küçük ve bilinçli bir davranış değişikliğidir. Emirlere ve risk limitlerine dokunmaz.
- **Geçerlilik süreleri:** Olay türüne göre geçerlilik süresi var (makro 12 sa, transfer 2 sa, regülasyon 72 sa …). Süreler yapılandırılabilir; Haberler sayfasındaki "Haberin karara etkisi" panelinde düzenlenir. Süresi dolan haber kararda kullanılmaz. Haber akışında her olayın "geçerli: … tarihine kadar" bilgisi görünür.
- **İşlem karar açıklamasına eklenenler:**
  - Her bileşenin katkısı "puan / azami" biçiminde (örn. haber **7,5 / 10**).
  - Kısmi puan uyarısı.
  - Karar anındaki haberler: özet, kaynak bağlantısı, yayın ve alınma zamanı, eşleşen coin, doğrulama seviyesi, bağımsız kaynak sayısı, etkisi.
  - Veto notu.
- **README:** "Haberin karara etkisi" bölümüne dört örnek eklendi.

**Kapanış kaynakları** (`binance_link/ledger.py`)
- Binance'in başlattığı kapanışlar artık ayrı kaynak olarak kaydediliyor: `LIQUIDATION`, `ADL`, `SETTLEMENT`, `DELIVERY`. Önceden hepsi `BINANCE_OTHER` altındaydı.
- İstekteki adlarla eşleşme: `UI_MANUAL` = `MEMOBOT_MANUAL`, `STOP` = `STOP_LOSS`.
- Döngüler fill'lerden yeniden kurulduğu için eski kayıtlar da bir sonraki senkronda doğru kaynağı alır. Hiçbir kayıt silinmez.

## 3. İstekte olup daha önce yapılmış olanlar (değiştirilmedi)

- **Binance Demo uzlaştırması:**
  - REST + User Data Stream;
  - fill, income ve funding kayıtlarında idempotent tekilleştirme;
  - kısmi kapanışların tek döngüde birikmesi;
  - MANUAL/UNASSIGNED işaretleme.
- **PnL hesabı:**
  - Gerçekleşen PnL yalnızca fill'lerden alınır. Income satırları yalnızca çapraz kontrol içindir, böylece aynı tutar iki kez sayılmaz.
  - Funding işaretiyle birlikte hesaba katılır.
  - USDT dışı varlıkla ödenen komisyon, olay dakikasındaki kurla çevrilir ve kullanılan kur kaydedilir.
- **Risk ve işlem puanı:**
  - Risk = |giriş − ilk stop| × miktar × exchangeInfo'dan doğrulanan çarpan.
  - Risk hesaplanamazsa `UNRATED_MISSING_RISK`.
  - İşlem puanı ve WIN/LOSS/BREAKEVEN sonucu.
- **Portföy sayfası:** günlük/haftalık/aylık/tüm dönem, filtreler, grafikler; gerçekleşmemiş ve gerçekleşmiş PnL ayrı.
- **Haber Merkezi:**
  - Kaynaklar: Binance duyuru ve basın, CryptoPanic (anahtar gerekir), CoinDesk, Cointelegraph, Whale Alert (anahtar gerekir), SEC, Fed, BTC/ETH resmî kaynakları.
  - Varlık sicili, etkin coin evreninin otomatik kapsanması, tekilleştirme, doğrulama seviyeleri, büyük transfer kayıtları.
- **Veritabanı migration'ları:** sürümlü ve ileri yönlü. Açılışta hiçbir veri silinmez.

## 4. Testler

- Tüm paket: **485 geçti, 1 atlandı**.
- Yeni testler:
  - `tests/test_strategy_perf.py` (5 test): 20 işlem öncesi sayaç ve sonrası skorlar; düzeltme sonrası sayacın geri gelmesi; eksik risk kaydının puan almaması; ayar gruplarının ayrılması; kayıt listesinden dinamik kartlar; API; `LIQUIDATION`.
  - `tests/test_news_hub.py` içinde 2 yeni test: haber ölçeği 100/75/50/25/0, çelişki ve kısmi puan, 7,5/10 katkı, süresi dolmuş haber, ayarlanabilir süre.
- **Bilinçli olarak güncellenen eski test beklentileri:**
  - Kaynak yokken haber bileşeni artık 50 değil, bilinmiyor.
  - Doğrulanmamış destekleyici haber artık 75.
  - Tasfiye artık `LIQUIDATION`.
  - Karar açıklamasında yeni `PARTIAL` durumu kabul ediliyor.
- Testler gerçek emir göndermez; Binance ve haber verileri etiketli test fixture'larıdır.
- Strateji Performansı sayfası fixture verisiyle masaüstü ve 400 px genişlikte render edildi: JS hatası yok, yatay taşma yok.

## 5. Kalan dış bağımlılıklar

- Bu ortamdan Binance REST/WS ve haber siteleri erişilemedi (proxy 403). Canlı veri, Demo uzlaştırması ve kaynak taramaları gerçek bağlantıyla burada denenmedi.
- CryptoPanic ve Whale Alert anahtar gerektirir. Anahtar girilene kadar `API_KEY_REQUIRED` görünür.
- Kontrat adresleri doğrulanamadığı için varlık siciline eklenmedi; `data/asset_registry.json` üzerinden düzeltilebilir.
- BTC ve ETH dışındaki coinler için resmî proje blogu tanımlı değil.

## Korunanlar

- Strateji giriş/çıkış kuralları, risk limitleri, emir davranışı ve açık pozisyon yönetimi değişmedi.
- Demo/Testnet ayrımı korundu; mainnet'e emir yok.
- Anahtarlar şifreli depoda tutuluyor; loglarda ve arayüzde görünmüyor.

## Ek düzeltme (28.11.2026 21:00): Strateji Performansı boş görünüyordu / manuel kapanışlar

- **Olası neden:** Portföy yamasından önce açılan işlemlerin defter kaydında sürüm anahtarı yoktu. Bu işlemler "sürüm kaydı yok" grubuna düşüyordu, kart ise ilk olarak boş güncel grubu gösteriyordu. Sonuçta kartlarda 0 / 20 görünüyordu.
- **Düzeltme:**
  - Sürüm anahtarı ve mum aralığı, işlemin değiştirilemez karar kaydından (`decision_snapshot`) okunuyor; tahmin yapılmıyor.
  - Kart önce işlemi olan grubu gösteriyor. İşlemler birden fazla gruptaysa kartta uyarı çıkıyor.
- **Manuel kapanışlar:**
  - Botun açıp senin kapattığın işlemler zaten stratejisinde sayılıyordu. Artık kartta "manuel kapattıkların (N) bu stratejide sayılır" olarak ayrıca görünüyor.
  - Botun açmadığı pozisyonlar ayrı bir kartta sayılıyor ama puanlanmıyor (ilk stop / risk yok).
- **Tanılama:** Sayfada defterin son senkronu, son hatası, işlem sayıları, durumlar ve puanlanamama nedenleri gösteriliyor.
- **Test:** Paket 486 geçti, 1 atlandı.

## Ek düzeltme (28.11.2026 22:00): "coroutine 'LiveRunner.ws_loop' was never awaited" uyarısı

- **Neden:** Tarama grupları sırayla bağlansın diye eklenen bekleme. WebSocket döngüsü beklemeden *önce* oluşturuluyordu. Grup bu bekleme sırasında yeniden başlatılırsa (coin seçimi değişince) ya da bot kapanırsa, döngü hiç çalışmadan atılıyor ve Python bu uyarıyı veriyordu.
- **Etkisi:** Veri kaybı yok; bağlantılar yeniden kuruluyordu. Uyarı log'u kirletiyordu.
- **Düzeltme:** Döngü artık bekleme bittikten sonra oluşturuluyor (`memobot/scan.py`).
- **Test:** Yeni test eklendi. Paket 487 geçti, 1 atlandı.

## Ek (28.11.2026 23:50): İşlem başı azami teminat ayarı

**Yeni limit:** Risk Ayarları'na `max_margin_per_trade_usdt` eklendi ("İşlem başı azami teminat", USDT).
- Varsayılan 0 (kapalı). Mevcut davranış, kullanıcı değeri girene kadar değişmez.
- Boyutlandırma: `teminat × kaldıraç` değeri nominal üst sınır olarak diğer sınırların yanına eklenir. Bu limit pozisyonu yalnızca küçültebilir.
- Belirleyici sınır bu limit olduğunda karar kaydında `MARGIN_PER_TRADE_LIMIT` görünür.
- Değeri artırmak, ya da 0'a (kapalı) çekmek, gevşetme sayılır ve onay ister.

**Kaldıraç:** Arayüzde ayarlanmıyor. `config.yaml` içindeki `risk.leverage` kullanılıyor; değer en fazla `risk.max_leverage` (3) olabilir.

**Testler:** Paket 488 geçti, 1 atlandı.

## Ek (29.11.2026 00:10): Kaldıraç Risk Ayarları'ndan 1–20x

**Ne değişti**
- Risk Ayarları'na `leverage` alanı eklendi. Tam sayı, 1 ile 20 arası.
- `risk.max_leverage` varsayılanı 3'ten 20'ye çıkarıldı. Bu değer bir sert üst sınırdır; `config.yaml` ile düşürülebilir.
- Varsayılan kaldıraç yine 3. Kullanıcı değiştirmedikçe davranış aynı kalır.

**Ayarın etkisi**
- Risk Yöneticisi bu değeri boyutlandırmada (kaldıraç/teminat sınırı, işlem başı teminat sınırı) ve teminat hesabında kullanır.
- Binance Demo yürütücüsü de kaldıraç uyuşmazlığı kontrolünde ve hizalamada aynı değeri kullanır (`leverage_fn`).
- Kaldıracı artırmak gevşetme sayılır ve onay ister.
- Yalnızca yeni girişleri etkiler.

**Testler:** Paket 489 geçti, 1 atlandı.
