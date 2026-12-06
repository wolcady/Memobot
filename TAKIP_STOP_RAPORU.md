# Takip Eden Stop — uygulama raporu

## Kullanılan ortak risk yönetimi bileşeni
- **`risk_agent/trailing.py`**: Risk Yöneticisinin ortak takip stopu politikası. İçinde şunlar var:
  - `step`: saf hesap fonksiyonu.
  - `TrailingEngine`: ATR için kapanmış 15 dk mum geçmişini tutar. Risk Yöneticisi (`RiskManager.trailing`) tarafından sahiplenilir.
  - `TrailingSettings`: genel ve strateji bazında ayarlar.
- Hesap PAPER, backtest, TESTNET ve LIVE için aynıdır. Orkestratör her kapanmış 15 dk mumdan sonra, mum tamamen işlendiğinde (strateji çıkışları ve stratejinin kendi stop güncellemeleri dahil) açık pozisyon için `TrailingEngine.on_bar` çağırır. Sonucu moda uygun adaptöre verir.
- Backtest aynı kodu ve Risk Yöneticisinin maliyet modelini kullanır. Ayarlar koşu başında dondurulur ve koşu kaydında saklanır.

## Mod adaptörleri (`execution_agent/stop_adapters.py`)
| Mod | Adaptör | Durum |
|---|---|---|
| PAPER (`PAPER_REALTIME`, `HISTORICAL_REPLAY`, `CANDLE_APPROXIMATION`/backtest) | `PaperStopAdapter` | Çalışıyor. Simüle reduce-only stop emri taşınır; tetiklenince mevcut paper dolum/kayma modeli kullanılır. |
| TESTNET | `ExchangeStopAdapter` | **Bağlı değil.** Her çağrı `NOT_CONNECTED` döner, istek gönderilmez, olay kaydedilir. |
| LIVE | `ExchangeStopAdapter` | **Bağlı değil ve kapalı.** Canlı emir yürütme yok. |

TESTNET/LIVE adaptörünün uyması gereken sözleşme dosyada yazılıdır:
- tickSize'a koruyucu yönde yuvarlama;
- hemen tetiklenecek seviyeyi reddetme;
- deterministik `newClientOrderId` ile reduce-only / closePosition `STOP_MARKET`;
- yeni stop doğrulanmadan eskisini iptal etmeme;
- belirsiz yanıtta önce clientOrderId ile sorgulayıp uzlaştırma;
- her adımı kaydetme.

## Ayarlar nereden değişir
- **Varsayılan:** `config.yaml → trailing_stop`. Başlangıç adayı +0,5R, ATR(14) × 1,0, güncelleme aralığı 15 dk. Optimum değildir.
- **Arayüz:** Strateji Ajanı → **Takip eden stop**:
  - genel aç/kapat, etkinleşme (R), ATR katsayısı ve periyodu;
  - strateji bazında Genel / Stratejiye özel / Kapalı seçimi ve ATR aralığı (boş = stratejinin mum aralığı).
- **Kayıt:** `data/trailing_stop.json` (sürümlü). Değişiklik yeni açılan pozisyonlara uygulanır; açık pozisyon başladığı parametrelerle sürer.
- **Backtest karşılaştırması:** Backtest Laboratuvarı → "Takip stopu karşılaştırması". Otomatik seçim yapmaz.

## Hesap ve zamanlama
- **R:** gerçek ortalama giriş − işlem açılırken belirlenen ilk stop (`initial_stop`). İlk stop yoksa veya R = 0 ise takip uygulanmaz, uyarı kaydedilir, stop değişmez.
- **En iyi lehine fiyat:** girişten sonra açılan kapanmış 15 dk kontrat mumlarının en yüksek / en düşük değeri. Giriş mumunun girişten önceki kısmı kullanılmaz.
- **Etkinleşme ve aday:** lehine hareket ≥ etkinleşme × R olduğunda etkinleşir. Aday = en iyi fiyat ∓ ATR × katsayı. LONG için yeni stop = max(mevcut, aday), SHORT için min.
- **Başabaş tabanı:** stop, maliyetli başabaşın kötüsüne taşınmaz. Başabaş = giriş × (1 ± (2×taker ücreti + stop kayması + funding payı)) ve dolum fiyatını garanti etmez. Aday başabaşa ulaşana kadar stop yerinde kalır (durum: "aday stop henüz başabaşın altında").
- **Fiyatın ötesindeki aday:** son kapanışın ötesindeki aday yerleştirilmez, çünkü borsa hemen tetiklenecek stopu reddeder. Mevcut stop korunur.
- **Uygulama zamanı:** yeni seviye canlıda sonraki fiyat güncellemesinden, backtestte sonraki mumdan itibaren geçerlidir. Geriye dönük uygulanmaz (testle doğrulandı).
- **Aynı mumda stop ve hedef:** 1 dk veri olmadığından stop önce kabul edilir.
- **Değişmeyenler:** hedef ve ilk stop korunur, OCO ile pozisyon bir kez kapanır, takip stopu ters işlem açmaz, manuel kapatma ve risk sınırları değişmedi.

## Kayıt ve grafik
- **Pozisyon kaydı (`trail`):** ayarlar, fiyat ve tetik kaynağı, ilk stop, R, başabaş, ATR değeri/aralığı, katsayı, en iyi fiyat ve zamanı, etkinleşme zamanı/fiyatı, tüm güncellemeler (hesaplandığı mum, uygulandığı an, eski/yeni stop, adaptör sonucu) ve notlar.
- **Ek alanlar:** `stop_source` ve `level_history` (`TRAILING_STOP`).
- **Kapanış nedeni:** `TRAILING_STOP`; arayüzde "Takip Eden Stop".
- **Orkestratör olayları:** `TRAILING_STOP_STARTED`, `TRAILING_STOP_ACTIVATED`, `TRAILING_STOP_UNAVAILABLE`, `TRAILING_STOP_ADAPTER_NOT_CONNECTED`, `TRAILING_STOP_ERROR`.
- **Grafik:** stopun basamaklı geçmişi, ◆ etkinleşme noktası, `TS✕` kapanışı, "T.Stop" etiketi.
- **Yeniden başlatma:** takip durumu exec.db'den sürer. ATR geçmişi yerel doğrulanmış mum deposundan yüklenir.
- **Eski açık pozisyonlar:** takip durumu olmayan pozisyonda takip o andan başlar, geçmiş hareket varsayılmaz. `started_late` ile bildirilir ve arayüzde "geç başladı" yazar.

## Doğrulama (sentetik test verisiyle)
- `tests/test_trailing_stop.py`: 15 test. Tam takım: **287 geçti, 1 atlandı**.
- Koordinatörlü backtest denetimi: 137 takip güncellemesinin hiçbiri stopu gevşetmedi veya başabaşın altına indirmedi. 49 takip stopu çıkışının hiçbiri hesaplandığı mumda tetiklenmedi. Tüm etkinleşmeler ≥ 0,5R. Takip kapalıyken sonuçlar önceki sürümle aynı (41 işlem).
- `test_coordinator.py` içindeki bir test "her SELECTED karar = bir işlem" varsayıyordu. Takip stopu açıkken bazı kararlar Risk tarafından (günlük zarar sınırı, borsa filtresi) reddedildiği için doğru eşitliğe güncellendi: SELECTED = Risk onayı + Risk reddi.

## Eksik entegrasyonlar ve açık konular
1. **TESTNET ve LIVE stop adaptörü yok.** Sözleşme hazır ama uygulama ve test yok. Binance Testnet aşamasında yazılmalı: emir gönderme, clientOrderId ile uzlaştırma, kullanıcı veri akışı.
2. **Koordinatör kalite puanı ayar sürümü** (`config_version`) takip stopu parametrelerini içermiyor. Takip stopu kapalı ve açıkken üretilmiş backtest sonuçları aynı ayar sürümü sayılır. Puanların takip stopuna göre ayrılması isteniyorsa ayrıca ele alınmalı. Öneri: yeni ayarla backtestleri yeniden çalıştırmak.
3. **Orkestratörsüz eski çalışma yolu** (orkestratör kapalıyken doğrudan Yürütme Ajanı) takip stopu çağırmıyor. Varsayılan yapılandırma orkestratörlüdür.
4. **Kârdayken geri verilen** değeri kapanmış 15 dk mumlardan hesaplanan yaklaşık bir değerdir; mum içi sıralama bilinmez.
5. **Funding etkisi** başabaşa yalnızca Risk Yöneticisinin funding payı (bps) olarak girer; gerçek funding sonradan hesaplanır.
