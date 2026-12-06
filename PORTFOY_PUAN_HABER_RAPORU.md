# Portföy · İşlem Defteri · Sinyal Puanı / Strateji Güveni · Haber Merkezi — 28.11.2026

Bu yeni bir rapor dosyasıdır; önceki raporlar değiştirilmedi.

**Doğrulama durumu**
- Test paketi: **455 test geçti, 1 test atlandı.**
- Uygulama başlatıldı ve Komuta Merkezi, Portföy, Haberler ile Strateji sayfaları ekran görüntüsüyle kontrol edildi.
- Bu ortamın proxy'si Binance'i ve haber sitelerini engelliyor (HTTP 403). Bu yüzden şunların hiçbiri gerçek verilerle denenmedi:
  - Binance Demo uzlaştırması,
  - haber kaynakları,
  - Whale Alert.
- Ekranda bu kaynaklar "hata: proxy_connect 403" olarak görünüyor; yani hata gizlenmiyor.
- Defter ve haber mantığı, belgelenmiş API yanıt biçimleriyle hazırlanmış test fixture'larıyla doğrulandı.

**Kapsam kuralları**
- Mainnet'e emir gönderilmez.
- Paper emirleri geri getirilmedi.
- Stratejilerin giriş/çıkış kuralları değişmedi (S01–S10 kaynak hash testi geçiyor).
- Pozisyon limitleri ve emir davranışı değişmedi. Tek davranış değişikliği aşağıdaki **sıralama** değişikliğidir.

---

## 1. Değişen modüller

**Yeni dosyalar**

| Dosya | İçerik |
|---|---|
| `binance_link/ledger.py` | Kalıcı işlem defteri. Fill, income ve emir kayıtlarından işlem döngüleri, PnL, risk, puan ve güven hesaplanır. |
| `memobot/portfolio.py` | Pozisyonlar, işlemler ve Portföy görünümleri. |
| `orchestrator/signal_score.py` | Ortak sinyal puanı. |
| `strategy_agent/suite/regime.py` | Kapanmış 15 dk ve 1 s mumlarından piyasa bağlamı (ADX, ATR, EMA'lar, hacim oranı, taker delta). |
| `newshub/` | Haber Merkezi: `registry` (varlık kaydı), `providers` (sağlayıcı kaydı), `classify` (sınıflandırma), `store` (veritabanı), `keys` (anahtar saklama), `service` (servis). |
| `tests/test_trade_ledger.py` | 10 test. |
| `tests/test_news_hub.py` | 12 test. |

**Değişen dosyalar**

| Dosya | Değişiklik |
|---|---|
| `binance_link/service.py` | Defter oluşturulur. Kullanıcı veri akışı (`ORDER_TRADE_UPDATE`, `ACCOUNT_UPDATE`) deftere işlenir. Yeniden bağlanınca tam REST uzlaştırması yapılır. |
| `binance_link/testnet_exec.py` | Defter senkronu ve 10 sn'lik hafif pozisyon/bakiye okuması eklendi. Giriş anı puanları dondurulur (`entry_scores`). Kapanış emri kimlikleri kaydedilir. |
| `orchestrator/orchestrator.py` | Sinyal puanı ve strateji güveni adaya eklenir. Eşzamanlı adaylar `signal_score` ile sıralanır. |
| `orchestrator/decision_snapshot.py` | Karar kaydına `scores` alanı eklendi. |
| `memobot/decision.py` | Karar açıklaması artık sinyal puanını ve girişteki güveni gösteriyor. |
| `memobot/api.py` | Yeni uç noktalar: `/api/testnet/positions`, `/api/testnet/trades`, `/api/portfolio`, `/api/news/*`. Strateji kartlarına güven bilgisi eklendi. |
| `strategy_agent/suite/agent.py` | Değerlendirme kaydına `market_context` eklendi. |
| `news_agent/runner.py` | Çekilen beslemeler Haber Merkezi'ne de aktarılır; aynı URL ikinci kez istenmez. |
| `notify/messages.py` | "Kritik doğrulanmış haber" kategorisi eklendi. |
| `data_agent/main.py` | Bağlantılar ve etkin coin listesi döngüsü. |
| `ui/index.html` | Yeni Portföy ve Haberler sayfaları. Komuta pozisyon paneli ve işlem listesi yenilendi. Karar açıklaması ve strateji kartları güncellendi. |

## 2. Veritabanı

**`data/trade_ledger.db`**
- Migration'lar yalnızca ileri yönlüdür (`schema_version` 1→3). Açılışta hiçbir veri silinmez.
- Tablolar:
  - `fills`: anahtar (env, symbol, trade_id); `orderId`, yan, positionSide, fiyat, miktar, realizedPnl, komisyon ve komisyon varlığı, zaman, kaynak (STREAM/REST), ham kayıt.
  - `income`: anahtar (env, incomeType, tranId); symbol, varlık, tutar, tradeId, zaman, ham kayıt.
  - `orders`: clientOrderId ve type/origType (kapanış kaynağını belirlemek için).
  - `cycles`: işlem döngüsü. Alanları:
    - `trade_cycle_id`, köken (`BOT` veya `MANUAL_UNASSIGNED`), strateji ve sürüm;
    - açılış/kapanış zamanı, kapanış kaynağı ve nedeni, kısmi kapanışlar;
    - brüt PnL, funding, işaretli komisyon, net PnL;
    - riske edilen tutar, R, puan, WIN/LOSS/BREAKEVEN;
    - uzlaştırma durumu ve eksikler.
  - `entry_snapshots`: **bir kez yazılır, sonra değişmez.** İçeriği: ilk stop ve kaynağı, planlanan miktar, sinyal puanı ve bileşenleri, strateji güveni, n ve sürüm, haber özeti, karar kaydı referansı.
  - `rates`: BNB vb. komisyon kuru; kaynağı ve dakikası kaydedilir.
  - `account_snapshots`: özsermaye eğrisi için 5 dakikada bir.
  - `cursors`, `sync_log`.
- Tekrar önleme: Binance kimlikleri birincil anahtardır. Bu yüzden akıştan ve REST'ten gelen aynı fill bir kez işlenir; yeniden senkron güvenlidir.
- Income kayıtları düzenli çekilip burada saklanır. Binance'in yaklaşık 3 aylık saklama süresine güvenilmez.

**`data/news_hub.db`**
- Tablolar: `items`, `item_assets` (eşleşme nedeniyle), `events`, `event_assets`, `transfers` (anahtar: ağ + tx hash), `transfer_assets`, `provider_state`, `alerts` (her kritik haber için tek uyarı).

## 3. Binance PnL / funding / komisyon uzlaştırması

- **Kaynaklar:**
  - `GET /fapi/v1/userTrades`: sembol başına, ≤7 günlük pencereler;
  - `GET /fapi/v1/income`: zamana göre sayfalı;
  - `GET /fapi/v1/order`: kapanış kaynağı için;
  - `/fapi/v3/positionRisk`, `/fapi/v1/accountConfig` (hedge/one-way), `/fapi/v3/account`;
  - kullanıcı veri akışı. Bağlantı koptuktan sonra kaçan kayıtlar REST'ten alınır.
- **Çift sayım yapılmaz:**
  - Gerçekleşen PnL ve komisyon **yalnızca dolumlardan** alınır.
  - income'daki `REALIZED_PNL` ve `COMMISSION` satırları yalnızca çapraz kontrol içindir. Fark çıkarsa `REALIZED_PNL_MISMATCH` olarak işaretlenir; toplama eklenmez.
  - Funding **yalnızca** `FUNDING_FEE` satırlarından gelir.
  - TRANSFER, yatırma ve çekme hareketleri işlem PnL'ine hiç katılmaz; Portföy'de ayrıca gösterilir.
- **Net PnL:** `net_pnl_usdt = realized_pnl + funding_net + signed_commission`. Ödenen komisyon negatif nakit akışıdır.
- **Başka varlıkla ödenen komisyon:** Dolum dakikasındaki aynı ortamın `<VARLIK>USDT` 1 dakikalık mum kapanışıyla çevrilir ve kaynağı kaydedilir. Kur bulunamazsa uzlaştırma `INCOMPLETE` olur ve işlem puanlanmaz (`UNRATED_INCOMPLETE_RECONCILIATION`).
- **İşlem döngüsü:**
  - (sembol, positionSide) başına pozisyon fill fill yeniden oynatılır.
  - Kısmi kapanışlar aynı döngüde birikir.
  - Pozisyon sıfırlanınca döngü kapanır; yeniden açılırsa yeni `trade_cycle_id` oluşur.
  - One-way modda tek fill pozisyonu tersine çevirirse fill bölünür: PnL kapanan tarafa yazılır, komisyon oranla paylaştırılır.
  - Hedge modda iki taraf ayrı döngüdür.
  - Bot tarafından açılmayan pozisyon `MANUAL/UNASSIGNED` olarak kaydedilir; strateji uydurulmaz.
- **Kapanış kaynağı (kapatan emre göre):**

  | Kaynak | Nasıl anlaşılır |
  |---|---|
  | Memobot'un `mbx` kapatma emri | `BOT`, ya da arayüzden kapatıldıysa `MEMOBOT_MANUAL` |
  | Stop emri (`mbs` / STOP_MARKET) | `STOP_LOSS` |
  | Hedef emri (`mbt` / TAKE_PROFIT) | `TAKE_PROFIT` |
  | `autoclose-` / `adl_autoclose` / `settlement_autoclose` | `BINANCE_OTHER` (tasfiye / ADL / uzlaşma) |
  | Memobot dışı istemci kimliği | `BINANCE_MANUAL` (Binance web/uygulama ya da başka bir API anahtarı) |
  | Emir bilgisi okunamadı | `UNKNOWN`, nedeniyle birlikte |

- **Riske edilen para:** `abs(gerçek ortalama giriş − ilk stop) × dolum miktarı × doğrulanmış çarpan`.
  - Çarpan exchangeInfo'dan doğrulanır. USDⓈ-M doğrusal perpetual'da miktar baz varlık cinsindendir, bu yüzden çarpan 1'dir. Doğrulanamazsa çarpan yok sayılır ve risk hesaplanmaz.
  - Marjin ayrı gösterilir; risk yerine kullanılmaz.
  - İlk stop veya miktar yoksa durum `UNRATED_MISSING_RISK` olur ve nedeni yazılır.
- **İşlem puanı:**
  - `R = net/risk`
  - `realized_trade_score = clamp(1, 100, round(50 + 25·R))`, tüm stratejilerde aynı katsayıyla.
  - Ham R, net PnL, risk tutarı ve `100·R` de saklanır.

## 4. Sinyal puanı ve strateji güveni

**Sinyal puanı**

`signal_score = 0,40·kurulum + 0,20·rejim + 0,15·bağımsız teyit + 0,15·giriş kalitesi + 0,10·haber`

Her bileşen 0–100 arasıdır (ölçek: 100 / 75 / 50 / 25 / 0).

- **Kurulum:** Tetik yoksa puan üretilmez. Tetik varsa `60 + 40 × geçen ikincil / toplam ikincil`.
  - **Sonuç:** Mevcut 16 stratejinin hiçbiri bloklamayan (ikincil) koşul raporlamıyor. Tüm koşullar tetiğin parçası. Bu yüzden şu an tüm kurulumlar **60** alır ve gerekçede "ikincil teyit yok" yazar. Puan uydurulmadı.
- **Rejim:** 15 dk ADX(14) ve EMA50/EMA200 yönü kullanılır. Stratejiler aileye ayrılır:
  - Trend: S01–S04, S07, S12–S16;
  - Dönüş: S05, S08–S10;
  - Nötr: S06, S11.
- **Bağımsız teyit:** hacim / medyan(20), taker delta yönü, 1 s EMA50/200 trendi, aynı mumda başka stratejilerin yönü.
- **Giriş kalitesi:** stop mesafesinin ATR'ye oranı ve fiyatın EMA20'den ATR cinsinden uzaklaşması.
- **Haber:** Yalnızca **doğrulanmış** haber yön etkisi yapar. Olumlu haber LONG'u, olumsuz haber SHORT'u destekler.
  - Kaynak çalışmıyorsa `NEWS_SOURCE_UNAVAILABLE` işaretlenir ve bileşen 50 (nötr) olur. Bu durum "haber yok" diye gösterilmez.
- **Çift sayım önlenir:** Bir stratejinin tetiğinde zaten olan ölçüt bu bileşenlerden çıkarılır ve kayıtta listelenir:
  - S02/S03 → EMA trendi;
  - S05 → ADX;
  - S07 → hacim;
  - S10 → delta;
  - S12/S13/S14/S16 → HTF trendi.
- **Davranış değişikliği (bilinçli):**
  - Orkestratör, eşzamanlı adayları artık koordinatör kalite puanına göre değil `signal_score`a göre sıralıyor.
  - Bekleyen sinyaller listesi de aynı puanla sıralanıyor.
  - Puan Risk ve Haber engellerini aşamaz; emir içeriğini değiştirmez.
  - **Uyumsuzluk notu:** Strateji Koordinatörü, aynı sembolde çakışan stratejiler arasında hâlâ kendi backtest kalite puanıyla seçim yapıyor. Bu ayrı ve mevcut bir kural; değiştirilmedi.

**Strateji güveni**

- `G = exp(ortalama(ln skor))`
- `güven = round(50 + (G − 50) × n/(n+20))`
- Hesaba yalnızca aynı strateji ve **aynı sürümün** uzlaştırılmış, puanlanmış, kapanmış işlemleri girer. Sürüm = kod sürümü + ayar hash'i.
- n=0 ise `UNRATED` gösterilir.
- Sınıflar:

  | Koşul | Sınıf |
  |---|---|
  | n < 20 | YETERSİZ ÖRNEKLEM |
  | n ≥ 20, net > 0, ortalama R > 0, PF > 1 | GEÇMİŞTE KÂRLI |
  | n ≥ 20, net < 0, ortalama R < 0, PF < 1 | GEÇMİŞTE ZARARLI |
  | diğer | KARMA/NET DEĞİL |

  Sınıf hem tüm zamanlar hem seçili dönem için gösterilir.
- Kazanma olasılığı değildir.
- Girişteki değer giriş kaydına yazılır; sonradan kapanan işlemler eski kayıtları değiştirmez.
- Strateji kartlarındaki "UNRATED" alanı artık bu değeri gösteriyor.

## 5. Haber sağlayıcıları — gerçekte hangisi etkin

Bu ortamda **hiçbir sağlayıcıya erişilemedi** (proxy 403); UI hepsini "hata" olarak gösteriyor. Sizin bilgisayarınızda beklenen durum:

| Sağlayıcı | Anahtar | Durum / not |
|---|---|---|
| Binance resmî duyuruları | Gerekmez | Haber ajanının mevcut sayfa ayrıştırıcısı. Resmî bir API değildir. |
| Binance Newsroom (`/en/press`) | Gerekmez | Sayfa yapısı doğrulanamadı. Bağlantı çıkarılamazsa `PARSER_ERROR` gösterir. |
| CoinDesk RSS, Cointelegraph RSS | Gerekmez | Haber ajanının çekimi kullanılır. |
| SEC basın, Fed para politikası | Gerekmez | Resmî kaynaklar. Piyasa geneli olaylar için. |
| BTC (Bitcoin Core), ETH (EF Blog) resmî kaynakları | Gerekmez | Diğer coinler için resmî kaynak tanımlı değil. |
| CryptoPanic | **Gerekli** (`CRYPTOPANIC_API_KEY`) | Ücretli plan. Dokümantasyon sayfası buradan okunamadı; varsayılan uç nokta `…/api/developer/v2/posts/` ayarlardan değiştirilebilir. |
| Whale Alert `/status` (desteklenen zincirler) | Gerekmez | Kapsam hesabında kullanılır. |
| Whale Alert canlı uyarılar (WebSocket) | **Gerekli** (`WHALE_ALERT_API_KEY`) | Alerts API planı gerekir. |

- Anahtarlar Haberler sayfasından girilir.
- Telegram token'ı ve Binance anahtarlarıyla aynı şifreli depoda (DPAPI veya AES-GCM) ya da ortam değişkeninde saklanır.
- Arayüzde ve API yanıtlarında yalnızca maskeli görünür; hata metinlerinden de temizlenir.

## 6. Etkin coin kapsamı

- **Etkin liste:** çekirdek semboller + stratejilerin seçtiği coinler + tarayıcı açıksa Top-100 + Binance Demo'daki açık pozisyonlar.
- Liste her 60 saniyede yenilenir; haber kapsamı kendiliğinden güncellenir.
- **Bu çalıştırmada** etkin liste yalnızca BTCUSDT ve ETHUSDT idi:
  - hiçbir strateji ek coin seçmemişti;
  - Top-100 listesi proxy yüzünden çekilemedi.
- İkisinin durumu: varlık eşleşti; resmî kaynak tanımlı ama henüz kontrol edilemedi; CryptoPanic API anahtarı bekliyor; zincir üstü takip henüz kontrol edilemedi.
- **Varlık kaydı:** 68 baz varlık için kanonik kimlik, ad ve takma ad içeren elle bakımlı bir varsayılan kayıt var.
  - Bu kayıt buradan doğrulanmadı.
  - Hiçbir kontrat adresi eklenmedi (doğrulanamadı).
  - `data/asset_registry.json` dosyasından düzeltilebilir.
- Kayıtta olmayan coin `UNMAPPED` olur; ona haber atanmaz.
- Sıradan kelimeye benzeyen ya da başka projelerde de kullanılan ticker'lar (NEAR, ONE, OP, LINK…) tek başına yeterli değildir. Proje adı, `$ETİKET` ya da sağlayıcının kendi varlık etiketi gerekir.
- BTC ve ETH dışındaki her coin için resmî kaynak durumu `NO_OFFICIAL_SOURCE`'dur.
- Zincir üstü kapsam her coin için Whale Alert'in `/status` sembol listesine göre hesaplanır: `SUPPORTED`, `UNSUPPORTED_ASSET`, `API_KEY_REQUIRED` ya da `NOT_YET_CHECKED`.
- **Sınıflandırma ve doğrulama:**
  - 9 olay türü kural tablosuyla belirlenir.
  - Doğrulama seviyeleri:
    - resmî kaynak → `VERIFIED_OFFICIAL`;
    - en az iki bağımsız yayıncı → `CORROBORATED` (aynı başlığın sendikasyon kopyaları tek sayılır);
    - yalanlama içeren rapor → `CONFLICTING_REPORTS`;
    - tek kaynak → `UNVERIFIED`.
  - LONG ve SHORT için etki ayrı gösterilir.
  - Piyasa geneli türler (regülasyon, ETF, makro, borsa, hack), adı geçen belirli bir coin yoksa tüm coinlerin akışında görünür. Coine özel haber yalnızca o coinde görünür.
  - Türkçe özet şablonla üretilir (makine çevirisi değildir); orijinal başlık tırnak içinde verilir.
- **Transferler:**
  - ağ + hash ile tekilleştirilir;
  - etiketsiz adres "etiketsiz" olarak gösterilir;
  - Whale Alert'in yaptığı etiketler `PROVIDER_ATTRIBUTED` olarak işaretlenir;
  - gönderen ve alıcı aynıysa iç transfer sayılır;
  - "AL/SAT sinyali değildir" notu eklenir.
- **Telegram:** Yüksek önemli ve doğrulanmış haberler için her olaya tek bildirim gider. Hem Haberler sayfasında hem Bildirimler'de kapatılabilir.

## 7. Ana ekran ve Portföy

**Komuta Merkezi → Pozisyonlar**
- Yalnızca Binance Demo'da gerçekten açık olan pozisyonlar listelenir.
- Gösterilenler: sembol, yön (ve hedge tarafı), miktar, strateji ya da `MANUAL/UNASSIGNED`, gerçekleşen ortalama giriş, mark fiyatı, gerçekleşmemiş PnL, doğrulanmış stop, TP, ayrı kullanılan marjin.
- Son Binance eşitleme zamanı ve TESTNET/DEMO etiketi görünür.
- Altında, defterden son işlemler kapanış kaynağıyla birlikte listelenir.
- Kapatma düğmesi ve takip stopu paneli eskisi gibi çalışır. Kapanış ancak Binance dolumu doğrulandıktan sonra kesinleşir.

**Portföy**
- Kartlar:
  - özsermaye, cüzdan ve kullanılabilir bakiye (güncelleme zamanıyla);
  - açık pozisyonlar ve gerçekleşmemiş PnL;
  - bugün / bu hafta / bu ay / tüm zamanlar gerçekleşmiş net PnL, K/Z/B sayılarıyla;
  - brüt PnL, funding ve komisyon;
  - risk başına ortalama sonuç (R);
  - bugünkü işlem sayısı;
  - PnL dışı hesap hareketleri.
- Grafikler: kümülatif gerçekleşmiş PnL ve özsermaye; günlük PnL ve işlem sayısı.
- Strateji tablosu: güven, n, iki sınıf (tüm zamanlar ve seçili dönem), net PnL, ortalama R, PF.
- İşlem tablosu: brüt, funding, komisyon, net, risk, R, puan ve girişteki sinyal/güven.
- Filtreler: tarih, sembol, strateji, yön, kapanış kaynağı, kapanış nedeni.
- Kartlara, grafik noktalarına ve strateji satırlarına tıklayınca dayanak işlemler açılır.
- Paper verisi yoktur.

## 8. Bilinen sınırlar

- Uygulama gerçek Binance Demo, haber ya da Whale Alert verisiyle bu ortamda denenmedi (proxy 403). Testlerin tamamı fixture'larla yapıldı.
- Defter kurulmadan önce açılmış pozisyonların açılış zamanı ve giriş fiyatı bilinmiyorsa uydurulmaz. Bu işlemler `ENTRY_BEFORE_LEDGER` olarak işaretlenir ve puanlanmaz.
- Funding, döngü açıkken o sembole ait `FUNDING_FEE` kayıtlarıdır. Hedge modda iki taraf aynı anda açıksa funding hangi tarafa ait ayrılamaz; bu durumda `FUNDING_AMBIGUOUS_HEDGE` işaretlenir ve işlem puanlanmaz.
- Komisyon kuru Binance Demo'nun kendi mumundan alınır; gerçek piyasa kuru değildir.
- Haber sınıflandırması anahtar kelime kurallarına dayanır; ince anlamları kaçırabilir. Türkçe özet şablon tabanlıdır.
- Kârlılık iddiası yoktur. Sinyal puanı ve strateji güveni olasılık değildir; ağırlıklar ve eşikler kanıtlanmış optimum değildir.
