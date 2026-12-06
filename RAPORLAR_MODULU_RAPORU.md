# Raporlar ve Strateji Geliştirme modülü (2026-11-29)

## Ne eklendi

- Üst menüde **Raporlar** sekmesi. Bölümleri:
  - Günlük Strateji Analizi;
  - Strateji Performans kartları;
  - Claude için Tanılama Raporu;
  - Gmail ayarları.
- Modül salt okunurdur:
  - strateji, sinyal, emir, risk limiti, kaldıraç veya açık pozisyonlara dokunmaz;
  - Binance'e emir göndermez;
  - OpenAI API'sine bağlanmaz.
- **Veri / Ajan Durumu** sayfası değiştirilmedi. Tanılama raporu yalnızca o sayfanın arka ucunu okur:
  - `pipeline_view`;
  - `METRICS`;
  - `engine.incidents`.

## Değişen / yeni dosyalar

| Dosya | Durum | Ne yapar |
|---|---|---|
| `reports/__init__.py` | yeni | Modül tanımı. |
| `reports/store.py` | yeni | `data/reports.db` deposu: raporlar, gönderimler, telemetri özetleri, ayarlar. Migration tablosu bulunur. |
| `reports/redact.py` | yeni | Anahtar, secret, imza, parola, token, çerez ve e-posta maskeleme. |
| `reports/daily.py` | yeni | Günlük strateji analizi: toplama, hipotezler, Markdown. |
| `reports/diagnostic.py` | yeni | Claude tanılama raporu ve periyodik telemetri özeti. |
| `reports/mailer.py` | yeni | Gmail SMTP + uygulama şifresi. |
| `reports/service.py` | yeni | Zamanlayıcı, kaçırılan günleri tamamlama, tek seferlik gönderim, yeniden deneme. |
| `memobot/version.py` | yeni | Uygulama sürüm etiketi. |
| `memobot/api.py` | değişti | `/api/reports/*` uçları eklendi. Strateji performansı hesabı ortak `strategy_perf_view` fonksiyonuna taşındı; kartlara reddedilen sayıları eklendi. |
| `data_agent/main.py` | değişti | `ReportService` başlatılır. Hata verirse bot rapor modülü olmadan çalışmaya devam eder. |
| `notify/messages.py` | değişti | Telegram'a `report` kategorisi eklendi (varsayılan kapalı). |
| `ui/index.html` | değişti | Raporlar sekmesi ve sayfası. |
| `tests/test_reports.py` | yeni | 20 test. |
| `data_agent/rest.py` | değişti | 5xx sayacı, oran sınırı / 5xx olay geçmişi. |
| `memobot/pipeline_view.py` | değişti | REST görünümüne `http_5xx`, `rate_events`, `process_started_ms` eklendi (yalnızca JSON). |
| `strategy_agent/store.py` | değişti | `run` kayıtları için indeks sütunu ve indeks, eski kayıtlar için arka plan dolumu. |
| `README.md` | değişti | Kurulum: Gmail ve ChatGPT görevi. |

## Migration

- `data/reports.db` yeni bir dosyadır.
- `schema_version` tablosu yalnızca eksik sürümleri uygular. Mevcut veritabanları (strateji, orkestratör, işlem defteri) değişmez.
- Eski raporlar silinmez. Yeniden üretim yeni sürüm (v2, v3…) olarak eklenir.

## API

- GET:
  - `/api/reports`
  - `/api/reports/item?id=`
- POST:
  - `/api/reports/daily/run` `{day}`
  - `/api/reports/diagnostic` `{hours | day, symbol, error_class}`
  - `/api/reports/send` `{report_id, confirm_resend}`
  - `/api/reports/email/settings`
  - `/api/reports/email/test`
  - `/api/reports/email/forget`
- `/email/settings` ve `/email/forget` yalnızca 127.0.0.1'den çağrılabilir.

## Gmail

- **Bağlantı:** SMTP `smtp.gmail.com:587`, STARTTLS.
  - Uygulama şifresi kullanılır; ana parola istenmez.
  - Şifre `data/report_secrets` altında şifreli tutulur (DPAPI veya AES-256-GCM). Alternatif: `MEMOBOT_GMAIL_APP_PASSWORD` ortam değişkeni.
  - Arayüzde şifre ve adresler maskeli görünür.
- **E-posta:**
  - Konu: `Memobot Günlük Strateji Raporu | YYYY-AA-GG`.
  - Gövde: raporun tam Markdown metni.
  - `.md` / `.json` ekleri isteğe bağlıdır.
- **Tek gönderim:**
  - Bir gün için SENT kaydı varsa yeni sürüm de otomatik gönderilmez.
  - Yeniden göndermek için sayfada açık onay gerekir.
- **Hata yönetimi:**
  - Giriş / bağlantı hatası (hiçbir şey gönderilmemiş): 5, 15 ve 30 dk sonra en fazla 3 otomatik deneme.
  - Gönderim sırasında kopma: **UNCERTAIN** sayılır, otomatik tekrarlanmaz.
  - Her durumda rapor saklanır.
- ChatGPT görevini Memobot kurmaz. Kurulum adımları ve önerilen talimat README'dedir.

## Testler

- `tests/test_reports.py` 15 test içerir. Fikstürler test verisidir; SMTP sahte nesnedir; Binance'e bağlanılmaz.
- Kapsanan konular:
  - gizli bilgi maskeleme;
  - yeni sürüm oluşturur, eskiyi silmez;
  - migration'ın tekrar çalıştırılabilmesi;
  - işlem yokken performans uydurulmaması;
  - haber kaynağı hatasının "haber yok" sayılmaması;
  - açık pozisyonların kapanmış sayılmaması;
  - UNRATED işlemlerin ayrı tutulması;
  - MFE/MAE'nin yalnızca mumlar tüm süreyi kapsıyorsa hesaplanması;
  - İstanbul günü sınırları;
  - kaçırılan günleri tamamlama ve kurulumdan önceye gitmeme;
  - tek gönderim ve açık onayla yeniden gönderim;
  - hata ve yeniden deneme; UNCERTAIN durumunda otomatik tekrar yapılmaması;
  - tanılama raporunun e-postayla gönderilememesi;
  - "bu senaryo ölçülmedi" ifadesi;
  - eksik değerin 0 değil `None` olarak kalması;
  - süreç yeniden başlarken sayaç farkı;
  - API uçları ve yerel kısıtı;
  - kartlardaki reddedilen sayısı;
  - ticaret durumunun değişmemesi.
- Telemetri düzeltmeleri için 5 ek test: süreç yeniden başlarken kesin sayım, olayların ve Retry-After geçmişinin yeniden başlatmadan sonra kalması, gün sonu okuma penceresi, indeks dolumu ve çift sayım olmaması, REST olay kaydı.
- Bu ortamda tam paket sonucu: **509 passed, 1 skipped**.
  - 3 uyarı var; hepsi önceden var olan gzip test kalıntılarıdır.
- Arayüz, sahte arka uçla headless Chromium'da açılıp kontrol edildi:
  - JS hatası yok;
  - 400 px genişlikte yatay kaydırma yok.

## Telemetri düzeltmeleri (2026-11-29, ikinci adım)

İlk sürümde "eksik telemetri" olarak raporlanan altı konu düzeltildi. Veri / Ajan Durumu sayfasının görünümü değişmedi; yalnızca arka uç alanları eklendi.

| # | Eksik | Düzeltme |
|---|---|---|
| 1 | Veri olayları yalnızca bellekte (son 300), yeniden başlatınca kayboluyordu. | Her dakika `reports.db › incidents` tablosuna yazılıyor. Önceki süreçten AÇIK kalan olay yeni süreçte `PROCESS_ENDED` olarak kapatılır ("bitiş zamanı bilinmiyor" notuyla; uydurulmaz). Kayıtlar silinmez. |
| 2 | REST / 429 / WS sayaçları yeniden başlatmada sıfırlanıyordu; dönem değeri 10 dk'lık özetlerden çıkarılıyordu. | Dakikalık sayaç kaydı (`counters`) ve kapanışta son kayıt (`final`). Her kayıtta süreç başlangıç zamanı var; yeniden başlatma kesin bilinir, artış kesin hesaplanır. Kapanış kaydı yazamadan biten süreç (çökme) raporda sayılır: en fazla ~1 dk'lık sayaç eksiktir, tahmin edilmez. |
| 3 | Retry-After yalnızca son hatada tutuluyordu. | `RestClient.rate_events`: her 429 / 418 / 5xx için zaman, istemci, yol (sorgu dizesi ve imza YOK), durum, Retry-After başlığı, uygulanan bekleme ve kaynağı, ağırlık, Binance kodu. Dakikada bir `rate_events` tablosuna yazılır. Tanılama raporunda "Retry-After geçmişi" bölümü. |
| 4 | 5xx ayrı sayaçta değildi. | `rest.http_5xx` sayacı; `/api/data/pipeline` › `rest.http_5xx`; tanılamada durum koduna göre dağılım. |
| 5 | Orkestratör `run` kayıtlarında `at_ms` sütunu boştu; günlük rapor JSON ile tam tarama yapıyordu. | Yeni kayıtlarda sütun = karar zamanı (`started_at_ms`; kayıt gövdesi değişmez). `(kind, at_ms)` indeksi. Eski kayıtlar arka planda 2000'lik partilerle bir kez doldurulur (orkestratör bir partiden uzun beklemez). Dolum bitene kadar eski kayıtlar eski filtreyle de okunur; çift sayım yok. |
| 6 | Gün sonu gerçekleşmemiş PnL kaydedilmiyordu. | 23:58–24:00 arasında açık pozisyonlar ve gerçekleşmemiş PnL (`eod_positions`). O saatte kaçırılırsa 00:00–00:10 arasındaki ilk okuma etiketli olarak kaydedilir. Bot o saatlerde kapalıysa kayıt oluşmaz; rapor bunu ve oluşturma anındaki değeri ayrı etiketle gösterir. |

**Migration:**
- `reports.db` şema v2: `counters`, `incidents`, `rate_events`, `eod_positions` tabloları eklendi. Mevcut v1 verisi korunur.
- `orchestrator.db` ve `strategy.db`: `ix_kind_at` indeksi eklendi. Büyük bir veritabanında ilk açılışta bir kez birkaç saniye sürebilir.

**Saklama:** Dakikalık sayaç, 10 dakikalık özet ve oran sınırı olayları 45 gün tutulur. Raporlar, gönderimler ve veri olayları silinmez.

**Kalan sınırlamalar:**
- Çöken süreçte son dakikanın sayaçları kayıp olabilir; raporda sayısı belirtilir.
- Bu sürümden önceki dönemler için geçmiş olay ve sayaç kaydı yoktur.

## Bilinen sınırlamalar

- **MFE / MAE:**
  - 15 dakikalık mum yüksek/düşük değerlerinden yaklaşık hesaplanır; mum içindeki sıra bilinmez.
  - Mumlar işlemin tüm süresini kapsamıyorsa N/A gösterilir.
- **Reddedilen sayısı:**
  - Kartta tüm sürümler ve tüm zaman için gösterilir.
  - Yalnızca orkestratörün seçtiği adaylardan risk kontrolü veya engel nedeniyle açılmayanları kapsar.
  - Seçilmeyen sinyaller günlük raporda ayrıca sayılır.
- **Hipotez ve etiketler:** Kurala dayalıdır ve yalnızca ölçülmüş desenlerden üretilir. Kanıt değildir, otomatik uygulanmaz.
- **Gmail:**
  - OAuth yerine uygulama şifresi kullanılır (Google hesabında 2 adımlı doğrulama gerekir).
  - SMTP bağlantısı bu ortamda gerçek Gmail'e karşı denenmedi (ağ erişimi yok). Kendi bilgisayarında "Bağlantıyı test et" ile doğrula.
- **Kaçırılan raporlar:** En fazla 7 gün geriye tamamlanır.
- **10/25/50/75/100 sembol canlı yük ölçümleri:** Bu ortamda çalıştırılamadı (Binance erişimi yok). Tanılama raporu bu senaryolar için "bu senaryo ölçülmedi" yazar.
