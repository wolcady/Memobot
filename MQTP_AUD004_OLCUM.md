# MQTP AUD-004 — Kaynak ve gecikme ölçümü (08.12.2026, `mqtp` dalı)

Durum: **tamam.** Referans = laptop ölçümü 08.12.2026 20:08 (bot ~17 saattir açık, 2 açık pozisyon, BINANCE_DEMO).
Ham çıktı repoda değil (kullanıcıda: `MQTP_AUD004_OLCUM_20261208_2008.json`).

## Botta zaten ölçülen (TUT)
| Ne | Nerede | Görünür |
|---|---|---|
| Akış başına CPU (µs/mesaj, duvar saati payı), tüketici ve olay döngüsü meşguliyeti %, ağ süreci CPU %, devir gecikmesi p50/p95 | `data_agent/loadmeter.py`, `feedproc.py` | `/api/metrics` `load`; Tanılama raporu "İşlemci yükü" (10 sn / 60 sn / 10 dk) |
| WS olay→işlenme gecikmesi, işleme gecikmesi, döngü gecikmesi, motor saati geriliği | `METRICS`: `ws.delay_event_to_processed`, `ingest.processing_delay`, `loop.lag`, `engine.clock_behind_wall` | `/api/metrics`, `/api/data/pipeline` (ort., p95, en uzun) |
| REST gecikme / kuyruk / havuz bekleme, kullanılan ağırlık, 429/418 | `data_agent/rest.py` | `/api/metrics` `rest` |
| Tam çöp toplama duraklaması, donmuş nesne sayısı | `gc.gen2_pause` | `/api/metrics` |
| Ajan çağrı süresi (her çağrı), zaman aşımı | `orchestrator._call` `duration_ms_wall` | kayıt + zaman aşımında 60 sn bekleme |
| Arayüz API süresi, grafik DB okuma | `api.request_total`, `chart.candles_db_read` | `/api/metrics` |
| Koruma emri gecikmesi | `binance_link/protection_metrics.py` | günlük rapor |
| Yük testi (sentetik, kayıtlı) | `data_agent/loadtest.py` | `/api/data/pipeline` |

## Eksik olan (GELİŞTİR)
| Eksik | Neden gerekli | Ne zaman |
|---|---|---|
| Süreç RAM'i (working set), makine RAM'i | 8 GB laptop; GARCH/HMM/ML yükü buna göre yerel/bulut ayrılacak | **Şimdi:** `tools/aud004_probe.py` (dışarıdan ölçer) · kalıcı panel → `INFRA-005` |
| `data\` disk kullanımı (klasör / .db kırılımı, ~70 GB) | Parquet/DuckDB geçişi ve saklama kararı | **Şimdi:** probe · kalıcı → `DATA-006` |
| Uçtan uca **mum kapanışı → karar** gecikmesi (P95) | DATA kabul kriteri "kapalı mum gecikmesi P95 < 1 sn" bugün tek sayı olarak yok; parçaları (WS gecikmesi, ajan süreleri) ayrı ölçülüyor | `DATA-012` (sağlık paneli) — `DATA-001`'de bu ölçüm eklenmeli |
| Strateji başına / istatistik modeli başına hesap süresi kırılımı | Hangi strateji/model CPU yiyor; INFRA-002 hızlandırma önceliği | `INFRA-002` |
| Backtest / optimizer koşu süresi ve tepe RAM'i | Laptopu çökerten Otomatik Backtest; neyin bulutta koşacağı | `INFRA-001` |
| Ağ bayt sayacı (gelen MB/sn) | 100+ coin abonelik maliyeti | `DATA-003` |

## Eski ölçümlerden bilinenler (referans değil, bağlam)
- 30.11 laptop: 11 sembolde ~2.500 mesaj/sn (çoğu bookTicker); mesaj başına 400–480 µs → kuyruk doldu, ~35 sn gecikme.
  Kök neden (Yürütme Ajanı her mesajda tüm emir geçmişini tarıyordu) düzeltildi: değişiklik yokken 0,2–0,8 µs.
- Sentetik (2 çekirdek): 3000 mesaj/sn'de tüketici %18–22, ağ süreci bir çekirdeğin %8–12'si; devir p95 5–6 ms.
- Canlı mum kapanışı 20 sembol × 10 strateji ≈ 35 ms (sentetik); tam GC duraklaması 180–245 ms (gc.freeze öncesi).
- Motorun ayrı sürece bölünmesi yapılmadı (`engine.syms` 13 modülde 75 noktada okunuyor) → DATA-011 / INFRA-002 adayı.

## Laptopta yapılacak
Bot çalışırken PowerShell'de (script bot klasörünün **dışına** iner; bekçinin `main` güncellemesini bozmaz):
```
cd D:\memobot_tam_2026-11-28_portfoy
Invoke-WebRequest https://raw.githubusercontent.com/wolcady/Memobot/mqtp/tools/aud004_probe.py -OutFile aud004_probe.py
python aud004_probe.py --data tradebot\data
```
Çıkan `MQTP_AUD004_OLCUM_<tarih>.json` dosyasını gönder. Salt okunur: yalnız 127.0.0.1'e GET atar, ayar değiştirmez,
anahtar/token/e-posta alanlarını siler, süreçlerin komut satırını almaz. İdeal: biri sakin, biri yoğun saatte (2 ölçüm).

## Referans (laptop, 08.12.2026 20:08 — süreç 17 saattir açık)
**Makine:** Windows 11, 12 mantıksal çekirdek, **RAM 7,9 GB — %90 dolu, 0,77 GB boş**. Laptop Python **3.12.10**
(CI Windows işi 3.15 ile koşuyor). Veri diski 366 GB, 216 GB boş.

**Süreçler (python):**
| PID | RAM (çalışan / ayrılmış) | CPU (toplam) | Tahmini rol |
|---|---|---|---|
| 18048 | 1,0 GB / **2,06 GB** | 39.716 sn ≈ bir çekirdeğin **%65'i** (17 saat ort.) | Memobot ana süreç (54 iş parçacığı) |
| 2972 | 19 MB / 52 MB | 13.691 sn ≈ %22 | Ağ süreci (feedproc) |
| 20096 | 2 MB / 910 MB | 2.247 sn | Bottan 13 saat önce başlamış — **doğrulanacak** (hisse botu / bekçi?) |
| 22988 | 3 MB / 418 MB | 1.250 sn | Bottan 5 dk sonra başlamış — **doğrulanacak** (S11 servisi?) |
| diğer 7 | < 30 MB | ~0 | yardımcı / bekçi |
- Ana sürecin ayrılmış belleğinin yarısı RAM'de değil (çalışan 1,0 GB < ayrılmış 2,06 GB): **bellek sayfa dosyasına taşıyor**.

**Disk (`data\` 56,7 GB, 6.046 dosya):** `raw\` 51,9 GB (5.910 dosya) · `agent.db` 2,26 GB · **`news.db` 1,53 GB** ·
`orchestrator.db` 373 MB · `testnet_exec.db` 160 MB · `strategy.db` 155 MB · diğerleri < 70 MB.

**Yük ve gecikme (süreç başından beri / son 10 dk):**
| Ölçü | Değer | Yorum |
|---|---|---|
| Mesaj hızı | 3.550–4.000 mesaj/sn | 21 sembol (2 işlem + 19 tarama) + S11 için 100 × 1m kline |
| Olay döngüsü meşguliyeti | ort. %55–65, **tepe %100** | ana çekirdek zaman zaman doluyor |
| Tüketici meşguliyeti | ort. %35–40, tepe %90 | |
| bookTicker maliyeti | BTC/ETH: 120 µs/mesaj, duvar saatinin **%17,6'sı** · tarama: 59 µs, %9,6 | en büyük tek kalem; BTC/ETH mesajı taramadakinin 2 katı pahalı |
| WS olay → işlenme | ort. 460 ms, **p95 713 ms**, en uzun 16,8 sn | |
| İşleme gecikmesi (kuyruk) | ort. 196 ms, p95 276 ms, en uzun 13,5 sn | ingest kuyruğu 1.227 kez doldu (toplam 55 sn bekleme) |
| Döngü gecikmesi (loop lag) | p95 216 ms, **981 kez > 500 ms**, en uzun 5,7 sn | |
| **Tam GC duraklaması** | **ort. 610 ms, p95 870 ms, en uzun 1,8 sn; 573 kez** | 30.11'de 180–245 ms idi → bellek sayfa dosyasına taştığı için 3 kat |
| Ağ süreci devir gecikmesi | p50 8 ms, **p95 211 ms** | sentetik ölçümde p95 5–6 ms idi |
| Eylem kuyruğu bekleme (onarım/REST eylemleri) | ort. 11,4 sn, p95 22,7 sn | `not_before` ertelemesi dahil olabilir — DATA-001'de ayrıştırılacak |
| Strateji `on_news` | **ort. 93 ms, p95 144 ms** (1.301 çağrı) | her haber çağrısı ana döngüyü ~0,1 sn tutuyor |
| Strateji `on_bar` | ort. 8,8 ms, p95 20 ms | strateji başına değerlendirme 0,01–0,3 ms — ucuz |
| Arayüz `/api/strategies` | **ort. 1,14 sn** · strategy-performance 0,61 sn | |
| REST | p95 716 ms, 429/418 yok, ağırlık 10/2400 | |
| Ajan zaman aşımı | 1 (`data.engine.process`, en uzun 2,0 sn) | 60 sn giriş beklemesi tetiklemiş olabilir |

**Canlı ayarlar (laptoptan):** etkin stratejiler S01–S16, S18, S20, S21 (19); **S17 ve S19 kapalı**. Taranan 19 coin.

## AUD-004 sonucu (laptop): darboğaz RAM, sonra ana çekirdek
1. **RAM (en kritik):** 8 GB'nin %90'ı dolu; ana süreç 2 GB, bilinmeyen 2 python süreci 1,3 GB. Bellek sayfa dosyasına
   taşıyor → tam GC 610 ms'ye çıkmış, döngü gecikmesi ve veri gecikmesi (p95 0,7 sn) bundan besleniyor.
   **Sonuç (yalnız laptop için):** GARCH/HMM/ML/Optuna laptopta çalışmaz. **Güncelleme 08.12:** bot hedef masaüstü PC'ye
   (32 GB) taşınacak → yerel/bulut ayrımı `MQTP_DONANIM.md` kural 2'ye göre; RAM azaltma artık birinci iş değil
   (bkz. `MQTP_DONANIM.md` "AUD bulgularının hedef PC'ye göre durumu").
2. **Ana çekirdek:** döngü tepe %100; en büyük kalem BTC/ETH bookTicker (her mesajda yürütme/risk kancaları) ve
   `strategy.on_news` (93 ms/çağrı). → `INFRA-002`, `DATA-011`.
3. **DATA kabul kriteri** "kapalı mum gecikmesi P95 < 1 sn": bugünkü WS p95 0,71 sn, en uzun 16,8 sn → sınırda; GC ve
   döngü duraklamaları giderilmeden güvenilir değil. Uçtan uca mum→karar ölçüsü yok → `DATA-001/DATA-012`.

## AUD-005'e giden bulgular (hata / borç adayları)
- **BTC/ETH son karar RISK_REJECTED: `ACCOUNT_STATE_UNKNOWN` + `DATA_NOT_READY`** (veri READY iken). `DATA_NOT_READY`
  burada "taze bid/ask yok" (`risk_agent/manager.py` quote yaşı) — GC/döngü duraklamasıyla bağlantılı olabilir. Ne sıklıkta
  olduğu `risk.db`'den sayılmalı.
- `openInterestHist` her sembolde başlangıçta **HTTP 400 (-1130 startTime geçersiz)**: `data_agent/runner.py` `now-30 gün`
  sınırı Binance'in kabul ettiği aralığı aşıyor → OI geçmişi hiç yüklenmiyor olabilir (S08 FUNDING_OI etkilenir).
- Tarayıcı demo'da işlem görmeyen coin seçiyor: BTWUSDT (NOT_LISTED), EVAAUSDT (PENDING_TRADING) → boşa veri/CPU.
- `news.db` 1,5 GB (haber için büyük) → saklama politikası `DATA-006`.
- CI Windows Python 3.15, laptop 3.12.10 → CI'ya 3.12 eklenmeli (`INFRA-004`).
- Bilinmeyen 2 python süreci (910 MB + 418 MB) kullanıcıyla doğrulanacak.
