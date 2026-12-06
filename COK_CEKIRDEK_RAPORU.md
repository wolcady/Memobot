# Çok çekirdek ve veri hattı verimliliği (30.11.2026)

İstek: Seçenek 1 (aynı çekirdekte verimlilik) ve Seçenek 2 (çok çekirdek), **veri atlamadan / birleştirmeden** ("veriler net olmalı").
Strateji giriş/çıkış kuralları, risk limitleri, emir davranışı ve açık pozisyon yönetimi **değişmedi**. LIVE kilitli; Binance'e emir gönderen kod yok.

## Kök neden (önceki ölçümlerden)

Botun bütün veri işi tek çekirdekte, tek olay döngüsünde dönüyordu:
- WebSocket okuma (TLS çözme, çerçeve, JSON ayrıştırma),
- motor, ajanlar, depolar,
- ham kayıt sıkıştırma,
- arayüz istekleri.

Yoğun anlarda bu çekirdek doluyor, kuyruk birikiyor ve LOCAL_PROCESSING_LAG görünüyordu.

## Yapılanlar

### Seçenek 2: Ağ süreci (çok çekirdek), `data_agent/feedproc.py`

**Ne değişti**
- Taranan coinlerin WebSocket bağlantıları ayrı bir süreçte, başka bir çekirdekte okunur. TLS, çerçeve, JSON ayrıştırma ve alan doğrulama orada yapılır; `ws_to_rec` önceki fonksiyonun aynısıdır.
- Ana sürece hazır kayıtlar ~5 ms'lik paketlerle, **geliş sırasıyla** gelir. Aynı kuyruğa girer, aynı tüketici işler.
- Bağlantı mantığı (yeniden bağlanma, 24 saat yenileme, durma zaman aşımı, geri çekilme) tek bir fonksiyondadır: `run_ws_session`. Hem ana süreç hem ağ süreci bunu kullanır; kopya kod yoktur.

**Veri kuralları**
- **Atlama yok, birleştirme yok:** her çerçeve tam olarak bir kayıt olur. Orijinal metin (`payload_text`) korunur; ham kayıt ve REPLAY aynı girdiyi görür.
- **Alış zamanı:** çerçevenin okunduğu anda, ağ sürecinde damgalanır.
- **Geri basınç:** ana süreç geride kalırsa boru dolar, ağ süreci soketi okumayı bekletir (TCP akış kontrolü). Eski kuraldaki gibi veri atılmaz.
- **Motor saati:** ağ sürecinde alınmış ama ana sürece henüz uygulanmamış kayıt varsa motor saati onu geçmez. Bunun için paylaşılan bellekte "en eski bekleyen alış zamanı" tutulur. Böylece yoğun bir an veriyi bayat göstermez; gecikme varsa LOCAL_PROCESSING_LAG olarak doğru görünür.
- **Ağ süreci kapanırsa:** tuttuğu her bağlantı motora DOWN bildirilir (boşluk onarımı ve bayat durumlar normal ağ kopması gibi çalışır). Süreç 1, 2, 4 … 30 sn geri çekilmeyle yeniden başlatılır. Hiçbir şey uydurulmaz.
- **Windows:** süreç `spawn` yöntemiyle başlar (backtest havuzuyla aynı).

**Ayar** (`config.yaml → performance.feed_process`; config.yaml'a yazmazsan varsayılan `scan` olur)

| Değer | Anlamı |
|---|---|
| `scan` | Taranan coinlerin bağlantıları ağ sürecinde; çekirdek coinler (BTC/ETH vb.) ana süreçte kalır. Önerilen, varsayılan. |
| `all` | Çekirdek coinler dahil tüm bağlantılar ağ sürecinde. |
| `off` | Eski davranış: tek süreç. |
| Geçersiz değer | Başlangıçta hata verir. |

Ağ süreci başlatılamazsa bu sessizce geçilmez: `sys.error feed_process_unavailable` kaydı düşülür ve tanılama raporunda "Ağ süreci BAŞLATILAMADI" yazar. Bu durumda bağlantılar ana süreçte okunur.

### Seçenek 1: Aynı çekirdekte verimlilik

| Değişiklik | Dosya | Etki |
|---|---|---|
| Toplu boşaltma: kuyrukta bekleyen kayıtlar tek geçişte işlenir; her kayıt için `await` yok. Döngü en geç 20 ms'de bir yine serbest bırakılır. | `runner.py` | Kayıt başına zamanlayıcı yükü azaldı. |
| Ham kayıt yazıcısı ayrı iş parçacığında (`raw_writer_thread: true`). Satır alındığı anda kurulur; sıkıştırma ve disk ayrı iş parçacığında yapılır (zlib GIL'i bırakır). Yazıcı geride kalırsa bekler, kayıt atmaz. Disk hatası sayılır ve bir sonraki yazımda yükseltilir: STORAGE_FAILURE eskisi gibi görünür. | `rawstore.py` | Sıkıştırma tüketicinin üzerinden kalktı. |
| Örneklemeli metrik: mesaj başına 3 ajan çağrısı (`engine.process`, `execution before/after`) için süre her çağrıda ölçülmeye devam eder (zaman aşımı ve kapalı-güvenli kural aynı). Ölçüm kaydına 16'da 1'i yazılır. En uzun süre ve çağrı sayısı tamdır. | `metrics.py`, `orchestrator.py` | Kilit ve deque işi 1/16'ya indi. |
| Ajan çağrısının hızlı yolu (`_call_quick`): aynı sayaçlar, aynı zaman aşımı ve liste doğrulaması, aynı hata kayıtları. Bilgi sözlüğü yalnızca hata olduğunda kurulur. | `orchestrator.py` | Mesaj başına 3 sözlük ve 3 yuvarlama daha az. |
| Derinlik (depth) seviyeleri bir kez ayrıştırılır. Önce iki kez ayrıştırılıyordu: doğrulamada bir kez, defterde bir kez daha. Düz liste kullanılır; çöp toplayıcının izlediği nesne sayısı artmaz. | `engine.py`, `book.py` | Eşitlenmiş defterde 28 seviyeli mesaj 29–32 µs → 21–25 µs. |
| Bekleyen mum yoksa sıralama yapılmaz. | `engine.py` | Küçük kazanç. |

**Davranış farkı (yalnızca bozuk veride):** sayı olmayan veya sonsuz/NaN bir derinlik seviyesi artık mesajı "malformed" yapar.
- Önce: NaN deftere girebiliyordu; "abc" gibi bir değer ajan hatası üretiyordu.
- Şimdi: mesaj yarım uygulanmaz, defter değişmez.
- Geçerli verideki sonuç birebir aynıdır (test: aynı 500 olaydan iki yolla aynı defter).

### Canlı yük ölçümü: `data_agent/loadmeter.py`

Senin laptopundaki gerçek darboğazı görmek için eklendi.

**Ne ölçüyor**
- **Akış başına maliyet** (kaynak × akış, örneğin `scan-public / ws.depth`): adet, ortalama µs, en uzun ms, duvar saati payı.
- **Tüketici meşguliyeti %:** mesaj işleme süresinin duvar saatine oranı.
- **200 ms tick %.**
- **Olay döngüsü meşguliyeti %:** seçicide bekleme dışında geçen süre. WS okuma, REST ve arayüz dahildir; yaklaşık bir değerdir.
- **Ağ süreci:** CPU %, toplam CPU, yeniden başlatma sayısı, gönderilmemiş kayıt, devir gecikmesi (p50/p95/en uzun).
- **Ham kayıt yazıcısı:** satır, bekleyen, geri basınç, kayıp, yazıcı CPU'su.

**Nerede görünür**
- **Raporlar › Tanılama raporu › "İşlemci yükü"** bölümü: son 10 sn / 60 sn / 10 dk, akış tablosu ve 10 dakikalık telemetri geçmişi. Ölçülen bir yük bulgusu da "ölçülmüş bulgular" listesine yazılır.
- `/api/metrics` → `load`.
- Veri akışı arayüzü **değiştirilmedi**.

Ölçülmeyen değer `None` / "ölçüm yok" olarak gösterilir, 0 yazılmaz.

## Ölçümler (bu ortamda, SENTETİK test çerçeveleriyle)

**Ortam:**
- Linux sandbox, Python 3.13.
- Yerel TLS WebSocket sunucusu, 100 taranan coin, gerçeğe benzer karışım: %55 bookTicker, %25 depth (3–25 seviye), %15 aggTrade, %3 kline, %2 markPrice.
- Kod yolları gerçek: LiveRunner, motor, orkestratör, stratejiler.
- **Bunlar Binance verisi değildir.** Senin Windows laptopundaki rakamlar farklı olacak. Orada ne olduğunu yeni tanılama raporunun "İşlemci yükü" bölümü gösterecek.

**En yüksek işleme hızı (defterler eşitlenmiş, her biri 3 koşu):**

| Sürüm | Saniyede işlenen mesaj | Ana süreç CPU / mesaj |
|---|---|---|
| Önceki sürüm (analiz001) | 21.200 – 21.450 | 43–44 µs |
| Yeni, tek süreç (`feed_process: off`) | 24.100 – 25.000 (**+%15**) | 40–41 µs |
| Yeni, ağ süreci (`scan`) | 28.000 – 29.700 (**+%35**) | 31–36 µs |

**Defter yeniden eşitlenirken (tüm defterler SYNCING, 2 koşu):**

| Sürüm | Saniyede işlenen mesaj | Ana süreç CPU / mesaj |
|---|---|---|
| Önceki | 19.300 – 19.900 | 49–50 µs |
| Yeni, tek süreç | 20.700 – 20.800 | 46–47 µs |
| Yeni, ağ süreci | 29.900 – 30.200 (**+%53**) | 29–30 µs |

**Sabit 3000 mesaj/sn (canlıdakine yakın hız):**

| Sürüm | Ana süreç CPU | Alış → işlenme p95 |
|---|---|---|
| Önceki | %22,1 | ≤15 ms |
| Yeni, tek süreç | %20–22 | ~1 ms |
| Yeni, ağ süreci | %18,3 | 6 ms (devir p50 1 ms, p95 5–6 ms) |

Bu hızda ağ süreci ~%8–12 CPU kullandı (bir çekirdeğin).

**Değiş tokuş:** ağ süreci paketleme nedeniyle ~5 ms gecikme ekler. 15 dakikalık mumlarla ve saniyeler mertebesindeki stop yönetimiyle çalışan bot için bu ihmal edilebilir düzeydedir. Yoğun anda ise ana çekirdekte daha çok yer açar.

## Yapılmayan ve nedeni

Mesaj başına asıl iş ana çekirdekte kalıyor: motor (defter, özellikler, kalite) ve ajanlar (yürütme adımı, risk/sıralama). Bu sandbox'ta mesaj başına ~30–40 µs.

Taranan coinlerin motorunu da ayrı sürece taşımak gerçek bir bölme gerektirir. Motor durumu (`engine.syms`) 13 modülden 75 noktada doğrudan okunuyor: risk, yürütme, stratejiler, arayüz, tarayıcı, backtest. Bunu bölmek bu çalışmanın riskini çok büyütürdü. Önce yeni ölçüm laptopunda ana çekirdeğin hâlâ dolup dolmadığını göstersin; gerekirse o adımı ayrıca planlarız.

## Testler

- Yeni: `tests/test_multicore_feed.py`, 17 test.
  - Arka plan yazıcı: sıra ve içerik birebir aynı; satır yazım anında kuruluyor; disk hatası sayılıyor ve yükseltiliyor; geri basınç var, kayıp yok.
  - Örneklemeli metrik: tüm çağrılar sayılıyor, en uzun süre tam.
  - Yük ölçer ve döngü sondası.
  - Tüketici: geliş sırası korunuyor ve kayıt başına maliyet hesaplanıyor.
  - Ağ süreci iç mantığı: 2.500 çerçevenin hepsi sırayla geliyor, orijinal metin korunuyor, filigran ve onay çalışıyor.
  - Ana süreç teslimi.
  - Motor saatinin ağ sürecini beklemesi.
  - Ayar doğrulama.
  - **Gerçek `spawn` alt süreç:** ulaşılamayan adres raporlanıyor, sahte başarı yok; alt süreç ölünce DOWN bildiriliyor ve yeniden başlıyor.
  - Rapor bölümü.
  - Derinlik: bir kez ayrıştırma aynı defteri veriyor; bozuk seviye iki defter durumunda da "malformed" ve yarım uygulama yok.
- Tüm paket: **547 geçti, 1 atlandı** (`python -m pytest -q`, bu ortamda).

## Değişen / yeni dosyalar

- Yeni: `data_agent/feedproc.py`, `data_agent/loadmeter.py`, `tests/test_multicore_feed.py`, `COK_CEKIRDEK_RAPORU.md`
- Değişen: `data_agent/runner.py`, `data_agent/rawstore.py`, `data_agent/engine.py`, `data_agent/book.py`, `data_agent/metrics.py`, `data_agent/config.py`, `orchestrator/orchestrator.py`, `memobot/metrics_view.py`, `reports/diagnostic.py`, `memobot/version.py`, `README.md`, `YAMA_2026-11-28_OKUBENI.md`

## Kurulumdan sonra

1. Botu başlat. Görev Yöneticisi › Ayrıntılar'da iki `python.exe` göreceksin: ana süreç ve ağ süreci. Bu beklenen durumdur.
2. Birkaç saat çalıştıktan sonra **Raporlar › Tanılama raporu** üret. "İşlemci yükü" bölümünde tüketici meşguliyeti, olay döngüsü meşguliyeti ve en pahalı akışlar görünecek.
3. Döngü meşguliyeti hâlâ sık sık %90+ ise o raporu bana gönder. Sıradaki adımı (motor bölme ya da hedefli optimizasyon) ölçüme göre seçeriz.

## Ek (30.11.2026 akşam): ağ sürecinde boşa dönme hatası düzeltildi

**Belirti (laptoptaki Görev Yöneticisi):** iki Python süreci de ~%8,3 CPU gösteriyordu. 12 iş parçacıklı işlemcide bu, her birinin bir iş parçacığını tamamen doldurması demek.

**Kök neden:** ana süreç verilere yetişemediğinde ağ sürecinin gönderim kuyruğu doluyordu. O sırada ağ sürecinin döngüsü `sleep(0)` ile durmadan dönüyordu (busy loop). Bu bir çekirdeği boşa yakıyordu; veri kaybı yoktu. Ayrıca her gönderimde bekleyen kayıt listesi baştan kopyalanıyordu.

**Düzeltme:**
- Gönderim kuyruğu doluyken ağ süreci 5 ms bekler, dönmez.
- Liste yerinde kısaltılır, kopyalanmaz.
- Okuyucuların bekleme aralığı 5 ms.
- Geri basınç kuralı aynı: kayıt atılmaz.

**Test:** `test_worker_does_not_spin_when_the_main_process_is_behind`
- Önceki kodla başarısız: 1 saniyede 0,99 sn CPU.
- Yeni kodla geçiyor: hiçbir kayıt kaybolmuyor.
- Tüm paket: 548 geçti, 1 atlandı.

**Not:** Ana sürecin %8,3'te (bir iş parçacığının tamamında) durması, ana çekirdeğin dolu olduğunu gösteriyor. Bunun nedenini tanılama raporundaki "İşlemci yükü" tablosu gösterecek.

## Ek 2 (30.11.2026 20:30): ana çekirdeği dolduran asıl neden bulundu ve düzeltildi

**Ölçüm (laptoptaki tanılama raporu, 20:23):**
- Yalnızca 11 sembol varken saniyede ~2.500 mesaj geliyordu; bunun büyük kısmı bookTicker.
- Mesaj başına işlem süresi **~400–480 µs** idi (her akışta benzer).
- Tüketici %89, olay döngüsü %99 meşguldü.
- Ana kuyruk 20.000'de dolu, yerel gecikme ~35 sn.
- Arayüzde Yürütme ajanının çağrı sayısı (1,56 milyon), Veri ajanınınkinin (0,78 milyon) **iki katı** görünüyordu.

**Kök neden:** BINANCE_DEMO modunda Yürütme Ajanı her akış mesajından sonra (`after`) şunları yapıyordu:
- Binance Demo adaptörünün yayımladığı tüm işlemlerin kopyasını alıyordu.
- **Şimdiye kadar oluşmuş bütün emirleri ve pozisyonları** sıralayıp tarıyordu. Bunlara kapanmış olanlar da dahildi.

Bu maliyet işlem geçmişi büyüdükçe artıyordu. Bu yüzden sorun "önce düzeldi, sonra yine geldi" gibi görünüyordu. Ölçüm (bu ortamda): 500 geçmiş işlemde mesaj başına 94 µs, 3000 geçmiş işlemde 683 µs.

**Düzeltme:** `execution_agent/demo.py`, `binance_link/testnet_exec.py`
- Adaptör her yayında bir sayaç (`pub_seq`) artırır.
- Yürütme Ajanı anlık görüntüyü yalnızca bu sayaç değiştiğinde okur. Ayrıca 5 dakikalık zaman aşımı kontrolleri için en az saniyede bir okur.
- Değişmemiş anlık görüntüyü yeniden uygulamak zaten hiçbir şey değiştirmiyordu: her adım sürüm ve durum anahtarlıdır. Bu yüzden sonuç aynıdır.
- Binance'ten gelen bir değişiklik bir sonraki mesajda işlenir; gecikme eklenmez.
- Ölçüm: değişiklik yokken mesaj başına 0,2–0,8 µs.

**Testler:** 2 yeni test eklendi (değişiklikte hemen okuma, saniyelik zaman aşımı kontrolü, sayaç). Tüm paket: 550 geçti, 1 atlandı.

**Not:** "Yürütme çağrı" sayısı Binance'e gönderilen emir değildir. Ajanın iç adım sayısıdır: her mesaj için `before` + `after`. Sayı yüksek kalmaya devam eder ama her adım artık neredeyse hiç maliyetsizdir.
