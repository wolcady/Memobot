# Binance Demo emir denetimi — 30.11.2026

Kaynak: `memobot_emir_denetim.txt`. Son 3 günde 208 işlem kaydı ve 1097 emir günlüğü satırı var.

## Ölçülenler

| Ne | Sayı |
|---|---|
| `-4116 ClientOrderId is duplicated` (yalnızca stop emirleri) | **684** — 17 ayrı kimlik; biri 351 kez, biri 271 kez denenmiş |
| `CANCEL_FAILED -2011 Unknown order sent` | 30 |
| `-4005 Quantity greater than max quantity` (PORTALUSDT girişleri) | 15 |
| `-2021 Order would immediately trigger` | 5 |
| Başarılı iptal | 362 |

## Ne oldu (kök neden)

**Ne gözlendi.** En kötü örneklerde (WLFIUSDT 351, ZECUSDT 271, ZECUSDT 43, XRPUSDT 6) aynı sıra var:
1. Giriş yapıldı.
2. ~3 saniye içinde `PROTECTION_RESTORED` ("koruma yeniden kuruldu") alarmı düştü.
3. Hemen ardından **v2** kimlikli stop, işlem kapanana kadar her denemede `-4116` ile reddedildi (54–207 dakika).
4. Kayıtlarda işlemin stopu hep **v1** olarak kaldı; geçmişte v2 hiç yok.

**Neden.** Binance Demo yürütücüsünde iki ayrı iş parçacığı aynı işlemi aynı anda değiştirebiliyordu: iş kuyruğu (giriş / stop / çıkış) ve yoklayıcı (koruma kontrolü, miktar eşitleme).
1. Giriş işi pozisyonu `OPEN` yaptı. İlk stop (v1) henüz yolda, kayda geçmemişti.
2. Yoklayıcı işlemi "stopu yok" sandı ve v2 stopunu yerleştirdi.
3. Giriş işi bitince `tr["stop"] = v1` ile v2'nin kaydını sildi. v2 Binance'te **açık** kaldı ama Memobot artık onu bilmiyordu.
4. Takip eden stop bir sonraki sürüm olarak yine v2'yi denedi. Binance, açık emirler arasında aynı kimliğe izin vermediği için `-4116` döndü. Bu her denemede tekrarlandı.

**Sonuçları.**
- Bu işlemlerde **takip eden stop hiç ilerlemedi.**
- Kapanışta yalnızca kayıtlı emirler iptal edildiği için kayıtsız v2 ve benzerleri hesapta **sahipsiz reduce-only emir** olarak kaldı. Ekranda gördüğün fazla emirler bunlar.
- Bu emirler sonradan aynı sembolde açtığın manuel bir pozisyonu kapatabilirdi.

Daha küçük ikinci bir yol: yeniden yerleştirilen ama doğrulanamayan stoplar koruma kontrolünde ve miktar eşitlemede geri çekilmiyordu.

## Düzeltmeler (`binance_link/testnet_exec.py`)

1. **Tek kilit.** Giriş, stop, çıkış, yoklama, uzlaştırma, manuel kapatma, kaldıraç ayarı ve test turu artık sırayla çalışıyor. Yoklayıcı, ilk stop kaydedilene kadar bekliyor.
2. **Stop sürümü hiç tekrar kullanılmıyor.** Her deneme yeni bir numara alıyor (başarısız veya geri çekilmiş olsa bile).
3. **`-4116` artık döngüye girmiyor.** Aynı kimlikli açık emir sorgulanıyor. Açıksa sahipleniliyor ve stop yönetimi oradan devam ediyor.
4. **Kabul edilen her koruyucu emir kayda giriyor.** Kapanışta temizliği yapılıyor; kayıt kaybolsa bile kapanışta iptal ediliyor.
5. **Doğrulanamayan emirler geri çekiliyor.** Koruma kontrolünde veya miktar eşitlemede yeniden yerleştirilip doğrulanamayan stop iptal ediliyor ve geçmişte tutuluyor.
6. **Sahipsiz emir taraması** (Bağlantı sayfası › Binance Demo › "Sahipsiz koruyucu emirler").
   - Tarama salt okunur: `GET /fapi/v1/openAlgoOrders`.
   - Her emir üç sınıftan birine giriyor:
     - **sahipsiz:** Memobot kimliği taşıyor ama açık bir işlemin güncel stopu veya hedefi değil;
     - **kullanımda:** açık bir işlemin güncel stopu veya hedefi;
     - **senin emrin:** Memobot kimliği taşımıyor; dokunulmaz.
   - İptal yalnızca onay kutusu ve onay penceresiyle yapılıyor. İptalden hemen önce yeniden taranıyor; o anda hâlâ sahipsiz olmayan emir atlanıyor.
7. **`-4005` önleme.** Miktar borsanın MARKET azami miktarını aşıyorsa giriş gönderilmeden `QTY_ABOVE_MAX` ile atlanıyor. Miktar kesilmiyor; boyutu Risk Yöneticisi belirliyor.

## Değişmeyenler
- Strateji giriş/çıkış kuralları değişmedi.
- Takip eden stop formülü (R, ATR) değişmedi.
- Risk limitleri ve kaldıraç değişmedi.
- Mainnet'e istek yok; LIVE kilitli.

## Testler
`tests/test_demo_orders_hygiene.py` (5 test; borsa sahte demo nesnesi, test fikstürü):
- **Yarış durumu:** Giriş sürerken yoklayıcı ikinci bir stop yerleştirmiyor. Test kilit kaldırılınca başarısız oluyor; kilidin işe yaradığını gösteriyor.
- **Sürüm ve `-4116`:** Sürümler tekrar kullanılmıyor. `-4116` bir kez görülüp emir sahipleniliyor, sonra stop ilerliyor.
- **Geri çekme ve temizlik:** Doğrulanamayan yeniden yerleştirme geri çekiliyor. Kayıttan düşmüş kabul edilmiş emir kapanışta iptal ediliyor.
- **Sahipsiz tarama:** Tarama hiç emir göndermiyor. Onaysız iptal yok. "Kullanımda" ve "senin emrin" iptal edilmiyor.
- **Azami miktar:** Azami miktar üstü giriş gönderilmiyor.

Tam paket: **520 geçti, 1 atlandı**.

## Senin için
- **Sahipsiz emirleri temizle.** Yamadan sonra Bağlantı › Binance Demo › **Sahipsiz emirleri tara**. Listeyi kontrol et, ardından **Seçilenleri iptal et…**.
- **PORTALUSDT.** Bu coinde giriş miktarı borsanın azami MARKET miktarını aşıyor. Artık emir gönderilmeden atlanacak. Bu coinde işlem açılmasını istiyorsan işlem başına teminat sınırını düşürmek veya coini listeden çıkarmak senin kararın.

## Ek (30.11 00:50)

**1. Raporlarda `REPORT_LOOP_ERROR: 'list' object has no attribute 'items'`**
- Günlük rapor, strateji koşullarını `{ad: doğru/yanlış}` sözlüğü sanıyordu. Gerçek kayıtlarda koşullar bir listedir: `[{name, passed, value}]`. Benim hatam; test fikstürüm de yanlış biçimdeydi.
- Düzeltildi: koşullar listeden okunuyor (eski sözlük biçimi de kabul ediliyor).
- Test fikstürü gerçek biçime çevrildi. Gerçek ajanlarla çalışan uçtan uca orkestratör testine, üretilen gerçek kayıtlardan günlük rapor oluşturma adımı eklendi.
- Bu hata yüzünden 29.11 raporu oluşmadı. Yamadan sonra zamanlayıcı kaçırılan günü kendisi tamamlar.

**2. Telegram'da her ~30 sn'de "Stop güncellenemedi … -4116"** (PORTALUSDT SHORT)
- Bu, ilk bölümde anlatılan döngünün kendisi. Mesajlar 00:47–00:48'de aynı kimlikle tekrarlanıyor. Bunu bu raporun yamasıyla gelen yeni kod üretmez; yeni kodda her deneme farklı bir kimlik kullanır. Botta hâlâ eski kod çalışıyor gibi görünüyor: yama kurulmamış ya da bot yeniden başlatılmamış.
- **Ek düzeltme:** `-4116` alındığında açık emir sorgulanıyor.
  - Seviye, miktar ve yön aynıysa emir sahipleniliyor.
  - Farklıysa (eski kalıntı) emir iptal edilip geçmişe yazılıyor ve istenen stop **yeni, hiç kullanılmamış** bir sürümle yerleştiriliyor. Bu kontrol yapılmasaydı, sahiplenilen kalıntının seviyesi istenen stop seviyesinden farklı olabilirdi.
- **Telegram:** Aynı hata (aynı pozisyon, denenen seviye, aşama ve Binance kodu) **30 dakikada bir** bildiriliyor. Demo emir hataları da aynı kuralla bildiriliyor. Kayıt ve arayüzde her deneme görünmeye devam ediyor.

**Testler:** 522 geçti, 1 atlandı (yeni: farklı seviyedeki kalıntı geri çekilir ve yeni sürümle değiştirilir; aynı hata 30 dakikada bir bildirilir).
