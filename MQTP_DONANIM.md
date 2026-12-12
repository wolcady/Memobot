# MQTP — Hedef donanım ve kaynak bütçesi (her görevde geçerli)

Kaynak: kullanıcı, 08.12.2026; donanım 09.12.2026'da güncellendi (i7-14700F, 750 W PSU, 4 disk). Memobot ve hisse botu (MemoBot-Hisse, BIST; o da quant oluyor) **aynı makinede**
birlikte çalışacak. Her tasarım kararı bu makineye ve bu paylaşıma göre verilir.

## Hedef makine (evdeki masaüstü PC; laptoptan taşınacak)
| Parça | Değer |
|---|---|
| İşlemci | Intel Core i7-14700F — 20 çekirdek / 28 iş parçacığı (8 P + 12 E), 5,4 GHz'e kadar, 65 W TDP. BIOS: **güncel mikrokod/BIOS şart** (13/14. nesil kararsızlık yaması), 7/24 için PL1=65 W, PL2 makul sınır (örn. 125 W) önerilir |
| Soğutucu | Thermalright Peerless Assassin 120 Digital White (çift kule, 6×6 mm ısı borusu) |
| Anakart | Gigabyte B760 Gaming X AX — LGA 1700, DDR5, ATX, Wi-Fi 6E, 2.5GbE |
| RAM | 32 GB DDR5 — 2×16 GB Kingston Fury Beast KF560C40-16 (6000 MT/s CL40; şu an 4800'de. XMP açılabilir ama 7/24 için önce bellek testi; hata varsa 4800'de kalır) |
| Ekran kartı | NVIDIA RTX 3060 Ti, 8 GB **GDDR6X** (19 Gbps, NVIDIA raporu; aygıt 10DE 24C9), CUDA (sürücü 621.14) |
| Disk | **223 GB SSD (Windows + sistem)** · **464 GB SATA SSD (botlar + veritabanları/DuckDB, aktif çalışma alanı)** · 1,8 TB **eski WD Green** HDD (yavaş; yalnız yeniden indirilebilir arşiv) · 931 GB USB 3.0 harici (daha hızlı; yedek) — rolleri aşağıdaki 'Disk rolleri' bölümünde |
| İşletim sistemi | **Yalnız Windows 11 Pro** (temiz kurulum yapılacak), Python 3.12. Linux/Ubuntu'ya geçiş **planlanmıyor** (kullanıcı, 12.12.2026). Linux yalnız GitHub bulut işlerinde var (bulut backtest/optimizasyon `ubuntu-latest`). |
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
| Disk (464 GB SATA SSD; 223 GB SSD yalnız Windows) | — | ≤ 200 GB sıcak veri | ≤ 150 GB | geri kalanı; yeniden indirilebilir arşiv WD Green'e, yeri doldurulamaz verinin yedeği harici diske + Drive'a |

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

## Disk rolleri (09-13.12.2026; kullanıcı: 1,8 TB eski WD Green yavaş, USB 3.0 harici daha hızlı - kararı Claude verdi)
| Disk | Rol | Neden |
|---|---|---|
| 464 GB SATA SSD | **Canlı yol + sıcak veri**: botların veritabanları, son aylık ham kayıtlar, DuckDB/Parquet çalışma kümesi, backtest girdisi | Canlı yol ve sık rastgele erişim yalnız SSD'de |
| 1,8 TB WD Green (eski, yavaş) | **Yalnız yeniden indirilebilir / yeniden üretilebilir veri**: Binance Public Data zip arşivi (DATA-004), arşivden türetilen eski Parquet | Yalnız büyük sıralı okuma/yazma (backtest arşivi okur, ~100 MB/sn yeter). Disk bozulursa kayıp yok: yeniden indirilir. Canlı yol ASLA burada değil; yeri doldurulamaz hiçbir verinin TEK kopyası burada olmaz. Kullanmadan önce SMART kontrolü (CrystalDiskInfo); "Dikkat/Kötü" ise kullanılmaz. |
| 931 GB USB 3.0 harici (daha hızlı) | **Yedek**: yeri doldurulamaz veri - bot veritabanları (işlem/karar geçmişi), kendi ham akış kayıtlarımız (emir defteri vb.; Binance'te birebiri yok), ayarlar | Daha hızlı ve daha yeni; gece artımlı yedek. USB disk uyuyabilir / çıkarılabilir: canlı yol buna bağlı olmaz, yedek işi disk yoksa atlar ve raporlar. |
| Google Drive (2 TB) | **Site dışı yedek**: kritik veritabanları ve sıkıştırılmış ham kayıt özeti | Ev dışı kopya (yangın, hırsızlık, iki diskin birden bozulması) |
