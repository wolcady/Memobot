# Veri Ajanı "ENGELLİ" (BOOK_STALE · MARK_STALE · QUOTE_STALE) düzeltmesi — 2026-11-29

## Belirti
Yalnızca 10 coin açıkken Veri ajanı sık sık **ENGELLİ** duruma düşüyor. Nedenlerde üç kod birlikte görünüyor:
- `BOOK_STALE` (emir defteri)
- `MARK_STALE` (markPrice)
- `QUOTE_STALE` (bookTicker)

## Neden üçü birlikte?
Bu üç akış birbirinden bağımsızdır. `markPrice` ise Binance'ten her saniye gelir. Üçünün aynı anda 5 saniyeden eski görünmesi bu yüzden Binance kaynaklı olmaktan çok **botun kendi tarafında** bir gecikmeye işaret eder.

Kodda iki zayıf nokta bulundu:

1. **Motor saati kuyruktaki mesajları beklemiyordu.**
   - Sağlık kontrolü motor saatini duvar saatiyle ilerletiyordu.
   - Mum kapanışı gibi yoğun anlarda (strateji, orkestratör, kayıt), Binance'ten **alınmış** ama henüz işlenmemiş mesajlar kuyrukta bekler.
   - O sırada yapılan kontrol veriyi bayat sanıyordu. Veri aslında botun kendi kuyruğundaydı.
   - Aynı nedenle bir karar paketi, kesme zamanından önce alınmış kayıtlar uygulanmadan dondurulabiliyordu.
2. **Olay döngüsü bloke olunca bayatlık kaynağa yazılıyordu.**
   - Döngü 1 saniyeden uzun bloke olduğunda soket okunamaz.
   - Döngü serbest kalınca ilk kontrol, okunmamış verileri bayat sayıyordu.
   - Sonuç her akış için aynı anda `*_STALE` alarmıydı.

Bugünkü Raporlar yamasında olay döngüsünde çalışan iki ağır işlem vardı; ikisi de düzeltildi:
- Strateji kartları için "reddedilen" sayımı, tüm orkestratör veritabanını tarayan bir sorguydu. Raporlar veya Strateji Performansı sayfası açıkken yaklaşık her 5 dakikada bir döngüde çalışıyordu.
- Günlük rapor sorgusu, orkestratörün yazma kilidini tutuyordu.

## Düzeltmeler

**Motor saati**
- `runner.engine_clock` motor saatini hiçbir zaman alınmış ama işlenmemiş en eski mesajın ilerisine geçirmez.
- Bayatlık, kuyruktaki veri işlendikten sonra değerlendirilir.
- Karar paketi, kesme zamanından önce alınmış tüm kayıtlar uygulanmadan donmaz.

**Döngü blokajı**
- Ticker, döngünün 1,2 saniyeden uzun bloke olduğunu ölçer.
- Ardından bir tur bekler; böylece soket okuyucular veriyi kuyruğa alabilir.
- Her blokaj sayılır ve zamanı, süresi ve o anki kuyruk uzunluğuyla kaydedilir.

**Yeni neden kodu `LOCAL_PROCESSING_LAG`**
- **Bayat kodlarla birlikte:** Son 3 saniyedeki yerel gecikme ≥1 sn ise kod bayat kodların yanına eklenir. Böylece nedenin bot tarafı olduğu görünür. Durum yine `STALE` kalır; eski veriyle karar verilmez.
- **Tek başına:** Yalnızca işlenmemiş kuyruk 5 saniyeden eskiyse görünür. Bu durumda veri gerçekten bayattır.
- **Yeni DEGRADED durumu yaratmaz.** 1–5 saniyelik gecikme tek başına hiçbir durumu değiştirmez.
- Veri olayı kaynağında "yerel işlem gecikmesi (Binance akışı değil)" yazar.

**Raporlar modülü**
- Uzun okumalar ayrı, salt okunur bir SQLite bağlantısında yapılır. WAL modunda okuyucu yazanı engellemez ve orkestratör kilidi tutulmaz.
- "Reddedilen" sayımı yalnızca arka planda, iş parçacığında ve 30 dakikada bir yapılır. Sayfa isteği yalnızca son değeri okur.

**Tanılama raporu**
- Yeni "Olay döngüsü ve yerel gecikme" bölümü:
  - dönemdeki blokajlar ve en uzun süre;
  - yerel gecikmeyle çakışan bayat veri olaylarının sayısı;
  - `loop.lag`;
  - motor saatinin duvar saatinin ne kadar gerisinde kaldığı.
- Blokajlar `reports.db › loop_stalls` tablosunda kalıcıdır (şema v3).

## Değişmeyenler
- Tazelik eşikleri değişmedi: bookTicker / markPrice / depth 5 sn.
- Risk kuralları ve strateji giriş/çıkışı değişmedi.
- Bayat veri hâlâ bayat sayılır. Değişen tek şey, kendi kuyruğumuzda bekleyen verinin artık bayat sayılmaması ve nedenin doğru adlandırılması.

## Senden istenen
Yamayı kurduktan sonra bir süre çalıştır. Sonra Raporlar › **Claude için Tanılama Raporu** (son 6 saat) → **Claude için kopyala** ile raporu bana gönder. "Olay döngüsü ve yerel gecikme" bölümü iki şeyi gösterecek:
- ENGELLİ durumlarının bot içi gecikmeden mi, bağlantıdan mı kaynaklandığı;
- döngüyü hâlâ bir işlem bloke ediyorsa, blokajların hangi saatlerde olduğu (ör. her mum kapanışı xx:00/15/30/45).

## Testler
- `tests/test_processing_lag.py` (3 test):
  - motor saatinin kuyruktaki en eski mesajı geçmemesi;
  - döngü blokajından sonra yerel gecikmenin 3 saniye boyunca geçerli olması;
  - `LOCAL_PROCESSING_LAG` kodunun yeni DEGRADED yaratmaması ve yalnızca kuyruk 5 saniyeden eskiyse tek başına bayat sayılması;
  - ticker'ın blokajdan sonra bir tur atlayıp sonra devam etmesi.
- Rapor testlerine eklenenler:
  - "reddedilen" sayımının sayfa isteğinde hesaplanmaması;
  - şema v3.
- Tam paket: **512 geçti, 1 atlandı**.

---

## Ek (29.11 akşam): tanılama raporuna göre ikinci düzeltme

**Tanılama raporunda ölçülenler** (Windows, Python 3.15, 24 saatlik dönem):
- BOOK/MARK/QUOTE bayat olayı 1498 kez yaşandı. Bunların 1228'i yerel gecikmeyle çakışıyor. Neden Binance değil, botun kendisi.
- **Alım kuyruğu sürekli dolu.**
  - Kapasite 20.000; kuyruk 403.758 kez doldu.
  - İşlenmemiş kuyruk ortalama 4,5 sn, en çok 15 sn geride kaldı.
  - Olaydan işlenmeye kadar geçen süre ortalama 9 sn.
- **Mesaj hızı ~2.700/sn** (4,4 saatte 42,8 milyon mesaj).
  - "10 coin" dışında tarayıcı **~20 coin daha** izliyor: `scan1-market` ve `scan1-public` bağlantıları, toplam 155 akış.
  - Tarayıcı her coin için bookTicker, aggTrade, depth, markPrice ve kline akışlarını açıyor.
- **WebSocket 74 kez yeniden bağlandı.** Kuyruk dolunca okuyucu bekliyor. Binance, yavaş okuyan istemcinin bağlantısını kapatıyor.
- **Olay döngüsü 31 kez 1,6–2,6 sn bloke oldu.** Neredeyse tamamı tam 10 dakikada bir (xx:05, xx:15, …). Hangi kodun yaptığı bu raporla belirlenemedi.

**Kök neden (ölçülmüş):** Ana coinlerde her bookTicker, aggTrade ve depth mesajı orkestratörün bütün iç işlerini tetikliyordu:
- risk güncellemesi, sıralama, takip eden stop işaretleri;
- strateji `on_time`, onay yoklaması, durum anlık görüntüsü (JSON).

Taranan coinlerde bu zaten en fazla 200 ms'de birle sınırlıydı; ana coinlerde değildi. Yerel profilde mesaj başına maliyet ~165 µs'ti, bunun yarıdan fazlası bu iş.

**Düzeltme:**
1. **Paket üretmeyen mesajlar hafif yoldan geçer.** Kural artık ana coinler için de taranan coinlerdeki gibi:
   - Yürütme ajanı yine **her mesajda** çalışır (stoplar ve dolumlar gerçek fiyatla).
   - Kalan iç işler en fazla 200 ms'de bir çalışır.
   - Paket üreten mesajlar (durum değişikliği, mum kapanışı) eskisi gibi tam yoldan geçer.
   - Sonuç: yerel ölçümde tüketici kapasitesi **~1,85 kat** arttı (5.700 → 10.600 mesaj/sn, profil altında; test fikstürü).
2. **Blokaj izleyicisi** (`data_agent/watchdog.py`): Döngü ≥1 sn çalışmazsa ayrı bir iş parçacığı o anda çalışan kodun yığınını kaydeder. Meşgul iş parçacıklarının yığınlarını da alır.
3. **Tam çöp toplama (GC gen2)** ≥100 ms sürerse zaman damgasıyla kaydedilir. Her blokaj kaydına o aradaki GC süresi eklenir.
4. **Tanılama raporuna eklenenler:**
   - bağlantı başına saniyedeki mesaj sayısı (tarayıcının yükü ayrı görünür);
   - GC duraklamaları;
   - "Blokaj anındaki kod" bölümü.

**Değişmeyenler:**
- Strateji giriş/çıkış kuralları, risk limitleri, tazelik eşikleri ve emir davranışı aynı.
- Orkestratörsüz araç ve tekrar oynatmalar eski davranışta kalır.

**Sonraki adım:** Yeni yamayla birkaç saat çalıştırıp tanılama raporunu tekrar gönder.
- 10 dakikalık blokajın kaynağı "Blokaj anındaki kod" bölümünde görünecek.
- Kuyruk hâlâ doluyorsa iki seçenek kalıyor. İkisi de strateji verisini etkilediği için senin onayınla yapılır:
  - tarayıcının coin başına akışlarını azaltmak (ör. taranan coinlerde bookTicker yerine 500 ms depth);
  - `scanner.max_symbols` değerini düşürmek.

**Testler:** 514 geçti, 1 atlandı. Yeni testler:
- ana coin mesajının hafif yoldan geçmesi;
- izleyicinin bloke eden fonksiyonu yakalaması.

---

## Ek 2 (30.11 gece): 29.11 23:58 tanılama raporuna göre

**İkinci düzeltmenin etkisi (ölçülen):**
- Mevcut süreçte işlenme gecikmesi p95 **52 ms** (önceki süreçte ortalaması 4,5 sn idi).
- Olaydan işlenmeye geçen süre son p95 **280 ms**.
- Kuyruk hâlâ zaman zaman doluyor (65.877 kez); bunlar çoğunlukla aşağıdaki blokajların hemen ardından.

**10 dakikalık blokajın kaynağı (yakalanan yığın, 25+ kayıt):**
`runner._score_loop → coordinator.refresh_scores → _bt_trades → json.load`

- Strateji kalite puanı her 10 dakikada bir yenileniyordu.
- Her yenilemede `data/backtests/*.json` altındaki **tüm** backtest dosyaları, **her strateji × sembol çifti için** yeniden okunuyordu.
- Bu işlem olay döngüsünde yapılıyordu ve botu her seferinde 1,5–3 sn donduruyordu.

**Düzeltme:**
- Her backtest dosyası yalnızca bir kez, değiştiğinde ayrıştırılıyor. Okuma ayrı bir iş parçacığında yapılıyor.
- Yenilemede klasör bir kez taranıyor; puan hesabı bellekteki dizinden yapılıyor.
- Puanlar, formül ve seçilen backtest aynı. Yalnızca dosyayı okuma şekli değişti.

**Çöp toplama:**
- Ölçüm: ~2.400 tam çöp toplama, ortalama 180 ms (en uzun 800 ms). Her biri tüketiciyi durduruyor.
- Bir akış mesajı için oluşturulan nesnelerin neredeyse tamamı referans sayımıyla zaten serbest kalıyor.
- Genç nesil eşiği 2.000'den 20.000'e çıkarıldı (`gc.threshold0` göstergesi). Böylece daha az nesne eski nesle geçiyor ve tam toplama daha seyrek oluyor.
- Etkisi bir sonraki raporda `gen2_pause` sayısında görülecek.

**Ölçülen ama değiştirilmeyenler:**

Bu konular stratejilerin gördüğü veriyi etkilediği için kullanıcı onayı gerekir.

- **Tarayıcı mesaj yükü:** Saniyede 2.023 mesajın %60'ı tarayıcıdan geliyor (`scan1-public` 928/sn, `scan1-market` 296/sn). Ana coinlerden gelen: `public` 768/sn, `market` 31/sn.
- **Diğer tek seferlik blokajlar:**
  - tarayıcının sembol değiştirirken stratejileri ısıtması (4,4 sn, bir kez);
  - haber deposu yazımı (1,8–3,2 sn, 2 kez).
- **WebSocket:** 89 yeniden bağlanma; çoğu tarayıcı bağlantılarında (5+5) ve önceki süreçte.

**Testler:** 515 geçti, 1 atlandı. Yeni test: backtest dosyası değişmedikçe yeniden ayrıştırılmıyor; değişince bir kez ayrıştırılıyor; silinince dizinden çıkıyor.
