# Strateji 11–15 entegrasyon raporu (26.11.2026)

> **Güncelleme (26.11.2026, öğleden sonra): Strateji 11 artık çalışır durumda.** Bölüm 5 eklenen altyapıyı anlatır.
> Bölüm 1'deki "S11 veri ve zamanlama" satırı ilk sürümün durumunu kayıt için korur.

Beş yeni strateji **araştırma / backtest adayı** olarak eklendi. Hiçbiri için kârlılık iddiası yoktur. Beşi de
**varsayılan KAPALI**; her biri Strateji Ajanı kartından ayrı açılır. "Hepsini aktif et" düğmesi yalnızca
Strateji 1–10'u açar. Önceki raporlar (PERFORMANS, TAKIP_STOP, TESTNET_KURULUM) değiştirilmedi.

## 1. Uyumsuzluk raporu (önce okunmalı)

| Konu | Bulgu | Uygulanan karar |
|---|---|---|
| **S11 veri ve zamanlama** *(ilk sürüm — giderildi, bkz. bölüm 5)* | Data Agent yalnızca kapanmış **15 dk** mum üretir (`data_agent/common.py INTERVAL="15m"`). Orchestrator her 15 dk kapanışta sembol başına çalışır; backtest motoru 15 dk adımla ilerler. S11 ise **tüm evren için 1 dk mum**, **10 dk yeniden dengeleme saati** ve kesitsel karar ister. | Sessizce 15 dk'ya uyarlanmadı, sahte veriyle çalışır gösterilmedi. Model çekirdeği yazıldı ve test edildi (`strategy_agent/leadlag.py`). S11 listede görünür, **etkinleştirilemez ve backtest edilemez** (doğrulama reddeder; arayüzde "bu sürümde çalışmaz"). Çalışması için: Data Agent'a 1 dk kline akışı ve geçmiş indirme (ilk 100 sembol, oran sınırı içinde), Orchestrator'a 10 dk zamanlayıcı, backtest motoruna 1 dk adım gerekir. |
| **S12/S13 "mevcut risk tamponu"** | Risk Ajanı'nda yapısal stoplar için ortak bir tampon kuralı **yok** (mevcut stratejiler kendi ATR tamponlarını parametre olarak taşır). | S14/S15'te tanımlanan formül kullanıldı: `max(1 tick, k × ATR14)`. k varsayılan **0,10**; strateji ayarlarında görünür ve değiştirilebilir. Kullanılan k değeri her sinyalin kaydına yazılır. |
| **Tick kuralı** | Stratejiler daha önce tickSize görmüyordu. | Data Agent exchangeInfo (canlı) veya backtest filtrelerinden `tick_size` stratejiye iletiliyor. Tick bilinmiyorsa sinyal üretilmez (`TICK_SIZE_UNKNOWN`); tick varsayılmaz. |
| **Stablecoin/stablecoin filtresi** | Mevcut sembol filtresi (PERPETUAL + TRADING + USDT) ayrı bir stablecoin filtresi içermiyor. | S11 çekirdeği `exclude` listesi alıyor; yeni bir filtre uydurulmadı. |
| **Tarihsel ilk 100 evreni** | Projede geçmiş tarihli ilk 100 sıralaması yok. | Backtest varsayımlarına ve sonuç ekranına **survivorship bias riski** notu eklendi. S11 çekirdeği evreni karar anına kadar bilinen hacimle kurar. |
| **Puanlama** | Koordinatör puanı backtest/PAPER sonucundan üretiliyor. | İkinci bir puanlama kurulmadı. Yeni stratejiler sonuç oluşana kadar **UNRATED**. UNRATED tek sinyale izin verilip verilmeyeceğini mevcut koordinatör politikası (`unrated_single_signal`) belirler. |

## 2. Uygulanan kurallar (özet)

Ortak kurallar:
- Yalnızca kapanmış mumlar kullanılır. 1s/4s mumlar yalnızca eksiksiz 15 dk mumlardan (UTC hizalı) kurulur. Eksik mum gelirse tüm durum sıfırlanır.
- Pivot 3 sol / 3 sağ mumdur ve üç sağ mum kapanmadan teyitli sayılmaz.
- Her yapı (swing, order block, bölge, seviye) bilindiği zaman damgasıyla saklanır ve yalnızca o andan sonra açılan mumlarla test edilir. Geometrisi kayda dondurulur.
- "Gövde ≥ x × ATR" kontrolleri, ilgili mumdan **önce** bilinen ATR ile yapılır. Stop tamponları sinyal kapanışındaki ATR'yi kullanır.
- Stoplar tick'e koruyucu yönde yuvarlanır (LONG aşağı, SHORT yukarı).
- Sabit kâr hedefi yoktur; çıkış ortak takip eden stop ve Risk/Yürütme kurallarıyla yapılır.
- Ters sinyalde otomatik pozisyon çevirme ve aynı yöne ekleme yoktur.
- Zaman dilimleri sabittir; arayüzde seçilemez.

- **S12 Fibonacci (4s):**
  - Trend: EMA50/EMA200 aynı 4s mumlarla hesaplanır.
  - Swing: teyitli pivot low'dan teyitli pivot high'a (SHORT için tersi). Swing, high/low teyit edildiği anda sabitlenir.
  - Fib seviyeleri %38,2 / %50 / %61,8; fırsat alanı %38,2–%61,8.
  - Teyit: alanı test eden, yeşil ve %38,2 üstünde kapanan 4s mum.
  - Swing başlangıcının ötesinde kapanış setup'ı iptal eder. Bir swing en fazla bir sinyal üretir.
- **S13 Order Block (1s + 4s trend):**
  - BOS: son teyitli swing'in ötesinde kapanış; gövde ≥ ATR14 (1s).
  - OB: BOS öncesindeki 1–5 mum içinde ters renkli en yakın mum. Bullish OB = low–open; bearish OB = open–high.
  - OB, BOS mumu kapandıktan sonra aktif olur; bir BOS tek OB üretir.
  - Giriş yalnızca ilk retestte, orta nokta teyidiyle.
  - Bölge 48 mum geçerlidir. Ötesinde kapanış OB'yi geçersiz kılar; 4s trend tersine dönerse kurulum iptal olur.
- **S14 Supply/Demand (4s bölge + 15 dk teyit):**
  - Base: displacement öncesi 1–4 mum; aralık ≤ 1,25 × ATR (base başlangıcında bilinen ATR).
  - Displacement base'ten sonra ≤ 3 mum içinde gelmeli: swing kırılımı, gövde ≥ 0,8 × ATR, kapanış mum aralığının üst/alt %25'inde, base'ten ≥ 1 × ATR uzakta.
  - Seçim deterministiktir: displacement'a en yakın base, sonra en uzun uygun base.
  - Distal/proximal sınırlar spesifikasyondaki gibi. Sembol ve yön başına en fazla 3 bölge tutulur; bölge 30 adet 4s mum geçerlidir; distal sınırın ötesinde 4s kapanış bölgeyi geçersiz kılar.
  - İlk dokunuş teyitsizse bölge tüketilir. Stop tamponu max(1 tick, 0,10 × ATR15dk).
- **S15 Pivot S/R (4s seviye + 15 dk kırılım/retest):**
  - Küme: ≤ 0,25 × ATR mesafede ve ≥ 3 mum aralıkla en az iki teyitli pivot. Bant tamponu max(1 tick, 0,05 × ATR); genişlik ≤ 0,60 × ATR.
  - Ek pivot yeni bir zaman damgalı sürüm oluşturur. Kesişen aynı tip seviyeler o andan itibaren birleşir. Seviye 60 adet 4s mum geçerlidir.
  - Kırılım koşulları: önceki kapanış bandın ötesinde olmamalı; eşik max(1 tick, 0,05 × ATR15); gövde ≥ 0,60 × ATR15; kapanış mum aralığının üst/alt %25'inde.
  - Kırılımda pozisyon açılmaz. İlk retest 8 mum içinde aranır.
  - Karşıt seviye mesafesi < 1,5 × stop mesafesi ise işlem açılmaz; karşıt seviye yoksa "uygulanamadı" olarak kaydedilir.
- **S11 Lead-Lag (çekirdek):**
  - Özellikler: diğer sembollerin 1/5/10 dk getirileri. Hedef: sonraki 10 dk getiri.
  - Eğitim satırlarının etiketi karar anında tamamlanmış olmalı; eğitim ile validasyon arasında 10 dk purge/embargo uygulanır.
  - Model: ridge ağırlıklı Adaptive LASSO. λ yalnızca kronolojik validasyonla seçilir; standardizasyon yalnızca eğitim verisiyle.
  - Yeniden dengeleme 10 dk sınırlarındadır; aynı sınırda tekrar çalışmaz.
  - Kesitsel beşte bir dilimler, işaret ve maliyet filtresi uygulanır.
  - Eksik veri veya yakınsamayan model o sembol için tahmin üretmez.

Karar kaydı:
- Strateji sinyali; zaman dilimi; mum zamanları ve OHLC; pivot/swing/OB/bölge/seviye ayrıntıları; kullanılan tick ve tampon değeri `frozen` alanında saklanır.
- Karar anlık görüntüsüne eklenenler: `trailing_stop_config` (o andaki takip stopu ayarı), `strategy_version` ve `outcome`.
- Risk'in reddettiği sinyaller için de anlık görüntü yazılır (`outcome = RISK_REJECTED`); emir oluşmaz.
- Eski işlemler değiştirilmez.

## 3. UI ve yapılandırma
- **Strateji Ajanı kartları:**
  - 15 strateji listelenir.
  - Yeni kartlarda "araştırma" rozeti ve metodoloji zaman dilimleri görünür (ör. `4h + 15m`).
  - S11 kartında metodoloji `1m + 10 dk` gösterilir; numpy yoksa "bu sürümde çalışmaz" rozeti çıkar ve anahtar kapalı kalır.
- **Strateji ayrıntı sayfası:**
  - Metodoloji zaman dilimleri ve rolleri, sürüm ve kurallar gösterilir.
  - Sabit zaman dilimi seçilemez.
  - Semboller, çalışma saatleri ve stop tamponu (S12/S13) mevcut formdan ayarlanır.
- **Backtest:**
  - Yeni stratejiler tek tek veya birlikte (portföy koşusu) seçilebilir. S11 için: en fazla 14 gün; ilk 100 listesi doğrulanmış olmalı.
  - Sonuçlara yön, 4 kronolojik dilim, tutarlılık ve beklenti (R) tablosu eklendi.
  - Survivorship uyarısı gösterilir.
- **Ayar dosyası:** Eski `strategy_settings.json` aynen yüklenir; yeni stratejiler kapalı başlar. Veritabanı şemasında değişiklik yok, migration gerekmedi.

## 4. Testler
- **`tests/test_new_strategies.py`** (29 test, sentetik ve etiketli fixture'larla). Kapsadıkları:
  - S1–10 sınıf kaynaklarının 26.11 paketindekiyle birebir aynı olduğu (sha256);
  - yeni stratejilerin varsayılan kapalı başladığı, bulk açmanın onları açmadığı;
  - ayarların yeniden başlatmada korunduğu ve eski 10 stratejili dosyanın yüklendiği;
  - 4s mumun yalnızca 16 eksiksiz 15 dk mumdan kurulduğu; pivotun 3 sağ mum şartı;
  - tick yuvarlama;
  - S12: seviyeler, yön, teyit, trend, iptal, tek sinyal ve gelecek verinin geçmiş sinyali değiştirmediği;
  - S13: BOS ve OB sınırları, aktivasyon, ilk retest, geçersizlik, 48 mum sınırı, trend dönüşü;
  - S14: bölge sınırları, aktivasyon, ilk retest tüketimi, trend filtresi, distal kırılım ve süre dolumu; kapanmamış mumun ajan düzeyinde reddi;
  - S15: ikinci pivot şartı, bant, kırılımda pozisyon açılmaması, 8 mum penceresi, ilk retest, karşıt seviye, sürüm ve süre dolumu;
  - S15 uçtan uca ortak backtest motoru: giriş sinyal mumundan sonraki açılış + kayma, yapısal stop, Risk boyutlandırması; yetersiz geçmişte işlem açılmaması;
  - karar kaydında takip stopu ayarı ve Risk reddinde emir oluşmaması.
- **Uyarlanan mevcut testler:** 4 test "10 strateji / hepsi aktif" varsayımına bağlıydı; beklenen sayılar 15'e güncellendi ve 1–10 ile 11–15 ayrı kontrol edildi.
- **`tests/test_s11.py`** (12 test): bkz. bölüm 5.
- **Tüm paket:** 349 geçti, 1 atlandı (26.11.2026, Python 3.12 + numpy 2.5 ile bu ortamda çalıştırıldı).

**Çalıştırılmayan testler / işler:**
- **Gerçek Binance verisiyle backtest:** Bu çalışma ortamının ağ erişimi kapalı olduğu için yapılmadı; dolayısıyla sonuç ve maliyet etkisi raporlanmıyor. Kullanıcı kendi bilgisayarında Backtest Laboratuvarı'ndan çalıştırabilir. Komisyon, kayma ve funding ayarları mevcut formdan alınır, sıfır varsayılmaz.
- **S11'in gerçek Binance akışıyla canlı çalışması:** Bu ortamda ağ olmadığı için doğrulanamadı. 1 dk akış, REST geçmiş/onarım ve WebSocket kodu sahte REST/WS nesneleriyle test edildi. Gerçek bağlantıyı ilk açılışta Strateji 11 ayrıntı sayfasındaki "canlı durum" panelinden izleyin.
- **TESTNET/LIVE uçtan uca:** Yeni stratejiler aynı Orchestrator → Risk → Yürütme yolundan geçer; TESTNET iletimi strateji bağımsızdır. LIVE kilitlidir.

## 5. Strateji 11 için eklenen altyapı

| Parça | Dosya | Ne yapar |
|---|---|---|
| 1 dk evren akışı | `data_agent/minute.py` | Doğrulanmış ilk 100 listesi için 1 dk kline verisi toplar. **Yalnızca S11 aktifken çalışır.** Ayrıntılar aşağıda. 15 dk motoruna, paketlerine ve kayıtlarına dokunmaz. |
| Model çekirdeği | `strategy_agent/leadlag.py` (v0.2.0) | Vektörel panel; ortak Gram matrisi tek seferde hesaplanır; Adaptive LASSO **FISTA** ile çözülür. 100 sembol için tüm modeller bu ortamda yaklaşık 10 sn'de eğitildi; 10 dk karar yaklaşık 30 ms sürdü. Çıktılar saf fonksiyonlardan gelir ve tekrarlanabilir. |
| Saat ve eğitim | `memobot/s11_service.py` | Her 10 dk sınırından **5 dk önce** model, o dakikaya kadarki veriyle **ayrı bir işlemde** (ProcessPool) yenilenir; canlı döngü bloklanmaz. Karar :00/:10/…'da, o dakikanın kapanmış mumlarıyla verilir (en fazla 15 sn beklenir). Ayrıntılar aşağıda. |
| Karar yolu | Strateji Ajanı `on_rebalance` → Orchestrator `on_s11` → Koordinatör → Risk → Yürütme | 15 dk mumlarıyla aynı kayıt biçimi ve aynı adımlar kullanılır: veri kontrolü, T anındaki haber bağlamı, koordinatör puanı/çatışması, Risk onayı, PAPER emir, TESTNET aynası. Ayrıntılar aşağıda. |
| Risk aday kontrolü | `risk_agent/manager.py` | "Aday kapanmış, UTC hizalı bir muma dayanmalı" kuralı **gevşetilmedi**. Yalnızca sahibi S11 olan ve `data_interval = 1m` taşıyan aday, kendi kapanmış 1 dk mumuyla kontrol edilir; diğer tüm stratejiler için 15 dk şartı aynen geçerlidir. |
| Backtest | `backtest/engine.py` (`_S11Backtest`), `memobot/backtest_service.py` | Ayrıntılar aşağıda. |
| Arayüz | `ui/index.html` | S11 ayrıntı sayfasında **canlı durum paneli** (`/api/s11`): akış, geçmiş yükleme, model, maliyet ve son kararlar (iletilen / iletilmeyen ve nedenleri). Backtest sonucunda S11 özeti gösterilir. |

**1 dk evren akışı:**
- Geçmiş: REST `GET /fapi/v1/klines` 1m, sayfalı, ağırlık limit'e göre hesaplanır.
- Canlı: tek WebSocket bağlantısında `<sembol>@kline_1m`; yalnızca `x=true` (kapanmış) mumlar saklanır.
- Eksik dakikalar REST ile onarılır; aynı oran sınırlayıcı (RateGate) kullanılır.
- Binance'in hiç vermediği dakika eksik kalır; dolduran veya uyduran kod yok.

**Saat ve eğitim:**
- Uygulama açılırken geçmiş bir sınır geriye dönük karara bağlanmaz; her sınır yalnızca bir kez karara bağlanır.
- Parametre değişince eski model atılır.

**Karar yolu:**
- **Emir yalnızca S11'in COİNLER listesinde seçili ve canlı verisi olan sembollerde oluşur.** Diğer sıralanan semboller nedeniyle kaydedilir.
- Koordinatör kapalıysa ajan, diğer stratejilerdeki gibi kendi adayını üretir: haber yön kontrolü uygulanır, aynı yöne ekleme yapılmaz.
- Açık pozisyonu olan sembole sinyal verilmez; ters çevirme ve değiştirme yoktur.

**Backtest:**
- 1 dk geçmiş, bugünkü doğrulanmış ilk 100 listesi için indirilir ve `data/minute_cache/` altında önbelleğe alınır.
- Model, canlıdaki gibi her sınırdan 5 dk önce o ana kadarki veriyle yeniden eğitilir (yürüyen pencere, geleceğe bakmaz).
- Karar aynı `on_s11` yolundan geçer.
- Giriş, kararı izleyen ilk 15 dk mumun açılışında ve kaymayla yapılır (ortak dolum modeli; **0–10 dk gecikme**). Bu, 10 dk ufku olan bir strateji için önemli bir sınırlamadır ve sonuçta yazılıdır.
- En fazla 14 gün seçilebilir.

**Bilinen sınırlar ve varsayımlar (S11):**
- **Stop (varsayım):** Tanımda yapısal stop yok, ama Risk boyutlandırması bir stop gerektiriyor. Kullanılan formül: `giriş ∓ max(1 tick, k × σ10dk × fiyat)`; σ10dk = eğitim penceresindeki örtüşmeyen 10 dk getirilerin standart sapması. k varsayılan **2,0** ve ayarlarda değiştirilebilir. ATR(14)×2 değildir. Değeri birlikte belirleyebiliriz.
- **Maliyet tahmini:** Risk ayarlarından alınır: 2 × taker ücreti + giriş kayması + stop kayması (mevcut ayarlarla gidiş-dönüş 17 bps). Değer yoksa işlem açılmaz.
- **Evren:** Bugünkü ilk 100 listesiyle canlıda doğru çalışır. Backtestte geçmiş ilk 100 listesi olmadığı için **survivorship riski** vardır. Ayrı bir stablecoin filtresi yoktur.
- **Yeniden başlatma:** Model kaydedilmez. Açılışta 1 dk geçmiş yüklenir (yaklaşık 2–3 dk, 100 sembol × 2 istek) ve ilk eğitim yapılır; o zamana kadar kararlar `MODEL_NOT_READY` (işlem yok) olur.
- **Yük:** Canlıda ek bir WebSocket bağlantısı açılır (100 akış). Eğitim ayrı işlemde saatte bir yapılır (varsayılan 60 dk).
- **numpy zorunlu:** `requirements.txt` dosyasında var. Kurulu değilse S11 "kullanılamaz" görünür ve açılamaz.

**`tests/test_s11.py` (12 test, sentetik ve etiketli 1 dk veriyle, ağ yok):**
- **1 dk depo:** boşluk, onarım, tekrar, geçersiz değer, kırpma.
- **Ayrıştırma:** WS/REST ayrıştırıcıları yalnızca kapanmış mumu alıyor; ağırlıklar doğru.
- **Akış:** sayfalı geçmiş yükleme, REST onarımı, WS'de yalnızca kapanmış mum.
- **Model:**
  - purge/embargo;
  - öncü özelliği (5 dk gecikme) yalnızca geçmişten öğrenme;
  - gelecek verinin modeli ve tahmini değiştirmemesi;
  - ayrı işlem yolunun aynı sonucu vermesi.
- **Evren:** karar anına göre (as-of) kurulması; stale veya boşluklu sembolün dışlanması.
- **Karar mantığı:**
  - model hazır değil / eski;
  - sıralama, işaret ve maliyet filtresi;
  - pozisyonu olan sembol;
  - tekrar koruması.
- **Servis saati:** eğitim sınırdan 5 dk önce; karar her sınırda bir kez; açılışta geçmiş sınır karara bağlanmaz; kapalıyken akış durur.
- **Uçtan uca (Orchestrator + Koordinatör + Risk + Yürütme, ortak backtest motoru):**
  - işlemler sonraki 15 dk açılışı + kaymayla dolar ve Risk tarafından boyutlanır;
  - aynı girdiyle tekrar koşu aynı işlemleri verir;
  - aynı sınır iki kez işlenmez; seçilmeyen sembolde emir oluşmaz;
  - servis yalnızca seçili ve canlı sembolleri iletir; gerçek ayrı işlemde eğitim çalışır.
- **Backtest doğrulaması:** 14 gün sınırı ve doğrulanmış evren şartı.
