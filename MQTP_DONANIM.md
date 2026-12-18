# MQTP — Hedef donanım ve kaynak bütçesi (her görevde geçerli)

Kaynak: kullanıcı, 08.12.2026; donanım 09.12.2026'da güncellendi; **18.12.2026: PC kuruldu, gerçekleşen değerler aşağıda** (kaynak: kullanıcının devir özeti MQTP_YENI_PC_DONANIM_DEVIR_2026-12-18, OCCT/HWiNFO ve PowerShell çıktıları). Memobot ve hisse botu (MemoBot-Hisse, BIST; o da quant oluyor) **aynı makinede**
birlikte çalışacak. Her tasarım kararı bu makineye ve bu paylaşıma göre verilir.

## Hedef makine (evdeki masaüstü PC; 18.12.2026'da kuruldu)
| Parça | Değer |
|---|---|
| İşlemci | Intel Core i7-14700F — 20 çekirdek / 28 iş parçacığı (8 P + 12 E), 5,4 GHz'e kadar, 65 W TDP. BIOS **F18**. OCCT 20 dk 0 hata, en sıcak çekirdek ~79 °C, paket tepe ~225 W (kart güç sınırı açık). 7/24 sessizlik için Intel varsayılan güç profili / PL1 sınırı önerilir (zorunlu değil; botlar tüm çekirdekleri yüklemez) |
| Soğutucu | Scythe Mugen 6 Dual Fan Black Edition (planlanan Peerless Assassin yerine) |
| Anakart | Gigabyte B760 Gaming X AX — LGA 1700, DDR5, ATX, Wi-Fi 6E, 2.5GbE |
| RAM | 32 GB DDR5 — 2×16 GB Kingston Fury Beast KF560C40-16 — **XMP açık, 6000 MT/s 40-40-40-80, 1,35 V**; OCCT bellek 30 dk 0 hata |
| Ekran kartı | NVIDIA RTX 3060 Ti, 8 GB **GDDR6X** (19 Gbps, NVIDIA raporu; aygıt 10DE 24C9), CUDA. OCCT 3D 10 dk + VRAM 10 dk 0 hata, yükte ~80-82 °C. Yeni sürücü/CUDA sürümü henüz kaydedilmedi (`nvidia-smi`) |
| Disk (18.12 gerçekleşen) | **C:** MLD M300 NVMe 500 GB (Windows + **Memobot**) · **F:** Kingston A400 SATA SSD 240 GB (**hisse botu**) · **G:** WD20EZRX 2 TB HDD (WD Green; arşiv) · **H:** WD Elements 1 TB USB (yedek). Hepsi temiz/boş, Healthy. Rolleri 'Disk rolleri' bölümünde |
| İşletim sistemi | **Yalnız Windows 11 Pro** (temiz kurulum yapılacak), Python 3.12. Linux/Ubuntu'ya geçiş **planlanmıyor** (kullanıcı, 12.12.2026). Linux yalnız GitHub bulut işlerinde var (bulut backtest/optimizasyon `ubuntu-latest`). 18.12: temiz kurulum yapıldı; sürücüler ve güncellemeler tamam, sorunlu aygıt yok. Build/edition henüz kaydedilmedi. |
| Güç / kasa | MSI MAG A750GL PCIE5 750 W 80+ Gold, tam modüler (ATX 3.0) · Antec NX416L beyaz ATX orta kule, file (2×160 mm + 1×120 mm ARGB fan). 7/24 açık, sessiz olmalı. |
| Ağ | Ev bağlantısı; uzaktan erişim Tailscale (iPhone + iş laptopu) |
| Kullanım | Kullanıcının **günlük kullandığı PC** (oyun Xbox'ta; Ableton ara sıra). Botlar ön plandaki kullanımı boğmamalı. |

**`mqtp` dalı doğrudan bu hedef makineye göre geliştirilir** (kullanıcı kararı, 08.12.2026). Canlı bot taşınana kadar
laptopta (Ryzen 5 4600H, 8 GB, %90 RAM) `main`'den çalışır; taşınana kadar `mqtp` -> `main` birleştirmesi yapılmaz
(yalnız acil düzeltmeler `main`'e). Laptop sınırları yalnız `main`'e giden acil düzeltmeler için geçerlidir.

## Kaynak bütçesi (iki bot + günlük kullanım)
| Kaynak | Windows + günlük kullanım | Memobot (kripto) | Hisse botu | Pay |
|---|---|---|---|---|
| RAM (32 GB) | 5 GB (kullanıcı: günlük kullanım bunu bile doldurmuyor) | **≤ 12 GB** (canlı ≤ 4 GB, yerel backtest/ML ≤ 8 GB) | ≤ 12 GB | 3 GB boş |
| İşlemci (28 iş parçacığı: 8 P + 12 E) | 2 | canlı: ana döngü 1 + ağ süreci 1 (P çekirdeğinde kalmalı) · ağır iş: şimdilik en çok 4 işçi (taşınınca ölçüp 6'ya çıkarma adayı) | aynı | ≥ 12 iş parçacığı boş |
| GPU (8 GB VRAM) | oyun/ekran | ≤ 3 GB (FinBERT vb. çıkarım, küçük model eğitimi) | ≤ 3 GB | 2 GB |
| Disk | C: Windows | ≤ 200 GB sıcak veri (C: NVMe) | ≤ 150 GB (F: SATA SSD) | geri kalanı; yeniden indirilebilir arşiv WD Green'e, yeri doldurulamaz verinin yedeği harici diske + Drive'a |

## Kurallar
1. **Canlı yol önce gelir.** Canlı veri → karar → emir zinciri hiçbir yerel ağır işle yarışmaz: ağır işler ayrı süreçte,
   düşük öncelikte (Windows `BELOW_NORMAL`), işçi sayısı sınırlı (`backtest_workers ≤ 4`).
2. **Yerel mi bulut mu?** Yerelde koşar: bütçeye sığan, ≲ 30 dk süren işler (tek strateji backtest, küçük Optuna,
   GARCH/HMM fit, LightGBM, FinBERT çıkarımı, GPU'da küçük model). Bulutta (GitHub Actions, ücretsiz) koşar: çok
   saatlik/çok kombinasyonlu taramalar, uzun walk-forward, büyük Monte Carlo, günlük optimizasyon döngüsü.
   Gereksiz bulut işi yok; ama yerel işler canlı yolu darboğaza sokuyorsa buluta gider.
3. **Ölçmeden açma:** Yeni yerel bileşen RAM/CPU/GPU ölçülmeden açılmaz (`tools/aud004_probe.py`); bütçeyi aşan bileşen
   ya küçültülür ya buluta taşınır.
4. **GPU isteğe bağlı:** CUDA varsa kullanılır, yoksa CPU'ya düşer (CI ve bulut GPU'suz). Kod GPU'ya bağımlı olmaz.
5. **İki bot aynı makinede:** Portlar, veri klasörleri, zamanlanmış işler (ör. gece optimizasyonu, rapor saatleri)
   çakışmayacak şekilde planlanır; ağır işler iki bot arasında aynı saate konmaz.
6. **7/24:** Uyku kapalı, elektrik gelince otomatik açılma, bekçi/otomatik başlatma; kapanma ve yeniden başlatma güvenli.

## AUD bulgularının hedef PC'ye göre durumu (gözden geçirme 08.12.2026, donanım güncellemesi 09.12.2026)
AUD ölçümleri **laptopta** alındı (`MQTP_AUD004_OLCUM.md`). Hedef PC'de değişenler:

| AUD bulgusu (laptop) | Hedef PC'de | Ne yapılır / hangi görev |
|---|---|---|
| RAM %90, sayfa dosyasına taşma, tam GC 610 ms (T9) | 32 GB, canlı bütçe ≤ 4 GB → taşma beklenmez; GC ~200 ms'ye inmeli (30.11 değeri). GC süresi nesne sayısıyla da büyür → hâlâ izlenir | RAM azaltma artık "birinci iş" **değil**; INFRA-005 bütçe ölçümü (iki bot) + INFRA-002'de GC `freeze` kalır |
| "Ağır hesap bulutta, yerelde yalnız hafif çıkarım" (AUD-004 sonucu) | **Geçersiz.** Kural 2: ≲ 30 dk + bütçeye sığan iş yerelde (GARCH/HMM fit, LightGBM, küçük Optuna, FinBERT). Çok saatlik taramalar bulutta | VOL/REG/PROB/ML fazları yerel-öncelikli tasarlanır; bulut gecikirse yerel yedek de olur |
| Ana döngü tepe %100, ort. %55–65; bookTicker BTC/ETH %17,6; `on_news` 93 ms (T10) | i7-14700F P çekirdeği laptoptan belirgin hızlı (Zen 2 → Raptor Cove, 5,4 GHz) → yük düşer, ama kod maliyeti aynı | INFRA-002 kalır (öncelik orta); **taşınınca yeniden ölç** |
| WS olay→işlenme p95 713 ms, en uzun 16,8 sn | Büyük kısmı GC/sayfa dosyası kaynaklı → düşmeli | DATA-001 referansı taşınmadan sonra yeniden alınır |
| `backtest_workers: "auto"` = çekirdek−1 (hedef PC'de 27) | Kural 1 ile çelişir (iki bot + günlük kullanım) | **Düzeltildi:** `auto` en çok 4 (`AUTO_WORKER_CAP`); elle sayı korunur. 28 iş parçacığı limiti gevşetebilir ama **ölçmeden artırılmaz** (P/E çekirdek dağılımı, iki bot, canlı yol gecikmesi) — taşınınca ölçülüp karar (INFRA-005) Arka plan işçileri zaten `BELOW_NORMAL` |
| FinBERT torch **CPU** sürümü, `set_num_threads(1)`, GPU kullanılmıyor | RTX 3060 Ti (8 GB) var; kural 4: GPU isteğe bağlı | NEWS fazı: CUDA torch kurulumu + `device` seçimi (CUDA yoksa CPU), VRAM ≤ 3 GB |
| `data\` 56,7 GB (raw 51,9 GB, `news.db` ~150 MB/gün) tek klasörde (T12, T17) | Sıcak veri ≤ 200 GB (464 GB SATA SSD, hisse botuyla paylaşımlı); 1,8 TB HDD arşiv, 931 GB harici soğuk yedek | DATA-006: ham veri katmanı (sıcak SSD → soğuk HDD / Drive) için ayrı yol ayarı + `news.db contexts` küçültme. Bugünkü büyümeyle SSD bütçesi aylar içinde dolar |
| `aud004_probe` python süreçlerini ayıramıyordu (PID 20096/22988 belirsiz) | İki bot aynı makinede → ayrım şart | **Düzeltildi:** probe 1.1 python.exe yolunu yazar; her bot kendi venv'inde çalışmalı (INFRA-005) |
| Hibrit çekirdek (P/E): canlı ana döngü E çekirdeğine düşerse gecikme artar | Yeni donanımla geldi | Ağır işçiler `BELOW_NORMAL` (Windows zaten ağır işi E çekirdeğe yöneltir); canlı süreç yüksek öncelik. Taşınınca p95 gecikme ölçülür (INFRA-002/005) |
| Port 8787, bulut senk. 01:17 UTC, günlük rapor/e-posta saatleri | Hisse botuyla çakışmamalı (kural 5) | INFRA-005: iki botun port + zamanlanmış iş tablosu |
| Python 3.12 (laptop, CI, bulut) | Hedef PC de 3.12 | Değişiklik yok |
| Risk bulguları (T13–T16), `openInterestHist`, tarayıcı filtresi | Donanımdan bağımsız | Değişiklik yok |

**Taşınma sonrası ilk iş (referans yenileme):** bot hedef PC'de 24 saat çalıştıktan sonra `aud004_probe.py` +
`tools/data001_report.py` yeniden koşulur; `MQTP_AUD004_OLCUM.md`'ye "Hedef PC referansı" bölümü eklenir ve bundan sonraki
karşılaştırmalar o referansa göre yapılır.

## DATA fazına etkisi (09.12.2026, i7-14700F güncellemesiyle)
| Görev | Hedef PC'ye göre tasarım kararı |
|---|---|
| DATA-001 | Laptop raporu (09.12 akşamı) yalnız **tanı** içindir: kopma nedeni, 21:00 TR tepesi. Kabul ölçütü (mum kapanışı → karar P95 < 1 sn) laptopta adil ölçülemez (8 GB RAM/GC) → **kabul ölçümü taşınmadan sonra hedef PC'de** (yukarıdaki referans yenileme ile aynı koşu). Laptop kök nedeni (RAM) hedef PC'de düzeltme değil **doğrulama** konusudur. |
| DATA-002 | Kütüphane benchmark'ı (native WS / CCXT Pro / CryptoFeed / SDK) hedef PC'ye göre karar verir: ölçüt mesaj başına CPU (P çekirdeğinde) + RAM. Bulutta (CI) karşılaştırmalı ölçülebilir; laptop sayıları referans değildir. |
| DATA-003 | 100+ coin: veri **eksiksiz** kalır (birleştirme/atlama yok, kullanıcı şartı). Hedef PC'de ağ/ayrıştırma süreçleri sembol gruplarına bölünebilir: canlı Memobot için **en çok 3 ağ süreci** (bugün 1 ana + 1 tarama), toplam canlı ≤ 4 GB RAM. Süreç sayısı ölçülerek artırılır. |
| DATA-004 | Binance Public Data toplu indirmeleri **WD Green HDD'ye** iner (yeniden indirilebilir; disk ölse kayıp yok, `--verify-only` bozulmayı yakalar). SSD'ye yalnız aktif dönemin Parquet/DuckDB özeti. |
| DATA-005 | Mum türetme (1m → üst zaman dilimleri) hafif; değişiklik yok. |
| DATA-006 | Katmanlar: RAM ring buffer (canlı, bütçe ≤ 4 GB içinde) → DuckDB/Parquet sıcak (**464 GB SSD**, Memobot ≤ 200 GB) → soğuk (**WD Green**, yalnız yeniden üretilebilir/indirilebilir veri) → yedek (**USB harici + Drive**; yeri doldurulamaz veri). DuckDB `memory_limit` ≤ 2 GB ve `threads` ≤ 4 açıkça ayarlanır (varsayılanı tüm RAM'in %80'i + tüm çekirdekler, iki botu boğar). Veri kökü ayarlanabilir yol (SSD/HDD ayrı). |
| DATA-007 / 008 | Donanımdan bağımsız mantık; DATA-001 kopma geçmişi girdisi. |
| DATA-009 / 010 | aggTrades + CVD + derinlik 100+ coin için en ağır akış: DATA-003 süreç bölmesine dahil, açılmadan önce RAM/CPU ölçülür (kural 3). Ham tick kaydı önce SSD; eskiyen kısmı WD Green'e taşınırken yedeği harici diskte de olmalı (Binance'te birebiri yok). |
| DATA-011 | EventBus süreçler arası (multiprocessing) çalışmalı; tek süreç varsayımı yok. |
| DATA-012 | Sağlık paneli: süreç başına CPU/RAM, hangi çekirdek türü (P/E) değil ama gecikme p95; Windows saat senkronu (w32time) kontrolü. |

## Disk rolleri (18.12.2026 gerçekleşen disklere göre; önceki 09-13.12 tablosunun yerine)
Laptoptan **hiçbir şey taşınmadı**, her şey sıfırdan (kullanıcı, 15.12.2026).

| Disk | Rol | Not |
|---|---|---|
| **C:** MLD M300 NVMe 500 GB (418 GB boş) | Windows + **Memobot canlı yol ve sıcak veri** (≤ 200 GB): veritabanları, son 14 gün ham kayıt (raw_hot_days), DuckDB/Parquet çalışma kümesi | Kalan ömür ~%69 bildirildi → yazma hacmi izlenir (laptopta ham kayıt ~52 GB birikmişti). Ham kayıt 14 günden sonra G:'ye taşınır |
| **F:** Kingston A400 240 GB | **Hisse botu** (≤ 150 GB) | Memobot buraya yazmaz. Kalan ömür ~%67 |
| **G:** WD20EZRX 2 TB (WD Green) | İki botun arşivi: Binance Public Data zip'leri (DATA-004 `archive.cache_dir`), türetilmiş eski Parquet (göl), 14 günü geçen ham kayıt (`storage.raw_cold_dir`) | Canlı yol ASLA burada değil. Yeri doldurulamaz verinin TEK kopyası burada olmaz: ham kayıt yedeği olmadan taşınmaz (DATA-006 kuralı). **Kullanmadan önce SMART (05, C5, 09, sıcaklık) bakılmalı**; "Dikkat/Kötü" ise yalnız indirilebilir arşiv kalır |
| **H:** WD Elements 1 TB USB | Yedek (`storage.backup_dir`): bot veritabanları, ham kayıtlar, ayarlar | USB uyuyabilir/çıkarılabilir: canlı yol buna bağlı değil; yedek işi disk yoksa atlar ve raporlar |
| Google Drive (2 TB) | Site dışı yedek: kritik veritabanları | Ev dışı kopya |

**Klasörler (kullanıcı, 18.12.2026):** `C:\Bots\Memobot-Kripto` (repo + `data\`), `F:\Bots\Memobot-Hisse`,
`G:\BotArchive\Kripto` / `Hisse`, `H:\BotBackup\Kripto` / `Hisse`. Memobot yolları `config.local.yaml`'da
(örnek: `config.local.example.yaml`; Git'e girmez, CI/bulut etkilenmez): raw_cold_dir `G:\BotArchive\Kripto\raw_cold`,
backup_dir `H:\BotBackup\Kripto`, archive.cache_dir `G:\BotArchive\Kripto\binance_zip`; toplu indirme
`--dest G:\BotArchive\Kripto\binance_zip`, göl `G:\BotArchive\Kripto\lake`.

**Ölçümler (kullanıcı, 18.12.2026 21:37; disk aracı sıcaklıkları °F):**
- Python 3.12: `C:\Users\wolca\AppData\Local\Programs\Python\Python312\python.exe`. Git: henüz bildirilmedi.
- Uyku kapalı; BIOS elektrik gelince açılma hazır.
- Ağ: **Wi-Fi 5 GHz**; `ping fapi.binance.com` ort. 22 ms, kayıp 0. Kart 2.5GbE kablolu destekliyor → **kablolu önerilir**
  (laptop kopmalarının tekrarlanmaması için; kablosuz kalırsa Wi-Fi güç tasarrufu kapatılmalı).
- Saat: time.windows.com, stratum 5, yoklama 1024 sn, root dispersion 7,8 sn. Bot saat sapması sınırı 1000 ms →
  daha sık senk + daha iyi kaynak önerildi (time.google.com / time.cloudflare.com).
- Diskler: C: NVMe ort. okuma 1454 MiB/s, 9061 saat · F: A400 370 MiB/s · **G: WD20EZRX 166 MiB/s, 16,7 ms, 4801 güç
  döngüsü, durum "operational (unreliable) — kritik olmayan parametreler tasarım sınırını aşmış"** · H: WD10SMZW 2,5"
  USB 255 MiB/s.
- **G: kararı:** yalnız yeniden indirilebilir/üretilebilir veri (Binance zip, göl) + yedeği H:'de olan ham kayıt
  (DATA-006 yedeksiz taşımaz). Yeri doldurulamaz hiçbir verinin tek kopyası G:'de olmaz. Hangi SMART parametresinin
  aştığı (05/C5/C6 ise risk yüksek) CrystalDiskInfo ile görülmeli; sektör sayaçları artıyorsa G: emekliye ayrılır.
