# MQTP AUD-004 — Kaynak ve gecikme ölçümü (08.12.2026, `mqtp` dalı)

Durum: **ölçüm altyapısı incelendi, laptop ölçümü bekleniyor.** Bu dosyadaki sayılar eski raporlardandır
(`PERFORMANS_RAPORU.md`, `COK_CEKIRDEK_RAPORU.md`, `OLCEK_VERI_HATTI_RAPORU.md`); yeni ölçüm gelince "Referans" bölümü doldurulur.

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

## Referans (laptop ölçümü gelince doldurulacak)
- Makine / RAM / disk: —
- Süreçler (ana + ağ süreci + S11 + backtest işçileri): —
- CPU yükü, WS / işleme gecikmesi p95, GC, REST: —
