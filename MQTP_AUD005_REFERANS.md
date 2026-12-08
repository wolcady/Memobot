# MQTP AUD-005 — Referans sabitleme, hata ve teknik borç listesi (08.12.2026, `mqtp` dalı)

## 1. Referans (bundan sonraki her karşılaştırmanın sıfır noktası)
| Ne | Değer |
|---|---|
| Canlı kod | `main` @ `44acdc5` (laptop bunu çalıştırıyor) · MQTP dalı `mqtp` bu commit'ten ayrıldı |
| Ölçüm | `MQTP_AUD004_OLCUM.md` (08.12 20:08, 17 saat açık süreç) |
| Ayarlar | `mqtp_ref/20261208/` : `strategy_settings.json` (sürüm 53), `risk_limits.json`, `entry_guards.json` |
| Koordinatör | `coordinator_policy.json` gelmedi (gelen `policy.py` koddu, repodakiyle aynı) → repo varsayılanı varsayıldı: HOLD_EXISTING |
| Python | 3.12.10 (laptop) → CI ve bulut da 3.12'ye alındı |

**Laptop ayarlarından önemli farklar (repo varsayılanına göre):**
- Risk (BINANCE_DEMO, "Test aşaması v1", 28.11): günlük zarar **%10** (varsayılan 1,5) · toplam ayrılmış risk **%1** (0,5) ·
  en fazla **20** pozisyon (2) · işlem başı teminat **200 USDT**. Not: işlem başı risk %0,25 iken toplam %1 sınırı fiilen en
  fazla ~4 eşzamanlı pozisyona izin verir; 20 pozisyon sınırına ulaşılamaz.
- **Giriş korumaları KAPALI** (`entry_guards.enabled: false`, 06.12 arayüzden). Daha önce "açalım" kararı vardı → teyit edilecek.
- 19 strateji açık (S01–S16, S18, S20, S21), S17/S19 kapalı. Filtreler: S01'de 9 filtre açık (adx, regresyon, roc_atr, aroon,
  cooldown, ema200, retest, rsi bandı, hacim z) → aşırı filtre adayı (RES/VAL'de ölçülecek). S02 5, S06 5, S20 1 filtre.
- Dosyadaki S21 sembol listesi 2 coin, canlı ölçümde 11 coin → yüklenen dosya canlıdan eski olabilir (güncelleme 07.12).

## 2. Bu görevde düzeltilenler
| # | Sorun | Düzeltme | Durum |
|---|---|---|---|
| 1 | Açılışta her sembolde `openInterestHist` HTTP 400 (-1130): başlangıç tam 30 gün önce, Binance reddediyor → **OI geçmişi hiç yüklenmiyordu**; S08 FUNDING_OI her yeniden başlatmada 7 günlük OI'yi sıfırdan bekliyordu | Başlangıç 29 gün önce (`data_agent/runner.py` `OI_HIST_DAYS`) | Kod + test |
| 2 | Demo'da işlem görmeyen coin (BTWUSDT listede yok, EVAAUSDT PENDING_TRADING) taranıyor, akış/CPU/REST harcıyordu | Tarayıcı bu coinleri `ORDER_ENV_*` gerekçesiyle dışarıda bırakır, arayüzde Türkçe görünür. Açık pozisyon varsa yine izlenir; Demo listesi okunamadıysa (UNKNOWN) dışlanmaz. Kapatmak için `scanner.skip_order_env_unsupported: false` | Kod + test |
| 3 | CI Windows 3.15, Linux/bulut 3.13, laptop 3.12.10 | Hepsi **3.12**; Windows işi zorunlu kapı | CI |
| 4 | 3.12'ye geçince CI'da çıkan **gerçek hata**: çok bacaklı (S17/S19) risk rezervasyonunda zaman aşımı olursa, Python 3.12'de geç kalan rezervasyon iptal edilemeyip defterde kalabiliyordu (3.13+ farklı sıraladığı için görünmüyordu) | `execution_agent/group_engine.py`: zaman aşımından sonra başlamamış iş hiç çalışmaz (kilitli bayrak). 3.12'de yerelde önce/sonra doğrulandı | Kod + mevcut test |
| 5 | Windows/3.12'de bir test node çıktısını yanlış kodlamayla okuyordu (3.15'te UTF-8 varsayılan) | Testte `encoding="utf-8"`; üretim kodunda kodlamasız metin `open()` yok (tarandı) | Test |

## 3. İncelenen, kanıt bekleyen
**BTC/ETH risk reddi (`ACCOUNT_STATE_UNKNOWN` + `DATA_NOT_READY`).** Koddan bulunan mekanizma (`risk_agent/manager.py`):
- Özsermaye, açık pozisyonların mark fiyatıyla hesaplanır; **herhangi bir** açık pozisyonun fiyatı 5 sn'den eskiyse
  (`price_max_age_ms: 5000`) özsermaye "bilinmiyor" olur → **tüm yeni girişler** `ACCOUNT_STATE_UNKNOWN` ile reddedilir.
- `DATA_NOT_READY` aynı kararda "taze bid/ask yok" (bookTicker 5 sn'den eski) demek.
- AUD-004'te WS gecikmesi en uzun 16,8 sn, döngü takılması 5,7 sn, GC 1,8 sn → fiyat yaşı 5 sn'yi aşabiliyor.
- **Hipotez:** red, RAM/GC kaynaklı gecikme sıçramalarında oluyor. Sıklığı `tools/aud005_db_report.py` ile `risk.db`'den
  sayılacak (salt okunur). Sıklık yüksekse çözüm iki yönlü: gecikmeyi düşürmek (INFRA-002/005) ve risk tarafında fiyat yaşı
  kuralını açık pozisyon başına ayırmak (DATA-001 / RISK-005; tek bayat coin tüm girişleri durdurmasın). Risk kuralı
  kanıtsız gevşetilmez.

**news.db 1,5 GB.** `config news.retention_days: 21` tanımlı ama **hiçbir kod uygulamıyor** (silme yok) → dosya sınırsız
büyüyor. Hangi tablonun büyüdüğü `aud005_db_report.py` ile ölçülecek; budama + VACUUM (bot kapalıyken) `DATA-006`'da,
kullanıcı onayıyla (veri silme geri alınamaz; önce Google Drive arşivi).

## 4. RAM planı → `INFRA-005`, `INFRA-002` (güncellendi 08.12: hedef masaüstü PC)
- Laptop dönemi hedefi "bot ≤ 1,5 GB" **geçersiz**. Hedef PC bütçesi (`MQTP_DONANIM.md`): Memobot ≤ 12 GB
  (canlı ≤ 4 GB, yerel backtest/ML ≤ 8 GB), hisse botu ≤ 12 GB.
- Kalan iş: iki botun süreçlerini ayrı ölçmek (probe 1.1 python.exe yolu), canlının 4 GB'ı aşmadığını izlemek,
  GC duraklamasını (`gc.freeze` kapsamı) INFRA-002'de düşürmek. Önce taşınma sonrası referans ölçümü.
- Kural: yeni yerel bileşen RAM/CPU/GPU ölçülmeden açılmaz (`MQTP_DONANIM.md` kural 3).

## 5. Teknik borç listesi (AUD-001…004'ten)
| # | Borç | Kaynak | Hedef görev |
|---|---|---|---|
| T1 | `data_agent.minute → strategy_agent.leadlag` modül başı bağımlılık (veri katmanı strateji koduna bağlı) | AUD-001 | DATA-011 (EventBus) |
| T2 | `memobot.tuner ↔ optimizer` karşılıklı import | AUD-001 | RES-001 |
| T3 | `backtest/proof.py` Monte Carlo + Deflated Sharpe kopyaları (SM25/SM31'in eşi) | AUD-002 | VAL-004/005 |
| T4 | 23 istatistik modeli çalışma zamanında kullanılmıyor (yalnız motor + test) | AUD-002 | VOL/REG/PROB fazları |
| T5 | 7 strateji sinyal puanı rejim ailesinde yok (rejim uyumu hep 50) | AUD-003 | ORCH-002 |
| T6 | İki ayrı puan sistemi (sinyal puanı + koordinatör puanı) | AUD-003 | ORCH-001 |
| T7 | LEGACY motor kalıntısı (`strategy_agent/strategies.py`, config s1/s2/s4) SUITE10 temel sınıfıyla bağlı | AUD-003 | ORCH-001 öncesi temizlik |
| T8 | Uçtan uca mum kapanışı → karar gecikmesi ölçülmüyor | AUD-004 | DATA-001/012 |
| T9 | RAM %90, GC 610 ms, döngü tepe %100 (laptop; hedef PC'de yeniden ölçülecek) | AUD-004 | INFRA-005/002 |
| T10 | `strategy.on_news` 93 ms/çağrı; BTC/ETH bookTicker duvar saatinin %17,6'sı | AUD-004 | INFRA-002 |
| T11 | `/api/strategies` 1,1 sn | AUD-004 | INFRA-002 |
| T12 | `news.retention_days` uygulanmıyor | AUD-005 | DATA-006 |
| T13 | Tek bayat fiyat tüm girişleri durduruyor (`ACCOUNT_STATE_UNKNOWN`) — 7 günde 2 red, düşük öncelik | AUD-005 | DATA-001 (BTC/ETH hataları) + RISK-005 |
| T14 | Toplam risk %1 / işlem %0,25 → `max_positions: 20` fiilen 4 | AUD-005 | RISK-005 (kullanıcıyla) |
| T15 | Giriş korumaları kapalı (kullanıcı bilerek kapattı) | AUD-005 | — |
| T16 | Azaltılmış risk bütçesi asgari miktarın altında: 7 günde 186 sinyal emre dönüşemedi | AUD-005 DB | RISK-005 |
| T17 | `news.db contexts` satır başı ~103 KB, günde ~150 MB | AUD-005 DB | DATA-006 / NEWS |
| T18 | Ham veri tek klasörde (52 GB, büyüyor); hedef PC'de sıcak veri ≤ 200 GB SSD → soğuk katman HDD/Drive | DONANIM | DATA-006 |
| T19 | FinBERT yalnız CPU torch; hedef PC'de RTX 3060 Ti kullanılmıyor | DONANIM | NEWS |
| T20 | İki bot aynı makinede: port ve zamanlanmış iş çakışma tablosu yok | DONANIM | INFRA-005 |

## 6. DB raporu sonucu (laptop, 08.12 20:39, son 7 gün, 1.517 risk kararı)
- **`ACCOUNT_STATE_UNKNOWN` nadir:** 7 günde yalnız 2 red, ikisi aynı an (08.12 17:00:06, BTC+ETH, S04). Eksik fiyat
  WLFIUSDT + HYPEUSDT (açık pozisyonlar). Mekanizma doğrulandı ama etkisi küçük → T13 düşük öncelik (DATA-001'de ele alınır).
- **Asıl kısıt risk ayarları ve düşüş modu:**
  - `DRAWDOWN_REDUCED_RISK` 906 / 1.517 (%60): hesap 03.12'den beri çoğunlukla %3 düşüş → azaltılmış riskte.
  - `RISK_BUDGET_BELOW_MIN_QTY` + `EXCHANGE_FILTER_REJECT` 186 red (%12): azaltılmış risk bütçesi borsanın asgari miktarının
    altında kalıyor → sinyal var, emir açılamıyor. → RISK-005 (risk bütçesi / asgari miktar).
  - `TOTAL_RISK_LIMIT` 115 red + 394 küçültme: %1 toplam risk sınırı dolu. → RISK-005.
  - `MARGIN_PER_TRADE_LIMIT` 465 küçültme (200 USDT teminat sınırı).
- **news.db:** 1,53 GB'nin **1,49 GB'ı `contexts`** (14.478 satır, satır başı ~103 KB, 10 günde) → günde ~150 MB.
  21 günlük saklama uygulansa bile ~3 GB'de durur; asıl çözüm bağlam gövdesini küçültmek (her mumda tam haber listesi
  kopyalanıyor olabilir) → DATA-006 + NEWS fazı.
- Kullanıcı teyidi: giriş korumalarını kendisi kapattı; risk ayarları bilinçli ("Test aşaması v1").
