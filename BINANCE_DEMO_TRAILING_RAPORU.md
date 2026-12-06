# BINANCE DEMO yürütmesi, takip stopu düzeltmesi, Risk Ayarları (28.11.2026)

> LIVE etkinleştirilmedi; gerçek parayla emir gönderilmedi. Bu ortamdan Binance hostlarına erişim yok (vekil sunucu 403).
> **Gerçek Binance Demo hesabında doğrulama yapılmadı.** Aşağıdaki "doğrulandı" ifadeleri, sahte (fixture) Binance Demo
> borsasına karşı çalışan otomatik testlere aittir. Gerçek doğrulama listesi §10'dadır.

## 1. Trailing sorununun kök nedeni

Kullanıcı ortamının çalışma kayıtları (log, `data/*.db`) bu çalışmada elimde değildi. Kök neden; kod, mevcut testler ve aynı akışın sahte borsayla yeniden üretilmesiyle belirlendi.

**A. Trailing, Binance Demo pozisyonu yerine PAPER pozisyonu üzerinden hesaplanıyordu.**
- Eski akış şöyleydi: `Orchestrator._trail_bars → _trail_one`. Girdiler `ExecutionAgent` PAPER pozisyonundan geliyordu:
  - `avg_entry`: PAPER dolumu;
  - `stop`: PAPER stopu;
  - en iyi fiyat: ana ağ 15 dk mumlarının tepe/dibi.
- Yeni seviye önce PAPER'da uygulanıyordu. Ancak `APPLIED` olursa `exchange_mirror.submit("stop")` ile Demo'ya "ayna" olarak gidiyordu.
- Demo'daki `TestnetExecutor._do_stop`, seviyeyi **demo mark fiyatına** göre yanlış tarafta bulursa `STOP_NOT_MOVED` yazıyordu. Demo fiyatı ana ağdan farklı olabildiği için bu durum oluşabiliyordu.
- Bu durumda PAPER stopu yükselmiş, Demo stopu eski seviyede kalmış oluyordu. Sonraki adaylar PAPER stopunu geçmedikçe Demo'ya bir daha gönderilmiyordu, yani kalıcı ayrışma başlıyordu.
- Demo'da açılıp PAPER'da açılmayan (veya tersi) pozisyonlarda trailing hiç çalışmıyordu.
- R ve MFE, Binance'in gerçek dolumundan değil PAPER dolumundan hesaplanıyordu.

**B. Aktivasyon ile hareket kuralı birbirini engelliyordu.**
- Kural +0,5R'de "aktif" oluyordu. Ama aday stop (`en iyi − 1,0×ATR`) masraf ayarlı başabaşın altındaysa stop taşınmıyordu (`ACTIVE_WAITING_BREAKEVEN`; eski `tests/test_trailing_stop.py` bunu bekliyordu).
- Örnek: giriş 100, stop 98 (1R = 2), ATR(15m) = 1,33.
  - +0,5R'de en iyi fiyat 101 olur, aday 101 − 1,33 = 99,67 olur. Bu değer başabaşın (≈100,15) altında olduğu için stop **değişmez**.
  - Stopun oynaması için kapanmış bir 15 dk mumun tepesinin ≈101,48'e (≈0,74R) ulaşması gerekiyordu.
- Bu sırada "TAKİP EDEN STOP AKTİF" bildirimi gidiyordu. Stop ise yerinde duruyordu.

**C. Yönetim sıklığı ve fiyat kaynağı uygun değildi.**
- Hesap yalnızca kapanmış 15 dk mumlarda yapılıyordu (en fazla 15 dakikada bir).
- Kontrat fiyatının tepe/dibi kullanılıyordu. Binance'te stop ise **mark fiyatıyla** tetikleniyor.

**D. Binance doğrulaması eksikti.**
- Yeni stop için yalnızca POST yanıtına bakılıyordu; açık emir olarak GET ile doğrulanmıyordu.
- Eski stopun iptali doğrulanmıyordu.
- Pozisyon miktarı değişince stop miktarı uzlaştırılmıyordu.
- Stopu kaybolmuş pozisyon tespit edilmiyordu.

**E. Gösterim yanıltıcıydı.** PAPER'daki `STOP_UPDATED` kaydı arayüze ve Telegram'a "stop güncellendi" diye gidiyordu. Bu, Demo'da stop değişmese bile oluyordu.

**Binance bağlantısı ve başlangıç stopu bozuk değildi.** Emir altyapısı baştan yazılmadı. Yalnızca trailing güncelleme yolu ile doğrulama ve uzlaştırma eksikleri düzeltildi.

## 2. Başlangıç stopu korundu

- Giriş ve ilk koruma yolu aynı kaldı. Kullanılan çağrılar: `TestnetExecutor._do_entry` ve `_protect` (reduce-only `STOP_MARKET`, algo API, `workingType=MARK_PRICE`, tick'e girişe doğru yuvarlama, deterministik `clientAlgoId`, zaman aşımında client id ile sorgu).
- Risk Ajanı'nın onayladığı strateji stopu değişmeden yerleştirilir.
- Eklenen tek şey: yerleştirmeden sonra `GET /fapi/v1/algoOrder` ile `algoStatus=NEW` doğrulaması.
- İlk stop yerleşmezse eskisi gibi pozisyon reduce-only kapatılır.
- Test: `test_initial_stop_unchanged_and_position_is_what_binance_filled`.

## 3. Çalışma modu: BINANCE DEMO

**Yürütme**
- **PAPER emir yürütmesi kapalı.** Canlı çalıştırıcı Orkestratör'ü `BINANCE_DEMO` modunda kurar. `config.yaml → orchestrator.mode: BINANCE_DEMO`.
- Yürütme Ajanı (`ExecutionAgent`) aynı defteri tutar: emir, dolum, pozisyon, kill-switch ve kayıtlar.
- Hiçbir şey simüle edilmez. Risk onaylı giriş Binance Demo adaptörüne gider (`binance_link/testnet_exec.py`).
- Dolum fiyatı/miktarı, komisyon, koruyucu stop, miktar değişimi ve çıkış Binance Demo'nun bildirdiği değerlerdir. Bu değerler `execution_agent/demo.py` içindeki uzlaştırma adımında (`demo_sync`) alınır.
- Borsa adaptörü sınırı korunur. İleride başka bir borsa aynı sözleşmeyi uygulayabilir: `submit` / `snapshot` / `marks` / `entry_blockers` / `manage_blockers`.

**Kayıtlar**
- Yeni defterler ayrıdır: `binance_demo-exec-…`, `binance-demo-risk`, `binance_demo-orchestrator`.
- **Eski PAPER kayıtları silinmedi.** `exec.db` içinde durur ve İşlem Analizi → **PAPER arşivi** sekmesinde yalnızca okunur geçmiş olarak gösterilir. O sırada açık kalmış eski PAPER pozisyonları "ARCHIVED_NOT_ACTIVE" görünür; aktif pozisyon ya da emir sayılmaz.

**Arayüz**
- Üst çubukta **BINANCE DEMO · GİRİŞ AÇIK/KAPALI** gösterilir.
- Binance Bağlantısı sayfasında PAPER seçeneği yoktur. `POST /api/binance/environment {"env":"PAPER"}` isteği 409 `PAPER_EXECUTION_REMOVED` döner.
- LIVE kilitli kalır.

**Yeni girişler ve koruma**
- "Binance Demo yeni girişler" anahtarı her açılışta KAPALI başlar. Bu güvenlik tercihi korundu.
- Açık pozisyonların stop yönetimi, çıkışlar, koruma tekrarı ve uzlaştırma bu anahtardan, kill-switch'ten ve bağlantı kontrolü süresinden **bağımsız** sürer. Bunun için `manage_blockers` yalnızca demo ortamı, kayıtlı anahtar ve doğrulanmış host ister.

**Üretim hostu reddi**
- Demo istemcisi yalnızca doğrulanmış demo hostlarına kilitlidir.
- Ayrıca `TestnetExecutor.client()` host `fapi.binance.com` / `api.binance.com` / `fstream.binance.com` ise `LinkError` ile reddeder.

**Backtest** kendi izole simülatöründe (`CANDLE_APPROXIMATION`) sanal dolum üretmeye devam eder. Arayüzde "Backtest" olarak geçer ve Binance'e istek göndermez.

## 4. Başabaş ve trailing kuralları (`risk_agent/trailing.py`, trailing-2, tek ortak kural `decide()`)

**Açılışta saklananlar**
- Binance'in gerçekleşmiş ortalama girişi, gerçek miktarı ve yönü.
- Binance'te doğrulanmış ilk stop.
- 1R = |giriş − ilk stop|.

**MFE**
- Açılıştan beri görülen en iyi **Binance Demo mark** fiyatı izlenir: LONG için en yüksek, SHORT için en düşük.
- Mark, `GET /fapi/v3/positionRisk` ile 5 sn'de bir ve kullanıcı akışı olayında okunur.
- MFE pozisyon kaydında (`exec.db`) kalıcıdır; yeniden başlatmada korunur.
- Kurtarılamazsa uydurulmaz. Takip o andan başlar (`TRAIL_STARTED_LATE`), doğrulanmış mevcut stop korunur ve uyarı gösterilir.

**Net gerçekleşmemiş PnL**
- Formül: brüt − **Binance'te gerçekleşen giriş komisyonu** − tahmini çıkış komisyonu (taker 5 bps) − kayma tahmini (Risk `stop_slippage_bps` = 5 bps) + birikmiş funding.
- Funding, `GET /fapi/v1/income?incomeType=FUNDING_FEE` ile 10 dk'da bir okunur.
- Komisyon varlığı USDT değilse veya funding okunamazsa **sıfır kabul edilmez**. Durum "başabaş EKSİK" olur ve başabaş uygulanmaz.

**Başabaş kuralı**
- Net PnL > 0 olunca stop masraf ayarlı başabaşa taşınır.
- Başabaş, `net PnL = 0` denkleminin tam çözümüdür; giriş fiyatı değildir.

**ATR trailing**
- MFE ≥ +0,5R olunca başlar:
  - LONG aday = en iyi mark − 0,75 × ATR(14);
  - SHORT aday = en iyi mark + 0,75 × ATR(14).
- ATR, pozisyonu açan stratejinin sinyal zaman diliminden ve yalnızca kapanmış mumlardan hesaplanır.
- Aday başabaştan kötüyse başabaş korunur.

**Kısıtlar**
- Stop LONG'da yalnızca yükselir, SHORT'ta yalnızca düşer. İlk Risk stopundan gevşemez.
- Seviye tick'e korumacı yuvarlanır: LONG yukarı, SHORT aşağı.
- Mevcut stopu en az 1 tick iyileştirmeyen aday gönderilmez.
- Mark'a 1 tick'ten yakın (hemen tetiklenecek) seviye gönderilmez. Mevcut stop korunur ve bir sonraki fiyat güncellemesinde yeniden değerlendirilir.
- Bütün stratejiler aynı kuralı kullanır. Strateji bazlı CUSTOM ayarlar eskisi gibi yalnızca katsayıyı/aktivasyonu değiştirir.

**Varsayılan ayar**
- 0,5R ve 0,75×ATR başlangıç ayarıdır; optimum ya da kâr garantisi değildir ve otomatik optimize edilmez.
- Strateji Ajanı → Takip eden stop bölümünden değiştirilebilir.
- Kayıtlı `trailing_stop.json` içindeki dokunulmamış eski varsayılan 1,0×ATR, 0,75'e taşındı (arayüzde not olarak görünür). Başka bir kayıtlı değer kullanıcı tercihi sayılıp korunur.

**Güncelleme güvenliği (`TestnetExecutor._do_stop`)**
1. Yeni reduce-only stop oluşturulur.
2. GET ile `NEW` olarak doğrulanır.
3. **Ancak ondan sonra** eski stop iptal edilir ve iptal GET ile doğrulanır.

Hata durumları:
- **Ret** (ör. -2021): eski stop yerinde kalır.
- **Doğrulanamama**: doğrulanamayan yeni emir geri çekilir, eskisi korunur.
- Her iki durumda kayıt ve bildirim oluşur.
- **Zaman aşımı**: yeniden göndermeden önce client id ile sorgulanır.

Diğer kurallar:
- Kapatma tarafı LONG için SELL, SHORT için BUY'dır. Yalnızca reduce-only kullanılır; Binance yön uyuşmazlığında gönderilmez.
- Miktar değişirse stop gerçek pozisyon miktarıyla yeniden kurulur.
- Kapanışta bu pozisyon için açılmış **tüm** stop, hedef ve eski trailing emirleri iptal edilir ve açık kalmadığı doğrulanır (`cleanup.verified`).
- Doğrulanmış stopu olmayan pozisyon **KORUMASIZ** gösterilir, yeni girişler durur ve aynı yolla yeniden kurulmaya çalışılır. Başarısızlık arayüze ve Telegram'a gider.
- Yeniden başlatmada `reconcile()` çalışır:
  - Binance pozisyonları ve emirleri kayıtlarla karşılaştırılır;
  - `SENDING` durumunda kalmış giriş client id ile çözülür;
  - uygulamanın bilmediği pozisyon görünür yapılır ve yeni girişler durur.

**Arayüzde stop aşamaları** ayrı rozetlerle gösterilir: **hesaplanan · gönderilen · Binance doğruladı · reddedilen/doğrulanamayan · tetiklenen**.
- Pozisyon kartındaki "Stop", yalnızca Binance'in doğruladığı seviyedir.
- Gönderilen ama doğrulanmayan seviye başarılı gösterilmez.

## 5. Backtest

- Aynı `decide()` kuralı kullanılır.
- Mark yerine kapanmış 15 dk mumun kapanışı, en iyi fiyat için tepe/dip kullanılır.
- Seviye **sonraki** mumdan uygulanır; gelecek mum kullanılmaz.
- Aynı mumda stop ve hedef varsa mevcut muhafazakâr varsayım geçerlidir (önce stop); bu varsayım backtest raporuna yazılır.
- Ücret, kayma ve funding mevcut backtest ayarlarından alınır. Funding verisi yoksa başabaş uygulanmaz ("eksik" sayılır).
- Eşikler sonuçlara bakılarak seçilmez; karşılaştırma ızgarası sıralama yapmaz.

## 6. Risk Ayarları (Komuta Merkezi → Risk paneli altında "Risk Ayarları · Risk Ajanı limitleri")

| Ayar | Varsayılan (config) | Güvenlik aralığı |
|---|---|---|
| Maksimum eşzamanlı açık pozisyon | 2 | 1–10 |
| Sembol başına maksimum açık pozisyon | 1 | 1–1 |
| Toplam ayrılmış risk (% özsermaye) | 0,50 | 0,05–5,0 |
| İşlem başı azami risk (% özsermaye) | 0,25 | 0,01–2,0 (≤ toplam) |

**Sembol başına sınır neden 1:** Binance Demo tek yönlü (one-way) modda sembol başına tek net pozisyon tutar ve hedge modu engellidir. Bu sınır arayüzde açıklanır.

**Kaydetme ve onay**
- Önce **"Etkisini göster"** ile önizleme alınır. Önizlemede eski/yeni değer, boş yer, kalan risk bütçesi ve sonraki işlem için azami risk görünür.
- Artış onay ister (`CONFIRM_REQUIRED`).
- Değerler backend'de doğrulanır ve `data/risk_limits.json` dosyasında kalıcı saklanır.
- Her değişiklik için denetim kaydı yazılır: kullanıcı, zaman, eski/yeni değer, mod `BINANCE_DEMO`. Kayıt `risk.db`'de `RISK_LIMITS_CHANGED` olarak ve dosya geçmişinde tutulur.
- Yalnızca yeni girişleri etkiler. Açık pozisyonun miktarı, stopu, MFE'si ve trailing durumu değişmez (test 8).

**Panelde ayrı ayrı gösterilen değerler (mevcut / limit):**
- açık pozisyon;
- sembol başına pozisyon;
- ayrılmış risk;
- işlem başı risk;
- brüt nominal maruziyet;
- günlük zarar;
- kalan risk bütçesi.

**Bekleyen / engellenen uygun sinyaller** ayrı bir panelde listelenir.
- Gösterilenler: koordinatörün mevcut puanı, ret nedeni ve kalan geçerlilik süresi. Liste yalnızca kapasite veya bütçe nedeniyle reddedilenleri içerir.
- **"Öncelik ver"** sinyali Risk Ajanı'na yeniden gönderir. Tüm limitler, günlük zarar, kill-switch ve stop gereksinimi emirden hemen önce yeniden denetlenir; hiçbiri atlanmaz.
- Süresi dolan sinyal çalıştırılmaz.
- Aynı anda gelen uygun sinyaller 1,5 sn'lik pencerede puana göre sıralanıp Risk'e gönderilir (`orchestrator.rank_window_ms`).

**Bütçe küçültme**
- Kalan bütçe işlem başı riskten küçükse miktar kalan bütçeye küçültülür (`APPROVE_REDUCED / TOTAL_RISK_LIMIT`).
- Minimum emir miktarına yetmezse `RISK_BUDGET_BELOW_MIN_QTY` gerekçesiyle reddedilir.

## 7. Telegram (mevcut bot ve token ayarları değişmedi; yeni mod etiketi `[BINANCE DEMO]`)

**"Stop güncellendi" mesajı**
- Yalnızca Binance yeni stopu `NEW` (açık) olarak doğruladıktan sonra gönderilir.
- İçerik: sembol, LONG/SHORT, strateji, değişiklik türü (başabaş koruması / ATR trailing), önceki → yeni stop, neden/kural, mark fiyatı, net gerçekleşmemiş PnL, MFE (R), Binance doğrulama zamanı ve emir durumu.
- Aynı değişiklik tek mesajdır; kimlik pozisyon + clientAlgoId'dir.

**Diğer mesajlar**
- **"[BINANCE DEMO] Stop güncellenemedi"**: ret, doğrulanamama veya miktar uzlaştırma hatasında gönderilir. Denenen seviye, kısa neden, Binance kodu ve eski stopun durumu yer alır. Hiç gönderilmeyen aday seviyeler (mark'a çok yakın) mesaj üretmez.
- KORUMASIZ POZİSYON, koruma yeniden doğrulandı, kapanan pozisyonun eski emri hâlâ açık, kapatma emri gönderilemedi.
- "ATR TAKİBİ ETKİN (stop henüz değişmedi)" bildirimi de açıkça bu şekilde yazılır.

**Çalışma güvenliği**
- Gönderim ayrı kuyrukta ve asenkron yapılır.
- Telegram hatası stop yönetimini durdurmaz (test 7).
- Emir ve pozisyon mesajları yinelenmez: Demo adaptörünün eski "TESTNET" mesajları kapatıldı; yalnızca bağlantı kontrolü hatası ve uzlaştırma notları gönderilir.

## 8. Değişen / eklenen dosyalar

**Yeni**
- `execution_agent/demo.py`
- `memobot/paper_archive.py`
- `tests/test_binance_demo.py` (19 test)
- `BINANCE_DEMO_TRAILING_RAPORU.md`

**Değişen**
- `risk_agent/trailing.py`: trailing-2 kuralı.
- `risk_agent/manager.py`: kullanıcı limitleri, kapasite, denetim, `RISK_BUDGET_BELOW_MIN_QTY`.
- `execution_agent/agent.py`, `execution_agent/constants.py`, `execution_agent/stop_adapters.py`: `BINANCE_DEMO` modu, `SUBMITTED_EXCHANGE`, `DemoStopAdapter`.
- `binance_link/testnet_exec.py`: birincil yürütücü, doğrulama, mark, funding, uzlaştırma, temizlik, korumasızlık tespiti, üretim hostu reddi.
- `binance_link/service.py`: ortam BINANCE DEMO, PAPER reddi.
- `orchestrator/orchestrator.py`, `orchestrator/constants.py`, `orchestrator/build.py`: mark tabanlı trailing, sıralama penceresi, bekleyen sinyaller, öncelik.
- `coordinator/agent.py`: sonuç metni.
- `data_agent/runner.py`, `data_agent/main.py`, `data_agent/config.py`.
- `memobot/api.py`: `/api/risk/limits`, `/api/risk/limits/preview`, `/api/signals/waiting`, `/api/signals/priority`.
- `memobot/trades.py`: BINANCE_DEMO, PAPER arşivi, stop aşamaları.
- `memobot/backtest_service.py`: metinler.
- `notify/messages.py`, `notify/service.py`.
- `ui/index.html`.
- `config.yaml`, `README.md`.

**Test güncellemeleri (davranış değiştiği için)**
- `test_trailing_stop.py`: yeni kural.
- `test_testnet_exec.py`: sahte borsaya `startTime`, `income`, `reject`, saat eklendi.
- `test_binance_link.py`, `test_memobot.py`, `test_trade_analysis.py`, `test_perf_stage.py`: PAPER → BINANCE DEMO / arşiv.
- `test_backtest_ledger.py`: kilit testinde trailing kapalı, çünkü fixture lock anında açık pozisyon gerektiriyor.
- `test_execution.py`: fixture'a `tick_size` eklendi.

## 9. Çalıştırılan testler

- `python -m pytest -q` → **385 geçti, 1 atlandı.**
- Uygulama sunucusu gerçekten başlatıldı (ağ yok):
  - `/api/app` → `orchestrator_mode: BINANCE_DEMO`, PAPER devre dışı;
  - Risk Ayarları uçları:
    - artış onaysız → 409;
    - 40 pozisyon → 400 (üst sınır);
    - 3 pozisyon onaylı → 200, denetim kaydı ve `risk_limits.json` yazıldı;
  - PAPER ortam isteği → 409.
- Arayüz başsız tarayıcıda açıldı: Risk Ayarları önizlemesi, Binance Bağlantısı ve Strateji sayfası çalıştı, JS hatası yok. Görülen iki konsol hatası ağ kaynaklıydı (font ve kline; erişim yok).

**Doğrulama maddeleri** (yalnızca sahte Binance Demo borsasıyla, otomatik test olarak):

| # | Madde | Test | Gerçek Binance Demo |
|---|---|---|---|
| 1 | Başlangıç stopu çalışıyor | `test_initial_stop_unchanged…` | doğrulanmadı |
| 2 | LONG/SHORT net kârda masraf ayarlı başabaş | `test_long_breakeven_then_atr…`, `test_short_breakeven_and_atr_mirror` | doğrulanmadı |
| 3 | MFE +0,5R'de ATR trailing | aynı testler | doğrulanmadı |
| 4 | Stop Binance'te değişiyor, arayüzle eşleşiyor | `stops(fake)` = `pos["stop"]` | doğrulanmadı |
| 5 | Her doğrulanmış değişikliğe tek Telegram mesajı; ret/doğrulanamamada "güncellenemedi" | `…once_each…`, `test_rejected_stop_update…`, `test_unverifiable…` | doğrulanmadı |
| 6 | Stop gevşemiyor, ters pozisyon yok | `…never_loosened`, `test_trailing_stop_trigger…` | doğrulanmadı |
| 7 | Manuel kapatma, kısmi dolum, restart, API hatası, Telegram hatası | `test_manual_close…`, `test_partial_quantity…`, `test_restart_keeps_mfe…`, `test_mfe_not_recoverable…`, `test_binance_api_error…`, `test_timeout_on_stop_create…`, `test_missing_protective_stop…` | doğrulanmadı |
| 8 | Risk ayarları yalnızca yeni girişler | `test_risk_limits_new_entries_only…` | — |
| 9 | Pozisyon limiti artsa da toplam risk aşılmıyor | aynı test | — |
| 10 | Öncelik seçimi Risk'i atlamıyor; süresi dolan çalışmıyor; puan sırası | `test_waiting_signal_priority…`, `test_simultaneous_candidates…`, `test_entry_is_rechecked_by_risk…` | — |
| 11 | PAPER kapalı, Backtest çalışıyor, eski PAPER arşivde | `test_paper_execution_is_off…`, backtest testleri, `test_old_paper_records…` | — |
| 12 | Üretim hostuna emir gönderilemiyor | `test_paper_execution_is_off_and_production_hosts_are_refused`, `test_misconfigured_url…` | — |

## 10. Bilgisayarınızda Binance Demo doğrulaması (yapılmadı — sizin yapmanız gerekir)

1. Uygulamayı açın ve Binance Bağlantısı'nda demo anahtarı ile "Bağlantıyı Kontrol Et" yapın.
   - Yeni PC'de DPAPI anahtarları taşınmaz; demo anahtarını yeniden girin.
2. "Binance Demo yeni girişler" kutusunu açın. Bir sinyalle pozisyon açıldığında şunlar görünmeli: pozisyon kartında **korumalı**, Binance Demo'da tek `STOP_MARKET` (reduce-only, MARK_PRICE).
3. Net kâra geçtiğinde kartta sırasıyla rozetler belirmeli: *hesaplanan → gönderilen → Binance doğruladı*. Ardından Binance Demo "Açık emirler"de stop yeni seviyede olmalı ve Telegram'a tek "[BINANCE DEMO] Stop güncellendi" mesajı gelmeli.
4. MFE ≥ 0,5R olduğunda değişiklik türü "ATR trailing" olmalı.
5. Pozisyonu arayüzden kapatın. Binance Demo'da bu sembol için açık stop/hedef kalmamalı.
6. Uygulamayı yeniden başlatın. Açık pozisyonun stopu ve "MFE" değeri korunmalı. Binance Bağlantısı → BINANCE DEMO yürütme panelinde uzlaştırma notu görünmeli.

Bir adım beklenen gibi değilse BINANCE DEMO yürütme panelindeki "Demo emir kaydı" satırlarını (Adım / Ayrıntı) gönderin.

## 11. Sınırlar ve açık noktalar

- **Mark örnekleme:** Mark 5 sn'de bir okunur. Arada görülen uç fiyatlar MFE'ye girmeyebilir; bu durumda MFE eksik tarafta kalır, hiçbir zaman fazla gösterilmez.
- **ATR kaynağı:** ATR, Veri Ajanı'nın ana ağ kapanmış mumlarından hesaplanır. Stop ve MFE ise Binance Demo mark fiyatıyla yönetilir; demo fiyatı ana ağdan farklı olabilir.
- **Funding:** 10 dk'da bir yenilenir. Bir funding anından sonraki birkaç dakikada başabaş seviyesi bir önceki funding toplamıyla hesaplanabilir.
- **Özsermaye:** Risk hesabındaki özsermaye `risk.bot_capital_usdt` (10.000) ve Binance Demo dolumlarıyla tutulur; demo cüzdan bakiyesi değildir. Bu, mevcut yapılandırma düzenidir.
- **Yeni girişler anahtarı:** Her yeniden başlatmada kapalı başlar. Açık pozisyonların koruması ve trailing yönetimi buna bağlı değildir.
