# DATA-011 2. dilim — çok çekirdekli veri işleme (Seçenek A, kullanıcı onayı 20.12.2026)

## Neden
Hedef PC 24 saat ölçümü (20.12.2026): ~300 milyon WS mesajı / 25 sa (~3.300/sn ort., ~%90'ı emir defteri
güncellemesi). Okuma (TLS, çerçeve, JSON) zaten ayrı süreçte (`feedproc`); **uygulama** (defter, mum, işlem
toplamı, kalite, paket) + ajanlar TEK ana süreçte. Sonuç: işleme gecikmesi ort 0,65 sn / en çok 24,6 sn,
paket→karar P95 2,5 sn, kapanış→karar P95 5,8 sn; GC tam toplama ~1 sn. 20 çekirdeğin biri tıkalı.

## Hedef mimari
```
            ┌──────────── veri işçisi 0 (çekirdek BTC/ETH) ─────────────┐
 Binance WS │ WS okuma → Engine(semboller) → paket / olay / özet        │──┐
            └────────────────────────────────────────────────────────────┘  │  paketler (bar_closed, backfill)
            ┌──────────── veri işçisi 1..N (taranan coin grupları) ─────┐  │  olaylar (incident, sağlık)
 Binance WS │ WS okuma → Engine(semboller) → paket / olay / özet        │──┤  özet: her 250 ms sembol başına
            └────────────────────────────────────────────────────────────┘  │  mark, quote, defter üstü, sağlık,
                                                                            ▼  bağlantı durumu
   ana süreç: Ayna (EngineMirror, Engine okuma arayüzü) → Orkestratör → Strateji → Risk → Yürütme,
              kullanıcı akışı, haber, arayüz, REST aracısı (tek ağırlık bütçesi), tarayıcı (sembol → işçi ataması)
```
* İşçi = bugünkü `Engine` sınıfının AYNISI, yalnız kendi sembolleri için. Aynı kod REPLAY/backtest'te tek süreçte
  çalışmaya devam eder (backtest ve tekrar oynatma değişmez).
* Ana süreç ham akışı görmez; yalnız hazır paketleri ve küçük özetleri alır.
* REST tek yerden: işçiler REST isteğini ana sürece gönderir (bugünkü ağırlık bütçesi ve 418/429 kuralları aynen).
* Ham kayıt: her işçi kendi dosyasına yazar (`raw/<gün>/w<k>-...`); tekrar oynatma dosyaları birleştirir.

## Değişmeyen kurallar
Hiçbir mesaj atlanmaz / birleştirilmez; sembol içinde sıra korunur · geri basınç (kuyruk dolarsa okuma durur,
düşürme yok) · işçi ölürse sembolleri DOWN sayılır (bugünkü ağ kopması gibi: boşluk onarımı, STALE), işçi geri
alma ile yeniden başlar · yeni yapı ayar anahtarıyla gelir: `performance.data_workers` (0 = bugünkü tek süreç,
varsayılan; hedef PC'de ölçüldükten sonra açılır).

## Kaynak bütçesi (MQTP_DONANIM)
Varsayılan 4 işçi (çekirdek coinler ayrı işçide) + ana süreç + mevcut ağ süreci kalkar (okuma işçiye geçer).
Hisse botu payı korunur. Her işçinin CPU / RSS / GC / gecikmesi sağlık panelinde.

## Adımlar (her biri test + CI; mqtp-data011 dalı)
1. **Sınır**: Engine'in dışarıya verdiği her şey (paket, olay, eylem, durum) envanteri; mesaj şeması; `EngineMirror`
   (bugün `engine.syms[...]` okuyan ~20 yerin ihtiyacı: info, mark, quote, conn_state, health, published, saat).
2. **İşçi süreci**: `feedproc` ile birleşik — kendi WS bağlantıları + Engine + toplu gönderim; REST ana sürece
   vekâlet; spawn (Windows).
3. **Yönlendirme**: sembol → işçi ataması (çekirdek işçi 0; taranan coinler mesaj hızına göre dengeli); tarayıcı
   eklemesi/çıkarması işçiye canlı abone olur (DATA-003 kuralları).
4. **Okuyucular aynaya**: runner, pipeline, scan, strategy policy, metrics_view, health, server/view.
5. **Eşdeğerlik testi (altın test)**: aynı kayıtlı akış tek süreçte ve işçilerle → paketler BİREBİR aynı.
6. **Ölçüm**: işçi başına CPU, RSS, GC, kuyruk, gecikme → /api/health; data001_report'a işçi bölümü.
7. **Hedef PC**: `data_workers: 4` ile 24 saat; kabul: paket→karar P95 < 1 sn, kapanış→karar P95 < 3 sn.
