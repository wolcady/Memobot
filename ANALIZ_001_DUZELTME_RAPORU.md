# Günlük Analiz #001 — teknik iyileştirme raporu (29.11.2026 raporu, 30.11.2026)

Kök nedenleri doğrulamak için şu kaynaklar kullanıldı:
- `memobot_gunluk_2026-11-29.json` (senin gönderdiğin);
- `memobot_emir_denetim.txt`;
- kaynak kod.

Her düzeltmenin testi var. Testlerde gerçek ajanların ürettiği kayıt biçimleri kullanılıyor. Test fikstürleri test verisi olarak etiketli. Binance'e bağlanılmadı.

---

## P0-1 PnL mutabakatı

**Bulgu.** Raporda brüt +83,01, net −8,51 USDT; komisyon 0 ve funding 0 görünüyordu.

**Kök neden 1 (benim rapor kodum).**
- Rapor `commission_usdt` ve `funding_usdt` alanlarını okuyordu. İşlem defterinde bu adlarda alan yok. Gerçek alanlar `signed_commission_usdt` (ödenen tutar negatif) ve `funding_net_usdt`.
- Var olmayan alan sıfır sayıldı. "Eksik veriyi sıfır sayma" kuralını ben ihlal etmişim.
- **91,52 USDT'lik "açıklanamayan fark" gerçekte komisyon + funding toplamı.**
  - Defter her işlem için net = brüt + komisyon + funding hesaplıyordu.
  - Rapor bu iki kalemi göstermediği için fark açıklanamamış gibi görünüyordu.

**Kök neden 2.**
- `net_complete` "net değeri boş mu" diye bakıyordu.
- Defter, maliyeti eksik işlemlerde de net değeri hesaplıyor; o işlemleri yalnızca `reconciliation=INCOMPLETE` olarak işaretliyor.
- Bu yüzden `net_complete` hiç `false` olamıyordu.

**Düzeltme (`reports/daily.py`).**
- Gerçek defter alanları okunuyor.
- Mutabakat tablosu iki kümeye ayrılıyor:
  - **maliyet verisi TAM:** brüt + komisyon + funding = net. "Fark" sütunu bu eşitliği her rapor için ayrıca doğruluyor.
  - **maliyet verisi EKSİK:** işlem sayısı, brüt ve eksik kalem nedenleri gösteriliyor. Net N/A; eksik maliyet sıfır sayılmıyor.
- `net_complete=false` artık eksik veri olduğunda doğru şekilde çıkıyor.

**Fill tekilleştirme.**
- Defterde fill'in birincil anahtarı (env, symbol, trade_id). Income'ınki (env, type, tranId). İkisi zaten tekildi.
- Ek koruma: Aynı emrin REST kaydı varken farklı kimlikli bir akış (stream) kopyası gelirse kopya atılıyor; REST esas alınıyor.

**29.11 günü için gün bazında yaklaşık maliyet (bilgi amaçlı).** 29.11 raporundaki işlemlerden hesaplandı (net − brüt = komisyon + funding). Aşağıdaki P0-2 bölünme hatası nedeniyle bu sayılar kesin değil; doğru değerler bir sonraki raporda gelecek.

| Strateji | Kapanan | Brüt | Net | Maliyet |
|---|---|---|---|---|
| S02 EMA Trend | 26 | −6,83 | −22,18 | −15,34 |
| S06 VWAP | 29 | +17,18 | +5,45 | −11,74 |
| S11 Lead-Lag | 22 | +51,73 | +47,63 | −4,10 |

Maliyet, kısa süreli işlemlerde kazancın büyük bölümünü yiyor.

## P0-2 Pozisyon mutabakatı (19 açık kayıt / Binance'te 2 pozisyon) — 58R ile aynı kök neden

**Bulgu.**
- 30 "manuel" işlemin çoğu **BOT emriyle** kapanmış. Miktarları kayan nokta kalıntısı gibi: 1,6549999…, 17,180000000000014, 0,002000000000000001.
- SOLUSDT 58,02R işleminin giriş miktarı **0,06000000000000627**. Brüt kâr ise yaklaşık 9 SOL'luk bir hareketi gösteriyor.

**Kök neden (`binance_link/ledger.py`).** İşlem defteri bir sembolün fill'lerini baştan oynatarak işlem döngülerini kuruyor.
1. Başlangıç pozisyonu, Binance'teki `positionRisk` okuması ile kayıtlı fill'lerin toplamı arasındaki farktan çıkarılıyordu ("defter öncesi pozisyon").
2. Pozisyon okuması fill'ler indirilmeden **önce** yapılıyor. İkisi arasında gerçekleşen bir çıkış fill'i toplama dahil ediliyor, pozisyon okumasına edilmiyordu.
3. Böylece sahte bir "defter öncesi" pozisyon oluşuyordu. O sembolün **sonraki bütün döngüleri** yanlış miktardan bölünüyordu:
   - bir bot işleminin büyük kısmı önceki sahte döngüyü kapatıyordu;
   - yalnızca küçük bir kalıntı (0,06) yeni döngü olarak açılıyordu.
4. Sonuçlar:
   - **58R:** R küçücük bir miktar üzerinden hesaplandı.
   - **"Manuel" sanılan işlemler:** kalıntı döngülerin başlangıç emri bot girişi olmadığı için sahipsiz kaldı.
   - **Açık sayılan bayat döngüler.**
5. Eski bölünmeyle oluşan döngüler sonraki yeniden hesaplamada üretilmese de silinmiyor, açık kalıyordu. Mükerrer kayıt da buradan geliyor.

**Düzeltmeler.**
- **Başlangıç pozisyonu:** Pozisyon okuması yalnızca **okuma anına kadarki** fill'lerle karşılaştırılıyor. Pozisyon miktarı 10 basamağa yuvarlanıyor; 1e-9 altı düz (kapalı) sayılıyor.
- **Yeni eşleştirmenin üretmediği eski döngüler** `SUPERSEDED` olarak işaretleniyor. Silinmiyor, sayılmıyor, günlükte görünüyor.
- **Borsa kontrolü:** Her sembolün açık döngüleri Binance `positionRisk` ile karşılaştırılıyor (pozisyon yönü, miktar).
  - Sonuç `MATCH`, `EXCHANGE_FLAT` veya `QTY_OR_SIDE_MISMATCH` olarak işaretleniyor.
  - Rapordaki "gün sonu açık" yalnızca Binance'in doğruladığı açık pozisyonları ve gün sonrasında kapananları sayıyor.
  - Uyuşmayan kayıtlar ayrı bir "mutabakat sorunu" listesinde.
- **Pozisyon ile işlem döngüsü ayrımı:** "Pozisyon" Binance'in o anki açık miktarıdır. "İşlem döngüsü" fill'lerden kurulan aç-kapa kaydıdır. Rapor ikisini ayrı satırlarda gösteriyor.

## P0-3 Veri ajanı / karar anı

**Bulgu.** Bütün kararlarda `data_status=N/A` görünüyordu.

**Kök neden (rapor kodum).**
- Karar kaydında alan `data.data_status` ve `data.quality_state` olarak duruyor.
- Rapor `data.quality.data_status.code` yolundan okuyordu; bu yol yok.
- Veri ajanı durumu kaydediyordu (bar yolu); rapor yanlış yerden okuyordu.

**Düzeltme.** Rapor doğru alanı okuyor. Kayıt yoksa artık `NOT_RECORDED` yazıyor (`N/A` değil).

**Karar kaydına eklenenler (değişmez kayıt).**
- **Bar yolu:**
  - veri kaynağı;
  - son kapanmış mumun açılış zamanı;
  - karar kesme zamanı;
  - karar anında verinin yaşı.
- **S11 (Lead-Lag) yolu:**
  - `data_status` ve gerekçesi;
  - kaynak;
  - kalite durumunun son gözlem zamanı ve yaşı;
  - son kapanmış 1 dakikalık mum.

**Geçersiz veri engeli.** Bar yolunda ve S11 yolunda veri kalitesi `READY` veya `DEGRADED` değilse yeni giriş zaten engelleniyor (`DATA_*` nedeni); değiştirilmedi.

**CUTOFF_IN_FUTURE — kök neden (benim 29.11 yamamda bir gerileme).**
- Motor saati, işlenmemiş en eski mesajın zamanına sabitleniyordu.
- Kuyruk dolu olduğu için geç kuyruğa giren bir mesaj, saatin zaten ulaştığı andan **daha eski** bir alım zamanı taşıyabiliyordu.
- Saat bu eski zamana geri gidince, önceden dondurulmuş bir paket orkestratöre "gelecekten" geliyormuş gibi görünüyordu.

**Düzeltme.** Motor saati artık hiçbir zaman geri gitmiyor (`runner.engine_clock`). Sistem saatiyle ilgili ayrı bir hata bulunmadı. Saat sapması REST tarafında Binance sunucu saatiyle ölçülmeye devam ediyor.

## P1-4 Puanlama (146 işlemin 88'i puanlanamamış)

29.11 raporundaki dağılım (145 kapanmış işlem):

| Puanlanmama nedeni | Sayı |
|---|---|
| "ilk stop fiyatı kaydedilmemiş" (BOT) | 57 |
| "bot tarafından açılmadı" (MANUAL) | 30 — çoğu P0-2'deki bölünme kalıntısı |
| Puanlanan | 58 |

**Kök neden (yarış durumu).**
- İşlem defteri senkronizasyonu ayrı bir iş parçacığında çalışıyor.
- Giriş emri dolduktan sonra, ilk stop Binance'te doğrulanıp kaydedilmeden **önce** işlemin kopyasını alıyordu.
- Tek seferlik giriş kaydı (snapshot) stopsuz yazılıyordu. Kalıcı olduğu için o işlem sonsuza dek puanlanamıyordu.
- Gönderdiğin dosyada bu işlemlerin bot kayıtlarında Binance'te doğrulanmış sürüm-1 stopu görünüyor.

**Düzeltmeler.**
- **Tutarlı kopya:** Defter senkronizasyonu işlemlerin kopyasını, emir yürütücüsünün kilidi altında alıyor. Giriş akışı ortasında bir işlem artık görülmüyor.
- **Bekleyen giriş:** İlk stopu henüz belli olmayan girişin kaydı bir sonraki senkronizasyona bırakılıyor.
- **Eski kayıtların tamamlanması:** Yalnızca doğrulanabilir kaynaktan, ayrı ve tek seferlik bir tamamlama tablosuna (`entry_snapshot_supplements`) yazılıyor. Orijinal kayıt değişmiyor; kaynak not ediliyor. Kaynaklar sırasıyla:
  1. bot işleminin girişte kaydettiği ilk stop;
  2. yoksa Binance'in açık olarak doğruladığı sürüm-1 stop emri.
- **Doğrulanamayan kayıt** puanlanmamış kalıyor.

**Initial risk tanımı (tek ve değişmez).**
- Initial risk = |gerçekleşen ortalama giriş − ilk stop| × gerçekleşen giriş miktarı × sözleşme çarpanı.
- Takip eden stop bu değeri değiştirmez; hesap ilk stop üzerinden yapılır. R ve MFE/MAE aynı tanımı kullanıyor.

**Ek koruma.** Döngünün giriş miktarı bot işleminin dolan miktarından %1'den fazla saparsa işlem puanlanmıyor, nedeni yazılıyor. 58R gibi bölünme hataları puana giremiyor.

**SOLUSDT 58,02R kök nedeni.** P0-2'deki hatalı bölünme. R, 9 SOL'luk işlemin yalnızca 0,06'lık kalıntısının riski üzerinden hesaplandı: risk 0,0156 USDT, net 0,905 USDT.

## P1-5 Strateji analitiği

**Bulgu.** 1/7/30/90 günlük pencereler hep 0 gösteriyordu.

**Kök neden.** Defterdeki 145 döngünün hepsinde `strategy_version` boş. Pencere tabloları güncel sürümle filtreleniyordu.

**Düzeltme.**
- Pencereler strateji bazında **tüm sürümleri** sayıyor ve hangi sürümlerin dahil olduğu yazılıyor.
- Sürüm bazında ayrım Strateji Performansı kartlarında kalıyor; orada sürüm karar kaydından çıkarılıyor.

**Eklenen metrikler.** Pencere başına ve gün geneli için:
- beklenti (USDT/işlem ve R);
- profit factor;
- net PnL;
- maksimum düşüş (kapanış sırasına göre kümülatif net);
- ortalama kazanç ve ortalama zarar;
- K/Z/B.

**Kapsam ve gün sınırları.**
- Yalnızca maliyet verisi tam işlemler hesaba giriyor. Eksikler sayılıyor ama sıfır kabul edilmiyor.
- Manuel işlemler ayrı bir satırda; strateji performansına katılmıyor.
- Europe/Istanbul gün sınırı testli (gün başlangıcı UTC 21:00).

## P2 Backtest deneyleri

Bu ortamda Binance verisine erişim olmadığı için **hiçbir deney çalıştırılmadı ve sonuç üretilmedi.**

### Şimdi mevcut sistemle çalıştırılabilecek deney

**Tüm stratejiler — breakeven aktivasyonu × ATR takip eden stop.**
- Backtest Laboratuvarı → "takip stopu karşılaştırması" seçeneği kullanılır.
- Izgara: 0,5 / 0,75 / 1,0 R × 0,75 / 1,0 / 1,25 / 1,5 ATR, ayrıca kapalı referans.
- Maliyet: komisyon, gerçek funding kayıtları ve kayma.
- Sonuç 4 kronolojik pencerede gösteriliyor. En iyi hücre otomatik seçilmiyor.

**Önceden kayda geçirilmiş protokol** (walk-forward + out-of-sample):
1. Veri: son 120 gün, 15m.
2. Eğitim: ilk 60 gün. Parametre seçimi yalnızca burada yapılır.
3. Walk-forward: 60 gün eğitim / 15 gün test, 15 gün kaydırarak 3 tur. Seçim eğitimde yapılır, test penceresine dokunulmaz.
4. Out-of-sample: son 30 gün hiç kullanılmadan ayrılır. Karar yalnızca bu dönemin sonucuna göre verilir.
5. Başarı ölçütü (önceden belirlenmiş): Mevcut ayara göre
   - OOS'ta beklenti ≥ +0,10R,
   - n ≥ 30,
   - maksimum düşüş %20'den fazla kötüleşmemeli,
   - profit factor ≥ 1,1.
6. Maliyet varsayımı: taker %0,05/taraf, kayma 2 bps, funding gerçek kayıtlardan. Funding eksikse sonuç "funding dahil değil" etiketi taşır.

### Strateji filtre deneyleri — onayın gerekiyor

Bu deneyler stratejiye yeni bir koşul eklemeyi gerektiriyor:
- **EMA Trend:** RSI aşırı satım, pullback teyidi, trend gücü.
- **VWAP:** onay mumu, ilk stop mesafesi.
- **Squeeze:** hacim teyidi, sahte kırılım.
- **CVD:** fiyat teyidi, likidite.

Mevcut stratejilere varsayılanı kapalı yeni parametre eklemek bile strateji sürüm anahtarını değiştirir; performans grupları bölünür. Talimat "mevcut aktif stratejileri değiştirme" diyor. Bu yüzden önerim, bunları **yalnızca backtestte görünen, canlıya bağlanamayan ayrı deney stratejileri** olarak eklemek (ör. `X02_EMA_TREND_RSI`). Bu ayrı bir iş ve kod tabanına yeni strateji ekler. Onay verirsen hazırlarım.

### Lead-Lag ve WLFI yoğunlaşması (29.11 verisinden ölçülen, gün bazında)

| Sembol | İşlem | Net (USDT) | Yön |
|---|---|---|---|
| WLFIUSDT | 12 | +32,61 | 11 short / 1 long |
| PORTALUSDT | 6 | +14,67 | 6 short |
| ZECUSDT | 4 | +0,34 | 2 short / 2 long |
| **Toplam** | **22** | **+47,63** | |

- WLFI, S11'in günlük net kârının **%68'i**.
- Tek bir gün ve tek bir sembol üzerine kurulu bu sonuç, stratejinin genel başarısını göstermez.
- **Hipotez (BACKTEST):** Sembol başına net katkıyı sınırlamak veya WLFI'yi hariç tutmak için OOS testi. Başarı ölçütü: WLFI hariç OOS beklentisi > 0 ve n ≥ 30.

---

## Değişen dosyalar

| Dosya | Değişiklik |
|---|---|
| `binance_link/ledger.py` | Başlangıç pozisyonu düzeltmesi, kayan nokta toleransı, `SUPERSEDED` işaretleme, borsa kontrolü, fill tekilleştirme, ilk stop tamamlama, miktar uyuşmazlığı koruması, migration v4 |
| `binance_link/testnet_exec.py` | Defter senkronizasyonu için kilit altında tutarlı kopya |
| `data_agent/runner.py` | Motor saati geri gitmez (CUTOFF_IN_FUTURE) |
| `orchestrator/orchestrator.py` | Karar kaydına kaynak, son mum ve veri yaşı alanları; S11 veri durumu |
| `reports/daily.py` | Doğru defter alanları, mutabakat tablosu, `net_complete`, açık pozisyon kontrolü, tüm sürümler penceresi, metrikler, manuel ayrımı, karar anı veri durumu, puanlanmama nedenleri |
| `tests/test_ledger_reconciliation.py` | Yeni test dosyası |
| `tests/test_reports.py`, `tests/test_processing_lag.py`, `tests/test_orchestrator.py` | Test eklemeleri |

## Migration
- `trade_ledger.db` v4: `entry_snapshot_supplements` tablosu eklendi. Mevcut kayıtlar değişmiyor.
- İlk senkronizasyonda yeniden oynatma doğru bölünmeyi üretiyor. Eski hatalı döngüler `SUPERSEDED` olarak işaretleniyor, silinmiyor.

## Testler
- Tam paket: **530 geçti, 1 atlandı, uyarı yok.**
- Kritik test (sahte başlangıç pozisyonu senaryosu): Eski kodla çalıştırıldığında **başarısız** oluyor (doğrulandı); yeni kodla geçiyor.

## Kabul kriterleri
- Risk limitleri değişmedi.
- Binance Live'a geçilmedi.
- Strateji parametreleri değişmedi.
- Testler çalıştırıldı.
- Bir sonraki günlük e-posta raporu düzeltilmiş metrikleri içerecek.
- 29.11 raporunu düzeltilmiş haliyle görmek için yamadan sonra Raporlar sayfasında 29.11 için yeniden oluştur. Yeni sürüm (v2) olarak eklenir, eski sürüm silinmez. Bundan önce defterin bir senkronizasyon yapmasını bekle (birkaç dakika).
