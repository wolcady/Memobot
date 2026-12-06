# Memobot — İlk Aşama: Veri Akışı, İşlem Analizi ve Grafik Performansı

Kapsam: yalnızca performans ve grafik. Takip eden stop, Binance Testnet ve sunucuya taşıma bu aşamada yok.
Strateji kuralları, risk limitleri, PAPER yürütme kuralları, stop/hedef hesabı değişmedi. LIVE emri gönderen hiçbir şey eklenmedi.
Veritabanından veri silinmedi, saklama süreleri değişmedi.

Ölçümler 2 çekirdekli bir test makinesinde, **sentetik test fixture mumlarıyla** yapıldı (gerçek piyasa verisi değil).
Senin bilgisayarındaki sayılar farklı olacaktır. Gerçek değerler artık **Sistem** sayfasında görünür.

## 1. Tespit edilen ana darboğazlar (koddan ve ölçümden)

| # | Darboğaz | Kanıt | Etkisi |
|---|---|---|---|
| 1 | **Geçmiş mum yüklemesi olay döngüsünü kilitliyordu.** 1500 mumluk REST sayfası tek senkron çağrıda işleniyordu: her mum için özellik hesabı, 10 stratejiye besleme, kayıt. | Tek çağrı 0,7–1,7 sn. Sembol başına 3400 mum ≈ 1,1–1,35 sn. 100 coinde dakikalar. | Bu sürede WebSocket mesajları, arayüz istekleri ve canlı mum kapanışı bekliyordu. Panel donması bundan kaynaklanıyordu. |
| 2 | **Ajan zaman aşımı → 60 sn giriş beklemesi.** Orkestratör, 2 sn'yi aşan veri/strateji çağrısını TIMEOUT sayar ve yeni girişleri 60 sn tutar. | Kod: `orchestrator.timeouts_ms`, `agent_error_hold_ms`. Döngü bloklandığında çağrılar bu sınırı aşabiliyordu. | "Ajan durdu/sıkıştı" ve başarısız işlem denemelerinin **olası** nedeni. Senin kayıtların olmadan **doğrulanamadı**. |
| 3 | **Kontrolsüz geçmiş yükleme başlangıcı.** Coin seçilince tüm coinlerin geçmiş yüklemesi aynı anda başlıyordu. | `scan.apply()` her eklenen coin için hemen görev açıyordu. | Aynı anda onlarca REST sayfası ve CPU yükü. |
| 4 | **WebSocket okuyucusu döngüyü tekeline alabiliyordu.** `readexactly` tampon doluyken hiç beklemeden döner. | Yoğun akışta bir bağlantı arka arkaya mesaj işler. | Diğer bağlantılar ve arayüz istekleri aç kalıyordu. |
| 5 | **Her kayıtta fsync.** Ajan depoları SQLite `synchronous=FULL` (varsayılan) ile çalışıyordu. | Mum başına ~100 kayıt (20 sembol) → ~100 fsync. | Yavaş disklerde her mum kapanışında gecikme. |
| 6 | **Grafik okuması yazıcı kilidini tutuyordu.** Backtest/grafik veri okuması paylaşılan bağlantının kilidini alıyordu. | `Storage._r` tek bağlantı + kilit. | Uzun okuma sırasında canlı yazıcı bekliyordu. |
| 7 | **Tam çöp toplama duraklamaları.** Büyük bellekteki geçmiş verisi yüzünden Python'un tam (2. nesil) çöp toplaması 180–245 ms sürüyordu. | Çöp toplayıcı geri çağrısıyla ölçüldü. En yavaş 5 parça = tam 5 toplama anı. | Geçmiş yüklemede kısa ama tekrarlayan donmalar. |
| 8 | **İşlem Analizi grafiği her fare hareketinde SVG'yi baştan kuruyordu.** | `drawTA` her `pointermove`'da `innerHTML` ile tüm SVG'yi değiştiriyordu. | İşaretçi yakalaması (pointer capture) kayboluyordu, bu yüzden kaydırma çalışmıyordu. İşaretler seçilemiyordu. |
| 9 | **Panel her 15 sn'de her şeyi baştan çiziyordu.** Tüm işlem listesi ve grafik yeniden oluşuyordu. | `loadTA` her seferinde `renderTA` + `drawTA`. | Yakınlaştırma/kaydırma ve seçim sıfırlanıyordu. Liste uzunsa donma. |
| 10 | **Sayfalama yoktu; mumlar tüm filtre aralığı için yükleniyordu.** | `/api/trades` tüm işlemleri döndürüyordu. Grafik filtre aralığının tamamını (≤2000 mum) istiyordu. | Uzun tarih aralığında büyük yanıt ve yavaş çizim. |

**Zaten doğru olan noktalar (kod incelemesinde doğrulandı, değiştirilmedi):**
- Veri zaten merkezi. Her sembol için **tek** 15m akış ve ortak mum belleği var. 1h/4h/1d strateji aralıkları bu akıştan yerelde türetiliyor; strateji başına ayrı indirme yok.
- REST yalnızca geçmiş, boşluk doldurma ve doğrulama için kullanılıyor. Oran sınırı bütçesi `exchangeInfo` `rateLimits` alanından okunuyor (sabit değil). 429/418'de `Retry-After`'a uyuluyor.
- Tamamlanmamış mumlar sinyalde kullanılmıyor (yalnızca kapanmış kline).
- Göstergeler zaten artımlı. Örnek başına besleme ≈ 12 µs; canlı mum kapanışı 20 sembol × 10 stratejide ≈ 35 ms.

## 2. Yapılan değişiklikler

**Veri akışı (`data_agent/`)**
- `runner.call`: 1500 mumluk sayfa 50 mumluk parçalarla işleniyor (`performance.ingest_chunk_bars`). Her parçadan sonra döngü serbest kalıyor. Arşiv yüklemesi de aynı şekilde parçalı. **Sonuç parçalamasız işlemeyle aynı:** aynı mumlar, aynı paket kimlikleri, aynı strateji durumu ve aynı REST istek sayısı (test edildi).
- `ws_loop`: 20 ms'de bir döngüye zorunlu bekleme noktası eklendi, böylece hiçbir bağlantı döngüyü tekeline alamıyor.
- REST: 429 ve geçici hatalarda üstel bekleme + jitter. `Retry-After` her zaman önce geliyor. Sunucunun bildirdiği kullanılmış ağırlık (`X-MBX-USED-WEIGHT-1M`) yerel bütçeye yazılıyor; aynı IP'deki başka programlar da hesaba katılıyor.
- `features.kline_features`: tek 97 mumluk pencere bütün getiri ve oynaklık pencerelerine hizmet ediyor. 1 mumluk log getirisi mumun kendisinde önbelleğe alınıyor: mumla birlikte silinir, düzeltilen mumda yeniden hesaplanır. Sonuçlar bit düzeyinde aynı (test edildi).
- `common.dumps`: kayıt yazımında hızlı JSON yolu. Çıktı eski yolla aynı (test edildi).
- Başlangıçta yüklenen kalıcı durum çöp toplayıcının taramasından çıkarılıyor (`gc.freeze`). Tam toplama duraklamaları ölçülüyor.

**Kuyruk ve öncelik (`memobot/scan.py`)**
- Geçmiş yükleme kuyruğu: aynı anda en fazla `scanner.backfill_concurrency` (2) coin.
- Öncelik: önce açık pozisyonu olan coin, sonra 24 saatlik hacim sırası.
- 15 coin tarayan strateji 15'te kalıyor. Kapsam, etkin stratejilerin seçtiği coinlerin birleşimi.

**Backtest ve veritabanı**
- Backtest işçi süreçleri düşük öncelikte çalışıyor (Windows: BELOW_NORMAL). Canlı akış ve arayüz önce gelir.
- `Storage`: işçi iş parçacıkları kendi salt-okunur bağlantısını kullanıyor; uzun okuma yazıcıyı bekletmiyor (test edildi). Kilit bekleme süresi ölçülüyor.
- Ajan depoları WAL + `synchronous=NORMAL`. **Yürütme (emir/dolum) defteri FULL kalıyor.** `busy_timeout` 5 sn.
- Kalite olayları için indeks eklendi (`ix_quality_sym_ts`). `CREATE INDEX IF NOT EXISTS` kullanıldı; veri değişmez.

**İşlem Analizi API (`memobot/trades.py`)**
- `/api/trades` sayfalı (`page`, `page_size`, varsayılan 50, en yeni önce).
- Grafik için `chart_trades` yalnızca **seçili sembolün** işlemlerini içeriyor; diğer coinler yüklenmez.
- Mum okuması iş parçacığında yapılıyor; olay döngüsünü durdurmuyor (test edildi).

**İşlem Analizi grafiği (`ui/index.html`)**
- Tek ve kalıcı SVG. Kaydırma, tekerlek yakınlaştırma ve canlı güncelleme yalnızca içeriği yeniden boyuyor (`requestAnimationFrame` ile en fazla kare başına bir kez).
- Kaydırma artık çalışıyor; işaretlere tıklanabiliyor.
- Canlı güncelleme yakınlaştırmayı, kaydırmayı ve seçili işlemi korur. Grafikte yalnızca yeni mumlar eklenir; liste yalnızca değiştiyse yeniden çizilir.
- Mumlar yalnızca seçili sembol ve görünen aralık (+ kenar payı) için isteniyor. Mum aralığı görünen süreye göre otomatik seçiliyor; elle seçilen aralık korunuyor. Eski yanıtlar yok sayılıyor.
- İmleç çizgileri, fiyat ve zaman etiketi (TSİ), mumun açılış/yüksek/düşük/kapanış değerleri ve yüzde değişimi gösteriliyor.
- **"İşleme sığdır"** düğmesi (veya çift tıklama): giriş, çıkış, stop ve hedef görünür olur.
- Durumlar grafiğin üstünde yazılı: yükleniyor, güncelleniyor, yükleme hatası (önceki mumlar gösterilir, "Yeniden dene"), bağlantı kesildi. Mum yoksa "fiyat uydurulmaz" yazar.
- Renkler ve kurallar korunuyor: giriş mavi, stop kırmızı, hedef yeşil, giriş mumu açık mavi.
  - LONG/SHORT kutuları kayıtlı seviyelere göre doğru yönde çiziliyor.
  - Kapalı işlem gerçek çıkışa, açık işlem son muma kadar uzanıyor.
  - Gerçek dolum fiyatları kullanılıyor.
  - Eksik kayıt açıkça yazılıyor.

## 3. Önce / sonra (sentetik fixture, 20 sembol × 3400 mum, 10 etkin strateji, 2 çekirdek)

| Ölçüm | Önce | Sonra |
|---|---|---|
| En uzun tek bloklayıcı çağrı (geçmiş yükleme) | 700–1700 ms | ≈ 40 ms normal parça; en kötü ≈ 105 ms (tam çöp toplamaya denk gelen parça) |
| En uzun tam çöp toplama duraklaması | 180–245 ms | ≈ 94 ms |
| Ölçülen en büyük olay döngüsü gecikmesi | saniyeler mertebesi (tek sayfa) | ≈ 230 ms (2 eşzamanlı geçmiş yüklemesi + test düzeneği yükü dahil) |
| Canlı mum kapanışı (20 sembol, tümü aynı anda) | 40–80 ms | 32–35 ms |
| Toplam geçmiş yükleme süresi | ≈ 27 sn | ≈ 28 sn (**değişmedi** — kazanç toplam süre değil, döngünün donmaması) |
| İşlem Analizi: grafik pan sırasında SVG | her harekette yeniden kuruluyordu | aynı öğe kalıyor (otomatik tarayıcı testiyle doğrulandı) |
| 15 sn canlı güncellemede görünüm / seçim | sıfırlanıyordu | korunuyor (doğrulandı) |
| Grafik için istenen sembol | seçili sembol, tüm filtre aralığı | yalnızca seçili sembol, görünen aralık |

## 4. Eklenen ölçümler — **Sistem** sayfası (`#/sistem`, `GET /api/metrics`)

| İstenen | Nerede |
|---|---|
| Sembol/zaman aralığı başına son veri zamanı ve eskilik | "Sembol / veri tazeliği": son kapanmış 15m mum, kaç mum geride, son olay yaşı, kanal yaşları, veri kalitesi ve nedenleri, sembolü kullanan stratejiler ve zaman aralıkları |
| WS durumu, yeniden bağlanma, veri boşluğu | "WebSocket bağlantıları" (bağlantı başına) ve sembol başına mum boşluğu / defter yeniden eşitleme |
| REST istek, oran limiti yanıtları, yeniden deneme | Üst kartlar: istek, 429, 418, yeniden deneme, ağ hatası, sunucu ağırlığı, bütçe, bekleyen istek |
| Kuyruk uzunluğu ve en uzun bekleme | "Geçmiş yükleme kuyruğu" (bekleyen, çalışan, en eski / en uzun bekleme); orkestratör ertelenen kayıt |
| Strateji başına sembol sayısı, son değerlendirme, işlem süresi | "Stratejiler": seçili sembol, örnek sayısı, canlı değerlendirme sayısı, ort/maks ms, son değerlendirme |
| API yanıt süresi, grafik mum yükleme, DB kilit bekleme | "Süreler": `api.*`, `chart.candles_db_read`, `db_lock_wait.*`, ajan çağrı süreleri; grafikte "yükleme N ms" |
| Atlanan değerlendirmelerin nedeni | "Stratejiler → Durumlar" (ör. `OUTSIDE_HOURS`, `PAUSED`, veri durumu) ve sembol tablosunda son orkestratör sonucu ve nedenleri |
| Ek | Olay döngüsü gecikmesi (p95/maks, >500 ms sayısı), WS olay→işlenme gecikmesi, tam çöp toplama duraklaması, ajan zaman aşımları |

İzlenmeyen değer `null` / "—" döner; 0 varsayılmaz.

## 5. Bu aşamada yapılmayanlar ve doğrulanamayanlar

- **Emir durumu uzlaştırma (istemci emir kimliği, Binance emir sorgusu, kullanıcı akışı):** Memobot'ta gerçek emir gönderen bir yol yok. PAPER emirleri yerel ve anında, belirsiz yanıt oluşmuyor. Bu yüzden uzlaştırma Testnet aşamasında, gerçek emir adaptörüyle birlikte yapılmalı. PAPER davranışına dokunulmadı.
- **"4 işlem denemesinden 3'ü başarılı" ve "ajan durdu" sorunlarının kesin nedeni:** senin kayıtların olmadan **doğrulanamadı**. En olası neden 1. ve 2. darboğaz (döngü bloklanması → ajan zaman aşımı → 60 sn giriş beklemesi). Yeni sürümde şunlara bak:
  - Sistem sayfası: "Ajan zaman aşımları" ve "Olay döngüsü gecikmesi".
  - Ajan Kayıtları: `AGENT_ERROR` / TIMEOUT olayları.
- **Senin bilgisayarındaki gerçek süreler** ölçülmedi. Python 3.14'te çöp toplayıcı farklı çalıştığı için duraklamalar daha kısa olabilir; Sistem sayfasından kontrol edilebilir.
- **Değişen dayanıklılık:** `sqlite_synchronous: NORMAL` ile ani elektrik kesilmesinde ajan kayıtlarının son birkaç satırı kaybolabilir. Yürütme defteri etkilenmez. İstersen `FULL` yaz.

## 6. Testler
- `python -m pytest -q` → **261 geçti, 1 atlandı** (önceki 237 + yeni `tests/test_perf_stage.py` içindeki 24 test).
- Tarayıcı kontrolü (1300 px ve 400 px, test fixture ile):
  - İşlem Analizi: kaydırma, yakınlaştırma, canlı güncelleme ve sığdırma çalışıyor; SVG korunuyor; mum istekleri yalnızca seçili sembol için gidiyor.
  - Sistem sayfası çiziliyor; yatay taşma yok, JavaScript hatası yok.
