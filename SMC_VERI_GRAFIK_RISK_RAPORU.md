# SMC Stratejisi · BTC/ETH Veri Hataları · Telegram Grafikleri · Risk Ayarları — 28.11.2026

Bu rapor önceki raporların üzerine yazılmadı (yeni dosya). Kârlılık iddiası yoktur; hiçbir varsayılan değer kanıtlanmış optimum değildir.

**Doğrulama durumu (dürüst özet)**
- Test paketi: **433 geçti, 1 atlandı** (`python -m pytest -q tests/`). Paket temiz bir açılışta da çalıştırıldı (aşağıda).
- Uygulama bu ortamda başlatıldı ve arayüz ekran görüntüsüyle kontrol edildi. Ancak bu ortamın proxy'si Binance'e erişimi reddediyor (HTTP 403). Bu yüzden **gerçek Binance verisiyle canlı doğrulama yapılamadı.** Ekranda bu durum "SOURCE_UNAVAILABLE" olarak doğru biçimde görünüyor.
- Telegram'a gerçek gönderim denenmedi (token yok). `sendPhoto` sahte bir taşıyıcıyla test edildi.

---

## 1. Değişen / eklenen dosyalar

| Dosya | Değişiklik |
|---|---|
| `strategy_agent/suite/smc.py` | **YENİ.** Strateji 16 (SMC). |
| `strategy_agent/suite/strategies.py` | S16 kayda eklendi. S01–S15 kimlikleri, sınıfları ve ayarları değişmedi (S01–S10 kaynak hash testi geçiyor). |
| `strategy_agent/suite/agent.py` | Veri kalitesi strateji bağlamına geçiyor (yalnızca S16 okuyor). Karar grafiği kaydedici eklendi (salt okunur; backtest/replay'de kapalı). |
| `strategy_agent/suite/chart_spec.py` | **YENİ.** Her stratejinin grafikte çizdiği gösterge, seviye ve bölgeler. |
| `notify/chart.py`, `notify/chart_source.py` | **YENİ.** PNG çizimi (matplotlib Agg). Veri yalnızca kayıttan okunur. |
| `notify/telegram.py` | `sendPhoto` (multipart). Token hata metinlerinden temizleniyor. |
| `notify/messages.py` | Sinyal, risk reddi, açılış, doğrulanmış stop ve kapanış mesajlarına grafik isteği eklendi. |
| `notify/service.py` | Grafikli gönderim; hata olursa metne düşer ve sayaç tutulur. "charts" ayarı eklendi. Veri mesajlarına 30 dk bekleme süresi konuldu. |
| `data_agent/engine.py`, `state.py`, `assemble.py`, `view.py` | Hatalar sembol bazına indirildi (kök neden düzeltmesi). Olay kaydı ve görünüm eklendi. |
| `data_agent/runner.py` | Boşluk mumu (gap) isteği için sınırlı yeniden deneme eklendi. |
| `data_agent/main.py` | Grafik kaynağı bağlandı. |
| `risk_agent/manager.py` | 7 düzenlenebilir limit, ortam profilleri, önce-kaydet-sonra-uygula, kullanım görünümü. `update()` artık kaydedilen günlük zarar ve düşüş değerlerini kullanıyor. |
| `memobot/api.py` | `GET /api/risk/limits?env=…` ve `GET /api/risk/panel?env=…` eklendi. |
| `backtest/engine.py`, `memobot/backtest_service.py` | BACKTEST profili koşu başında kopyalanır ve koşu kaydında saklanır. |
| `ui/index.html` | Veri kartında olay tablosu. Risk Ayarları yeniden düzenlendi (ortam seçimi, gruplar, açıklamalar, kullanılan/limit, Vazgeç). Bildirimlerde grafik ayarı ve durumu. |
| `requirements.txt` | `matplotlib>=3.7` eklendi. Yoksa mesajlar metin olarak gider ve hata görünür. |
| `README.md` | Yeni bölüm notu ve test listesi. |
| `tests/test_smc.py`, `test_data_incidents.py`, `test_charts.py`, `test_risk_settings.py` | **YENİ** (48 test). |
| `tests/test_binance_demo.py`, `test_memobot.py`, `test_new_strategies.py`, `test_scan.py`, `test_trailing_stop.py` | Strateji sayısı (15→16) ve yeni limit alanları için güncellendi. |

---

## 2. Strateji 16 — SMC (`S16_SMC_SWEEP_MSS_RETEST`, sürüm 0.1.0)

- Araştırma adayıdır, **varsayılan olarak kapalıdır**. Varsayılan semboller BTCUSDT ve ETHUSDT'dir; LONG ve SHORT çalışır.
- Zaman dilimleri: giriş 15m, yön filtresi 1h. Yalnızca kapanmış mumlar kullanılır.
- Suite ajanı, bir 15 dk mumla aynı anda kapanan 1 saatlik mumu o 15 dk mum değerlendirilmeden önce işler. Bu yüzden "son kapanmış 1s mum" tam olarak karşılanır (testle doğrulandı).
- **SMC terimleri fiyat verisinden türetilmiş kurallardır. Bot kurumsal emir akışını veya "akıllı para" hareketini gözlemlemez.** Bu not strateji kurallarında, karar kaydında (`disclaimer`) ve grafik altında yazar.

### Sıra ve kurallar

Sıra sabittir: 1s yön → 15m sweep → MSS + displacement → FVG/OB retest → sinyal.

**1. 1s yön**
- Teyitli 1s pivot high'ın üzerinde 1s kapanış = yukarı kırılım → yalnızca LONG. Pivot low'un altında kapanış = aşağı kırılım → yalnızca SHORT.
- Yön, ters bir kırılım olana kadar korunur.
- Şu durumlarda sinyal yoktur:
  - kırılım yok (`HTF_NO_STRUCTURE_BREAK`);
  - aynı mumda iki yön birden kırılmış (`HTF_BOTH_SIDES_BROKEN_SAME_BAR`);
  - geçmiş yetersiz (`WARMUP`);
  - veri kalitesi READY/DEGRADED değil (`DATA_QUALITY_<durum>`).

**2. Likidite sweep'i**
- Yalnızca karar anında teyitli 15m pivotlar kullanılır.
- LONG: mum, önceki teyitli bir low'un altına iner ve aynı mumda o seviyenin üzerinde kapanır. SHORT bunun aynasıdır.
- Her seviye bir kez kullanılır. Seviyenin ötesinde kapanış "kırılım" sayılır ve seviye atılır.
- Kaydedilenler: süpürülen pivot, pivotun teyit zamanı ve sweep mumu.
- 1s yöne ters bir sweep sinyal üretmez: `SWEEP_AGAINST_HTF`.

**3. MSS (yapı kırılımı)**
- Seviye: sweep mumu kapandığında bilinen son internal pivot.
- Sweep'ten sonra en fazla 8 mum içinde bu seviyenin ötesinde ilk kapanış karar verir.
- Bu mum yön renginde olmalı ve gövdesi ≥ 1,0 × ATR14 olmalıdır. ATR, MSS mumundan önce bilinen değerdir.
- Bu koşul sağlanmazsa setup iptal olur: `MSS_WEAK_DISPLACEMENT` veya `MSS_BAR_WRONG_COLOUR`.
- Diğer iptaller: süre dolarsa `MSS_TIMEOUT`; MSS'ten önce sweep ucunun ötesinde kapanış olursa `SWEEP_EXTREME_BROKEN_BEFORE_MSS`.

**4. FVG ve Order Block**
- FVG: MSS mumu üç mumluk desenin ortasındadır.
  - LONG: 3. mumun low'u > 1. mumun high'ı; alan [1. high, 3. low].
  - FVG 3. mum kapanınca bilinir.
- OB: MSS'ten önceki son 3 mum içindeki son ters renkli mum; alan o mumun low–high aralığıdır. OB, MSS kapanınca bilinir.
- FVG ve OB ayrı saklanır. Bilinme zamanları (`active_ms`) kaydedilir. Geriye dönük alan eklenmez.

**5. Retest ve sinyal**
- Alan bilindikten sonra açılan bir mumun aralığı alanla kesişmeli ve mum strateji yönünde kapanmalıdır (LONG için kapanış > açılış).
- İlk geçerli retest kullanılır. Bir mum iki alana da dokunursa FVG önceliklidir.
- Sinyal retest mumu kapanınca oluşur. Backtestte giriş bir sonraki mumun açılışındandır (ortak dolum modeli).
- Süre: MSS'ten sonra 12 mum (`RETEST_EXPIRED`).
- Her setup en fazla bir sinyal üretir. 1s yön değişirse bekleyen setup iptal olur.
- Geçersizlik: retest beklenirken sweep ucunun ötesinde kapanış olursa setup biter.
- Kalite bozuk bir mumdaki retest geçerli sayılmaz; setup beklemeye devam eder.

**6. Stop ve sınırlar**
- Stop: LONG için sweep mumu low'unun altı, SHORT için high'ının üstü.
- Tampon max(1 tick, 0,1 × ATR14 15m). Stop tick'e korumacı yönde yuvarlanır.
- Tick boyutu bilinmiyorsa sinyal yok (`TICK_SIZE_UNKNOWN`).
- Plan şunları içerir: `entry_ref` (retest kapanışı), `stop`, `invalidation_level` (sweep ucu).
- Stratejide kaldıraç, risk yüzdesi, kendi hedefi veya kendi trailing stopu yoktur. Boyut ve onay Risk Ajanı'nda, çıkış ortak takip eden stoptadır.
- Ters sinyal açık pozisyonu çevirmez (`OWN_POSITION_OPEN`, `reverse=False`).

### Varsayılan parametreler

Hepsi ayarlanabilir başlangıç varsayımlarıdır; optimum değildir.

| Parametre | Değer |
|---|---|
| 1s pivot | 3/3 |
| Likidite pivotu | 3/3 |
| Internal pivot | 2/2 |
| MSS penceresi | 8 mum |
| Displacement | ≥ 1,0 × ATR14 |
| OB arama | 3 mum |
| Retest süresi | 12 mum |
| Stop tamponu | 0,1 × ATR14 |

### Karar kaydı (`plan.frozen`)

- Kimlik ve zaman: `smc_version`, sembol, yön, zaman dilimleri.
- 1s yön: `htf_1h` (yönü belirleyen kırılım, sweep anındaki görünüm).
- Yapı: `sweep`, `mss` (seviye pivotu, mum, sweep'ten sonraki mum sayısı, displacement oranı), `atr14_15m`.
- Alanlar: `fvg` / `order_block` (veya yoklarsa nedeni), `chosen_zone`, `zones_touched`, `retest_bar`, `retest_ms`.
- Fiyatlar: `entry_ref`, `stop`, `invalidation_level`, `stop_buffer`, `tick_size`.
- Diğer: `data_quality`, `params`, kısa Türkçe `explanation_tr`, `disclaimer`.
- Sinyal yoksa nedenler `reason_codes` içindedir.
- Strateji puan üretmez; Orkestratör/Koordinatör'ün mevcut puanı kullanılır.

---

## 3. BTC/ETH geçici veri hataları

### Kök neden (kodla kanıtlandı, regresyon testi var)

`engine.source_error` tek ve **global** bir bayraktı. Şu kaynakların herhangi birinden gelen tek bir `source_unavailable` hatası bu bayrağı açıyordu:
- ETH'nin, taranan bir coinin veya sembolsüz bir çağrının REST hatası (time, exchangeInfo, OI, funding, depth snapshot);
- tarayıcı WebSocket bağlantı hatası.

Bayrak açıkken **tüm semboller** (BTC ve ETH dahil) `SOURCE_UNAVAILABLE` → `STALE` oluyordu. Bayrak, herhangi bir REST yanıtı gelince kendiliğinden kapanıyordu. Bu, iki sembolde birden görülen kısa ve kendi kendine düzelen veri hatalarını açıklıyor.

Benzer şekilde IP genelindeki `rate_limited_until`, WebSocket verisi sağlıklı olan sembolleri de bozuyordu.

### Kanıt sınırı

Sizden çalışma zamanı logu gelmedi; gönderdiğiniz PDF ve görsellerde veri hatası kaydı yoktu. Bu nedenle **sahadaki olayın bu nedenden kaynaklandığı loglarla kanıtlanmadı.** Kanıtlanan şu: kod bu davranışı üretiyordu ve test ETH hatasının BTC'yi STALE yaptığını gösteriyordu (düzeltmeden sonra yapmıyor).

Diğer olası etkenler kodda vardı ve gerçek, kısa süreli olaylardır: proaktif WebSocket yeniden bağlanma ve depth yeniden senkronu (`BOOK_SYNCING`). Bunlar artık olay kaydında nedenleriyle görünüyor. Yeni kayıt sayesinde bir sonraki olayda kesin neden ekranda okunabilir.

### Düzeltmeler

- **Hata kapsamı:**
  - REST hatası yalnızca isteğin ait olduğu sembolü etkiler.
  - Sembolsüz hata yalnızca motor düzeyinde bilgi olarak görünür.
  - Hız sınırı yalnızca o anda REST bekleyen sembolü etkiler (geçmiş, defter snapshot'ı, boşluk onarımı).
- **Boşluk onarımı:** Başarısız mum isteği en fazla 4 kez, artan bekleme + jitter ile denenir. `Retry-After` / 418 yasağına mevcut RateGate uyar. Denemeler biterse bar yeniden istenebilir hale gelir. Önceden tek bir başarısız istek boşluğu bir sonraki mumu bekletiyordu.
- **Zaten mevcut olan ve korunan davranışlar:**
  - REST `Retry-After` ve artan bekleme;
  - WebSocket'in artan beklemeli yeniden bağlanması, abonelikleri geri yüklemesi ve bağlanınca kaçırılan mumları REST'ten tamamlaması;
  - mumların doğrulanması, sıralanması ve tekrarlarının atılması;
  - kapanmamış mumun stratejiye verilmemesi;
  - kalite bozukken yeni sinyal/girişin gerekçeyle engellenmesi.
- **Olay kaydı:** READY olmuş bir sembol READY'den çıkınca bir olay açılır ve düzelince kapanır. Kaydedilenler: sembol, aralık, başlangıç, bitiş, süre, en kötü durum, tüm nedenler, kaynak metni, REST hata/deneme sayısı, WebSocket yeniden bağlanma sayısı. Açılıştaki ısınma olay sayılmaz. BTC ve ETH ayrı tutulur.
- **Arayüz:** Veri Ajanı kartı, seçili sembol için son 10 olayı gösterir. Ayrıca o sembolün REST hatası ve sembole bağlı olmayan kaynak hatası ayrı satırlarda görünür.
- **Telegram:** Sembol başına 30 dakikada en fazla bir "veri sorunu" mesajı gider. "Geri geldi" mesajı yalnızca sorun bildirilmiş semboller için gider. Bastırılan mesajlar sayılır. Loglara ve mesajlara anahtar/secret yazılmaz.

### Yapılmadı (öneri)

Proaktif WebSocket yeniden bağlanmada "önce yenisini kur, sonra eskisini kapat" (make-before-break) uygulanmadı. Bu hâlâ birkaç saniyelik `BOOK_SYNCING` olaylarına yol açabilir; olaylar artık kayıtta görünür.

---

## 4. Telegram karar grafikleri (tüm stratejiler)

### Veri kaynağı

- Grafik **yalnızca kayıttan** çizilir. Sinyal anında `plan.chart` dondurulur ve karar kaydına (snapshot) girer. İçeriği:
  - son 80 kapanmış mum (strateji zaman diliminde);
  - stratejinin o anda **kendi hesapladığı** gösterge değerleri;
  - kayıtlı seviyeler ve bölgeler;
  - HTF filtresinin metni.
- Sonraki aşamalar ek olarak şunları kullanır:
  - o olay anındaki pozisyon kaydı (gerçek ortalama giriş, ilk stop, Binance'te doğrulanmış stop geçmişi, hesaplanan trailing adayları, reddedilen deneme, gerçek çıkış ve nedeni);
  - olay zamanına kadar kapanmış, depolanmış 15m mumlar (strateji zaman dilimine toplanır, yalnızca tam kovalar).
- Göstergeler karar anından sonra uzatılmaz; grafik bunu dipnotta belirtir.
- Kayıt yoksa grafik çizilmez; mesaj metin olarak gider ve nedeni eklenir.
- Geçmiş bir grafik yeni veriyle yeniden çizilmez: her aşama ayrı bir görseldir, aynı mesaj yeniden denenirse aynı PNG gönderilir.

### Grafikte neler var

- Karar mumu açık mavi zeminle vurgulanır; yön işareti (▲ / ▼) bulunur.
- Giriş mavi çizgidir. Sinyalde "giriş referansı (dolum değil)", pozisyonda "gerçek dolum" yazar.
- Stop kırmızı, hedef yeşildir (yalnızca kayıtlı hedef çizilir; R hedefinin fiyatı dolumda belirlendiği için sinyal anında yazıyla gösterilir).
- TradingView tarzı risk/ödül kutusu çizilir.
- Trailing: gerçekleşen (Binance doğrulamalı) stop kalın kırmızı basamak çizgidir; hesaplanan plan seviyesi turuncu ×; reddedilen deneme gri ×'tir.
- Gerçek çıkış ◆ işaretiyle ve nedeniyle gösterilir.
- Sağda fiyat ekseni, TSİ zaman ekseni, strateji adı, gösterge açıklaması (legend) ve HTF filtre kutusu bulunur.
- Boyut 1170 px genişliğindedir (telefonda okunur).
- **Reddedilen sinyal hiçbir zaman pozisyon gibi çizilmez:** kutu olmaz, seviyeler ince noktalıdır ve "RİSK AJANI REDDETTİ — pozisyon yok" yazar.

### Ne zaman gönderilir

- Sinyal (bu kategori varsayılan olarak kapalıdır).
- Risk reddi.
- Pozisyon açılışı.
- Binance'te doğrulanmış stop değişikliği.
- Kapanış.

Görsel, mevcut metin mesajının açıklaması olarak gider (≤1024 karakter). Çizim bildirim iş parçacığında yapılır; karar, emir, stop veya kapanış akışını beklemez ya da değiştirmez. Hata olursa metin gider, `chart_errors` sayılır ve son hata Bildirimler sayfasında görünür. Ayarlardan kapatılabilir ("Karar grafiği").

### Destek durumu

| Strateji | Çizilenler |
|---|---|
| S01 AlphaTrend | AT, AT[2]; alt panelde MFI/RSI (50 çizgisi) |
| S02 EMA Trend | EMA20 / 50 / 200 |
| S03 FVG | EMA200, FVG bölgesi (oluşum zamanı kayıtlı değil — dipnotta belirtilir) |
| S04 Donchian | Önceki N mumun kanalı (sinyal mumu hariç) |
| S05 Ortalamaya dönüş | Bollinger; alt panelde RSI ve 1s ADX (HTF); hedef çizgisi |
| S06 VWAP | Günlük VWAP |
| S07 Squeeze | Bollinger, Keltner; alt panelde hacim ve medyan |
| S08 Funding/OI | Salınım tepe/dip seviyeleri. Funding ve OI değerleri yazıyla verilir (mum grafiğine çizilmez). |
| S09 Önceki gün | PDH, PDL, günlük VWAP |
| S10 CVD | Alt panelde CVD, pivot fiyatı (pivot tarihi kayıtlı değil — belirtilir) |
| S12 Fibonacci | EMA50/200 (4s), swing uçları, Fib seviyeleri ve alanı |
| S13 Order Block | 4s EMA50/200 (HTF), OB bölgesi, BOS seviyesi ve mumu |
| S14 Arz/Talep | 4s EMA50/200 (HTF), bölge, uzak sınır, displacement mumu |
| S15 Pivot S/R | Seviye bandı, kırılım mumu, karşı seviye |
| S16 SMC | 1s yön metni ve kırılan pivot, süpürülen likidite ve pivot, sweep mumu, MSS seviyesi ve mumu (×ATR), FVG ve OB (seçilen vurgulu), geçersizlik seviyesi |
| **S11 Lead-Lag** | **Desteklenmiyor:** mum tabanlı değil (1 dk akış, 10 dakikalık saat). Mesaj metin olarak gider. |

- Grafik kaydedici yalnızca canlıda (BINANCE DEMO) çalışır. Backtestte kapalıdır, bu yüzden koşu kayıtları büyümez.
- Bu güncellemeden **önceki** kararlarda grafik verisi yoktur; bunlarda mesaj metin olarak gider ve nedeni yazılır.

---

## 5. Risk Ajanı → Risk Ayarları

### Düzenlenebilir limitler

Hepsi Risk Ajanı'nın zaten uyguladığı limitlerdir; **yeni bir risk kontrolü eklenmedi.**

| Grup | Limit | Birim | Aralık | Varsayılan (config) |
|---|---|---|---|---|
| İşlem başı | İşlem başı azami risk | % özsermaye | 0,01–2 | 0,25 |
| Günlük zarar | Günlük zarar limiti | % gün başı özsermaye | 0,1–10 | 1,5 |
| Toplam maruziyet | Toplam ayrılmış risk | % özsermaye | 0,05–5 | 0,5 |
| Toplam maruziyet | Brüt nominal | × özsermaye | 0,1–5 | 1,0 |
| Pozisyon sayısı | Maks. eşzamanlı açık pozisyon | adet | **1–50** | **2** |
| Pozisyon sayısı | Sembol başına | adet | 1 (sabit) | 1 |
| Düşüş kilidi | Düşüş kilidi eşiği | % zirveden | 0,5–50 | 6 |

### Davranış

- **Açıklamalar:** Her alan için Türkçe olarak ne ölçtüğü, birimi ve neyi engellediği yazar. Gruplar, kullanılan/limit değerleri ve "bir limiti artırmak diğerlerini artırmaz" notu gösterilir.
- **Kaydetme:**
  - Kaydet'e basana kadar hiçbir şey değişmez; Vazgeç kayıtlı değerlere döner.
  - Limit artırımı onay ister.
  - Geçersiz değer (aralık dışı, tam sayı olmayan, metin, işlem başı > toplam) reddedilir.
  - **Önce dosyaya yazılır.** Yazılamazsa HTTP 500 döner, "Ayar UYGULANMADI" denir ve önceki limitler geçerli kalır.
  - Değerler yeniden başlatmadan sonra da geçerlidir.
- **Ortamlar** (`data/risk_limits.json` → `profiles`):
  - `BINANCE_DEMO`: aktif hesap (testnet/demo); kaydedince yeni girişlerde hemen geçerli olur.
  - `BACKTEST`: bundan sonra başlatılan koşulara kopyalanır ve koşu kaydında `risk_limits_profile` olarak saklanır.
  - `LIVE`: kilitli; düzenleme 409 `LIVE_LOCKED` döner.
  - Eski tek profilli dosya `BINANCE_DEMO` olarak okunur.
  - Ekranda hem düzenlenen hem de aktif ortam yazar.
- **Ana panel:** Aktif ortam ve her limit için kullanılan / limit gösterilir (açık pozisyon `2 / 10` biçiminde; düşüş göstergesi de eklendi). Bu değerler, Risk Ajanı'nın karar verirken okuduğu `limits()` ile aynı kaynaktan gelir.
- **Yalnızca yeni girişler:** Limit düşürmek açık pozisyonu kapatmaz ya da değiştirmez; kullanım limitin altına inene kadar yeni giriş gerekçeyle engellenir (`POSITION_LIMIT` vb.).
- **Günlük zarar:**
  - Tanım: (gün başı − güncel özsermaye) / gün başı. Gün İstanbul saatiyle 00:00'da başlar.
  - Limite ulaşılınca o gün yeni giriş olmaz; stop, hedef ve kapanış yönetimi sürer.
  - Limit değişikliği sayaçları (gün başı, zirve) sıfırlamaz. Bugün tetiklenmiş kilit, limit yükseltilerek kaldırılmaz.
- **Düşüş kilidi:** Eşiği yükseltmek etkin kilidi kaldırmaz.
- **Kill-switch:** Hiçbir limit değişikliği kill-switch'i kapatmaz (testle doğrulandı).
- **Denetim kaydı:** Ortam, kullanıcı, eski ve yeni değer, zaman ve not kaydedilir; secret içermez.
- **Pozisyon sayımı:** Açık pozisyonlar + Risk onaylı ama dolmamış giriş slotları sayılır. Strateji bazında değildir. Reddedilen, iptal edilen ve kapanışı doğrulanmış pozisyonlar sayılmaz; kapanış borsada doğrulanana kadar pozisyon açık sayılır.
- **Atomiklik:** Onay ve slot rezervasyonu tek, senkron bir `on_candidate` çağrısında yapılır. Örneğin limit 1 iken iki aday gelirse ikincisi `POSITION_LIMIT` ile reddedilir (testli).
- **Borsa uyuşmazlığı:** Mevcut `reconcile` ve giriş engelleri korunur (önceki sürümden).

---

## 6. Bilinen sınırlar

- Binance'e (gerçek veya demo) bu ortamdan erişilemedi. SMC, veri olayları ve grafikler gerçek piyasa verisiyle denenmedi; testler etiketli fixture verisiyle yapıldı.
- Telegram'a gerçek fotoğraf gönderimi doğrulanmadı.
- SMC kuralları literatürdeki pek çok yorumdan birinin açık bir kodlamasıdır. Bazı tercihler varsayımdır ve değiştirilebilir:
  - MSS mumu FVG'nin orta mumudur;
  - seviyeyi ilk kapanışla geçen mum karar verir;
  - yeni bir sweep, MSS bekleyen eskisinin yerine geçer.
- Make-before-break WebSocket yeniden bağlanması yapılmadı (bkz. §3).
- Grafik göstergeleri yalnızca karar anına kadar kayıtlıdır. Açılış, stop ve kapanış grafiklerinde sonraki mumlar soluk çizilir ama göstergeler uzatılmaz.
- S03 (FVG oluşum zamanı) ve S10 (pivot zamanı) için bazı zamanlar kayıtlı değildir ve grafikte bu belirtilir. S08'in funding/OI dağılımı çizilmez.
- matplotlib kurulu değilse grafik çizilmez; mesajlar metin olarak gider ve hata sayılır.
