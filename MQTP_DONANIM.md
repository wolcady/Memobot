# MQTP — Hedef donanım ve kaynak bütçesi (her görevde geçerli)

Kaynak: kullanıcı, 08.12.2026. Memobot ve hisse botu (MemoBot-Hisse, BIST; o da quant oluyor) **aynı makinede**
birlikte çalışacak. Her tasarım kararı bu makineye ve bu paylaşıma göre verilir.

## Hedef makine (evdeki masaüstü PC; laptoptan taşınacak)
| Parça | Değer |
|---|---|
| İşlemci | Intel Core i5-12400F — 6 çekirdek / 12 iş parçacığı, 65 W (BIOS'ta PL1=PL2=65 W önerildi) |
| RAM | 32 GB DDR5 — 2× Kingston Fury Beast KF560C40-16 (6000 MT/s CL40 kit; şu an 4800'de çalışıyor) |
| Ekran kartı | NVIDIA RTX 3060 Ti, 8 GB GDDR6X, CUDA (sürücü 621.14) |
| Disk | 223 GB NVMe (Windows) · **464 GB SATA SSD (botlar + veritabanları)** · 1,81 TB HDD (ham veri arşivi, yedek) · 931 GB harici (yedek) |
| İşletim sistemi | Windows 11 Pro (temiz kurulum yapılacak), Python 3.12. Linux şimdilik yok. |
| Soğutma / güç | Yeni kasa (fanlı), kule tipi işlemci soğutucusu, 650 W 80+ Gold PSU alınıyor. 7/24 açık, sessiz olmalı. |
| Ağ | Ev bağlantısı; uzaktan erişim Tailscale (iPhone + iş laptopu) |
| Kullanım | Kullanıcının **günlük kullandığı PC** (oyun Xbox'ta; Ableton ara sıra). Botlar ön plandaki kullanımı boğmamalı. |

**`mqtp` dalı doğrudan bu hedef makineye göre geliştirilir** (kullanıcı kararı, 08.12.2026). Canlı bot taşınana kadar
laptopta (Ryzen 5 4600H, 8 GB, %90 RAM) `main`'den çalışır; taşınana kadar `mqtp` -> `main` birleştirmesi yapılmaz
(yalnız acil düzeltmeler `main`'e). Laptop sınırları yalnız `main`'e giden acil düzeltmeler için geçerlidir.

## Kaynak bütçesi (iki bot + günlük kullanım)
| Kaynak | Windows + günlük kullanım | Memobot (kripto) | Hisse botu | Pay |
|---|---|---|---|---|
| RAM (32 GB) | 5 GB (kullanıcı: günlük kullanım bunu bile doldurmuyor) | **≤ 12 GB** (canlı ≤ 4 GB, yerel backtest/ML ≤ 8 GB) | ≤ 12 GB | 3 GB boş |
| İşlemci (12 iş parçacığı) | 2 | canlı: ana döngü 1 + ağ süreci 1 · ağır iş: en çok 4 işçi | aynı (en çok 4) | — |
| GPU (8 GB VRAM) | oyun/ekran | ≤ 3 GB (FinBERT vb. çıkarım, küçük model eğitimi) | ≤ 3 GB | 2 GB |
| Disk (464 GB SSD) | — | ≤ 200 GB sıcak veri | ≤ 150 GB | geri kalanı; eski ham veri HDD'ye / Google Drive'a |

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
