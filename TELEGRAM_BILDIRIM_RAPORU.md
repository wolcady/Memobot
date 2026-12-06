# Telegram bildirimleri (26.11.2026)

## Kapsam ve dokunulmayanlar

- Yalnızca bildirim entegrasyonu eklendi.
- Strateji, sinyal, koordinatör, risk, emir, stop, kapatma, backtest ve PAPER/TESTNET/LIVE davranışları değişmedi.
- Bildirimler, ajanların zaten ürettiği kayıtları **salt okunur** dinler:
  - `pipeline.listener`: arayüze giden kayıtların aynısı;
  - TESTNET demo kayıtları;
  - kill-switch ve manuel kapatma API'sinin döndürdüğü kayıtlar.
- Dinleyici yalnızca kayıtları sınıflandırıp bellek kuyruğuna ekler. Ağ çağrısı yapmaz, beklemez ve hata fırlatmaz.
- Gönderim ayrı bir asyncio görevinde, HTTP isteği ise iş parçacığında yapılır. Böylece Telegram yavaşlığı veya hatası karar ve emir döngüsünü bekletmez.
- Testte Telegram kapalıyken aynı Orchestrator akışı aynı sonucu verdi.
- Bot **yalnızca gönderir**. Telegram'dan gelen mesajlar komut olarak işlenmez; emir, kapatma, kill-switch veya anahtar yönetimi yoktur.
- `getUpdates` yalnızca kullanıcı "Sohbeti Bul"a bastığında, sohbet bulmak için okunur. Güncellemeler onaylanmaz (offset kullanılmaz).

## Token nereye girilir

**Memobot arayüzü → üst menü "Bildirimler" → "1 · Bot token"** alanına BotFather'ın verdiği token girilip **"Tokenı şifreli kaydet"** düğmesine basılır.

Ardından:
1. Telegram'da botunuza `/start` gönderin.
2. **"Sohbeti Bul"** düğmesine basın ve kendi sohbetinizin yanındaki **"Bu benim sohbetim"** düğmesini seçin. İsterseniz chat ID'yi elle de girebilirsiniz.
3. **"Bağlantıyı Test Et"** düğmesine basın. Telegram'a "✅ Memobot Telegram bağlantısı başarılı" mesajı gelir.
4. **"4 · Tercihler"** bölümünde "Telegram bildirimleri açık" kutusunu işaretleyip kaydedin.

## Token güvenliği

- **Saklama:** Binance anahtarlarıyla aynı şifreli depo kullanılır (`binance_link/secret_store.py` arka uçları):
  - Windows'ta **DPAPI**: anahtar işletim sisteminde tutulur.
  - Diğer sistemlerde **AES-256-GCM**: ana anahtar `MEMOBOT_SECRET_KEY` ortam değişkenindedir, token dosyasının yanında tutulmaz.
  - Dosyalar: `data/secrets/telegram.cred` (şifreli) ve `telegram.meta.json` (yalnızca maskeli token).
- **Düz metne geri dönüş yok.** Güvenli depo yoksa token kaydedilmez. Bu durumda token `MEMOBOT_TELEGRAM_TOKEN` ortam değişkeniyle verilebilir.
- **API yanıtları** yalnızca maskeli token içerir (ör. `123…:…AbCd`). Kaydedilen token bir daha gösterilmez; giriş alanı kayıttan sonra temizlenir. Tarayıcı depolamasına (localStorage) hiçbir şey yazılmaz.
- **Hata metinleri:** Token, bot URL'si dahil her hata metninden çıkarılır (`bot***`).
- **Test kanıtı:** Testlerde ve ayrıca gerçek uygulama sunucusu çalıştırılarak, token'ın API yanıtında, logda ve diskte düz metin olarak bulunmadığı kontrol edildi.
- **Erişim:** Ayar uçları yalnızca bu bilgisayardan (127.0.0.1) kullanılabilir; Binance anahtar uçlarındaki kuralın aynısı uygulanır.
- **Webhook:** Botta webhook tanımlıysa sohbet otomatik aranmaz ve webhook silinmez ya da değiştirilmez. Webhook adresi gösterilmez; chat ID elle girilmelidir.
- **Grup ve kanallar:** Sohbet listesinde gösterilmez. Kullanıcı kendi özel sohbetini kendisi seçer.

## Bildirim olayları

Her olay türü kendi kutusuyla açılıp kapatılabilir. Mod tercihleri: [PAPER], [TESTNET], [LIVE] (LIVE kilitli, olay oluşmaz).

| Olay | Kaynak kayıt | Varsayılan |
|---|---|---|
| Strateji sinyali oluştu ("bu bir emir değildir") | `strategy_evaluation`: değerlendirilen LONG/SHORT ham sonuçlar | kapalı |
| Koordinatör seçti / eledi / çakışma; Orkestratör eledi | `coordinator_decision`, `orchestrator_run`: BLOCKED | kapalı |
| Risk Ajanı onayladı / reddetti (gerekçesiyle) | `risk_decision`: sinyal aşaması + dolum öncesi ret | açık |
| Emir gönderildi / kısmen / tamamen gerçekleşti / iptal / hata / süre doldu | `execution_order_event` + `execution_fill` | açık |
| Pozisyon açıldı / kapandı (ücret sonrası gerçekleşen kâr/zarar) | `execution_position_event` | açık |
| Manuel kapatma | `execution_manual_close` | açık |
| Stop / takip stopu güncellendi, takip stopu aktif, stop / hedef çalıştı | `STOP_UPDATED`, `TRAILING_STOP_ACTIVATED`, tetik olayları | açık |
| Kill-switch açıldı / kapandı | `execution_control` | açık |
| Veri kesildi / bozuldu / geri geldi | `DATA_QUALITY_CHANGED`; 60 sn'lik pencerede birleştirilir, düzelince ayrıca bildirilir | açık |
| TESTNET demo emir / pozisyon / atlama / hata | TESTNET yürütücü kayıtları | (aynı kategoriler, mod TESTNET) |
| Günlük özet (saat ayarlanabilir) | uygulama açıkken sayılan olaylar | kapalı |

**Mesaj içeriği:**
- Mesajlarda mod etiketi, sembol ve yön, strateji adı, zaman (TSİ), giriş/stop/hedef, Risk sonucu ve gerekçesi, emir ve pozisyon durumu yer alır.
- Koordinatör kalite puanı, **koordinatörün kayıttaki değeridir**; yeni puan üretilmez ve "kazanma olasılığı değildir" diye yazılır.
- "Kısa" seçeneğiyle mesajlar tek satıra indirilebilir.

## Gönderim güvenilirliği

- **Kuyruk ve hız:** Gönderimler kuyruktan, mesajlar arasında en az 1,1 sn bırakılarak yapılır.
- **Yeniden deneme:**
  - Ağ hatası veya 5xx: 5 / 15 / 45 / 120 / 300 sn aralıkla, en fazla 6 deneme.
  - 429: Telegram'ın `retry_after` değeri kadar tüm kuyruk bekler.
  - 400 / 401 / 403 / 404: yeniden denenmez. Bunlar ayar sorunudur ve arayüzde gösterilir.
- **İdempotency:** Her olayın kimliği vardır (ör. `risk:<kayıt_id>`). Aynı olay bir kez kuyruğa girer. Gönderilmiş kimlikler `data/notify.db`'de saklanır (ajanların kullandığı SQLite kayıt deposu), böylece yeniden başlatmada aynı mesaj tekrar gitmez.
- **Yeniden başlatma:**
  - Gönderilmemiş mesajlar 30 dk'dan yeniyse yeniden kuyruğa alınır.
  - 30 dk'dan eski olaylar gönderilmez (sayaçta gösterilir).
- **Kuyruk sınırı:** 500 mesaj; taşma sayılır ve gösterilir.
- **Arayüz:** Bağlantı durumu, son başarılı gönderim, son hata ve son bildirimlerin durumu (gönderildi / gönderilemedi / kuyrukta / yeniden denenecek) görünür.

## Değişen ve eklenen dosyalar

- **Yeni:**
  - `notify/__init__.py`
  - `notify/secret.py`
  - `notify/telegram.py`
  - `notify/messages.py`
  - `notify/service.py`
  - `tests/test_notify.py`
  - `TELEGRAM_BILDIRIM_RAPORU.md`
- **Değişen (yalnızca bağlantı):**
  - `data_agent/main.py`: servis oluşturma ve dinleyici.
  - `memobot/api.py`: `/api/notify*` uçları; kill-switch ve manuel kapatma kayıtlarını bildirime iletme.
  - `binance_link/testnet_exec.py`: kayıt yazılırken salt okunur dinleyici çağrısı.
  - `ui/index.html`: "Bildirimler" sayfası.

## Testler

- **`tests/test_notify.py`:** 12 test, sahte Telegram API ile (ağ yok). Kapsadıkları:
  - token'ın diskte, API'de ve hata metinlerinde düz görünmemesi; ortam değişkeni yedeği;
  - bağlantı testinin yalnızca gerçekleşeni raporlaması;
  - webhook varken arama yapılmaması ve webhook'a dokunulmaması; yalnızca özel sohbetlerin listelenmesi;
  - sinyal / gönderildi / gerçekleşti mesajlarının ayrı olması ve koordinatör puanının aynen kullanılması;
  - kapalı ayarlar, kategori ve mod filtreleri, tekrar engeli, eski olay atlama, bozuk kayıtta hata fırlatmama;
  - 429 `retry_after`, ağ hatasında artan aralıkla yeniden deneme, 401'de tekrar denememe;
  - veri hatalarının birleştirilmesi ve toparlanma bildirimi;
  - yeniden başlatmada tekrar göndermeme ve gönderilmemişleri kuyruğa alma;
  - Telegram kapalıyken işlem akışının değişmemesi;
  - API'nin yalnızca yerelden çalışması ve token döndürmemesi;
  - TESTNET etiketi.
- **Tüm paket:** 361 geçti, 1 atlandı.
- **Uygulama sunucusunda deneme:** Uygulama başlatıldı.
  - Güvenli depo yokken token kaydı reddedildi.
  - `MEMOBOT_SECRET_KEY` ile şifreli kaydedildi.
  - Telegram'a bu ortamdan erişilemediği için test **"Telegram'a ulaşılamadı"** dedi; başarılı gösterilmedi.

**Doğrulanamayan:**
- Gerçek bir Telegram botu ile gönderim bu ortamdan yapılamadı (ağ kapalı).
- İlk gerçek doğrulama, sizin bilgisayarınızda "Bağlantıyı Test Et" ile olacak.
