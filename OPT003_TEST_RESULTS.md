# OPT-003.1 test sonuçları

Tarih: 05.12.2026 · Sürüm: memobot 2026-12-05 (OPT-003.1)

Komut (tek tam koşu):

```
python -m pytest -q -p no:cacheprovider --basetemp <scratch>\pt tests
```

| Toplam | Geçti | Başarısız | Atlandı | Süre |
|---|---|---|---|---|
| 746 | 745 | 0 | 1 | 153 s |

Atlanan 1 test, `cryptography` paketi kurulu olmadığı için atlanan isteğe bağlı AES-GCM testidir (test_binance_link.py). OPT-003.1 ile ilgisi yoktur.

Hiçbir test Binance Demo'ya veya Live ortamına emir göndermiyor. Yürütme testleri mock borsa ile yapılıyor.

## Eksikler paketi (05.12.2026 akşam): 17 yeni test

Bu testler yazıldıkları anda burada koşturuldu ve geçti. **Tam takımı bundan sonra kullanıcı kendi makinesinde
koşuyor** (`python -m pytest -q tests`), beklenen toplam 746 + 17 = 763 test.

**Kullanıcının koşusu (05.12.2026):** Kullanıcı tam takımı kendi makinesinde koştu ve sonucu "sadece 1 [geçmedi],
diğerleri okey" olarak bildirdi; yani bir test dışında hepsi geçti. Bunun daha önce de atlanan isteğe bağlı
`cryptography` AES-GCM testi (`test_binance_link.py`) olduğunu düşünüyoruz, ancak **pytest'in son satırı bize
birebir aktarılmadığı için "0 başarısız" burada doğrulanmış sayılmıyor.** Birebir satır geldiğinde bu paragraf
kesinleştirilecek; tahmini bir sayı yazılmadı.

| Dosya | Test | Kapsam | Sonuç |
|---|---|---|---|
| test_opt0031_group_adapter.py (yeni) | 8 | LIVE ortamı emir gönderilmeden reddediliyor; `base_blockers` dolu ise reddediliyor; minQty ve minNotional altı miktar gönderilmeden reddediliyor; miktar aşağı yuvarlanıyor ve `reduceOnly` geçiyor; bilinmeyen POST → `TIMEOUT` (motor mutabık kılıyor); `ABSENT_AFTER_UNKNOWN` → `CANCELED`; bilinmeyen kimlik → `None`, okunamayan durum → `TIMEOUT` (asla "dolum yok"); kapı `multileg.enabled` kapalıyken her grup reddediliyor | 8 geçti |
| test_opt0031_partial_tp_wiring.py (yeni) | 2 | Kısmi TP bir kez gönderiliyor ve yalnızca onaylı dolumla tamamlanmış sayılıyor; yeniden başlatmada var olan kayıt benimseniyor, tekrar gönderilmiyor; varsayılan kapalı | 2 geçti |
| test_opt0031_guards_enforced.py (yeni) | 3 | Kaydedilen gerçek `data/entry_guards.json` geçerli ve açık; açık koruma kural / kapsam / bekleme bazında engelliyor ve `enforced` bildiriyor; kapalı korumanın görünümü blokların yalnızca sayıldığını söylüyor | 3 geçti |
| test_opt0031_multileg_backtest.py (yeni) | 4 | S17 kointegre çifti buluyor ve maliyeti alıyor; **ileriye bakış yok** (40 gelecek bar eklemek geçmiş kararları değiştirmiyor); S19 sonraki mumun açılışında dolduruyor; eksik mumlar asla doldurulmuyor | 4 geçti |
| test_opt003_trailing.py (güncellendi) | 7 | Üç yeni yöntemin seçilebilir ve doğrulanır olması; ortak kuralda aday stopun yalnızca sıkılaşması | 7 geçti |
| test_opt0031_group_engine.py (güncellendi) | 19 | `guard_check` sözleşmesi `(strategy_id, symbols)` oldu | 19 geçti |

**Düzeltilen test hataları (kendi testlerimde):** boolean önceliği hatası (`assert a and b or c`); ileriye bakış
testinde iki koşunun farklı rastgele yol üretmesi (artık uzun seri üretilip kesiliyor); kapalı korumanın
`blocked()` çağrısının her zaman kural bildirdiğini varsaymayan yanlış beklenti (gerçek sözleşme:
`manager.py:790` kapısı). Üretim kodu bu yüzden değiştirilmedi; testler düzeltildi.

## OPT-003.1 ile eklenen testler (97)

| Dosya | Test | Kapsam |
|---|---|---|
| test_opt0031_group_engine.py | 19 | C8'in 16 kabul senaryosu + stop yerleşmezse kurtarma, şema/kapı, sepet miktarları (mock borsa) |
| test_opt0031_s17.py | 14 | MacKinnon p, keşif, ileri doldurma yok, negatif beta / half-life sınırları, FDR, z yalnızca önceki barlardan, giriş modları, hedge, risk boyutu, çıkışlar, grup trailing, puan, grup motoru |
| test_opt0031_models.py | 9 | F dağılımı ve BH FDR referans değerleri, SM22, SM23, SM25, SM27, SM28, SM29, SM30, SM32 |
| test_opt0031_s19.py | 9 | Doğrulama, universe, momentum formülü, kötü veri, sıralama histerezisi, sepet modları, rebalance, maliyet, tam değerlendirme |
| test_opt0031_s18.py | 8 | Varsayılanlar, z referansı, momentum LONG/SHORT, reversal setup/teyit, nötr rejim, tutma süresi, eski mod |
| test_opt0031_entry_safety.py | 8 | Dolmayan girişte koruma yok, başka strateji pozisyonu, hedge modu reddi, stop yuvarlama, mark üstüne düşen stop, minQty/minNotional |
| test_opt0031_cutoff_tf.py | 8 | HTF bar yalnızca son 15m kapanışında, kısmi bar yok, gelecek cutoff reddi |
| test_opt0031_registry.py | 5 | Sayılar registry'den, üç durum alanı, karar modu reddi, REQUIRED model koruması, SM15/SM19 |
| test_opt0031_trail_methods.py | 5 | Chandelier, swing pivot, istatistiksel vol (sahte vol yok), kısmi TP idempotent, maliyet dahil BE |
| test_opt0031_filters.py | 4 | Varsayılan kapalı, HTF yalnızca tamamlanmış bucket, VWAP eğimi/rezidü, retest |
| test_opt0031_lifecycle.py | 3 | Durumlar, mükerrer sinyal, sembol cache |
| test_opt0031_snapshot_fields.py | 2 | Zorunlu alanlar, kanonik hash |
| test_opt0031_stat_shadow.py | 2 | Gölge skor kararı değiştirmiyor, eksik girdi listeleniyor; portföy istatistiği yalnızca gözlem |
| test_opt0031_accounting.py | 1 | net = brüt + komisyon + funding + düzeltme |

## Güncellenen mevcut testler

- test_opt003_statlib.py: sayılar ve ekonomik NOT_EVALUATED; SM27 ACTIVE isteği 400 döndürüyor.
- test_opt003_s17_19.py: v0 parametreleri sabitlendi; S18 eski modu `LEGACY_DAY_OPEN_ATR` ile test ediliyor.
- test_opt003_optfilters.py: NOT_IMPLEMENTED örneği artık likidite filtresi.

## Gerçek veriyle salt okunur denetimler (test değil, ölçüm)

| Denetim | Sonuç |
|---|---|
| A1 koruma gecikmesi | 332 işlem: medyan 4165 ms, P95 4519 ms, max 6117 ms; 25 işlemde gecikme bilinmiyor; 2 PROTECTION_FAILED (WLFIUSDT, XRPUSDT) |
| B2 snapshot | 354 kapalı BOT döngüsünün tamamı doğrulanmış snapshot ile kurtarılabilir (344 eski anahtar hash, 10 kanonik) |
| B4 muhasebe | 404 kapalı döngü (tümü BINANCE_DEMO): eşitlik 404/404 |
| Model gecikmesi (test ekranı) | SM25 58 ms, SM27 67 ms, SM28 83 ms; diğerleri 4 ms altında |

## Kapsanmayanlar

- Gerçek Binance adaptörüyle grup (PAIR/BASKET) yürütmesi: emir yasağı nedeniyle test edilmedi.
- Tek bacaklı 12 adımlı restart kurtarma testi yazılmadı.
- Stop değiştirme güvenliği (A4) OPT-003.1 kapsamında yeniden test edilmedi.
- UI için otomatik test yok.
