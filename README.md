# Memobot — komuta merkezi, 15 strateji, Backtest Laboratuvarı · emir yürütme: BINANCE DEMO

> **28.11.2026 — Portföy / işlem defteri / puanlar / haber merkezi:** Binance Demo fill + income + pozisyonlarından kalıcı işlem defteri (`data/trade_ledger.db`), kapanış kaynağı, net PnL, R ve işlem puanı; strateji güveni (geometrik ortalama, sürüm başına); ortak sinyal puanı (0,40/0,20/0,15/0,15/0,10) ve buna göre sıralama; Portföy ve Haberler sayfaları; tüm etkin coinler için haber / transfer kapsamı. Ayrıntı: `PORTFOY_PUAN_HABER_RAPORU.md`.
>
> **28.11.2026 — SMC + veri olayları + karar grafikleri + Risk Ayarları:** Strateji 16 (SMC: likidite sweep → MSS/displacement → FVG/OB retest, 1s yön filtresi; araştırma adayı, varsayılan kapalı). BTC/ETH geçici veri hatalarının kök nedeni (tek, global REST hata bayrağı tüm sembolleri STALE yapıyordu) sembol bazına indirildi; Veri kartında olay kaydı (başlangıç/bitiş/süre/neden/kaynak/deneme). Telegram mesajları karar kaydından çizilen grafikle gider (çizilemezse metin). Risk Ayarları: 7 mevcut limit, ortam bazında (BINANCE DEMO / BACKTEST / LIVE kilitli), maks. pozisyon 1–50. Ayrıntı: `SMC_VERI_GRAFIK_RISK_RAPORU.md`.
>
> **28.11.2026 — BINANCE DEMO:** PAPER emir yürütmesi kapatıldı; tek yürütme modu Binance Demo hesabıdır (gerçek para değil, LIVE kilitli). Takip stopu düzeltildi: masraflar dahil başabaş + MFE ≥ 0,5R'de en iyi mark − 0,75×ATR(14); stop yalnızca Binance doğrulayınca değişir ve her doğrulanmış değişiklik Telegram'a gider. Risk Paneli → **Risk Ayarları** ve **Bekleyen sinyaller**. Backtest kendi izole simülatöründe aynı kuralla sürer. Ayrıntı ve doğrulama listesi: `BINANCE_DEMO_TRAILING_RAPORU.md`. (Aşağıdaki eski bölümlerdeki "PAPER" ifadeleri tarihsel açıklamadır.)

> **26.11.2026:** Strateji 11–15 araştırma adayı olarak eklendi (varsayılan kapalı). S11 kendi 1 dk evren akışı ve 10 dk saatiyle çalışır (yalnızca aktifken). Ayrıntı: `YENI_STRATEJILER_RAPORU.md`.
> **Telegram bildirimleri:** üst menü **Bildirimler** (token şifreli saklanır, bot yalnızca gönderir). Ayrıntı: `TELEGRAM_BILDIRIM_RAPORU.md`.

`python -m data_agent.main --config config.yaml` → `http://127.0.0.1:8787/`. Arayüz Türkçedir, PAPER seçilidir; **LIVE devre dışıdır** (gerçek emir gönderme kodu, canlı API anahtarı girişi veya canlı işlem eylemi yoktur). Hiçbir arayüz eylemi Binance'e emir göndermez.

## Sayfalar (`ui/index.html`, hash yönlendirme)
| Sayfa | Adres | İçerik |
|---|---|---|
| Komuta Merkezi | `#/komuta` | Orkestratör + Veri → Haber → Strateji → Risk → Yürütme durumları (neden kodlarıyla), Top-100 grafik (arama, aralık, % karşılaştırma), Veri kartı (kaynak, son kapanan mum, kanal yaşları, kalite nedenleri), Haber kartı (kaynak sayısı, duyarlılık özeti, tazelik), Risk paneli (günlük kayıp limiti, toplam risk, nominal, açık pozisyon, Kill-Switch), pozisyonlar, günlük PnL, son strateji kararları, son orkestratör koşuları |
| Ajan Kayıtları | `#/kayitlar` | Tüm ajanların bellekteki son kayıtları; ajan / sembol / strateji / metin filtresi, HOLD değerlendirmeleri isteğe bağlı |
| Strateji Ajanı | `#/strateji` | 16 kart (11–16 araştırma, varsayılan kapalı): ad, aktif/durduruldu anahtarı, mum aralığı, semboller, son değerlendirme, son sinyal (yalnızca Strateji Ajanı kayıtlarından), son engel, hazırlık; Tümü/Aktif/Durduruldu filtresi; onaylı "Hepsini aktif et / durdur" |
| Strateji ayrıntısı | `#/strateji/<id>` | Açıklama, kurallar, durum, semboller, mum aralığı (varsayılan işaretli, üst TF filtresi belirtilir), çalışma saatleri (7/24 veya özel; zaman dilimi açıkça seçilir), parametreler, Ayarları Kaydet / Vazgeç, kaydedilmemiş değişiklik uyarısı, son değerlendirmeler (koşul geçti/kaldı), son sinyaller, çıkış / stop güncelleme eylemleri |
| Bildirimler | `#/bildirim` | Telegram bildirim ayarları: şifreli bot token, sohbeti bul / chat ID, bağlantı testi, olay türü ve mod tercihleri, günlük özet, son bildirimlerin gönderim durumu |
| Backtest Laboratuvarı | `#/backtest` | Ayarlar, ilerleme, KPI'lar, özsermaye + düşüş grafikleri, strateji/sembol karşılaştırması, filtrelenebilir işlem kaydı, veri kapsamı, varsayımlar, dahil olmayan maliyetler |

Veri yoksa alanlar boş / "bilinmiyor" / hata olarak kalır; örnek değer, sahte KPI veya sahte grafik yoktur.

## Grafik listesi (Top-100)
`memobot/market.py`: `GET /fapi/v1/exchangeInfo` → `contractType=PERPETUAL`, `status=TRADING`, `quoteAsset=USDT`; `GET /fapi/v1/ticker/24hr` (ağırlık 40) → `quoteVolume` azalan, ilk 100, sıra numarası. 5 dakikada bir yenilenir; son doğrulanmış liste `data/universe.json` içinde zaman damgasıyla saklanır. Yenileme başarısızsa liste **"güncel değil" (STALE)** olarak gösterilir; hiç doğrulanmış liste yoksa **ERROR** ve boş liste (uydurma sembol yok). Mumlar `GET /fapi/v1/klines` ile alınır (kısa önbellek), kapanmamış son mum işaretlenir. Bu liste grafik/izleme için ve aynı zamanda stratejilerin seçebileceği coinlerin **izin listesidir** (aşağıda "Top-100 tarama"). Liste doğrulanamazsa yalnızca BTCUSDT / ETHUSDT seçilebilir.

## Top-100 tarama ve strateji başına coin seçimi (`memobot/scan.py`, `config.yaml → scanner`)
- **Seçim:** Strateji → *Ayrıntıları Gör* → **Coinler**. BTCUSDT / ETHUSDT (çekirdek) her zaman çalışır; diğer coinler yalnızca doğrulanmış ilk 100 USDⓈ-M perpetual listesinden seçilebilir (arama, "İlk 10'u ekle", "BTC/ETH dışını temizle"). Liste dışı / uydurma sembol kaydedilmez. Daha önce seçilmiş ama listeden düşmüş coin kayıtlı kalır, "ilk 100 dışı" olarak işaretlenir ve taranmaz.
- **Taranan küme:** aktif stratejilerin seçtiği coinlerin birleşimi − çekirdek, en fazla `scanner.max_symbols` (24s hacim sırasına göre). Açık / bekleyen paper pozisyonu olan coin, seçimden çıkarılsa da pozisyon kapanana kadar taranır. Seçim değişince `change_debounce_s` sonra yalnızca değişen WS grubu yeniden bağlanır.
- **Veri:** aynı Veri Ajanı motoru (kapanmış 15m kline, diff-depth yerel defter, bookTicker, aggTrade, mark/funding, OI); coin başına market 3 + public 2 akış, `symbols_per_connection` coinlik gruplar, depth `depth_speed` (500ms), REST snapshot `snapshot_limit` (100). Geri doldurma = stratejilerin ısınma ihtiyacı (+1 gün), yalnızca REST. Küme değişikliği `sys.scan_set` kaydı olarak motora girer. Veri yoksa / ısınıyorsa o coin için sinyal, aday ve emir yoktur; çekirdek Veri Ajanı durumu taranan coinlerden etkilenmez (ayrı `SCAN_NOT_READY_x_OF_y` nedeni).
- **Strateji:** taranan coinde yalnızca o coini seçen stratejilerin örneği kurulur (CPU tasarrufu); diğerleri `SYMBOL_DISABLED`. Sonradan seçen strateji kayıtlı geçmişten sinyalsiz yeniden kurulur.
- **Haber:** coin'e özel kaynak yok. Yalnızca makro / piyasa geneli öğeler (FOMC/CPI/istihdam takvimi, Fed, Binance USDⓈ-M platform bakımı, USDT, sektör geneli düzenleme) uygulanır; gerekli kaynaklar `scanner.news_required_sources`. Kayıtlarda `NEWS_SCOPE_MACRO_ONLY`; bu coinler için yön ipucu üretilmez.
- **Risk:** aynı limitler. Bakım marjı kademeleri imzalı uçtan alınmadığı için taranan coinlerde `scanner.default_liquidation_brackets` **KONSERVATİF VARSAYIM** kullanılır (yüksek MMR → tasfiye fiyatı daha yakın hesaplanır; 25.000 USDT nominal üstü reddedilir). Gerçek değerleri biliyorsanız `risk.liquidation.brackets.<SEMBOL>` olarak girin.
- **Kayıt:** varsayılan olarak taranan coinlerin yüksek frekanslı ham akışları diske yazılmaz (`record_raw_streams: false`) → bu coinler REPLAY ile yeniden oynatılamaz; mumlar ve paketler SQLite'a yazılır.
- **Yük:** sandbox ölçümü (sentetik mesaj, Python 3.13): 100 taranan coinle ~9–11 bin mesaj/sn işleme kapasitesi, sağlık hesabı ~5 ms/sn. Gerçek ilk 100 akışı saniyede birkaç bin mesaj olabilir; bilgisayarınızda yükü Komuta → *Taranan coinler* panelinden izleyin, gerekirse daha az coin seçin.
- **Backtest:** BTC/ETH + stratejilerde seçilmiş doğrulanmış coinler, bir çalıştırmada en fazla 10 sembol.
- **Komuta:** *Taranan coinler* paneli (kalite, defter, son mum, bağlantı, stratejiler, geri doldurma; taranmayan seçimlerin nedeni). `GET /api/scan`.

## 10 strateji (`strategy_agent/suite/`, `config.yaml → strategy.engine: SUITE10`)
Hepsi yapılandırılabilir başlangıç tanımlarıdır; optimal veya kârlı olarak sunulmaz. Göstergeler TradingView kurallarıyla artımlı hesaplanır; üst zaman dilimleri doğrulanmış 15m mumlardan UTC hizalı kurulur, eksik 15m mum tüm göstergeleri sıfırlar.

| # | Strateji | Varsayılan TF | Özet | Spesifikasyonda olmayan, belgelenmiş varsayım |
|---|---|---|---|---|
| 1 | AlphaTrend | 15m | AT/AT[2] kesişimi, ters sinyalde dönüş (Risk/Haber izin verirse), takip stopu = AT (yalnızca lehte), hedef yok | ATR = SMA(TR); hacim yoksa RSI |
| 2 | EMA Trend Kırılımı | 15m | EMA50/200 yönü, EMA20 kesişimi tetik; trend filtresi dönerse çıkış, otomatik ters yok | stop 1,5 ATR, hedef 2R |
| 3 | Swing Imbalance / FVG | 4h | orta mum gövdesi ≥ 0,5 ATR, boşluk ≥ 0,1 ATR, EMA200 konumu + 5 mum eğimi, ilk dönüş, 20 mum geçerli, stop uzak kenar ∓ 0,25 ATR, 2R, EMA200 dönerse çıkış | — |
| 4 | Donchian | 1h | sinyal mumu hariç 20 mum kanalı | stop 2 ATR, 2R |
| 5 | Yatay ortalamaya dönüş | 15m (+1h ADX<20) | BB(20,2), RSI(7) geri giriş, hedef orta bant | stop 1,5 ATR |
| 6 | Günlük VWAP geri kazanımı | 15m | VWAP UTC 00:00'da sıfırlanır; VWAP/hacim yoksa sinyal yok | stop mum dibi/tepesi ∓ 0,25 ATR, 2R, günde ≥4 mum |
| 7 | Sıkışma | 15m | BB Keltner içinde → hacim > 20 mum medyanı ile kırılım kapanışı | KC 1,5×ATR20, 3 mum geriye bakış, stop 1,5 ATR, 2R |
| 8 | Funding / OI aşırılığı | 1h | funding ve OI değişimi kendi geçmişine göre; fiyat teyidi şart; veri eksik/eski ise sinyal yok | funding p95/p5 (90 kayıt), 24s OI değişimi ≥ p80 (30 gün, en az 7 gün), stop swing ± 0,25 ATR |
| 9 | Önceki UTC günü tepe/dip başarısızlığı | 15m | süpürme ötesi + ATR tampon stop; hedef VWAP veya R; aynı seviyeden tekrar sinyal yok | — |
| 10 | CVD uyumsuzluğu | 15m | taker-buy hacminden CVD, bakış-ileri olmadan pivot, kapanış teyidi, 2R; aggressor verisi yoksa sinyal yok, order book CVD yerine kullanılmaz | pivot 3/3, teyit 12 mum |

Ayarlar `data/strategy_settings.json` (atomik yazım). Değişiklik **bir sonraki kapanan 15m mumdan** itibaren uygulanır; TF/parametre değişirse göstergeler kayıtlı geçmişten sinyal üretmeden yeniden kurulur. Durdurma yeni sinyalleri durdurur, açık pozisyonu kapatmaz (sahip stratejinin çıkış/stop yönetimi sürer). Birleştirme: haber izinli yönler, çelişkide HOLD, piramitleme yok, sahiplik ORDER önceliğiyle. Sinyal kayıtları strateji kimliği, sembol, TF, kapanmış mum zamanı, yön, gerekçe (koşullar), stop/hedef ve veri anlık görüntüsü kimliğini içerir; kayıt kimlikleri deterministiktir (tekrar sinyal/işlem yok).

## Backtest Laboratuvarı (`backtest/engine.py`, `memobot/backtest_service.py`)
- Aynı kod: Suite Strategy Agent → Orkestratör (BACKTEST) → Risk Ajanı (aynı limitler, `CANDLE_CLOSE_APPROX`) → Yürütme Ajanı (`CANDLE_APPROXIMATION`).
- Veri: önce yerel depo, eksik 15m mumlar `/fapi/v1/klines` ile indirilip saklanır; funding `/fapi/v1/fundingRate`; OI `/futures/data/openInterestHist` (Binance yalnızca son ~30 günü verir → daha eski aralıklarda S8 sinyal üretmez). Kademe/adım filtreleri doğrulanamazsa backtest çalışmaz.
- Bakış-ileri yok: yalnızca kapanmış mumlar; giriş / strateji çıkışı bir sonraki mumun açılışında + kayma. Aynı mumda stop ve hedef → önce stop. Gap → açılıştan çıkış.
- Her strateji **kendi kayıtlı** TF/sembol/parametreleriyle çalışır (genel geçersiz kılma yok). Tek strateji koşuları + Risk limitleriyle birlikte çalışan **portföy** koşusu.
- Haber filtresi kullanılmaz (geçmiş haber arşivi yok). Dahil olmayan maliyetler sonuçta listelenir; funding alınamazsa net PnL "funding dahil değil" olarak işaretlenir (sıfır varsayılmaz).
- Ayrı süreçte çalışır (canlı paper döngüsünü yavaşlatmaz); sonuçlar `data/backtests/`, son ayarlar `data/backtest_settings.json`.
- "Geçmiş sonuçlar geleceği garanti etmez."

### Koşu kaydı, ledger ve tutarlılık denetimi (`backtest/ledger.py`)
- **Koşu kaydı (run snapshot):** her backtest başlarken `run_id` (`bt-<sonuç id>`), semboller, stratejiler (mum aralığı, saatler, parametreler, yapılandırma sürümü, ayar sürümü), tarih aralığı (`[başlangıç 00:00 UTC, bitiş gününün ertesi 00:00 UTC veya son kapanmış mum)`), başlangıç sermayesi, boyutlandırmada kullanılan sermaye, global `risk.bot_capital_usdt` (ayrı alan; backtestte kullanılmaz), komisyon/kayma/funding, risk yapılandırmasının değerleri ve sürüm özeti, yürütme varsayımları dondurulur. Sonuç başlığı ve açıklamaları yalnızca bu kayıttan üretilir. Koşu sonunda kaydın değişmediği (`RUN_SNAPSHOT_UNCHANGED`) ve tam olduğu (`RUN_SNAPSHOT_COMPLETE`) denetlenir.
- **Tek muhasebe kaynağı:** ajanların her kaydı `record_sink` ile koşunun ledger'ına sayılır (ajanların UI için tuttuğu son 5000 kayıtlık bellek penceresi kullanılmaz). Net gerçekleşmiş P&L = brüt gerçekleşmiş (fill fiyatlarıyla, kayma dahil) − komisyon + fonlama (yalnızca dahil ve tam ise). Son özsermaye = başlangıç + net gerçekleşmiş + gerçekleşmemiş (+0 yatırma/çekme). Kayma etkisi yalnızca bilgi olarak gösterilir, ikinci kez düşülmez. Özsermaye grafiği aynı ledger'ın her 15m kapanıştaki değeridir; maks. düşüş aynı seriden (zirveden en büyük yüzde düşüş). Grafik seyreltmesi kova başına min/maks ve son noktayı korur; ölçekleme/offset yok. Risk Ajanı özsermayesi her mumda ledger ile karşılaştırılır.
- **Sayaçlar (tüm koşu):** strateji sinyali (aktif strateji), yok sayılan sinyal (pasif/kapsam dışı stratejiler — artık "ham aday" sayılmaz), ham aday, haber+koordinasyon sonrası aday, risk onayı/reddi (+ nedenler), dolum öncesi risk kontrolü, giriş emri isteği, oluşturulan emir (ENTRY/STOP/TARGET/EXIT), fill, açılan pozisyon, **tamamlanmış işlem (round-trip)**, dönem sonu açık, eksik kayıt. Giriş/çıkış fill kaydı eksik pozisyon tamamlanmış işlem sayılmaz (`INCOMPLETE_RECORD`).
- **Risk olayları:** düşüş kilidi, günlük kayıp kilidi, azaltılmış risk modu değişimleri zaman sırasıyla (özsermaye, düşüş %, günlük kayıp %) kaydedilir; kilit sonrası engellenen girişler neden koduyla sayılır, açık pozisyonların çıkışları sürer.
- **Arayüz:** sonuç başlığında `run_id`, tarih, sembol, strateji, sermaye; denetim durumu; "Özsermaye hesabı" açılır tablosu; grafikte strateji özsermayesi ile kesikli BTCUSDT al-tut karşılaştırmasının son değerleri ayrı yazılır. Form son koşudan farklıysa "Ayarlar son koşudan sonra değişti; gösterilen sonuç önceki koşuya ait" uyarısı. Bu düzeltmeden önceki sonuç dosyaları **"doğrulanmamış eski sonuç"** olarak gösterilir. En fazla 100 sonuç saklanır; sonuçlar üzerine yazılmaz.

### Kanıt Masası (`backtest/proof.py`, ayrıntı: `KANIT_MASASI_RAPORU.md`)
- Backtest formunda **Kanıt Masası** kutusu (varsayılan kapalı). Açılınca aynı mumlarla, aynı motorla ek varyant koşuları yapılır: bir mum geç giriş, başı / sonu kısaltılmış dönem, kural çıkarma, her sayısal parametre ±%20. Ek koşu sayısı `performance.proof_max_variants` (40) ile sınırlı; ölçülemeyen varyant "ölçülmedi" yazılır, geçti sayılmaz.
- İşlem düzeyi testler (yeniden koşu yok): maliyet ×2, en iyi 5 işlem çıkarma, rastgele giriş kıyası (300 çekiliş, p değeri), al-tut, Monte Carlo (1000 çekiliş, en kötü %5 düşüş), düzeltilmiş Sharpe (varyant günlüğündeki deneme sayısıyla).
- Sonuç her strateji için bir **kanıt kartı**: 6 kapı (Örneklem, Maliyet ×2, Kıyas, Şüpheci, Sağlamlık, Şans) GEÇTİ / KALDI / ÖLÇÜLMEDİ. Sıra: önce en kötü düşüş, sonra maliyet sonrası net, getiri en son. Hiçbir strateji veya ayar otomatik değişmez.
- Her koşu `data/backtests/variant_log.jsonl` dosyasına eklenir (üzerine yazılmaz).

### Giriş korumaları (`risk_agent/guards.py`, `config.yaml → entry_guards`, varsayılan KAPALI)
- Art arda stop sonrası bekleme, günlük stop sınırı, kârsız coin geçici dışlama. Yalnızca YENİ girişi durdurur; stop, çıkış, açık pozisyon ve kill-switch'e dokunmaz. Risk reddi nedeni `ENTRY_GUARD_<kural>`.
- Günlük raporda ve kanıt kartında "olsaydı" tablosu: korumalar açık olsaydı hangi işlemler açılmazdı. Açmak kullanıcı kararıdır (`entry_guards.enabled: true`).

## İşlem Analizi (`#/analiz`, `memobot/trades.py`)
- **Kaynak:** yalnızca Yürütme Ajanı kayıtları — `positions` (işlem kimliği = `position_id`, `direction`, `state`, `strategy_id`, `entry_fill_ids`, `exit_fill_ids`, `exit_reason`, `qty/entry_qty/exit_qty`), `fills` (`side` BUY/SELL, `at_ms`, `price`, `qty`, `fee_usdt`, `order_kind`, `fill_model`) ve `pnl()` (`realized_after_fees_usdt`, `realized_after_funding_usdt`, `funding_usdt`, `funding_status`, `unrealized_usdt`). Strateji sinyali dolum yoksa işlem değildir.
- **Sayım:** bir işlem = bir pozisyon; açılış/kapanış emirleri ve kısmi dolumlar ayrı sayılmaz. Giriş/çıkış fiyatı dolumların miktar ağırlıklı ortalaması. Açık pozisyonda kapanış işareti/fiyatı yok; kısmi kapanış "Kısmi kapanış"; yürütme durumu belirsizse "Durum doğrulanıyor", dolum kaydı eksikse "Veri eksik" (fiyat uydurulmaz).
- **PAPER / LIVE:** PAPER = `PAPER_REALTIME` yürütme kayıtları (test fixture hariç). LIVE yürütme olmadığı için LIVE görünümü "Henüz live işlem kaydı yok" der.
- **Grafik:** yalnızca seçili parite yüklenir (`/api/trades/candles`): 15m/1h/4h/1d yerel doğrulanmış 15m mumlardan (eksik UTC kovaları atlanır), 1m/5m Binance REST. En fazla 2000 mum; varsayılan mum aralığı tarih aralığına göre otomatik seçilir. İşaretler: ▲ LONG açılış (BUY), ▼ SHORT açılış (SELL), L✕ LONG kapanış (SELL), S✕ SHORT kapanış (BUY), kesikli giriş→çıkış çizgisi sonuç renginde; tekerlek/sürükle ile yakınlaştırma; satıra tıklayınca işleme odaklanır.
- **Yükleme ve etkileşim (performans aşaması):** işlem listesi sayfalı (50/sayfa, en yeni önce); mumlar yalnızca seçili sembol ve görünen zaman aralığı (+ kenar payı) için istenir, kaydırma/yakınlaştırmada eksik kalan bölüm 250 ms gecikmeyle tek istekle alınır. Grafik tek, kalıcı bir SVG'dir: kaydırma, tekerlekle yakınlaştırma, 15 sn'lik canlı güncelleme ekranı baştan kurmaz; yakınlaştırma, kaydırma ve seçili işlem korunur, canlı güncellemede yalnızca yeni mumlar eklenir. İmleçle fiyat/zaman çizgisi ve mumun A/Y/D/K değerleri; "İşleme sığdır" (veya çift tıklama) seçili işlemin giriş, çıkış, stop ve hedefini sığdırır. Yükleniyor / güncelleniyor / yükleme hatası (önceki mumlar gösterilir, "Yeniden dene") / bağlantı kesildi durumları grafiğin üstünde yazılır.
- **İşlem Karar Açıklaması** (`GET /api/trades/decision?trade_id=`, `memobot/decision.py`): seçili işlemin açıldığı andaki gerekçesi. Kaynak yalnızca Orkestratörün, sanal giriş emri gönderildiği anda **bir kez** yazdığı değiştirilemez `decision_snapshot` kaydı (`orchestrator/decision_snapshot.py`, orchestrator.db; sinyal kimliğiyle pozisyona bağlı; içerik özetiyle doğrulanır). Kayıtta: strateji koşulları ve değerleri, dondurulan göstergeler, giriş referansı/stop/hedef, Veri Ajanı kalite durumu ve gecikmesi, karar anında bilinen haber olayları ve politika, Koordinatör kararı (kullanılan puan, adaylar, elenenler, politika ve puanlama ayarı), Risk Yöneticisi kararı (limitler, boyutlandırma, bağlayıcı sınır).
  - **Sinyal puanı** = Koordinatörün gerçekten kullandığı 0–100 strateji kalite puanı (olasılık değil). Bileşen dökümü yalnızca kayıttaki bileşenler × yapılandırılmış ağırlıklarla gösterilir. Puan yoksa UNRATED ve nedenleri, Koordinatör yoksa "Sinyal puanı kaydedilmemiş". Veri kalitesi, haber ve risk puanın formülünde yoktur; ayrı uygunluk kontrolü olarak listelenir. Risk onayı ayrı zorunlu kontroldür.
  - **Kâr olasılığı**: kalibre edilmiş model yok → "Kâr olasılığı kalibre edilmemiş"; yüzde üretilmez.
  - Bu özellikten önce açılmış işlemler: "Bu işlem için karar açıklaması kaydedilmemiş" (sonradan gerekçe/puan üretilmez). Kaydın içeriği değişmişse veya işlemle eşleşmiyorsa gösterilmez. Kapanış sonucu gerekçede kullanılmaz.
  - Yalnızca görüntüleme: kayıt oluşturulamazsa `DECISION_SNAPSHOT_FAILED` olayı yazılır, emir akışı değişmez. Backtest koşularında yazılmaz.
- **Filtreler:** PAPER/LIVE, parite, tarih (TSİ gün; işlemin açık olduğu süre aralıkla kesişirse dahil), strateji, LONG/SHORT, açık/kapalı — özet, parite kartları, işaretler ve liste aynı `/api/trades` yanıtından gelir.

### İşlem Analizi grafiği: pozisyon aracı (TradingView Long/Short Position benzeri)
- Giriş = yürütme kaydındaki gerçekleşmiş ortalama giriş fiyatı (mavi çizgi), stop (kırmızı), hedef (yeşil); seçili işlemde fiyatlı etiketler (dar ekranda yalnızca fiyat, kutunun içinde). Yarı saydam kırmızı risk alanı (giriş↔stop) ve yeşil kâr alanı (giriş↔hedef); LONG/SHORT yönüne göre giriş iki alanın sınırıdır. Stop veya hedef kaydı yoksa o çizgi ve alan çizilmez.
- Zaman: giriş mumundan açık işlemde son muma, kapanmış işlemde gerçek kapanış mumuna kadar. Giriş mumu açık mavi; çıkış işareti gerçek çıkış fill fiyatı/zamanında (`L✕`/`S✕`, manuel kapanışta `M✕`).
- Seviye geçmişi: yürütme ajanı stop/hedefi her değiştiğinde zamanıyla `level_history`'ye ekler (yalnızca kayıt; yürütme davranışı değişmez). Her seviye yalnızca geçerli olduğu süre boyunca çizilir, eski seviyeler kesikli. Bu kayıttan önceki pozisyonlarda `STOP_UPDATED` olaylarından kurulur; değişim zamanı bilinmiyorsa seviyeler çizilmez ve bu yazılır. Eksik giriş/çıkış mumu grafikte uyarı olarak gösterilir.
- Üzerine gelince sembol, yön, strateji, giriş/çıkış zamanı ve fiyatı, stop/hedef, durum ve kayıtlı K/Z; tıklayınca işlem seçilir (diğer işlemler soluk). Yakınlaştırma/kaydırma ve filtreler aynen çalışır.

## Strateji Koordinatörü (`coordinator/`)
**Akış:** Veri + Haber → etkin stratejiler (Strateji Ajanı) → **Strateji Koordinatörü** → Risk Yöneticisi → Yürütme Ajanı. Orkestratör koordinatörü çağırır ve durumunu izler (ajan kartı + `/api/orchestrator/state` → `agents.coordinator`, `coordinator`). LLM kullanılmaz; her karar deterministik koddur ve tüm girdileri (`inputs`, `inputs_hash`) kayda geçer, `decide_pure` ile yeniden üretilebilir.

- **Strateji Ajanı** SUITE10'da artık sinyalleri birleştirmez (`final_result: DEFERRED_TO_COORDINATOR`); her stratejinin ham sonucu, planı ve haber politikası değerlendirmede kalır. Strateji kuralları değişmedi. Seçilen sinyal yine Strateji Ajanı'nın aday biçimiyle oluşturulur (`build_candidate`, geriye uyumlu) ve `coordinator_decision_id`, `strategy_config_version`, `portfolio_context` alanlarını taşır.
- **Sinyal doğrulama:** etkin strateji, sembol ve mum aralığı stratejinin ayarına uygun, stratejinin kendi mum aralığında kapanmış mum, geçerlilik süresi (`signal_max_age_ms`), veri kalitesi, kural/plan tutarlılığı (stop doğru tarafta), haber politikası yönü. Sinyal gücü modelde tanımlı olmadığı için uydurulmaz.
- **Pozisyon yokken karşıt sinyaller:** yalnızca uygun ve puanlı stratejiler karşılaştırılır; adaylardan biri UNRATED ise veya fark `min_score_margin` altındaysa `CONFLICT`. Geliş sırası ve rastgelelik kullanılmaz.
- **Açık pozisyonda başka stratejiden karşıt sinyal:** varsayılan `HOLD_EXISTING` — kaydedilir, pozisyon korunur. `SCORE_BASED_REPLACE` (açıkça seçilirse): iki taraf puanlı, challenger ≥ sahip + `replace_score_margin`, challenger'ın kendi mum aralığında `replace_confirm_bars` ardışık kapanmış sinyal, `replace_cooldown_minutes`. Önce yalnızca sahibin pozisyonu kapatılır; kapanış doğrulanmadan (pozisyon düz) yeni yön açılmaz; kapanış aday süresi içinde doğrulanmazsa değişim iptal edilir ve kaydedilir; yeni giriş Risk'ten yeniden onay alır. LIVE'da varsayılan kapalı (`replace_allowed_in_live`). Aynı yöne ekleme ve `ALLOW_OPPOSING_ALLOCATIONS` yürütme modeli (sembol başına tek pozisyon) desteklemediği için sunulmaz.
- **Stratejinin kendi kuralları:** sahibinin çıkış/stop kuralı yalnızca kendi pozisyonunu etkiler; kendi ters çevirme kuralı (AlphaTrend) `REVERSE` niyetiyle aynı kapanış-doğrula-yeniden-onayla akışından geçer.
- **Puan (0–100, olasılık değil):** (strateji, sembol, ayar sürümü = zaman dilimi+parametre+çalışma saati hash'i, kaynak) bağlamında; yalnızca kapanmış işlemler, komisyon+kayma+funding sonrası net R; beklenen değer, maliyet stresi, R düşüşü, en kötü işlem, pencere tutarlılığı, örnek büyüklüğü. Formül, ağırlıklar, aralıklar ve kapılar `config.yaml → coordinator.scoring` içinde ve arayüzde gösterilir. Kapılar sağlanmazsa `UNRATED`. Kaynak BACKTEST (yalnızca tek strateji koşuları, maliyetler dahil) veya PAPER; ayrı tutulur. Backtest içinde puan kullanılmaz (bakış-ileri olurdu).
- **Sanal pozisyonlar:** yürütme kaydındaki paper pozisyonları sahip strateji, yön, miktar, giriş, ayar sürümü, stop/çıkış ve durumla; sembol başına net / brüt maruziyet ve tahmini teminat. Borsa uzlaştırması PAPER'da uygulanmaz (gerçek emir yok).
- **Kayıt (`data/coordinator.db`):** puan girdileri/dönem/kaynak/sürüm, ham+normalize sinyaller, kararlar ve neden kodları, politika sürümleri, sanal pozisyon durum değişiklikleri, Risk/Yürütme sonuçları. Aynı strateji/sembol/mum sinyali ve aynı mum kararı tekrar işlenmez.
- **Hata davranışı:** geçersiz politika/puanlama yapılandırması → `BLOCKED`, otomatik karar yok; koordinatör hatası → o mumda yeni giriş yok (fail-closed); çıkışlar, stop güncellemeleri ve risk yönetimi koordinatörden bağımsız akmaya devam eder. Risk vetosu, limitler ve kill-switch puandan üstündür.
- **Arayüz:** Komuta Merkezi ajan akışında "Koordinatör" kartı + Strateji Koordinatörü kartı; Strateji Ajanı sayfasında Strateji puanları / Çakışma politikası / BTC/ETH sanal pozisyonlar / Karar günlüğü.
- **API:** `GET /api/coordinator`, `POST /api/coordinator/policy`, `POST /api/coordinator/refresh-scores`.

## Binance Bağlantısı (`#/baglanti`, `binance_link/`)
- **Ortam seçimi:** PAPER / TESTNET / LIVE. Uygulama her açılışta **PAPER** ile başlar; seçim diske yazılmaz, LIVE kendiliğinden etkinleşmez. Emir yürütme modu her durumda PAPER kalır.
- **Anahtar saklama:** Windows'ta **DPAPI** (işletim sisteminin gizli anahtar deposu, Windows kullanıcınıza bağlı). Başka sistemlerde `pip install cryptography` + `MEMOBOT_SECRET_KEY` ortam değişkeni (32 bayt base64; dosyaya/Git'e yazmayın) ile **AES-256-GCM**. İkisi de yoksa anahtar **diske yazılmaz**, yalnızca geçici bağlantı testi yapılır. Kayıtlar `data/secrets/` altında, TESTNET ve LIVE ayrı; ortam adı şifrelemeye bağlıdır (biri diğerinin yerine çözülemez). Secret hiçbir API yanıtında, logda veya tarayıcı deposunda yer almaz; kaydedince form temizlenir, yalnızca maskeli anahtar gösterilir.
- **İletim:** tarayıcı → yerel Memobot arka ucu (127.0.0.1, geri döngü; HTTPS değil ama makine dışına çıkmaz). Kimlik bilgisi uç noktaları yalnızca sunucu yerel adrese bağlıyken, yerel istemciden ve yerel `Host` başlığıyla (DNS rebinding koruması) çalışır. Binance'e yalnızca HTTPS.
- **Bağlantı testi (salt okunur):** `GET /fapi/v1/ping`, `/fapi/v1/time` → imzalı `GET /fapi/v1/accountConfig` (kimlik) → `GET /fapi/v3/account` (hesap) → LIVE'da `GET https://api.binance.com/sapi/v1/account/apiRestrictions` (enableFutures, para çekme/transfer, IP kısıtı). TESTNET'te anahtar izinleri okunamadığı için "trade izni doğrulanamadı" gösterilir. Emir göndermez, iptal etmez, pozisyon açmaz.
- **TESTNET emir kabul testi:** ayrı ve onaylı adım; `POST /fapi/v1/order/test` (Binance: eşleştirme motoruna gönderilmez), yalnızca TESTNET.
- **Adresler:** LIVE `https://fapi.binance.com`, özel akış `wss://fstream.binance.com/private/ws?listenKey=…&events=ORDER_TRADE_UPDATE/ACCOUNT_UPDATE`. TESTNET `https://demo-fapi.binance.com` (Binance General Info sayfası; bazı sayfalar hâlâ `testnet.binancefuture.com` gösteriyor, ikisi de yalnızca TESTNET'te izinli), testnet özel akış yolu belgelerde net değil → "doğrulanmadı". Ortamlar kodda sabit host izin listesiyle de ayrılır.
- **Hesap senkronizasyonu (salt okunur):** REST (`accountConfig`, `v3/account`, `v3/positionRisk`, `openOrders`) + listenKey ile User Data Stream; yeniden bağlanınca REST ile tekrar alınır ve farklar listelenir. Emir durumları NEW / PARTIALLY_FILLED / FILLED / CANCELED / REJECTED / EXPIRED / UNKNOWN.
- **LIVE güvenlik kapıları:** Live Execution Adapter **yok** → LIVE etkinleştirilemez. Kapılar ekranda listelenir: bağdaştırıcı, client order ID ile zaman aşımı uzlaştırması, bağlantı/kimlik/hesap/trade izni, para çekme kapalı, tek yön pozisyon modu, marjin ayarı, yalnızca BTCUSDT/ETHUSDT, Risk Ajanı, Kill-Switch, User Data Stream senkronu, iki adımlı onay.

## Manuel pozisyon kapatma (Komuta → Pozisyonlar · Yürütme → "Kapat")
- **Telefondan (Tailscale):** varsayılan kapalı. `config.yaml` → `remote_control: {tailscale_logins: ["hesabın@gmail.com"]}` yazılınca yalnızca o Tailscale hesabı, Tailscale Serve adresinden manuel kapatma yapabilir. Kimlik Serve'ün eklediği `Tailscale-User-Login` başlığından okunur. Diğer yalnızca-yerel işlemler (risk ayarları, giriş korumaları, API anahtarları) yine sadece laptoptan.
- Her açık pozisyon kartında kendi **Kapat** butonu; yalnızca o pozisyonun **kalan miktarını** simüle, yalnızca azaltan (reduce-only) piyasa emriyle kapatır. Ters yönde pozisyon açmaz, stratejiyi durdurmaz, kill-switch'i değiştirmez; kill-switch ve risk kilitleri manuel kapatmayı engellemez.
- Onay penceresi: sembol/yön, miktar, giriş fiyatı, güncel fiyat (mark → bid/ask ortası → son 15m kapanış; yoksa "bilinmiyor"), yaklaşık gerçekleşmemiş P&L, işlem modu ve "Bu pozisyon kapatılacak. Ters yönde yeni pozisyon açılmayacak." İstek sürerken buton devre dışı; sunucu tarafında ikinci istek `ALREADY_CLOSING` ile reddedilir. Onay sırasında stop/hedef dolmuşsa yeni emir oluşmaz, "zaten kapanmış (stop/hedef)" bildirilir.
- PAPER: mevcut yürütme yolu (stop/hedef aynı adımda iptal, dolum simüle gecikme sonrası yerel emir defterinden, komisyon `execution.taker_fee_rate`; geçerli defter yoksa "kapatılıyor", fiyat uydurulmaz; kısmi dolumda "kısmi kapandı", defter tutarsızsa "durum doğrulanıyor"). Pozisyon silinmez: kapalı işlem kaydı, risk (açık pozisyon, ayrılmış risk, günlük kayıp) ve P&L mevcut kurallarla güncellenir. Çıkış nedeni `MANUAL_CLOSE`.
- TESTNET/LIVE: bu projede yürütme bağdaştırıcısı yok → buton o modlarda devre dışı ve nedeni yazılı (`MODE_NOT_SUPPORTED`).
- Aynı eski sinyal yeniden açamaz: aynı `signal_id`, aynı `setup_id` + yön veya aynı strateji/yön/strateji mumu adayı `MANUAL_CLOSE_SAME_SIGNAL` ile engellenir (yürütme kaydından okunur, yeniden başlatmada da geçerli). Yeni ve geçerli bir sinyal girebilir; diğer semboller etkilenmez. O sembolde bekleyen ters çevirme/değiştirme iptal edilir.
- Kayıt: yürütme deposunda (`data/exec.db`) `manual_close` kayıtları — `REQUESTED` (talep zamanı, miktar, mod, not) ve `CLOSED` / `PARTIALLY_CLOSED` (kapanış zamanı, fill kimlikleri, miktar, ortalama çıkış fiyatı, komisyon, en iyi fiyata göre kayma, kalan miktar, P&L, hata); orkestratör olayı `MANUAL_CLOSE_REQUESTED` (`data/orchestrator.db`). `POST /api/positions/close` (`position_id`, `confirm: true`; yalnızca 127.0.0.1).

## Performans (`config.yaml → performance`)
SQLite bağlantı başına önbellek (`sqlite_cache_mb`), bellek eşlemeli okuma (`sqlite_mmap_mb`), geçici tablolar bellekte; Backtest Laboratuvarındaki her strateji koşusu ve portföy koşusu ayrı süreçlerde paralel çalışır (`backtest_workers: auto` = CPU çekirdeği − 1; sonuçlar sıralı çalıştırmayla aynıdır); ajan başına bellekte tutulan kayıt penceresi `agent_record_window` (Ajan Kayıtları sayfası). WAL günlükleme her yerde açık.

Veri akışı ve performans aşaması (ayrıntı: `PERFORMANS_RAPORU.md`):
- `ingest_chunk_bars: 50` — 1500 mumluk geçmiş sayfası 50 mumluk parçalarla işlenir, aralarda olay döngüsü serbest kalır (WS ve arayüz donmaz). Sonuç parçalamasız işlemeyle aynıdır (test: `tests/test_perf_stage.py`).
- `sqlite_synchronous: NORMAL` — ajan kayıt / veri depoları WAL + NORMAL (her kayıtta fsync yok). Elektrik kesilmesinde son birkaç kayıt kaybolabilir, veritabanı bozulmaz. **Yürütme defteri (emir/dolum) her zaman FULL.** Eski davranış: `FULL`.
- `scanner.backfill_concurrency: 2` — geçmiş yükleme kuyruğu: aynı anda en fazla 2 coin; önce açık pozisyonu olan coin, sonra 24s hacim sırası.
- Geçersiz değer hata verir (sessizce varsayılana dönülmez).
- Sunucu başlangıç durumunu çöp toplayıcıdan çıkarır (`gc.freeze`); tam toplama duraklamaları **Sistem** sayfasında görünür.

Çok çekirdek ve verimlilik (2026-11-30, ayrıntı: `COK_CEKIRDEK_RAPORU.md`):
- `feed_process: scan` — taranan coinlerin WebSocket bağlantıları (TLS, çerçeve, JSON ayrıştırma) ayrı bir **ağ sürecinde**, başka bir çekirdekte okunur; kayıtlar ana sürece aynı sırayla, toplu olarak gelir. `all` = çekirdek coinler dahil hepsi, `off` = eski tek süreç. **Hiçbir mesaj atlanmaz veya birleştirilmez**; ağ süreci kapanırsa bağlantıları DOWN görünür ve süreç yeniden başlatılır.
- `raw_writer_thread: true` — ham kayıt (data/raw) sıkıştırma ve diske yazma ayrı iş parçacığında; satır, alındığı anda oluşturulur.
- Canlı yük ölçümü: akış başına işlem maliyeti, tüketici ve olay döngüsü meşguliyeti, ağ süreci CPU'su → **Raporlar › Tanılama raporu › İşlemci yükü** (10 dakikalık geçmişle) ve `/api/metrics` → `load`.

## Binance USDⓈ-M Futures TESTNET/DEMO (`binance_link/`, ayrıntı: `TESTNET_KURULUM_RAPORU.md`)
- **Modlar:** PAPER (varsayılan, değişmedi) · TESTNET-DEMO (Binance demo hesabı) · LIVE-KİLİTLİ (ana ağ anahtarı kabul edilmez, canlı emir yok).
- **Uç noktalar:** REST `https://demo-fapi.binance.com`, WS `wss://demo-fstream.binance.com`. İstemci yalnızca demo/test hostlarına izin verir (kod içi sabit liste); ana ağa geçiş veya yedek bağlantı yok.
- **Anahtar:** Binance Bağlantısı → TESTNET-DEMO → API Key / Secret → "Güvenli Kaydet" → "Bağlantıyı Kontrol Et". Secret şifreli saklanır ve hiçbir yanıtta döndürülmez.
- **Kontrol:** sunucu erişimi + saat, imzalı salt okunur hesap. Başarılıysa salt okunur kullanıcı veri akışı başlar (bağlantı, listenKey yenileme, yeniden bağlanma sayaçları). Kontrol emir göndermez.
- **Otomatik demo işlem:** ayrı anahtarla açılır; varsayılan ve her yeniden başlatmada KAPALI. Açıkken PAPER ile aynı Koordinatör + Risk onayı (aynı miktar, stop, hedef) demo hesabına yönlendirilir. PAPER sürer; demo kayıtları `data/testnet_exec.db` içinde ayrı tutulur.
- **Emir gönderilmeden önce kontroller:**
  - pozisyon modu one-way;
  - kaldıraç ve marjin tipi Risk ayarıyla aynı (`/fapi/v1/symbolConfig`; değişiklik yalnızca onaylı "hizala" ile);
  - exchangeInfo filtreleri (tick, step, minQty, minNotional);
  - demo bakiyesi yeterli;
  - stop, demo fiyatına göre doğru tarafta.
- **Emirler:**
  - Giriş MARKET emridir. Stop ve hedef reduce-only `STOP_MARKET` / `TAKE_PROFIT_MARKET` olarak `POST /fapi/v1/algoOrder` ile gönderilir.
  - Takip stopu ve strateji stopunda önce yeni stop doğrulanır, sonra eskisi iptal edilir.
  - Çıkış ve manuel kapatma reduce-only MARKET emridir.
  - Zaman aşımında emir client ID ile uzlaştırılır; giriş asla yeniden gönderilmez.
- **Test emri:** "Test emri gönder…" — LIMIT (oluştur → sorgula → iptal) veya tam tur (MARKET aç → koruyucu stop → iptal → reduce-only kapat). Plan gösterilir, onay istenir.

## Takip eden stop (tüm stratejiler, `risk_agent/trailing.py`)
- **Ortak bileşen:** Risk Yöneticisinin `TrailingEngine` / `TrailingSettings` politikası. Hesap tüm modlarda aynıdır; modlara göre yalnızca stopu uygulayan adaptör değişir (`execution_agent/stop_adapters.py`):
  - **PAPER** (`PAPER_REALTIME`, `HISTORICAL_REPLAY`, `CANDLE_APPROXIMATION`, backtest): simüle reduce-only stop emri taşınır. Tetiklenince mevcut paper dolum ve kayma modeli kullanılır.
  - **TESTNET / LIVE:** **bağlı değil.** Adaptör `NOT_CONNECTED` döner, hiçbir istek göndermez. Gerekli sözleşme dosyada yazılıdır (tickSize yuvarlama, deterministik clientOrderId, yeni stop doğrulanmadan eskisini kaldırmama, belirsiz yanıtta önce sorgulama).
- **Hesap:**
  - R = gerçek ortalama giriş − ilk stop.
  - En iyi lehine fiyat, girişten sonra açılan kapanmış 15 dk mumların en yüksek (LONG) / en düşük (SHORT) değeridir.
  - Etkinleşme: lehine hareket ≥ `activation_r` × R.
  - Aday stop = en iyi fiyat ∓ ATR(`atr_period`, stratejinin mum aralığı veya stratejiye özel ATR aralığı) × `atr_mult`.
  - Stop yalnızca sıkılaşır; maliyetli başabaştan (giriş × (1 ± (2×ücret + stop kayması + funding payı)), Risk Yöneticisinin maliyet modeli) daha kötü bir seviyeye taşınmaz.
  - Son kapanışın ötesindeki aday yerleştirilmez.
  - İlk stop yoksa veya R = 0 ise takip uygulanmaz ve uyarı kaydedilir.
- **Zamanlama:** kapanmış 15 dk mumda hesaplanır; canlıda sonraki fiyat güncellemesinden, backtestte sonraki mumdan itibaren geçerlidir (geriye dönük uygulanmaz). Aynı mumda stop ve hedef birlikte görülürse stop önce kabul edilir (1 dk veri yok). Hedef ve ilk stop korunur. Takip stopu ters işlem açmaz. Manuel kapatma ve risk sınırları değişmez.
- **Ayarlar:** `config.yaml → trailing_stop` (başlangıç: +0,5R, ATR(14) × 1,0; optimum değildir). Arayüz: Strateji Ajanı → Takip eden stop (genel + strateji bazında: Genel / Özel / Kapalı, ATR aralığı); kayıt `data/trailing_stop.json`. Değişiklik yeni pozisyonlara uygulanır; açık pozisyon başladığı parametreleri saklar.
- **Kayıt:** pozisyonda `trail` (ilk stop, R, başabaş, ATR ve aralığı, katsayı, en iyi fiyat, etkinleşme zamanı/fiyatı, tüm güncellemeler, fiyat kaynağı, tetik kaynağı), `stop_source`, `level_history` (`TRAILING_STOP`). Kapanış nedeni `TRAILING_STOP` ("Takip Eden Stop"). Yeniden başlatmada durum exec.db'den sürer. Bu özellikten önce açılmış pozisyonda takip o andan başlar ve `TRAILING_STOP_STARTED` olayında `started_late` ile bildirilir.
- **Grafik:** stopun basamaklı geçmişi, ◆ etkinleşme noktası, `TS✕` kapanışı.
- **Backtest karşılaştırması** (Backtest Laboratuvarı → "Takip stopu karşılaştırması"):
  - Seçili her strateji için takip kapalı referans + 0,5/0,75/1,0R × 0,75/1,0/1,25/1,5 ATR.
  - Aynı veri, ücret, kayma, funding ve risk.
  - Her ayar için: işlem sayısı, net, kâr faktörü, işlem başına beklenti, ortalama kazanç/kayıp, maksimum düşüş, maliyet, kârdayken geri verilen miktar, 4 kronolojik pencerede net, pozitif pencere sayısı ve komşu ayarlarla işaret tutarlılığı.
  - Sıralama ya da otomatik seçim yok.

## Sistem sayfası (`#/sistem`, `GET /api/metrics`)
Sembol başına son kapanmış 15m mum, geride kalan mum sayısı, son olay yaşı, veri kalitesi ve nedenleri, mum boşluğu, defter yeniden eşitleme, son orkestratör sonucu; WebSocket bağlantı durumu / bağlanma / yeniden bağlanma / mesaj / tampon; REST istek, 429/418, yeniden deneme, ağ hatası, sunucunun bildirdiği ağırlık ve bütçe; geçmiş yükleme kuyruğu (bekleyen, çalışan, en uzun bekleme); strateji başına seçili sembol, canlı değerlendirme sayısı/süresi, son değerlendirme ve durum sayıları (atlanma nedenleri); API, grafik mum okuma, veritabanı kilit bekleme, ajan çağrı süreleri, olay döngüsü gecikmesi, tam çöp toplama duraklaması. Değerler süreç başından beri ölçülür; izlenmeyen değer `null` / "—" döner, 0 varsayılmaz.

## Yeni API (POST için `X-Memobot: 1` başlığı + JSON gövde zorunlu)
`GET /api/app`, `/api/metrics`, `/api/trades?…&page&page_size` (sayfalı liste + `chart_trades`: yalnızca seçili sembol), `/api/strategies`, `/api/strategies/<id>` (`symbol_choices` dahil), `/api/scan`, `/api/market/universe`, `/api/market/klines?symbol&interval&limit`, `/api/logs?agent&symbol&strategy_id&include_hold`, `/api/risk/panel`, `/api/news/summary`, `/api/execution/daily`, `/api/backtest/config|status|list|result?id=`; `POST /api/strategies/<id>/active`, `/api/strategies/<id>/settings`, `/api/strategies/bulk` (`confirm: true` zorunlu), `/api/backtest/run`, `/api/backtest/settings`, `/api/control/kill-switch` (operatör adı + not zorunlu; kendiliğinden sıfırlanmaz).

## Testler
`tests/test_trade_ledger.py` (10 test): kısmi kapanış + net PnL + R + puan + kapanış kaynağı; akış/REST aynı fill tek; Binance'ten açılan pozisyon MANUAL/UNASSIGNED ve puansız; one-way ters çevirme + tasfiye kaynağı; hedge modu; BNB komisyon kuru veya eksik uzlaştırma; strateji güveni formülü, sürüm ayrımı ve sınıflar; giriş kaydı bir kez yazılır, yeniden başlatmada korunur; Portföy toplamları/filtre/dayanak işlemler, transfer PnL dışı; pozisyon görünümü.
`tests/test_news_hub.py` (12 test): varlık kaydı (1000PEPE, UNMAPPED), belirsiz ticker; kapsam etkin listeyi izler; ortak besleme → olay, piyasa geneli ve coin akışları; doğrulama (resmî, ≥2 bağımsız, sendikasyon, çelişki); kaynak hatası "haber yok" sayılmaz; kesim anı; anahtar maskeleme; CryptoPanic adaptörü; Whale Alert tekilleştirme/etiket/kapsam; kritik uyarı; sinyal puanı formülü ve çift sayım engeli.
`tests/test_smc.py` (13 test): S16 kayıt/varsayılan kapalı; LONG dizisi (sweep → MSS/displacement → FVG retest), karar kaydı alanları; geçmiş kaydın sonradan değişmemesi; sweep olmadan MSS yok; MSS zaman aşımı, zayıf displacement, 1s filtre; retest süresi ve geçersizlik; kötü veri kalitesinde sinyal yok; açık pozisyon ters çevrilmez / tick yoksa sinyal yok; FVG yoksa OB retesti; SHORT ayna; 1s yön ve aynı mumda çift kırılım; HTF/15m besleme sırası; uçtan uca backtest (sonraki mum açılışı, ortak Risk boyutlandırma).
`tests/test_data_incidents.py` (6 test): ETH / taranan coin / sembolsüz REST hatası BTC'yi STALE yapmaz (kök neden regresyonu); kendi REST hatası nedenle engeller ve yanıtla temizlenir; IP hız sınırı sağlıklı akışı bozmaz; olay kaydı açılır/kapanır (süre, REST hatası, WS yeniden bağlantı); başarısız boşluk mumu isteği sınırlı denenir ve yeniden istenebilir; Telegram veri mesajı 30 dk bekleme süresi.
`tests/test_charts.py` (20 test): her mum tabanlı stratejinin grafik tanımı, kaydedilen serilerin stratejinin kendi değerleri olması, PNG üretimi; kayıtsız veride grafik yok, olay zamanından sonraki mum çizilmez; sinyal fotoğraf olarak, grafik hatasında metin + sayaç; reddedilen sinyalde risk/ödül kutusu yok; sendPhoto multipart ve token gizliliği.
`tests/test_risk_settings.py` (9 test): varsayılanlar config'den, maks. pozisyon 1–50; kaydetme hatasında hiçbir şey uygulanmaz; ortamlar ayrı, LIVE kilitli, yeniden başlatmada kalıcı; eski dosya biçimi; limit düşürme pozisyon kapatmaz, gerekçeli engeller; bekleyen giriş slotu sayılır; günlük zarar/düşüş limiti kaydedilen değerle, sayaç sıfırlanmaz, yükseltme kilidi kaldırmaz; kill-switch etkilenmez; backtest BACKTEST profilini dondurur.
`tests/test_testnet_exec.py` (15 test, sahte demo borsası): varsayılan PAPER ve otomatik işlem kapalı, LIVE kilidi, ortamdan çıkınca otomatik kapanma; engeller (kontrol, akış, hedge); yanlış yapılandırılmış adres ana ağa düşmez; filtrelerle miktar/tick yuvarlama, reduce-only algo koruma, dolum/komisyon kaydı, anahtar/secret/imza kayıtta yok; kaldıraç/marjin/bakiye/stop tarafı engelleri; zaman aşımında client ID ile uzlaştırma (mükerrer yok, giriş yeniden gönderilmez); stop değişiminde önce yeni sonra eski, gevşetme yok; reduce-only kapanış ve koruyucu iptal; borsada tetiklenen stopun algılanması; manuel kapatma ve onaylı hizalama; onaylı test emri akışları; orkestratörün aynı onaylı girişi iletmesi ve PAPER'ın değişmemesi; kuyruk; kullanıcı akışı yol sırası ve sayaçlar.
`tests/test_trailing_stop.py` (15 test): LONG/SHORT etkinleşme, aday, yalnız sıkılaştırma, başabaş tabanı, fiyatın ötesindeki aday; ilk stop/R/maliyet yoksa uygulanmaz; giriş mumunun öncesi ve tekrar eden mum yok sayılır; geç başlama; ATR yalnız tam ve kapanmış kovalar; ayarlar (genel, strateji, kalıcılık, geçersiz dosya); TESTNET/LIVE adaptörü bağlı değil; PAPER uçtan uca (stop emri taşınır, fiyat akışıyla TRAILING_STOP, OCO tek kapanış); yeniden başlatma; eski pozisyon; manuel kapatma; backtestte geriye dönük yok ve kapalıyken TRAILING_STOP yok; karşılaştırma ızgarası; API.
`tests/test_decision_explain.py` (11 test): anlık görüntü yalnızca gönderilen girişte ve bir kez yazılır, pozisyona bağlanır, JSON gidiş-dönüşünde özet tutar; engellenen girişte yazılmaz; yazım hatası akışı değiştirmez; açıklama yalnızca kayıttan, sonraki sonuçtan etkilenmez; eski işlem doldurulmaz; değiştirilmiş kayıt gösterilmez; okuma hatası 'kayıt yok' sayılmaz; puan dökümü kayıtlı bileşen × ağırlık, yoksa uydurulmaz; Koordinatörlü akışta anlık görüntü açık/kapalı aynı işlemler; API doğrulaması.
`tests/test_perf_stage.py` (24 test): hızlı JSON yolu = eski çıktı; parçalı geçmiş işleme = tek sayfa (mumlar, paketler, strateji durumu, REST istek sayısı); kuyruk eşzamanlılığı ve önceliği; geçersiz performans ayarı hata verir; yürütme defteri FULL / ajan depoları NORMAL; işçi iş parçacığı okuması yazıcı kilidini beklemez; sunucu ağırlığı bütçeye yazılır; sayfalı işlem listesi ve yalnızca seçili sembolün grafik işlemleri; grafik mum okuması olay döngüsünü durdurmaz; `/api/metrics` kapsamı ve veri yokken null; önbellekli log getirisi bit düzeyinde aynı ve düzeltilen mumda yeniden hesaplanır.
`tests/test_manual_close.py` (6 test): talep/sonuç kayıtları, aynı eski sinyalin yeniden açamaması, kitaptan dolum ve koruyucu emir iptali, çift kapatma yok, kill-switch açıkken çalışma, geçerli defter yokken bekleme, API onay ve yerel erişim, orkestratör olayı ve bekleyen ters çevirmenin iptali.
`tests/test_backtest_ledger.py` (6 test): 5000'den uzun koşuda sayaçların tüm koşuyu kapsaması, giriş emri = giriş fill = pozisyon, tamamlanmış işlem = metrik işlem sayısı; özsermaye eşitliği, grafik son noktası, düşüş serisi; min/maks korumalı seyreltme; koşular arası taşıma olmaması; düşüş kilidi kaydı, kilit sonrası giriş yok/çıkış var; servis koşu kaydını dondurur (koşu sırasında ayar değişse bile), eski sonuçlar doğrulanmamış işaretlenir.
`tests/test_scan.py` (13 test): ayarlar yalnızca doğrulanmış ilk 100 coini kabul eder; motor `sys.scan_set` (ayrı bağlantılar, dondurma); seyrek strateji örnekleri; risk izin/kademe varsayımı; haber kapsamı (yalnızca piyasa geneli); orkestratör çekirdek kısıtı; backtest parametreleri ve bir ilk 100 coininde backtest; ScanManager grupları/nedenleri/pozisyon tutma; taranan coinde uçtan uca zincir (Veri → Haber → Strateji → Risk → Yürütme, dolum o coinin defterinden).
`tests/test_memobot.py` (25 test): Top-100 süzme/sıralama/STALE/ERROR, grafik mumları, strateji kuralları (S4 kanal, S6/S8/S10 eksik veri), ayar doğrulama ve çalışma saatleri (zaman dilimi, gece yarısını aşan pencere), suite ajanı durumları ve kayıt alanları, ayar değişikliğinin sonraki mumda uygulanması, backtest bakış-ileri yokluğu, metrik tutarlılığı, aynı mumda stop önceliği, istek doğrulama, uçtan uca servis (fixture REST), erişilemeyen kaynak = hata, API ve POST güvenliği, takip stopu yalnızca lehte, strateji çıkışı (mum ve emir defteri modu), hedefsiz aday kabulü. Tüm veri **TEST FIXTURE**'dır (`tests/fixtures_market.py`).

# Veri Ajanı + Komuta Merkezi — Binance USDⓈ-M Perpetual, BTCUSDT/ETHUSDT, 15m

Veri Ajanı yalnızca veri toplar ve özellik üretir; emir, kaldıraç, pozisyon boyutu, stop, AL/SAT, güven skoru veya LLM çağrısı **yoktur**. Projenin tamamı paper-trading kapsamındadır: Yürütme Ajanı yalnızca simüle edilmiş emir üretir; Binance'e gerçek emir gönderilmez. Üretim akışında sentetik veya rastgele veri üretilmez. Sentetik veri yalnızca `tests/` altında, fixture olarak bulunur.

## Komutlar
```
python -m data_agent.main --config config.yaml       # LIVE; komuta merkezi: http://127.0.0.1:8787/
python -m data_agent.main --replay data/raw          # kayıtlı ham dosyalardan REPLAY
python -m data_agent.verify_live --config config.yaml --minutes 20 --report verify_report.json
python -m pytest -q                                  # birim ve bütünleşme testleri
python -m execution_agent.admin status               # yürütme kill-switch durumu
python -m data_agent.schema_gen > schema/data_packet.schema.json   # şemayı koddan üret
```
Gereksinimler: Python 3.11+, standart kütüphane ve PyYAML. Testler için ayrıca pytest ve jsonschema gerekir. `HTTPS_PROXY` ortam değişkeni tanımlıysa bağlantı HTTP CONNECT üzerinden kurulur. Kaynak adresi veya ortam hiçbir zaman sessizce değiştirilmez.

## Klasik komuta merkezi (ui/klasik.html, `/klasik`)
Memobot öncesi tek sayfalık ayrıntılı panel `/klasik` adresinde korunur. Sayfa, ilk tasarımdaki komuta merkezinin aynısıdır: halka, grafik, kayıt akışı ve paneller. Tek fark, verinin arka uçtan gelmesidir.

- **Veri Ajanı** gerçek durumu gösterir: kalite durumu ve neden kodları, son işlem, mark, bid/ask ve spread, son kapanmış mum, kanal yaşları, emir defteri eşitleme durumu, eksik ve çift kayıt sayaçları. Bağlantı hataları **aşamasıyla** gösterilir: proxy, DNS, TLS, HTTP, WebSocket.
- **Grafik**, `/api/candles` adresinden alınan gerçek 15 dakikalık mumları çizer. Henüz kapanmamış mum soluk gösterilir ve karar girdisi sayılmaz.
- **Kayıt akışı** SSE olaylarından beslenir: bar kapanışı, kalite değişimi, düzeltme kaydı, kaynak uyuşmazlığı, bağlantı kopması ve geçmiş yükleme.
- **Son paketler** tablosu, depodan okunan `bar_closed` paketlerini listeler.
- **Haber, Strateji, Risk ve Yürütme** ajanları "kapsam dışı" olarak, kesikli çizgiyle gösterilir. Sahte portföy, fiyat, pozisyon veya AL/SAT işareti yoktur.
- Yayınlanmış bir artifact sayfası yerel arka uca erişemez; bu yüzden arayüzü arka ucun kendisi sunar.

## Kalite sözleşmesi
- `quality.state` alanı yalnızca şu değerlerden birini alır: `WARMING_UP`, `READY`, `DEGRADED`, `STALE`, `INVALID`.
- `quality.reason_codes` alanı yalnızca neden kodu içerir (örneğin `SOURCE_UNAVAILABLE`). Bir durum adı hiçbir zaman neden kodu olarak kullanılmaz. Bu kural kodda bir `assert` ile, ayrıca şemada ve testlerde denetlenir.
- Öncelik sırası: `INVALID` > `STALE` (kaynağa ulaşılamıyorsa) > `WARMING_UP` > `STALE` (diğer bayat durumlar) > `DEGRADED` > `READY`.
- **Ağ kesildiğinde:** `state = STALE` olur ve `reason_codes` içine `SOURCE_UNAVAILABLE` eklenir. Bu, ısınma sürecinde de geçerlidir; kalıcı bir engel "ısınıyor" diye gösterilmez.
- `quality.scope` iki değer alır:
  - `live`: canlı paketlerde.
  - `historical_kline_only`: geçmiş paketlerinde. Geçmiş paketi yalnızca kline özelliklerine kefil olur. Geçmiş verinin doğru hesaplanmış olması, ajanın tamamını `READY` yapmaz.
- Şema (`schema/data_packet.schema.json`), `data_agent/schema_gen.py` tarafından koddaki sabitlerden üretilir. API, arayüzdeki `STATES` listesi ve şemanın aynı olduğu testle doğrulanır.

## Özellik formülleri
- **Getiri:** `log_return_k = ln(C_t / C_{t-k})`, k = 1, 4, 16, 96. k barlık getiri için **k+1 kapanış** gerekir; 96 için 97.
- **Oynaklık:** `window_vol_N = sqrt(Σ_{i=1..N} r_i²)`. Burada `r_i` tek barlık log getiridir. Değer gerçekleşmiş pencere oynaklığıdır ve yıllıklandırılmaz.
  - Önceki README'de bu değer yanlışlıkla "örnek standart sapma" olarak tarif edilmişti. Kod baştan beri `sqrt(Σr²)` hesaplıyordu.
- **Hacim oranı:** `volume_ratio = quote_vol_t / median(önceki 96 bar)`.
- **Taker dengesizliği:** `taker_imbalance = (taker alış − taker satış) / toplam`, quote cinsinden.
- **Spread:** `spread_bps = 1e4·(ask−bid)/mid`.
- **Defter bantları:** 10 ve 25 bps bantları. Defter bandı kapsamıyorsa değer `null` olur.
- **Basis:** `basis_bps = 1e4·(mark−index)/index`.
- **Funding:** anlık ve yerleşmiş funding ayrı tutulur. 8 saatlik aralık varsayılmaz.
- **Pencerede eksik bar:**
  - Daha eski geçmiş varsa neden kodu `KLINE_GAP` olur (delik).
  - Geçmiş o kadar geriye gitmiyorsa `INSUFFICIENT_HISTORY` olur.
- **Eşikler** (bid/ask ve mark için 5 sn, OI için 180 sn, kapanış penceresi 2 sn) mühendislik başlangıç değerleridir ve optimize edilmemiştir.

## Geçmiş: arşiv ve REST
1. **Dönem planı:**
   - Tamamen aralık içinde kalan ve dosyasının yayımlanmış olması beklenen aylar (sonraki ayın ilk pazartesisi geçmiş olmalı) aylık ZIP olarak indirilir.
   - Diğer günler, bitmiş ve sonraki UTC günü başlamışsa günlük ZIP olarak indirilir.
   - Bugünün verisi REST'ten alınır.
2. **Her ZIP için yapılan kontroller:**
   - `.zip.CHECKSUM` dosyası alınır ve SHA-256 doğrulanır (`<hex>  <dosya>` biçimi).
   - Dosyanın HTML/XML hata sayfası olup olmadığı kontrol edilir.
   - ZIP bütünlüğü ve tek beklenen CSV dosyası kontrol edilir.
   - CSV için başlık (varsa), 12 sütun, zaman birimi (ms veya µs, büyüklüğe göre algılanır ve kaydedilir), UTC 15 dakikalık hizalama, artan sıra, dönem sınırı, OHLC tutarlılığı ve çift satırlar denetlenir.
   - Sürüm bilgisi (`Last-Modified`/`ETag`), sha256 ve checksum satırı manifest kaydında tutulur.
3. **Başarısız dosyalar:** bozuk veya eksik bir aylık dosya o ayın günlük dosyalarına düşer. Başarısız günlük dosya REST aralığına düşer. REST'in de dolduramadığı dönem eksik kalır; **sentetik mum üretilmez**.
4. **Birden fazla kaynak:**
   - Aynı mum farklı kaynaklardan aynı değerle gelirse işlem idempotenttir ve `cross_source_confirmed` sayacı artar.
   - Değerler farklıysa `source_inconsistency` kaydı oluşur ve ilk değer korunur; üzerine yazılmaz.
   - Yayımlanmış bir bar için farklılık çıkarsa `data_correction` kaydı oluşur.

## Ağ hataları
`netdiag.py` her hatayı **aşamasıyla** kaydeder:

| Aşama | Ne zaman |
|---|---|
| `proxy_connect` | Proxy, CONNECT isteğini 200 dışı bir kodla reddetti |
| `dns`, `tcp_connect`, `tls` | Bağlantı kurulamadı |
| `source_http` | Binance veya arşiv sunucusu bir HTTP kodu döndü |
| `websocket_handshake`, `websocket_protocol` | WebSocket yükseltmesi veya protokol hatası |
| `timeout`, `malformed` | Zaman aşımı veya bozuk yanıt |

- `proxy_status` ve `http_status` ayrı alanlardır. Proxy 403'ü hiçbir zaman Binance yanıtı olarak raporlanmaz.
- 429/418 yanıtlarında `Retry-After` (saniye biçimi) uygulanır. Başlık yoksa sınırlı üstel bekleme kullanılır: 2 → 4 → 8 … en fazla 300 sn. HTTP-date biçimi yorumlanmaz.
- 403/451 yanıtlarında durum kodu ve gövde olduğu gibi saklanır; neden hakkında tahmin üretilmez.

## Canlı doğrulama (`verify_live`)
- Varsayılan süre en fazla 20 dakikadır ve tamamen gerçek ağ verisiyle çalışır.
- **REST:** 10 uç noktanın biçimini doğrular.
- **WebSocket:** `/market` ve `/public` gruplarından gerçek mesaj alınmasını bekler.
- **Emir defteri:** her iki sembolün defterinin `SYNCED` olmasını bekler.
- **Bar kapanışı:** her sembolde WebSocket üzerinden gelen en az bir gerçek 15 dakikalık kapanış ve buna ait `bar_closed` paketi (`candle.source = ws`, `kline_close_seq` dolu) gerekir.
- **Şema ve API:** paketi şemayla doğrular; `/api/state` ve `/api/candles` yanıtlarının paketle tutarlı olduğunu denetler.
- **Rapor:** `verify_report.json` dosyasına yazılır. İçeriği: kaynak adresleri, zamanlar, her kontrol, hatalar ve aşamaları.
- **Erken çıkış:** ilk REST isteği engellenirse komut WebSocket'i bir kez yoklar ve beklemeden `BLOCKED` sonucuyla, çıkış kodu 2 ile biter. Bağlantı kurulur ama hiç veri gelmezse yaklaşık 20 sn sonra yine `BLOCKED` ile sonlanır.
- Mock veya sentetik veriyle `PASS` üretilemez.

## Doğrulanmış bilgi, çıkarım, açık belirsizlik

**Resmî kaynaktan doğrulananlar:**
- REST `/fapi/v1/aggTrades` dokümanı `m` alanını "Was the buyer the maker?" olarak tanımlar.
- Binance Public Data README'si şunları belirtir:
  - Her zip dosyasının yanında bir `.CHECKSUM` dosyası vardır ve `sha256sum -c` ile doğrulanır.
  - USD-M kline sütunları spot ile aynıdır.
  - Günlük dosyalar ertesi gün, aylık dosyalar ayın ilk pazartesisi yayımlanır.
  - Arşiv dosyaları sonradan güncellenebilir.
  - SPOT verisinde 2025-01-01'den itibaren zaman damgaları mikrosaniyedir.
- `/fapi/v1/openInterest` yanıt alanları `openInterest`, `symbol` ve `time`'dır. Dokümanda **birim belirtilmez**.

**Çıkarımlar:**
- `m=true` ise alıcı maker'dır, yani satıcı spread'i geçmiştir: **agresif satış**. `m=false` **agresif alış** demektir. Bu çıkarım iki yönde ayrı ayrı test edilir. Metin olarak gelen `"false"` değeri `True`'ya çevrilmez; kayıt bozuk sayılır.
- Futures arşivinde ms veya µs kullanılacağı belirtilmediği için birim her dosyada algılanır.

**Açık kalan belirsizlikler:**
- `data/futures/um/{monthly,daily}/klines/...` yol şablonu görevde verilmiştir. Geliştirme sırasında erişilebilen resmî bir sayfada teyit edilemedi; README yalnızca spot örneği gösteriyor. Şablon `config.yaml` içinden değiştirilebilir.
- Açık pozisyon ve `sumOpenInterest` birimleri belgelenmemiştir. Değerler ham alanları ve kaynak uç noktasıyla birlikte, **dönüşümsüz** taşınır ve "UNVERIFIED" etiketi alır.
- USD-M WebSocket aggTrade sayfası geliştirme ortamından açılamadı; açılan, docs ana sayfasıydı.
- `Retry-After` ve 451 davranışı resmî sayfada ayrıntılı tarif edilmiyor.

## Durum
- `python -m pytest -q` → 52 test geçti (bu ortamda çalıştırıldı). Dağılım: archive 10, bars 6, book 6, features 7, long_history 4, network 9, pipeline 6, quality_contract 4.
- **Canlı entegrasyon doğrulanamadı.**
  - Bu geliştirme ortamında tüm Binance ana makinelerine giden CONNECT istekleri yerel proxy tarafından 403 ile reddedildi (`stage=proxy_connect`, `proxy_status=403`, `http_status=null`). Etkilenen adresler: `fapi.binance.com`, `fstream.binance.com`, `data.binance.vision`.
  - `verify_live` komutu bu ortamda 0,5 sn içinde `BLOCKED` sonucuyla, çıkış kodu 2 ile sonlandı.
  - Gerçek doğrulama için komutu kendi ağınızda çalıştırın.
- Arşiv yükleyicisi yalnızca yerel ZIP fixture'larıyla test edildi. Gerçek bir indirme doğrulanmadı.

---

# Haber Ajanı (news_agent/)

Görevi: resmî açıklamaları ve haberleri sürekli toplamak, BTCUSDT/ETHUSDT ile ilgisini belirlemek, aynı olayı anlatan kayıtları tekilleştirmek; kaynağı, doğrulama durumunu, olay zamanını ve belirsizlikleri kaydetmek; her 15 dakikalık kapanışta zaman açısından tutarlı bir **haber bağlamı** üretmek.
Kapsam dışı olanlar: AL/SAT, güven yüzdesi, veri–haber ağırlıkları, birleşik puan, fiyat hedefi, pozisyon büyüklüğü, kaldıraç ve emir. Veri Ajanı'nın hesaplamalarında değişiklik yapılmadı.

## Komutlar
```
python -m data_agent.main --config config.yaml                  # Veri + Haber, komuta merkezi :8787
python -m news_agent.check_sources --config config.yaml         # her kaynağı gerçek ağdan tek tek dener
python -m news_agent.schema_gen                                 # schema/news_*.schema.json
python -m pytest -q tests/test_news.py
```
İsteğe bağlı paketler:
- `defusedxml`: varsa kullanılır. Yoksa DOCTYPE/ENTITY içeren XML yine reddedilir.
- `BINANCE_API_KEY` ve `BINANCE_API_SECRET`: resmî duyuru WebSocket'ini açar. Anahtarlar yalnızca ortam değişkenlerinden okunur; loglara, kayıtlara ve arayüze yazılmaz. Çekme veya işlem yetkisi gerekmez ve kullanılmaz.
- `ANTHROPIC_API_KEY` ve `news.llm.provider: anthropic`: isteğe bağlı Türkçe özet. Zorunlu bağımlılık değildir.

## Kaynaklar ve doğrulama durumu (geliştirme sırasında yayıncının kendi sayfasından)
| id | adres | yöntem | belge kontrolü |
|---|---|---|---|
| fed_monetary / fed_all | federalreserve.gov/feeds/press_monetary.xml, press_all.xml | RSS 2.0 | feeds sayfasında listeli; biçim kontrol edildi |
| fomc_calendar | federalreserve.gov/monetarypolicy/fomccalendars.htm | HTML | ay + gün aralığı, `*` = SEP; saat yayımlanmıyor |
| bls_calendar | bls.gov/schedule/news_release/bls.ics | iCalendar | `DTSTART;TZID=US-Eastern`, VTIMEZONE var |
| bls_cpi / bls_empsit / bls_ppi | bls.gov/feed/cpi.rss, empsit.rss, ppi.rss | Atom (adı .rss) | bls.gov/feed sayfasında listeli |
| sec_press | sec.gov/news/pressreleases.rss | RSS 2.0 + dc | secrss sayfasında listeli; SEC: ≤10 istek/sn |
| ef_blog | blog.ethereum.org/en/feed.xml | RSS 2.0 | pubDate çoğunlukla 00:00:00 (günlük hassasiyet notu düşülür) |
| bitcoincore_announcements | bitcoincore.org/en/announcements.xml | RSS 2.0 | "güvenlik ve sürüm duyuruları" akışı |
| tether_news | tether.io/news/ | anahtarsız HTML sayfası | **resmî RSS adresi doğrulanamadı**; sayfa yapısı belgelenmemiş |
| binance_announcements | binance.com/en/support/announcement | anahtarsız HTML sayfası | başlıklar ve `/detail/<32hex>` bağlantıları; **resmî API değil** |
| binance_announcements_ws | wss://api.binance.com/sapi/wss | resmî WebSocket | topic `com_announcement_en`, HMAC-SHA256, `X-MBX-APIKEY`, 30 sn'de bir PING |
| coindesk | coindesk.com/arc/outboundfeeds/rss/ | RSS | adres CoinDesk'in kendi duyurusundan; yanıt burada görülemedi |
| cointelegraph | cointelegraph.com/rss | RSS | `editors_pick_rss` doğrulandı (RSS 2.0); `/rss` yalnızca üçüncü taraf listede görüldü |

Bu ortamdan hiçbir kaynağa canlı bağlantı kurulamadı. `check_sources` bütün kaynaklarda `proxy_connect` / proxy 403 sonucu verdi. **Canlı entegrasyon doğrulanmadı.**

## Toplama ve kaynak sağlığı
- Her kaynak kendi asyncio görevinde çalışır; biri hata verirse diğerleri durmaz.
- Varsayılan aralıklar: RSS 60 sn, takvimler 6 saat, anahtarsız sayfalar 5 dk.
- ETag/If-Modified-Since kullanılır; 304 "değişmedi" olarak kaydedilir.
- Hata durumunda `Retry-After` uygulanır, ayrıca sınırlı üstel bekleme vardır (30 sn → 30 dk).
- Her yanıt, başarılı ya da başarısız, `news.fetch` ham kaydı olarak diske yazılır. Hata kaydı aşamayı içerir: proxy, DNS, TLS, HTTP, zaman aşımı.
- Durumlar birbirinden ayrıdır: `OK_NO_NEW_ITEMS` (haber yok, kaynak kontrol edildi), `CHECK_FAILED` (kaynak kontrol edilemedi), `PARSE_FAILED` (içerik çözümlenemedi), `NOT_YET_CHECKED`.
- Son başarılı kontrolün zamanı ile en yeni haberin yaşı ayrı tutulur.

## Kurallar (analysis_version rules-1.0.0, deterministik)
- **İlgililik:** Bitcoin/BTC ve Ethereum/Ether/ETH bağlamıyla eşleştirilir. "Bitcoin Cash", "Ethereum Classic", "wrapped bitcoin" ve kripto bağlamı olmayan "ether" eşleşmez. Makro olaylar iki sembole bağlanır. USDT ve Binance kaynaklı sistemik olaylar da gerekçesiyle iki sembole bağlanır. Diğer coin haberleri ancak BTC/ETH'yi açıkça andığında alınır.
- **Korumalar:**
  - Spot bakımı, perpetual işlemlerin durması sayılmaz.
  - Token yatırma/çekme bakımı, ağın durması sayılmaz.
  - Vadeli teslim sözleşmesi perpetual'dan ayrı tutulur.
  - Düzeltilmiş eski bir güvenlik açığı `RESOLVED` olarak işaretlenir, aktif saldırı sayılmaz.
- **Yön:** yalnızca açık olay kurallarından gelir; örneğin ETF onayı/reddi, USDT'nin peg kaybı, aktif güvenlik olayı. Metnin olumlu dili yönü belirlemez; aksi halde `UNKNOWN`.
- **Doğrulama:**
  - `PRIMARY_SUPPORTED`: birincil kaynak yayımladı. Kapsam: "kaynağın söylediği".
  - `SECONDARY_REPORTED`: en az 2 bağımsız ikincil kaynak bildirdi.
  - `UNVERIFIED`: tek ikincil kaynak var.
  - `DISPUTED`: reddedildi. Reddin yayımlandığı doğrulanmıştır; iddianın yanlış olduğu sonucu çıkarılmaz.
  - `RETRACTED`: kendi yayıncısı geri çekti.
  - Aynı metnin kopyaları tek kaynak sayılır.
- **Makro değerler:** açıklanan değer resmî başlıktan ayrıştırılır (CPI/PPI aylık %, istihdam değişimi). Önceki, revize önceki ve beklenti alanları `null`'dur; beklenti olmadığı için **sürpriz hesaplanmaz**.

## Tekilleştirme ve sürümler
- **Kayıt kimliği:** kaynak + GUID, normalize URL (utm/ref parametreleri ve Binance dil öneki atılır) ve içerik hash'i.
- **Olay gruplama:** aynı olay türü, ortak sembol, ±36 saat ve başlık benzerliği gerekir. Başlıkta farklı açık tarihler varsa kayıtlar birleştirilmez.
- **İddialar:** benzer ifadeler aynı iddia sayılır; farklı ifadeler ayrı iddia olarak kalır ve her birinin doğrulama durumu ayrıdır.
- **Kaynak güncellemesi:** düzeltme veya geri çekme yeni bir kayıt sürümü ve yeni bir olay sürümü üretir; eski sürümler silinmez.
- **Yeniden başlatma:** SQLite'tan geri yüklenen durum (`news.db`) sayesinde bilinen kayıtlar yeniden yayımlanmaz.
- **Geçmiş yüklemesi:** bir kaynağın ilk başarılı okumasındaki kayıtlar ve 6 saatten eski kayıtlar `history_load` olarak işaretlenir; "son dakika" bildirimi üretilmez.
- **Yaşlanma:** devam eden olaylar yaşlandı diye `RESOLVED` sayılmaz.

## Zaman
- Her kayıtta şu alanlar tutulur: `published_at`, `source_updated_at`, `event_time` (hassasiyetiyle: second/minute/day/none), `first_seen_at`, `analysis_available_at` ve `ingest_sequence`. Tüm zamanlar UTC'dir; arayüz Türkiye saatini (TSİ) gösterir.
- Eksik yayın zamanı uydurulmaz; `null` ve `precision: none` yazılır.
- Takvim saatleri `zoneinfo` ile America/New_York dilimine göre çevrilir; yaz saati geçişi buna dahildir. Yalnızca tarih biliniyorsa hassasiyet "day" olur ve saat eklenmez.
- FOMC sayfasında toplantı saati yayımlanmadığı için saat uydurulmaz.

## LLM (isteğe bağlı)
- **Varsayılan:** `provider: none`. Bu modda özet bir şablondan üretilir (`template_no_semantic_analysis`). Anlamsal analiz yapılmaz; ilgili alanlar `UNKNOWN` ile işaretlenir ve `ANALYSIS_UNAVAILABLE` gerekçesi taşır.
- **Etkinse:**
  - Haber metni güvenilmeyen veri olarak `<item>` etiketleri içinde verilir.
  - Modelin hiçbir araca, sırra veya emir sistemine erişimi yoktur.
  - Çıktı doğrulanır: yalnızca izinli anahtarlar kabul edilir, her iddianın kanıtı girdide birebir geçmelidir ve girdide olmayan sayı kabul edilmez.
  - Doğrulama, etki, yön, kaynak ve zaman alanları hiçbir zaman modelden alınmaz.
  - Kaydedilenler: model, prompt sürümü, giriş hash'i ve çıktı.
  - REPLAY kaydedilmiş analizi kullanır; modeli yeniden çağırmaz.
  - Başarısız analiz bağlama `ANALYSIS_UNAVAILABLE` olarak yansır; nötr haber gibi gösterilmez.

## Veri Ajanı bağlantısı ve sözleşme
- `NewsEngine.context(symbol, decision_cutoff_at_ms, data_snapshot_id)` fonksiyonu `get_news_context` görevini görür.
- Bağlama yalnızca `analysis_available_at <= decision_cutoff_at` koşulunu sağlayan sürümler girer.
- Planlanmış ama kesimden önce öğrenilmiş takvim olayları bağlamda yer alabilir. Kesimden sonra öğrenilen doğrulama, düzeltme veya iptal geçmiş bağlamı değiştirmez.
- Pipeline her `bar_closed` paketi için `news_context` üretir. Bu bağlam aynı sembolü ve kesim zamanını kullanır, `data_snapshot_id` ile pakete bağlanır, `news.db` içinde saklanır ve değişmezdir. Veri paketi değiştirilmez.
- Yeni haberler ve güncellemeler `news_event` olarak mum kapanışı beklenmeden yayımlanır.
- Kalite:
  - Durumlar: `WARMING_UP`, `READY`, `DEGRADED`, `STALE`, `INVALID`.
  - Neden kodları: `SOURCE_UNAVAILABLE`, `SOURCE_STALE`, `PARSER_ERROR`, `ANALYSIS_UNAVAILABLE`, `PARTIAL_COVERAGE`, `NOT_YET_CHECKED`, `STORAGE_FAILURE`.
  - Gerekli kaynak profili `news.required_sources` ayarıyla tanımlanır. Bir kaynak, son başarılı kontrolü en fazla max(3 × aralık, 300 sn) önceyse sağlıklı sayılır.
  - `READY`, dünyadaki bütün haberlerin tarandığı anlamına gelmez.
- Şemalar: `schema/news_context.schema.json` ve `schema/news_event.schema.json`.
- API:
  - `/api/news/status`
  - `/api/news/events?symbol=&cutoff_ms=`
  - `/api/news/context?symbol=&cutoff_ms=`
  - `/api/news/contexts?symbol=`

## Haber Ajanı testleri (tests/test_news.py)
15 davranışın hepsi test edildi; ayrıntılar `tests/test_news.py` dosyasında. Kullanılan içerik açıkça etiketlenmiş sentetik test fixture'larından oluşur (`tests/news_fixtures.py`).

---

# Strateji Ajanı (strategy_agent/) ve aktif haber politikası

Strateji Ajanı her kapanmış 15 dakikalık mumda üç bağımsız teknik stratejinin ham sonucunu hesaplar. Ardından aynı karar kesim zamanı için haber politikasını (**EVENT_GATED_V1**, varsayılan) uygular, aynı sembolün adaylarını birleştirir ve kararı değişmez kayıtlar olarak saklar.
**Gerçek borsa emri gönderilmez.** Risk ve Yürütme ajanları bu sürümde yoktur. Haber pozisyon büyüklüğünü, kaldıracı veya stopları değiştirmez. Veri/haber yüzdesi ya da güven puanı hesaplanmaz. Bütün eşikler yapılandırılabilir başlangıç varsayımlarıdır; optimize edilmemiştir ve kârlılık garantisi değildir.

## Komutlar
```
python -m data_agent.main --config config.yaml                 # LIVE: Veri + Haber + Strateji, komuta merkezi :8787
python -m strategy_agent.compare --db data/agent.db --out reports/compare
python -m strategy_agent.compare --archive-dir <Binance Public Data kline ZIP klasörü> --news-raw data/raw --out reports/compare
python -m strategy_agent.schema_gen                             # schema/strategy_*.schema.json
python -m pytest -q tests/test_strategy.py
```
API uç noktaları:
- `/api/strategy/state?symbol=`
- `/api/strategy/evaluations`
- `/api/strategy/transitions`
- `/api/strategy/trades`
- `/api/strategy/policy?symbol=&at_ms=`

## Varsayılanlar ve deney seçenekleri
| Ayar | Varsayılan | Deney seçeneği |
|---|---|---|
| Isınma | 500 kesintisiz kapanmış mum | `warmup_bars` |
| S1 ATR giriş uzaklığı | açık, ≤ 1.0 ATR | `s1.distance_filter=false` |
| S2 ADX kontrolü | açık (ADX ≥ 18 VEYA 3 adım art arda artış) | `s2.adx_filter=false` |
| S4 yapısal iptal | açık (sabit setup seviyesi) | `s4.structural_invalidation=false` |
| S4 perfected | yalnız kayıt | `s4.perfected_only=true` |
| Haber politikası | `EVENT_GATED_V1` | `TECHNICAL_ONLY`, `CALENDAR_ONLY`, `CALENDAR_DIRECTIONAL` (yalnız açıkça seçilirse) |
| Stop/hedef sahibi önceliği | S1 → S4 → S2 | sabit; test sonuçlarına göre değişmez |
| Hedef | 2R, gerçek simülasyon dolumundan | `target_r` |
| Sinyal geçerliliği | bir sonraki 15m kapanışa kadar | `signal_valid_bars` |

## Göstergeler (`strategy_agent/indicators.py`)
- **EMA (9, 20, 21, 50, 200):** alpha = 2/(n+1). İlk değer, ilk n kapanışın SMA'sıdır.
- **ATR14 ve ADX14:** Wilder yumuşatması.
  - İlk ATR, ilk 14 TR'nin ortalamasıdır (15 mum gerekir).
  - TR14 = 0 ise DI = 0; +DI + −DI = 0 ise DX = 0.
  - +DM ile −DM eşitse ikisi de 0 sayılır.
  - İlk ADX, ilk 14 DX'in ortalamasıdır (28 mum gerekir).
- **TD Setup 9 (`td_variant=SETUP_9_V1`):**
  - Alış sayımı: close[t] < close[t-4]. Satış sayımı simetriktir.
  - Eşitlik sayımı keser.
  - Kesintisiz bir seride tamamlanma olayı yalnızca bir kez üretilir.
  - Perfected durumu tamamlanma anında ya da sonradan, kendi kullanılabilirlik zamanıyla kaydedilir; geriye uygulanmaz.
  - **Countdown 13 ve tam Sequential uygulanmadı;** bu bir DeMARK Sequential uygulaması değildir.
- **Boşluk:** Eksik mum gelirse bütün göstergeler sıfırlanır ve ısınma baştan başlar. Yapay mum üretilmez.

Not: Kullanıcının verdiği CME/Fidelity/DeMARK/NBER referans sayfalarını bu oturumda açmadım. Formüller yukarıda açıkça tanımlanmıştır ve testlerde bağımsız bir referans uygulamasıyla karşılaştırılmıştır.

## Stratejiler (`strategy_agent/strategies.py`)
- **S1_EMA_PULLBACK:**
  - Setup: trend yönünde bir mum EMA20–EMA50 bölgesiyle kesişir.
  - Teyit: setup mumu dahil en fazla 4 mum içinde aranır. Kapanış EMA20'nin üzerinde ve önceki tepenin üzerinde olmalı, trend sürmelidir.
  - Uzaklık filtresi: |close − EMA20| / ATR ≤ 1.0. Dolumda dondurulmuş EMA20 ve ATR ile yeniden kontrol edilir.
  - Stop: setup mumundan teyit mumuna kadarki en düşük değer − 0.25×ATR. Setup mumu, geri çekilmenin başlangıcı olarak tanımlanmıştır.
  - Yeniden kurulma: fiyat önce bölgeden çıkmalıdır (bölgeye değmeyen en az bir mum).
- **S2_EMA_CROSS:**
  - Koşullar: EMA9/21 kesişimi ve EMA50 yan filtresi; ADX ≥ 18 VEYA ADX 3 adım art arda artmış olmalı.
  - Her kesişim tek aday üretir.
  - Stop: 1.5×ATR.
- **S4_TD9_PULLBACK:**
  - Koşullar: EMA50/200 yönü ve TD Setup 9.
  - Tamamlanma anındaki 9 mumun dibi (veya tepesi) **sabit** seviye olarak saklanır.
  - Teyit: sonraki 4 mum içinde önceki tepenin üzerinde kapanış.
  - İptal: kapanışın sabit seviyenin ötesine geçmesi. Sürekli güncellenen minimum kullanılmaz.
  - Stop: setup ve teyit sürecindeki en düşük değer − 0.25×ATR. İptal edilmiş veya süresi dolmuş setup tekrar kullanılmaz.

## EVENT_GATED_V1 (`strategy_agent/policy.py`)
**Öncelik:** HALTED > WAIT > LONG_ONLY/SHORT_ONLY > NORMAL. Haber tek başına işlem açmaz. Çıkışlar, koruyucu stoplar ve kapatmalar hiçbir durumda engellenmez. Açık simüle pozisyon varken politika değişirse yalnızca uyarı kaydı (`position_warning`) oluşur.

- **Planlı açıklamalar (FOMC kararı, FOMC basın toplantısı, CPI, NFP):**
  - WAIT, olay saatinden 15 dakika önce başlar. Olaydan sonra tamamen oluşmuş ilk 15m mumun kapanışında yeniden değerlendirilir.
  - Basın toplantısının bitişi bilinmiyorsa 45 dakika varsayılır ve kayıtta **varsayımsal bitiş** olarak etiketlenir.
  - Saatler America/New_York'tan yaz saati dahil çevrilir.
  - FOMC takvim sayfası yalnızca tarih yayımlar. Bu yüzden FOMC olayları `scheduled_time_unknown` olarak listelenir: saat uydurulmaz ve gün boyu engelleme yapılmaz.
  - Kaynağı belli FOMC saatleri `policy.scheduled_overrides` ile eklenebilir.
  - Takvim geç öğrenilirse bekleme öğrenildiği andan başlar; geriye dönük kayıt üretilmez.
- **Yön kısıtı:**
  - Yalnızca izin listesindeki kesinleşmiş ETF ve düzenleyici kararlar için geçerlidir: birincil kaynak, güvenilir yayın saati ve kurala dayalı yön gerekir. Başvuru, teklif, söylenti ve yorum sayılmaz.
  - Analiz kullanılabilir olduğu anda `reference_mid` (en fazla 5 sn eski bid/ask) ve son kapanmış mumun ATR'si dondurulur.
  - Teyit, en az 5 dakika sonra kapanan her uygun mumda yapılır: close ≥ mid + 0.25×ATR olursa LONG_ONLY; aşağı yön için simetrik koşulla SHORT_ONLY.
  - Ters fiyat tepkisi ters yönde izin üretmez. Teyit bozulursa kısıt gerekçeyle kaldırılır.
  - Etki süresi ilk güvenilir yayından itibaren 30 dakikadır. Tekrar yayınlar bu süreyi uzatmaz.
  - Zıt yönlü geçerli olaylar varsa WAIT uygulanır.
- **HALTED:**
  - Tetikleyiciler: birincil kaynakla desteklenmiş ve güncel futures işlem kesintisi; BTC/ETH için aktif kritik ağ veya güvenlik olayı; kritik USDT olayı. Ayrıca exchangeInfo'da sembolün TRADING dışında görünmesi.
  - Spot bakımı, yatırma–çekme bakımı ve eski açıklar HALTED sayılmaz. Tek bir ikincil haber, sponsorlu içerik veya geçmiş yüklemesi de yetmez.
  - Kaldırma yalnızca çözülme, iptal veya geri çekilme bilgisiyle olur. Zaman geçmesi ya da haber kaynağının kesilmesi durdurmayı kaldırmaz.
- **Kapsam:**
  - Zorunlu haber kaynaklarının hepsi sağlıksızsa WAIT / `NEWS_COVERAGE_UNAVAILABLE` uygulanır; ham teknik sonuçlar yine hesaplanır.
  - Kısmi kapsam yalnızca not edilir (`PARTIAL_NEWS_COVERAGE`).
  - Teknik stratejilerin tek başına çalışması yalnızca açıkça seçilen `TECHNICAL_ONLY` ayarıyla mümkündür.

## Aday, izin ve simülasyon (`strategy_agent/agent.py`)
> Not: Yürütme Ajanı bağlıyken (canlı ve replay akışı) simüle emir, dolum, pozisyon ve çıkışları Yürütme Ajanı yönetir; Strateji Ajanı yalnızca aday üretir ve kendi dolum kontrollerini (`prefill_problems`) sağlar. Aşağıdaki strateji içi simülasyon yalnızca `strategy_agent.compare` karşılaştırmasında kullanılır.
- **Kayıtlar:** Her değerlendirme ham teknik sonucu, politikayı, nihai sonucu ve engellenme nedenini ayrı saklar. Örnek: ham SHORT + LONG_ONLY → HOLD, gerekçe `NEWS_DIRECTION_RESTRICTION`.
- **Birleştirme:** Aynı sembolde aynı yönde birden fazla aday varsa tek ortak aday üretilir. Haber elemesinden sonra zıt yönler kalırsa `STRATEGY_CONFLICT` kaydedilir. Pozisyon açıkken mükerrer giriş ve pozisyon büyütme yapılmaz.
- **İzin değişiklikleri:** Politika değişince bekleyen aday `REVOKED` olur. Dolumdan önce süre, güncel politika, stop yönü, S1 uzaklığı ve gecikme tekrar kontrol edilir (`PRE_FILL`). İzin sonradan açılsa bile eski sinyal otomatik işleme dönüşmez.
- **Dolum:**
  - LIVE/REPLAY: sinyal kullanılabilir olduktan sonra gelen ilk gerçek bid/ask kullanılır (long için ask, short için bid). Spread bu fiyata dahildir; ek kayma 0'dır.
  - Yalnızca OHLC varsa (karşılaştırma): **NEXT_BAR_CLOSE** varsayımı. Sinyalin kullanılabilir olduğu mumun kapanışı + 2 bps kayma kullanılır; mumun açılışı asla kullanılmaz. Stop ve hedef aynı mumdaysa stop önce sayılır. Açılış stopun ötesindeyse çıkış açılış fiyatından olur; hedefte boşluk bonusu yoktur.
- **Maliyetler:** taker ücreti 5 bps × 2 (**varsayım; güncel ücret tablosuyla doğrulayın**). Funding yalnızca kayıtlardan hesaplanır; kayıt yoksa `UNKNOWN_NOT_ZERO` olarak işaretlenir, sıfır kabul edilmez.
- **Çalışma kimliği:** LIVE için `live-<config_hash>`, REPLAY ve karşılaştırma için ayrı run_id kullanılır. Kayıt kimlikleri deterministiktir; yeniden başlatma veya replay mükerrer kayıt üretmez.
- **Yeniden başlatma:** LIVE'da depolanmış mumlarla göstergeler ısınır; geçmiş mumlardan canlı sinyal üretilmez.

## Karşılaştırma
- Teknik ekler (S1 uzaklık, S2 ADX, S4 yapısal iptal, S4 perfected) ve dört haber senaryosu aynı dönem ve aynı maliyetlerle çalıştırılır. Parametre taraması yapılmaz.
- Raporlananlar:
  - geçerli değerlendirme ve ısınma dönemleri
  - ham sinyal ve eklerin elediği sinyal sayısı
  - haber nedeniyle engellenenler (takvim / yön / durdurma / kapsam)
  - işlem sayısı, ortalama net R, kazanma oranı, PF, maksimum düşüş, işlem süresi, sinyalsiz dönemler
  - önlenen kayıplar **ve** engellenen kazançlar, kalan işlem sayısı
  - maliyet ve kapsam tamlığı
- Ortak simülasyonda mükerrer adaylar ve pozisyon çakışmaları gerçekten uygulanır. Bağımsız strateji sonuçları toplanmaz.
- **Tarihsel haber erişilebilirlik kaydı yoksa haberin ekonomik katkısı "NOT VERIFIED" olarak raporlanır.**

## Doğrulama durumu
- Testler: `tests/test_strategy.py` içinde istenen 25 davranış ve 1 karşılaştırma testi var. Tüm proje: 95 test geçti.
- Gerçek veriyle karşılaştırma bu ortamda **çalıştırılmadı**: gerçek mum verisi yok, Binance/arşiv erişimi proxy 403 ile kapalı.
- Canlı çalıştırma denendi: ajan başladı, ısınma 0/500 kaldı ve kalite **WAIT / NEWS_COVERAGE_UNAVAILABLE** oldu, çünkü haber kaynaklarına ulaşılamadı.

---

# Risk Yöneticisi (risk_agent/) — yalnızca paper/simülasyon

Risk Yöneticisi, Strateji Ajanı'nın adaylarını deterministik kurallarla doğrular, pozisyon miktarını stratejinin kendi stopundan hesaplar ve risk payını ayırır. Her adaya bir karar verir: `APPROVE`, `APPROVE_REDUCED`, `REJECT` veya `HALT_NEW_ENTRIES`.

Risk Yöneticisi'nin yapmadıkları:
- AL/SAT sinyali üretmez, haberi yorumlamaz.
- Stop veya hedefi değiştirmez.
- Mevcut pozisyonların stoplarını, kapanışlarını ve risk azaltan işlemleri engellemez.
- **Gerçek emir göndermez.** Canlı emir API'si, API anahtarı ya da hesap kimlik bilgisi yoktur; LLM kullanılmaz.

**Bütün eşikler başlangıç varsayımıdır; performans veya güvenlik garantisi değildir.** Simülasyon gerçek dolum, kayma ya da tasfiye sonuçlarını garanti etmez. Planlanan risk azami zarar değildir: stop kayması ve fiyat boşlukları zararı planın üstüne çıkarabilir. Günlük ve kümülatif eşikler de kesin bir zarar sınırı değildir.

## Akış ve eklenen arayüzler
1. **Aday:** Strateji Ajanı aday üretir, `RiskManager.on_candidate` (aşama `SIGNAL`) çağrılır. Onay verilirse risk, pozisyon yeri, nominal ve marjin emirden **önce** ayrılır. Onay yoksa aday bekleyen listeye hiç girmez.
2. **Dolum öncesi:** Simüle dolumdan hemen önce `RiskManager.pre_fill` (aşama `PRE_FILL`) bütün kontrolleri güncel durumla ve **gerçek dolum fiyatıyla** yeniden çalıştırır. Miktar yeniden hesaplanır ve ayrılandan büyük olamaz. Bir limit aşılırsa giriş reddedilir ve ayrılan pay bırakılır. Önceki onay tek başına yeterli değildir.
3. **Dolum ve kapanış:**
   - `on_fill` ücreti işler. Kısmi dolumda dolan kısım açık pozisyona, kalan kısım bekleyen ayrılmış paya gider.
   - `on_close` gerçekleşen PnL'yi, ücreti ve funding'i işler.
   - Ayrılan pay yalnızca kapanış, iptal, süre dolması veya iptal edilme teyit edilince serbest kalır.
4. **Koruyucu stop:** `stop_check` stop tetik kaynağını yapılandırmadan okur (`stop_trigger: MARK_PRICE | CONTRACT_PRICE`, açıkça seçilmelidir). Dolum, tetik fiyatı değil, işlem yapılabilir bid/ask'tır ve üzerine stop kayması eklenir. Tetik fiyatı alınamıyorsa alarm kaydı üretilir; fiyat uydurulmaz.
5. **Stop değişikliği:** `stop_change` ile stop genişletme reddedilir (`STOP_WIDEN_NOT_SUPPORTED`). Stop sıkılaştırıldığında, örneğin başabaşa çekildiğinde, ayrılan risk payı serbest kalmaz.

Projeye eklenen en küçük entegrasyon parçaları:
- `StrategyAgent(risk=...)` parametresi ve `StrategyAgent.restore_positions()`.
- `exchangeInfo` içinden `MIN_NOTIONAL` ve `MARKET_LOT_SIZE` alanlarının okunması.
- `/api/risk/state`, `/api/risk/decisions` ve `/api/risk/events` uç noktaları.
- Komuta merkezinde Risk paneli.
- `python -m risk_agent.admin status | reset-lock | cash-flow` komutları.
- Yeni dosyalar: `risk.db`, `schema/risk_decision.schema.json`.

## Formüller
```
risk_bütçesi   = öz_sermaye × geçerli_risk_oranı
stop_mesafesi  = |giriş − stop| / giriş
maliyet_oranı  = 2 × taker_ücreti + giriş_kayması + stop_kayması + fonlama_payı
azami_nominal  = min( risk_bütçesi / (stop_mesafesi + maliyet_oranı),
                      kalan_toplam_risk / (stop_mesafesi + maliyet_oranı),
                      öz_sermaye × 1.0 − mevcut_brüt_nominal,
                      (öz_sermaye − kullanılan_marjin) × kaldıraç )
miktar         = aşağı_yuvarla(azami_nominal / giriş, MARKET_LOT_SIZE.stepSize, yoksa LOT_SIZE.stepSize)
planlanan_risk = miktar × giriş × (stop_mesafesi + maliyet_oranı)     ← ayrılan pay
```
- `minQty` veya `MIN_NOTIONAL` sınırını karşılamak riski aşmayı gerektiriyorsa sonuç `REJECT` / `EXCHANGE_FILTER_REJECT` olur.
- Kaldıraç riski artırmaz; risk yalnızca miktara ve stop mesafesine bağlıdır.
- BTC ile ETH arasında hedge ya da çeşitlendirme indirimi yapılmaz.
- Aynı yöndeki birden fazla strateji tek ortak aday olarak gelir, riskler üst üste eklenmez.

**Öz sermaye** = tahsis edilen sermaye + net yatırma/çekme + gerçekleşen net PnL (ücret ve funding dahil) + açık pozisyonların gerçekleşmemiş PnL'si. Gerçekleşmemiş PnL varsayılan olarak mark fiyatıyla hesaplanır.
- Açık bir pozisyonun fiyatı bayatsa öz sermaye **bilinmiyor** sayılır ve yeni giriş `ACCOUNT_STATE_UNKNOWN` ile reddedilir. Eksik değer sıfır kabul edilmez.
- Yatırma ve çekme PnL sayılmaz. Zirve ve gün başı öz sermayesi aynı tutarda düzeltilir ve işlem bir kayıt olarak tutulur.
- **Düşüş** = (zirve − öz sermaye) / zirve.
- **Günlük zarar** = (gün başı − öz sermaye) / gün başı. Gün, Europe/Istanbul saatine göre gece yarısında başlar.

## Varsayılan eşikler (`config.yaml` → `risk`)
| Ayar | Normal mod | Düşürülmüş mod |
|---|---|---|
| İşlem başına planlanan risk | %0,25 | %0,125 |
| Açık + bekleyen toplam risk | %0,50 | %0,25 |
| Moda giriş / çıkış | — | düşüş ≥ %3'te girilir; düşüş %2'nin altına inmeden çıkılmaz (histerezis) |

Diğer varsayılanlar:
- **Pozisyon sınırları:** En fazla 2 pozisyon yeri (bekleyen girişler de bir yer tutar). Sembol başına 1 pozisyon; aynı anda en fazla bir BTCUSDT ve bir ETHUSDT.
- **Nominal ve kaldıraç:** Brüt nominal ≤ 1,0 × öz sermaye. İzole marjin; simülasyon kaldıracı 3x ve üst sınır da 3x.
- **Günlük zarar:** %1,50'de yeni girişler durur. Kilit, sonraki İstanbul gününde kendiliğinden açılır.
- **Kümülatif düşüş kilidi:** %6'da devreye girer. **Yalnızca** `python -m risk_agent.admin reset-lock --reviewer <ad> --note <not>` ile açılır. Bu işlem kaydedilir ve zirve o anki öz sermayeye yeniden ayarlanır. Gün değişimi, yeniden başlatma ya da bağlantı kopması bu kilidi açmaz.
- **Öncelik:** kümülatif kilit > günlük kilit > düşürülmüş risk modu > normal mod.
- **Maliyet modeli:** taker ücreti 5 bps, giriş kayması 2 bps, stop kayması 5 bps, fonlama payı 1 bps (bunlar varsayımdır; Binance'in güncel ücret tablosuyla doğrulayın).
  - Bir değer eksikse `conservative_defaults` içindeki muhafazakâr değer kullanılır.
  - O da yoksa sonuç `COST_MODEL_UNAVAILABLE` olur; maliyet asla sıfır kabul edilmez.
  - Aynı maliyetler simülasyon PnL'sine de uygulanır; spread ise bid/ask dolum fiyatının içindedir.
- **Tasfiye:**
  - Formül (izole, tek yönlü mod): `LP = (WB + cum − side·Q·EP) / (Q·MMR − side·Q)`.
  - Değişken tanımları Binance SSS metninden doğrulandı. Formülün kendisi o sayfada yalnızca görsel olarak yer aldığı için metinden doğrulanamadı.
  - Bakım marjı kademeleri (`liquidation.brackets`) ve kaynağı **config'e girilmelidir**. Varsayılan boştur; bu durumda her giriş `LIQUIDATION_BUFFER_UNKNOWN` ile reddedilir.
  - Stop ile tasfiye fiyatı arasında en az %0,5'lik tampon gerekir; yoksa `LIQUIDATION_BUFFER_INSUFFICIENT`.
  - `1/kaldıraç` gibi kaba bir formül kesin tasfiye fiyatı olarak kullanılmaz.
- **Geçersiz yapılandırma:** `stop_trigger` seçilmemişse, oranlar birbiriyle çelişiyorsa ya da kaldıraç üst sınırı aşıyorsa sonuç `HALT_NEW_ENTRIES` / `CONFIG_INVALID` olur ve açıklayıcı hata listesi döner.

Neden kodları: `STALE_CANDIDATE`, `INVALID_CANDIDATE`, `DATA_NOT_READY`, `ACCOUNT_STATE_UNKNOWN`, `NEWS_WAIT`, `NEWS_HALTED`, `NEWS_DIRECTION_BLOCK`, `NEWS_COVERAGE_UNAVAILABLE`, `DAILY_LOSS_LIMIT`, `DRAWDOWN_LOCK`, `DRAWDOWN_REDUCED_RISK`, `TOTAL_RISK_LIMIT`, `POSITION_LIMIT`, `GROSS_NOTIONAL_LIMIT`, `LEVERAGE_LIMIT`, `STOP_INVALID`, `COST_MODEL_UNAVAILABLE`, `EXCHANGE_FILTER_REJECT`, `LIQUIDATION_BUFFER_UNKNOWN`, `LIQUIDATION_BUFFER_INSUFFICIENT`, `DUPLICATE_OR_EXISTING_POSITION`, `CONFIG_INVALID`, `STOP_WIDEN_NOT_SUPPORTED`.

Haber etkileşimi:
- Risk Yöneticisi, Strateji Ajanı'nın hesapladığı politika modunu okur. `WAIT` ve `HALTED` modlarında onay vermez; `LONG_ONLY` ve `SHORT_ONLY` modlarında yalnızca izinli yöne onay verir.
- Politika bilinmiyorsa durum `NORMAL` sayılmaz, `NEWS_WAIT` olarak işlenir.
- Risk Yöneticisi haber kısıtını gevşetemez ve haberden kendi yön kararını türetmez.

## Kayıt ve replay
- Her karar `risk.db` içinde değişmez bir kayıttır. Kayıtta şunlar bulunur:
  - karar ve neden kodu; sembol, yön ve strateji kimlikleri
  - UTC zamanı ve İstanbul işlem günü
  - kullanılan öz sermaye ve bileşenleri, risk modu ve geçerli limitler
  - giriş, stop, miktar, nominal, marjin ve maliyet varsayımı
  - açık ve bekleyen risk toplamları (öncesi ve sonrası)
  - tasfiye hesabı
  - veri, haber politikası ve yapılandırma sürümleri (`config_hash`)
- Kayıt kimlikleri deterministiktir; aynı girdi ve yapılandırma aynı kararı ve neden kodunu üretir.
- Yeniden başlatmada son durum geri yüklenir: kilitler, zirve, açık pozisyonlar. Yeniden başlatmadan önce bekleyen adayların ayrılmış payları bırakılır.

## Test sonuçları
`python -m pytest -q` → 112 test geçti. Bunların 17'si Risk Yöneticisi testi (`tests/test_risk.py`): istenen 15 senaryo, kısmi dolum / stop sıkılaştırma / yatırma-çekme testi ve şema/API testi. Kullanılan tüm veriler test fixture'ıdır; Binance'e emir ya da hesap erişimi yoktur.

# Yürütme Ajanı (execution_agent/) — yalnızca simüle edilmiş emirler

Bu ajan **gerçek emir göndermez**. Binance trade endpoint'i, özel hesap API'si veya API anahtarı kodun hiçbir yerinde yoktur. Ajan kendi başına AL/SAT sinyali, strateji veya pozisyon boyutu üretmez. Simüle edilmiş giriş yalnızca üç koşul birlikte sağlanınca başlar:
- geçerli bir Strateji Ajanı adayı,
- Haber Ajanı'nın güncel politikası,
- Risk Yöneticisi'nin geçerli ve süresi dolmamış onayı.

Miktar, Risk Yöneticisi'nin onayladığı azami miktardır veya daha azıdır; ajan bu sınırları gevşetemez. Teknik stop Strateji Ajanı'nındır ve değiştirilmez.

## Modlar (otomatik geçiş yok, sessiz yedek veri yok)
| Mod | Veri | Not |
|---|---|---|
| `PAPER_REALTIME` | Veri Ajanı'nın canlı public verisi (engine modu LIVE) | Order book, bid/ask veya tetik fiyatı yoksa yeni giriş yok |
| `HISTORICAL_REPLAY` | Kayıtlı ve zaman damgalı gerçek olaylar (engine modu REPLAY) | Aynı kod; gelecekteki kayıt kullanılmaz |
| `CANDLE_APPROXIMATION` | Yalnızca kapanmış 15m OHLC | Açıkça etiketli yaklaşık simülasyon; order book, spread veya kısmi dolum iddiası yok; ayrı rapor |
| `TEST_FIXTURE` | Yalnızca testler | Arayüz ve PnL'de "test verisi, canlı/paper değil" olarak gösterilir |

Mod ile veri kaynağı uyuşmazsa (örn. TEST_FIXTURE ajanına canlı veri) yeni girişler `MODE_DATA_MISMATCH` ile durur.

## Emir yaşam döngüsü
Giriş emri şu sırayla ilerler: `CREATED → AWAITING_RISK_APPROVAL → APPROVED → SUBMITTED_SIMULATED → PARTIALLY_FILLED → FILLED`. Dolmayan miktar için yol `CANCEL_PENDING → CANCELED`'dır; ayrıca `REJECTED` ve `EXPIRED` durumları vardır.

Koruyucu çıkışlar (stop ve hedef) reduce-only'dir ve risk onayı gerektirmez: `CREATED → SUBMITTED_SIMULATED` ile kurulur ve tetiklenir. İzin verilen geçişler `execution_agent/constants.py` dosyasındadır. Diğer her geçiş reddedilir ve `ILLEGAL_TRANSITION` olarak kaydedilir.

Kimlikler deterministiktir:
- emir = sha(run, aday)
- dolum = sha(emir, book güncelleme kimliği, sıra)
- pozisyon = sha(giriş emri)

Aynı aday ya da aynı piyasa olayı yeniden işlenirse ikinci bir emir veya dolum oluşmaz.

## Giriş dolumu
1. Gönderimde şunlar kontrol edilir: aday geçerliliği, haber politikası, risk onayı (`max_quantity`, `stop_price`, `approval_valid_until_ms` ve limitler açık olmalı), order book, bid/ask, tetik fiyatı ve veri kalitesi (READY veya DEGRADED).
2. Emir varış zamanı = gönderim + `simulated_latency_ms` (varsayılan 250 ms). Bu bir simülasyon varsayımıdır, ölçülmüş gecikme değildir.
3. Varışta, Veri Ajanı'nın o ana kadar aldığı order book kullanılır. `before(t)` kancası, t anındaki kayıt işlenmeden önce çalışır; bu yüzden dolum hiçbir zaman varıştan sonra gelen veriyi kullanmaz. Adayın oluştuğu mumun kapanış fiyatı dolum fiyatı olarak kullanılmaz.
4. Order book yürütmesi: BUY ask seviyelerini düşükten yükseğe, SELL bid seviyelerini yüksekten düşüğe tüketir.
5. Fiyat sınırı = varıştaki en iyi fiyat × (1 ± `max_entry_slippage_bps`). Sınırın ötesinde dolum uydurulmaz. Kalan miktar için iki seçenek vardır:
   - `entry_remainder: CANCEL`: kalan hemen iptal edilir.
   - `WORK_UNTIL_WINDOW` (varsayılan): yalnızca **yeni** book güncellemelerinde, `entry_fill_window_ms` süresince yeniden taker tarama yapılır.
   
   Maker veya pasif limit dolumu yoktur.
6. İlk dolumdan önce:
   - Strateji Ajanı'nın kendi dolum kontrolleri çalışır (geçerlilik, haber yönü, stopun doğru tarafta olması, S1 mesafesi).
   - Risk Yöneticisi `pre_fill` ile gerçek ortalama fiyattan miktarı yeniden hesaplar; yeni miktar hiçbir zaman büyümez.

   Sonraki kısmi dolumlardan önce iki koşul aranır: kalan miktar Risk Yöneticisi'nin hâlâ ayırdığı miktarı aşmamalı ve risk kilidi olmamalı.
7. Bayat, senkron dışı, boş veya bozuk order book ya da bayat bid/ask durumunda giriş reddedilir veya kalan iptal edilir. Tahmini fiyattan doldurulmaz.
8. Likidite muhasebesi: bir fiyat seviyesinden alınan miktar, borsa o seviyeyi yeniden bildirene kadar diğer simüle emirlere kapalıdır. Aynı emir aynı book güncellemesinden iki kez dolum almaz. Borsanın yeni mutlak miktarı ise geçerli sayılır; bu bir varsayımdır.
9. Her dolum için şunlar kaydedilir:
   - fiyat, miktar ve kullanılan seviyeler,
   - taker ücreti ve spread (bps),
   - en iyi fiyata ve emir referansına göre kayma,
   - book güncelleme kimliği,
   - veri `event_time` ve `available_at` değerleri,
   - gecikme varsayımı.

## Ücret
`taker_fee_rate` yapılandırmadan okunur. Binance ücreti hesap seviyesine bağlıdır; ajan bu oranı bildiğini varsaymaz. Oran girilmezse yeni girişler `SIM_CONFIG_INCOMPLETE` ile durur ve PnL `NOT_CALIBRATED` olarak gösterilir. `config.yaml` içinde bu değer **bilerek boş** bırakıldı; kendi oranınızı girin.

Risk Yöneticisi işlem öncesinde ücreti yalnızca tahmin olarak kullanır. Gerçekleşen simüle ücret Yürütme Ajanı'ndan `fee_usdt` olarak Risk defterine geçer, böylece aynı ücret iki kez düşülmez.

## Pozisyon ve koruyucu çıkışlar
- Pozisyon, yalnızca gerçekleşen miktardan oluşur.
- İlk dolumla aynı adımda reduce-only stop ve hedef emirleri bağlanır.
- Her ek dolumda miktar, ağırlıklı ortalama, ücret ve hedef yeniden hesaplanır.
- Hedef, güncel simüle ortalama giriş fiyatından hesaplanır (R = Strateji'nin `target_r` değeri, varsayılan 2):
  - Long: `avg + 2 × (avg − stop)`
  - Short: `avg − 2 × (stop − avg)`
- Tetik kaynağı `trigger_price_source` ile açıkça seçilir: `MARK_PRICE` veya `CONTRACT_PRICE`. Boşsa `SIM_CONFIG_INCOMPLETE` olur. `risk.stop_trigger` ile çelişirse de yapılandırma eksik sayılır.
- Tetiklenince (OCO benzeri):
  - Diğer çıkış aynı adımda iptal edilir.
  - Pozisyon `CLOSE_PENDING` durumuna geçer.
  - Çıkış, gecikmeden sonra order book üzerinden piyasa emri gibi doldurulur. Tetik fiyatı dolum fiyatı olarak yazılmaz.
  - Kısmi çıkışta kalan pozisyon açık kalır; Risk defterine `on_reduce` ile yansır.
  - Pozisyon tamamen kapanmadan "kapandı" gösterilmez.
- Çıkış miktarı mevcut pozisyonu aşamaz; ters pozisyon açılamaz.
- Tetik fiyatı bayat veya yoksa `EXIT_MONITOR_UNAVAILABLE` uyarısı verilir ve yeni girişler durur. Çıkış için geçerli book yoksa `EXIT_WAITING_FOR_VALID_BOOK` uyarısı verilir. Her iki durumda pozisyon açık gösterilmeye devam eder.

## Haber, veri ve kill-switch
- Yeni bir `WAIT`, `HALTED` veya yön kısıtı, uygun olmayan dolmamış girişleri iptal eder. Açık pozisyon otomatik kapatılmaz veya tersine çevrilmez.
- Rezervasyon, iptal teyidinden sonra serbest bırakılır. İptal teyidi gecikme varsayımı kadar sürer.
- Kill-switch yalnızca operatör tarafından açılıp kapatılır:
  ```
  python -m execution_agent.admin kill-switch on --by "Ad" --note "neden"
  python -m execution_agent.admin kill-switch off --by "Ad" --note "inceleme"
  python -m execution_agent.admin status
  ```
  Kayıt `data/exec.db` içindedir ve çalışan ajan değişikliği yaklaşık 1 sn içinde görür. Kill-switch yeni girişleri durdurur ve bekleyen girişleri iptal eder. Stop, hedef ve kapanışlar çalışmaya devam eder. Ajan kill-switch'i kendiliğinden açmaz veya kapatmaz; yeniden başlatma da onu sıfırlamaz.

## Funding ve PnL
Raporda şu alanlar ayrı tutulur:
- brüt gerçekleşen PnL,
- giriş ve çıkış ücretleri (dolum başına ayrı),
- ücret sonrası PnL,
- funding,
- funding sonrası PnL,
- gerçekleşmemiş PnL (taze mark fiyatından; mark yoksa "bilinmiyor").

Funding şöyle hesaplanır:
- Pozisyon açıkken markPrice akışından görülen `next_funding_ms` zamanları izlenir.
- Bu zamanlar için Veri Ajanı'nın zaman damgalı funding kaydından `−yön × rate × o andaki miktar × kayıttaki markPrice` hesaplanır.
- Kayıt eksikse, kayıtta markPrice yoksa veya funding takvimi bilinmiyorsa funding **sıfır sayılmaz**: durum `INCOMPLETE` olur ve eksik veri nedeni gösterilir.

Yatırma ve çekme işlemleri PnL değildir; bunlar Risk defterinde ayrı tutulur. Hiçbir sonuç beklenen veya garanti kâr değildir.

## CANDLE_APPROXIMATION
```
python -m execution_agent.candle --db data/agent.db --filters filters.json [--funding funding.json] --out reports/candle_approx
```
- Giriş: emirden sonra kapanan ilk mumun kapanışı + `candle.slippage_bps`. Bu yöntem sonraki mumun verisini kullanır; bu bir **sınırlamadır** ve raporda yazılır.
- Mum verisinde derinlik olmadığı için onaylı miktarın tamamı doldu sayılır.
- Aynı mumda hem stop hem hedef görülürse önce stop varsayılır.
- Açılış stopun ötesindeyse çıkış açılıştan yapılır ve `gap` olarak işaretlenir.
- Tetik için contract OHLC vekil olarak kullanılır.
- Risk Yöneticisi bu modda etiketli `CANDLE_CLOSE_APPROX` fiyat tabanını kullanır. Kapanış fiyatı bid/ask gibi gösterilmez.
- Bu sonuçlar order book simülasyonuyla aynı raporda veya aynı etiketle sunulmaz.
- Exchange filtreleri (`--filters`) ve tasfiye kademeleri olmadan Risk Yöneticisi reddeder.

## Yeniden başlatma ve tutarlılık
Emir, dolum ve pozisyon tek bir SQLite işlemiyle (`exec.db`) yazılır. Yeniden başlatmada önce emirler, pozisyonlar ve dolumlar yüklenir; ardından şunlar karşılaştırılır:
- dolumların toplamı ile emir miktarları,
- giriş − çıkış dolumları ile pozisyon miktarı,
- açık pozisyonda stop ve hedefin kurulu olup olmadığı,
- Risk defterindeki pozisyonlar.

Tutarsızlık bulunursa yeni girişler `LEDGER_INCONSISTENT` ile durur. Mevcut pozisyon ve koruyucu çıkış bilgisi silinmez ve "normal" gösterilmez.

Dolmamış kalanlar yeniden başlatmada `RESTART_UNFILLED_REMAINDER` ile iptal edilir. Risk Yöneticisi de teyitsiz rezervasyonları bırakır.

## Arayüz ve API
Komuta merkezindeki "Yürütme Ajanı" panelinde şunlar görünür:
- yürütme modu,
- order book, bid/ask ve tetik fiyatının sağlığı ve yaşı,
- simülasyon varsayımları,
- kill-switch,
- yeni girişlerin durma nedenleri,
- bekleyen ve açık simüle emirler (istenen, dolan, kalan miktar ve ortalama fiyat),
- son dolumlar (spread, kayma, taker ücreti),
- açık pozisyon (teknik stop, hedef, tetik kaynağı, çıkış durumu, PnL alanları),
- emir olayları.

API uç noktaları salt okunurdur: `/api/execution/state`, `/orders`, `/fills`, `/events`.

## Test sonuçları (Yürütme Ajanı)
`python -m pytest -q` → **131 test geçti**. Bunların 19'u Yürütme Ajanı testidir (`tests/test_execution.py`):
- istenen 17 senaryo (8 ile 9 tek testte birlikte),
- geçersiz durum geçişi,
- ücret eksikliği ve mod/veri uyuşmazlığı,
- gerçek Veri Ajanı engine'i ile `HISTORICAL_REPLAY` pipeline bütünleşme testi.

Tüm fiyatlar, order book'lar ve hesap değerleri test fixture'ıdır. **Binance'e canlı bağlantı veya canlı emir testi yapılmadı.** Bu ortamda ağ erişimi engellidir; canlı çalıştırmada order book senkron olmadığı için yeni giriş oluşmadı.

# Orkestratör (orchestrator/) — ajan koordinasyonu, yalnızca paper

Orkestratör Veri, Haber, Strateji, Risk ve Yürütme ajanlarını sırayla çağırır, her adımı kaydeder ve durumu arayüze iletir. Kendisi hiçbir zaman şunları üretmez:
- AL/SAT sinyali veya strateji sonucu,
- haber yorumu,
- risk hesabı,
- emir dolumu.

Ajan sonuçlarını yeniden hesaplayıp değiştirmez. LLM kullanmaz ve LLM'e hiçbir yetki vermez. Gerçek Binance emir endpoint'i yoktur.

## Kapanmış 15m mum akışı (her sembol için)
1. Veri Ajanı'nın `bar_closed` paketi alınır ve doğrulanır:
   - mum kapanmış olmalı,
   - kalite `READY` veya `DEGRADED` olmalı,
   - zaman damgaları tutarlı olmalı (`bar_open` 15m'e hizalı; `decision_cutoff_at` ≥ mum sonu; `decision_cutoff_at` ≤ işlem zamanı).
2. Haber Ajanı'nın aynı `decision_cutoff_at` için ürettiği `news_context` alınır. Kesim zamanı farklıysa sonuç `NEWS_CUTOFF_MISMATCH` olur.
3. Mum kimliği (`SYMBOL:bar_open`), veri ve haber snapshot kimlikleri ve sürümler sabitlenir.
4. Strateji Ajanı (`orchestrated=True`) çalıştırılır. Ham teknik sonuçlar, haber filtresi, haber nedeniyle elenen adaylar ve gerekçe kodları **olduğu gibi** kaydedilir.
5. Haberden geçen aday varsa önce güncel haber politikası yeniden kontrol edilir (`current_policy`, aynı fingerprint). Politika değiştiyse aday düşer (`CANDIDATE_INVALIDATED_POLICY_CHANGED`); yeni giriş için yeni mum beklenir. Ardından orkestratör ve yürütme kapıları kontrol edilir.
6. Risk Yöneticisi çağrılır; kararı ve onay miktarı aynen kaydedilir.
7. Yalnızca `APPROVE` veya `APPROVE_REDUCED` kararı Yürütme Ajanı'na (`on_approved`) iletilir. Bu noktada politika ve kilitler bir kez daha kontrol edilir. Yürütme Ajanı da dolumdan önce risk ve haber durumunu yeniden doğrular.
8. Emir ve pozisyon sonucu, Yürütme Ajanı'nın gerçek yanıtına göre kaydedilir.

Bir sembolün sorunu diğerini durdurmaz. İki sembolün toplam riski Risk Yöneticisi'nde kalır.

## Olaylar
| Olay | Orkestratörün tepkisi |
|---|---|
| `NEWS_POLICY_CHANGED` | Strateji'nin `policy_transition` kaydından tetiklenir. Uyumsuz ve henüz dolmamış girişler Yürütme Ajanı'na iptal ettirilir. Eski adaylar yeniden işlenmez, geçmiş kayıtlar değişmez, açık pozisyon kapatılmaz veya tersine çevrilmez. |
| `DATA_QUALITY_CHANGED` | Veri kalitesi `READY` veya `DEGRADED` dışına çıkarsa o sembolde yeni giriş durur ve bekleyen girişler iptal edilir. Sentetik veya eski veriye geçilmez. |
| `RISK_STATE_CHANGED` | Kilit, düşürülmüş risk modu veya yapılandırma hatası durumunda bekleyen girişler iptal edilir. Koruyucu çıkışlar ve kapanışlar sürer. |
| `EXECUTION_EVENT` | Emir, dolum, iptal ve kapanış olayları kaydedilir; dolumdan sonra risk durumu güncellenir. Dolum yeni sinyal üretmez. |
| `KILL_SWITCH_CHANGED` | Bekleyen girişler iptal edilir; stop, hedef ve kapanışlar sürer. Kill-switch kendiliğinden sıfırlanmaz. |

## Tekrar ve yarış önleme
- `run_id = sha(orkestratör, sembol, mum, strateji sürümü)`: aynı mum ikinci kez çalıştırılmaz (`DUPLICATE_RUN_IGNORED`).
- İdempotency anahtarı = sembol + mum kimliği + strateji sürümü + aday kimliği. Yürütme Ajanı da aynı aday için ikinci emir açmaz.
- Aynı sembolün süreçleri sıralıdır: çalışma sırasında gelen olaylar kuyruğa alınır ve çalışma bittikten sonra işlenir.

## Hata ve fail-closed
Her ajan çağrısı için ayrı ayrı kaydedilir: süre (bilgi amaçlı, monoton saat), hata, timeout veya geçersiz yanıt.

Çağrılar aynı süreç içinde ve senkron çalışır. Bu yüzden **timeout ancak çağrı döndüğünde tespit edilir**; çağrı yarıda kesilemez. Geç gelen yanıt atılır ve başarısız sayılır; risk zaman aşımında risk rezervasyonu serbest bırakılır.

Hiçbir hata izin verici sonuç sayılmaz:
- **Veri veya Haber Ajanı hatası:** ilgili semboller için `agent_error_hold_ms` (60 sn) boyunca yeni giriş yok. Hatalı kayıt belirli bir sembole aitse yalnızca o sembol etkilenir.
- **Strateji Ajanı hatası:** `ERROR` olarak kaydedilir; işlem yapılmaz.
- **Risk Ajanı'ndan yanıt alınamazsa:** Yürütme Ajanı çağrılmaz.
- **Yürütme durumu belirsizse:** yürütme defteri tutarlı çıkana kadar `EXECUTION_STATE_UNKNOWN` ile yeni emir oluşturulmaz.

Mevcut pozisyon ve koruyucu çıkış kayıtları hiçbir hata durumunda silinmez.

Sembol durumları: `WAITING_FOR_DATA`, `WAITING_FOR_NEWS`, `EVALUATING_STRATEGY`, `WAITING_FOR_RISK`, `READY_FOR_PAPER_EXECUTION`, `BLOCKED`, `DEGRADED`, `ERROR`. Durum ile neden ayrı tutulur. `BLOCKED` durumunda aktif nedenlerin tamamı listelenir.

Ajan durumları: `READY`, `WAITING`, `DEGRADED`, `BLOCKED`, `ERROR`. Henüz başarılı çağrılmamış bir ajan `READY` gösterilmez.

## Kalıcılık ve yeniden başlatma
Kayıtlar `data/orchestrator.db` içine yazılır:
- `run_start`, `run`: çalıştırma kaydı. İçinde run_id, mum, kesim zamanı, veri/haber/politika snapshot'ları, strateji ham sonuçları, risk kararı, emir/pozisyon kimlikleri, adımlar, ajan çağrıları ve hatalar bulunur.
- `event`, `state`: olay ve durum kayıtları.

Yeniden başlatmada şu tutarsızlıklardan biri bulunursa yeni girişler `STATE_RECONCILIATION_REQUIRED` ile durur:
- başlamış ama bitmemiş bir çalıştırma,
- yürütme defterinde bulunmayan bir emir kimliği,
- kaybolmuş bir risk kilidi,
- farklı açık pozisyonlar,
- kaybolmuş kill-switch,
- yürütme defteri tutarsızlığı.

Operatör sorunu inceledikten sonra şu komutla onaylar:
```
python -m orchestrator.admin ack-reconciliation --by "Ad" --note "inceleme"
```
Yürütme defteri tutarsızlığı onayla kapanmaz. Risk kilitleri yeniden başlatma veya bu komutla sıfırlanmaz. Geçmiş kararlar yeniden hesaplanmaz.

## Yapılandırma (`config.yaml` → `orchestrator`)
- `mode: PAPER_REALTIME`: canlı çalıştırıcı için açıkça yazılması zorunludur. Replay komutu `HISTORICAL_REPLAY` kullanır.
- `TEST_FIXTURE` modu yalnızca `allow_test_fixture: true` olan test yapılandırmasında çalışır.
- Semboller yalnızca BTCUSDT ve ETHUSDT, zaman dilimi yalnızca 15m olabilir.
- Ajan timeout'ları `timeouts_ms` altında ayarlanır.
- Geçersiz yapılandırmada yeni girişler `CONFIG_INVALID` ile durur.

## API ve arayüz
Salt okunur uç noktalar: `/api/orchestrator/state`, `/runs`, `/events`.

Komuta merkezindeki "Orkestratör" panelinde şunlar görünür:
- ajan durumları ve son hataları,
- sembol durumu ve nedeni, son mum, son adım,
- ham aday → haberden geçen → risk onayı → simüle emir sayıları,
- Binance bağlantı sorunları,
- kill-switch ve risk kilitleri,
- son çalıştırmalar ve olaylar.

## Test sonuçları (Orkestratör)
`python -m pytest -q` → **145 test geçti**. Bunların 14'ü Orkestratör testidir (`tests/test_orchestrator.py`):
- istenen 12 senaryo,
- yapılandırma doğrulama testi,
- tam zincir testi: gerçek Veri motoru + Haber + Strateji + Risk + Yürütme ajanlarıyla `HISTORICAL_REPLAY`. Bu testte S2 adayı risk onayından geçer, simüle emir oluşur ve gerçek engine order book'undan dolar.

Testlerin çoğu Strateji Ajanı yerine bir test double kullanır; bu double'ın dolum kuralları gerçek Strateji kodudur. Tüm girdiler test fixture'ıdır. **Binance'e canlı bağlantı ve canlı emir testi yapılmadı.** Bu ortamdaki canlı çalıştırmada bağlantı kurulamadı; orkestratör bunu `SOURCE_UNAVAILABLE` ve `CONNECTION_*_DOWN` olarak gösterdi ve yeni girişleri durdurdu.

## Ölçeklenme: 50+ sembolde veri hatası (2026-11-28)

Ayrıntı ve ölçümler: `OLCEK_VERI_HATTI_RAPORU.md` ve `OLCEK_YUK_OLCUMLERI/`.

- **Veri ortamı açıkça yazılır** (`config.yaml` → `market_data`): piyasa verisi `MAINNET_PUBLIC` (halka açık, anahtarsız),
  emirler `BINANCE_DEMO`. Adresler ortamla uyuşmazsa uygulama açılmaz. Arayüzde "FARKLI ORTAM" etiketi görünür.
- **Sembol başına veri durumu:** READY · DEGRADED · STALE · SOURCE_UNAVAILABLE · UNSUPPORTED_IN_ENVIRONMENT ·
  INSUFFICIENT_HISTORY. Demo exchangeInfo saatte bir okunur. Demo'da olmayan veya TRADING olmayan sembol
  `UNSUPPORTED_IN_ENVIRONMENT` olur. Okunamazsa durum UNKNOWN gösterilir; sembol desteklenir varsayılmaz.
- **REST:**
  - geçici hata (ağ, 5XX, 429/418) için üst sınırlı üstel bekleme + jitter; `Retry-After` gelirse ona uyulur;
  - 401/403, geçersiz sembol (-1121) ve diğer 4XX için tekrar deneme yapılmaz;
  - aynı sembolün onarım istekleri birleştirilir;
  - kline LIMIT değeri eksik mum sayısına göre seçilir;
  - premiumIndex toplu tek istekle alınır;
  - fundingRate limit 200 ile (500/5dk penceresi);
  - aggTrade REST onarımı kapalı (doldurduğu veri hiçbir özellikte kullanılmıyordu);
  - aynı anda en fazla 8 istek; bekleme süresi ölçülür.
- **WebSocket:**
  - okuyucu ile işleyici arasında sınırlı kuyruk var; dolunca okuyucu bekler, mesaj atılmaz;
  - 24 saatlik yenileme bağlantı başına rastgele zamanda yapılır;
  - tarama grupları sırayla bağlanır;
  - kapanış kodu ve son mesaj zamanı kaydedilir.
- **CPU:**
  - taranan coinin açık 15m kline mesajı hafif yoldan gider;
  - hesap geneli giriş kapıları anlık görüntüde bir kez okunur;
  - motor her mesajda yalnızca ilgili sembolü ilerletir;
  - coin ısınması arasında olay döngüsü serbest bırakılır.
- **Yük değerlendirmesi** (emir yok, anahtar yok):
  - `python -m data_agent.loadtest offline`: yerel, sentetik test verisiyle;
  - `python -m data_agent.loadtest live --duration 120`: gerçek halka açık veriyle, 10/25/50/75/100 sembol.

  Sonuçlar `data/loadtest/` klasörüne yazılır ve **Veri / Ajan Durumu** sayfasında karşılaştırılır.

## Strateji Performansı sayfası (2026-11-28)

**Kartlar**
- Strateji Performansı sayfası, strateji kayıt listesindeki her strateji için bir kart gösterir. Kartlar kodda sabit yazılmaz, kayıt listesinden okunur.
- Her kartın verisi Binance Demo işlem defterinden gelir. Yalnızca uzlaştırılmış ve kapanmış işlemler kullanılır.

**Grup ayrımı**
- Sonuçlar şu dörtlüye göre ayrı gruplanır: strateji, strateji sürümü, piyasa ve parametre parmak izi.
- Sürüm anahtarı = kod sürümü + ayar hash'i. Ayar hash'i mum aralığını, parametreleri ve çalışma saatlerini kapsar.
- Mum aralığı veya parametre değişirse yeni bir grup başlar. Eski grup silinmez; "Ayar grubu" seçicisinden ve filtrelerden görülebilir.
- Yeni işlemlerde piyasa, mum aralığı, parametreler ve kod sürümü giriş anında kaydedilir (`strategy_config`).
- Bu kayıt olmayan eski işlemlerde ayar ancak sürüm anahtarı güncel ayarla eşleşiyorsa gösterilir. Eşleşmiyorsa "kaydedilmemiş" yazılır; ayar uydurulmaz.

**Puan formülleri**

| Puan | Formül |
|---|---|
| İşlem puanı | `R = net_pnl_usdt / risked_amount_usdt`, `clamp(round(50 + 25 × R), 1, 100)`. Bütün stratejilerde aynıdır. |
| Performans skoru | Puanlanabilir kapanmış işlemlerin aritmetik ortalaması. Her işlem eşit ağırlıktadır. |
| Güven skoru | `G = exp(ortalama(ln puan))`, `round(50 + (G − 50) × n/(n+20))`. Kazanma olasılığı **değildir**; örneklem büyüklüğüne göre 50'ye doğru daraltılmış bir geçmiş göstergesidir. |

**20 işlem eşiği**
- 20 puanlanabilir kapanmış işlem birikene kadar skorlar gösterilmez. Yerine gerçek bir sayaç görünür, örneğin "7 / 20 kapanmış işlem · 13 kapanmış işlem daha gerekli".
- Bir veri düzeltmesi sayıyı tekrar 20'nin altına düşürürse sayaç yeniden görünür.

**Sayaca katılmayan işlemler**
- Açık işlemler sayaca katılmaz.
- Risk tutarı hesaplanamayan işlemler (`UNRATED_MISSING_RISK`) ve Binance kaydı eksik işlemler (`UNRATED_INCOMPLETE_RECONCILIATION`) de katılmaz. Bunlar nedenleriyle kartta ayrıca listelenir.
- MANUAL/UNASSIGNED pozisyonlar hiçbir stratejiye puanlanmaz.

**Manuel kapanışlar ve eski işlemler**
- Botun açtığı, senin arayüzden ya da Binance'ten **manuel kapattığın** işlemler kendi stratejisinde sayılır ve puanlanır. Kartta kapanış kaynaklarıyla birlikte ayrıca gösterilir.
- Botun açmadığı (senin açtığın) pozisyonlar ayrı bir "Manuel açılan pozisyonlar" kartında sayılır; net PnL ve K/Z/B gösterilir ama strateji skoru verilmez.
- Sürüm anahtarı işleme yazılmadan önce açılmış eski işlemlerin ayar grubu, işlemin değiştirilemez karar kaydından bulunur. Karar kaydı yoksa "sürüm kaydı yok" grubunda kalır.
- Kart, işlemi olan grubu önce gösterir. Sayfadaki "Tanılama" bölümü defterin son senkronunu, işlem sayılarını ve puanlanamama nedenlerini listeler.

**Filtreler ve sıralama**
- Filtreler: piyasa, sembol, mum aralığı, tarih aralığı, strateji sürümü.
- Sıralama: performans skoru, güven skoru veya net PnL.

**Kapanış kaynakları**
- Değerler: `BOT`, `MEMOBOT_MANUAL` (arayüzden manuel), `BINANCE_MANUAL`, `STOP_LOSS`, `TAKE_PROFIT`, `LIQUIDATION`, `ADL`, `SETTLEMENT`, `DELIVERY`, `UNKNOWN`.
- Binance'in başlattığı kapanışlar artık ayrı kaynak olarak görünür. Önceden hepsi `BINANCE_OTHER` altında toplanıyordu.

## Haberin karara etkisi (2026-11-28)

**Haberin karara giden yolu**
1. Haber alınır. Yayınlanma ve sisteme alınma zamanı kaydedilir.
2. Varlık siciline göre bir coinle ya da genel piyasayla eşleştirilir. Eşleşme ölçütleri: ad, takma ad, `$ETİKET`, belirsiz olmayan ticker. Eşleşmeyen coin UNMAPPED kalır; ona haber bağlanmaz.
3. Şunlar kontrol edilir: kaynak, doğrulama seviyesi, mükerrerlik, bağımsız kaynak sayısı ve olay türü.
   - Doğrulama seviyeleri: resmî, en az 2 bağımsız kaynak, doğrulanmamış, çelişkili.
   - Sendikasyon kopyası bağımsız kaynak sayılmaz.
4. Önem derecesi, yön ve geçerlilik süresi belirlenir. Süre olay türüne göre değişir (aşağıdaki tablo). Süresi dolan haber kararda kullanılmaz.
5. Haber, önerilen yöne göre haber bağlamı puanına çevrilir:

   | Puan | Anlamı |
   |---|---|
   | 100 | Doğrulanmış güçlü destekleyici haber |
   | 75 | Destekleyici haber |
   | 50 | Tarama başarılı, ilgili haber yok |
   | 25 | Önerilen yönle çelişen haber |
   | 0 | Önerilen yöne karşı doğrulanmış kritik olay |

   - "Güçlü" ve "kritik", önem derecesinin HIGH veya CRITICAL olduğu anlamına gelir.
   - Birden fazla haber varsa en olumsuz olanı belirler.
6. Risk ajanı ve orkestratör mevcut haber politikasını (HALTED / LONG_ONLY / SHORT_ONLY) ve risk kurallarını yalnızca **yeni girişlerde** uygular.
   - Haber tek başına AL/SAT sinyali üretmez.
   - Açık pozisyonun stop, hedef ve kapanış yönetimini durdurmaz.
   - Yeni bir otomatik kapatma kuralı eklenmedi.
7. Kararın haber durumu, puana katkısı ve varsa engel gerekçesi karar kaydına dondurularak eklenir.
   - Örnek katkı: haber puanı 75 ise toplam puana katkısı 0,10 × 75 = **7,5 / 10** olur.
   - Sonradan gelen haber geçmiş işlemin açıklamasını ve puanını değiştirmez.

**Sinyal puanı** (tek formül, bütün stratejilerde aynı):

```
signal_score = 0,40 × kurulum + 0,20 × rejim + 0,15 × teyit + 0,15 × giriş kalitesi + 0,10 × haber
```

- Tetik oluşmazsa puan üretilmez.
- Kaynak taranamadıysa `NEWS_SOURCE_UNAVAILABLE`, kaynaklar çelişiyorsa `CONFLICTING_REPORTS` yazılır. İki durumda da haber bileşeni **bilinmiyor** olarak kaydedilir ve nötr (50) sayılmaz.
- Bu durumda puan **kısmidir** ve en fazla 90 olabilir. Eş zamanlı adayları sıralarken bilinen kısım kullanılır; eksik bileşene iyimser değer verilmez.

**Geçerlilik süreleri**
- Süre yayın anından, yayın zamanı yoksa ilk rapor anından başlar.
- Varsayılanlar mühendislik başlangıç değeridir. Haberler sayfasındaki "Haberin karara etkisi" panelinden değiştirilebilir.

| Olay türü | Saat |
|---|---|
| Regülasyon / hukuk | 72 |
| ETF / kurumsal | 48 |
| Listeleme / delist / bakım | 72 |
| Ağ yükseltmesi / kesinti | 24 |
| Hack / iflas / depeg | 72 |
| Token kilidi / yönetişim | 72 |
| Makro | 12 |
| Büyük transfer | 2 |
| Diğer | 6 |

**Örnekler**
1. **Doğrulanmış olumlu haber, LONG sinyali.** Binance resmî duyurusu: "X coin vadeli işlemlerde listeleniyor".
   - Haber resmî kaynaktan doğrulanmış (VERIFIED_OFFICIAL) ve önem derecesi HIGH. Yönü olumlu.
   - LONG için haber puanı 100, toplam puana katkısı **10 / 10**.
   - Strateji tetiklenmeseydi haber tek başına işlem açmazdı.
2. **Doğrulanmış olumsuz haber, SHORT sinyali.** Bir köprüde istismar haberi iki bağımsız kaynakta yer alıyor (CORROBORATED, HIGH). Yönü olumsuz.
   - SHORT için haber puanı 100, katkısı 10 / 10.
   - Aynı haber LONG adayında 0 puan alır ve katkısı 0 / 10 olur. Mevcut haber politikası o coinde LONG'u engelliyorsa engel yeni girişe uygulanır; açık pozisyonun stop ve hedef yönetimi sürer.
3. **Tarama başarılı, ilgili haber yok.** Kaynaklar sorunsuz taranmış, coin için geçerli bir haber yok.
   - Haber puanı 50, katkısı 5 / 10. Kayıtta "tarama başarılı; geçerli ilgili haber yok" yazar.
4. **Kaynak erişilemiyor veya kaynaklar çelişiyor.**
   - RSS kaynakları hata veriyorsa `NEWS_SOURCE_UNAVAILABLE` yazılır.
   - Bir kaynak bir olayı duyurup diğeri yalanlıyorsa `CONFLICTING_REPORTS` yazılır.
   - Her iki durumda haber katkısı **bilinmiyor** olarak kaydedilir. Puan örneğin "KISMİ 62,0 / 90" olarak gösterilir; "haber yok" ya da nötr diye sunulmaz.

## İşlem başı azami teminat (2026-11-28)

**Ayar:** Risk Ajanı → Risk Ayarları → **İşlem başı azami teminat (USDT, 0 = kapalı)**.

**Ne yapar:** Bir işleme bağlanabilecek teminatı sınırlar. Pozisyon büyüklüğü en fazla teminat × kaldıraç olur. Örnek: 200 USDT × 3x = 600 USDT nominal.

**Diğer limitlerle ilişkisi:** Bu limit pozisyonu yalnızca küçültebilir. Risk %, toplam risk veya nominal limitlerinden biri daha küçük bir pozisyon veriyorsa o limit geçerli olur.

**Uygulandığı yer:** Yalnızca yeni girişler. Açık pozisyonlar değişmez.

**Kaldıraç:** Risk Ayarları → **Kaldıraç (x, izole)** alanından 1–20 arasında ayarlanır. Üst sınır `config.yaml` içindeki `risk.max_leverage` değeridir (varsayılan 20).

- Kaldıraç yalnızca yeni girişleri etkiler; açık pozisyonların kaldıracı değişmez.
- Miktar risk yüzdesinden hesaplanır, bu yüzden stopa kadar olan zarar kaldıraçla artmaz. Yüksek kaldıraç daha az teminat bağlar ama tasfiye fiyatını girişe yaklaştırır. Tasfiye tamponu yetmezse giriş reddedilir.
- Binance Demo hesabında sembolün kaldıracı bu değerle aynı olmalıdır. "Demo kaldıraç/marjini otomatik hizala" seçeneği açıksa eşitleme senin onayınla yapılır; kapalıysa uyuşmayan sembolde emir gönderilmez.

## Raporlar ve Strateji Geliştirme (2026-11-29)

Üst menüde **Raporlar** sekmesi. Modül yalnızca mevcut kayıtları okur; strateji, sinyal, emir, risk limiti, kaldıraç veya açık pozisyonları değiştirmez. Veri akışının canlı durumu **Veri / Ajan Durumu** sayfasında kalır (yeniden yapılmadı; tanılama raporu onun arka ucunu kullanır).

- **Günlük Strateji Analizi:** Europe/Istanbul günü. Ertesi gün varsayılan 00:05'te (ayarlanabilir) oluşturulur. Bot kapalıyken kaçırılan günler yeniden açılışta tamamlanır (en fazla 7 gün geriye; modülün ilk çalıştığı günden önceye gitmez). Elle yeniden oluşturma yeni sürüm (v2, v3…) ekler, eskisini silmez. İçerik: sinyaller, seçilmeyen / reddedilen adaylar ve gerekçeleri, koşul geçme oranları, karar anındaki sinyal puanı, haber ve veri durumu, işlemler (fill, komisyon, funding, net, R, puan, stop zaman çizelgesi, 15m mumdan MFE/MAE), 1/7/30/90 günlük pencereler ve örneklem sayıları, etiketler (KORU / GÖZLEMLE / BACKTEST_HİPOTEZİ / RAFA_KALDIRMA_ADAYI / YENİ_STRATEJİ_HİPOTEZİ) ve test planlı hipotezler.
- **Strateji Performans kartları:** açılan / kapanan / reddedilen / açık, puanlanabilir, performans ve güven skoru, net, ort. R, PF, K/Z/B, n/20 ilerleme.
- **Claude için Tanılama Raporu:** dönem, sembol ve hata türü filtresi; Markdown / JSON indir, panoya kopyala. Gizli bilgiler `<REDACTED>`. Hiçbir yere otomatik gönderilmez. Ölçülmemiş 10/25/50/75/100 sembol senaryoları "bu senaryo ölçülmedi" yazar.
- Kayıtlar: `data/reports.db`. İçeriği:
  - raporlar, anonim veri anlık görüntüsü, strateji sürümleri, gönderim geçmişi;
  - ~10 dk'lık telemetri özetleri;
  - dakikalık sayaçlar (süreç başlangıcıyla; yeniden başlatma kesin bilinir);
  - kalıcı veri olayları;
  - 429 / 418 / 5xx olayları ve Retry-After geçmişi;
  - gün sonu açık pozisyon okuması.
  Şema sürümlü, ileri yönlü migration (v2). Yüksek frekanslı telemetri 45 gün saklanır.

### Gmail kurulumu (Memobot tarafı)

1. Google hesabında **2 adımlı doğrulamayı** aç.
2. Google Hesabı › Güvenlik › **Uygulama şifreleri** › yeni şifre (ör. "Memobot") → 16 haneli şifre.
3. Raporlar › Gmail ayarları: gönderen Gmail adresi, alıcı adresi, uygulama şifresi, gönderim saati → **Kaydet** → **Bağlantıyı test et** (e-posta göndermez, yalnızca giriş dener).
4. "e-posta gönderimi açık" ve "rapor hazır olunca otomatik gönder" kutularını işaretle.

Ana Gmail parolası istenmez. Uygulama şifresi `data/report_secrets` altında Binance anahtarlarıyla aynı şifreli depoda (Windows DPAPI veya AES-256-GCM) tutulur, arayüze maskeli döner, loglanmaz. Alternatif: `MEMOBOT_GMAIL_APP_PASSWORD` ortam değişkeni. Ayar değişikliği yalnızca bu bilgisayardan (127.0.0.1) yapılabilir.

Konu: `Memobot Günlük Strateji Raporu | YYYY-AA-GG`. Gövde: raporun tamamı (Markdown metni). `.md` / `.json` ekleri isteğe bağlı. Aynı günün raporu bir kez gönderilir; yeniden göndermek için sayfada açık onay gerekir. Giriş / bağlantı hatası en fazla 3 kez otomatik denenir (5, 15, 30 dk). Gönderim sırasında bağlantı koparsa sonuç **belirsiz** sayılır ve çift gönderim olmasın diye otomatik tekrarlanmaz. İsteğe bağlı kısa Telegram bildirimi: Bildirimler › kategori "report" + Gmail ayarlarında "kısa Telegram bildirimi".

### ChatGPT tarafı (kullanıcının kuracağı; Memobot kurmaz, OpenAI API'si kullanılmaz)

1. ChatGPT'de **Gmail** bağlantısını aç.
2. ChatGPT Work'te **Gmail olayıyla tetiklenen bir görev** oluştur. Filtre: gönderen = Memobot'un gönderen adresi; konu `Memobot Günlük Strateji Raporu |` ile başlar.
3. Göreve aşağıdaki talimatı ekle.
4. Görevin konuşmasını **"Memobot Günlük Strateji Analizi"** inceleme alanı olarak kullan.

Önerilen görev talimatı:

> Bu e-posta Memobot'un günlük strateji raporudur (Binance Demo, gerçek para değil). Raporu oku ve strateji geliştirmeye odaklan: (1) her strateji için etiketi (KORU / GÖZLEMLE / BACKTEST_HİPOTEZİ / RAFA_KALDIRMA_ADAYI / YENİ_STRATEJİ_HİPOTEZİ) gerekçesiyle değerlendir; (2) örneklem sayısı 20'nin altındaysa kesin yargı verme; (3) her öneri için değişiklik, gerekçe, lehte / aleyhte kanıt, yan etki, backtest + walk-forward + out-of-sample planı ve önceden belirlenmiş başarı ölçütü yaz; (4) veri kalitesi sorunlarını ve haber kaynağı erişilemezliğini strateji başarısızlığı sayma; (5) yeni strateji fikirlerini ölçülebilir giriş / çıkış / stop / rejim ile yaz ve kanıtlanmış gibi sunma; (6) kâr vaadinde bulunma.

## Tek tıkla başlatma (Windows)

`MEMOBOT_BASLAT.bat` dosyasına çift tıkla. Sırasıyla şunları yapar:
1. Python'u ve klasörü kontrol eder.
2. Bot zaten çalışıyorsa ikinci kopyayı başlatmaz, sadece komuta merkezini açar.
3. `requirements.txt` değiştiyse gereklilikleri kurar.
4. Testleri çalıştırır. Başarısız olursa sorar; 60 sn içinde cevap verilmezse **başlatmaz**. Ayrıntı: `data/son_test_sonucu.txt`.
5. Botu başlatır ve tarayıcıda komuta merkezini açar. Bot beklenmedik şekilde durursa 30 sn sonra yeniden başlatır; Ctrl+C ile düzgün kapanışta yeniden başlatmaz.

- Testsiz hızlı başlatma: `MEMOBOT_BASLAT.bat hizli`
- Başlatma geçmişi: `data/baslatici.log`
