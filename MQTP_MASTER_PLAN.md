# MQTP-2026 — Quant Transformation (çalışma kuralları)

Kaynak plan: `MemoBot_Quant_Transformation_Master_Plan_V1.pdf` (08.12.2026). Görev / deney / repo kodları kalıcıdır:
`MQTP_TASK_REGISTER.json`, `MQTP_EXPERIMENT_REGISTER.json`, `MQTP_REPO_REGISTER.json`.

## Dal düzeni
- Çalışma dalı: **`mqtp`**. Canlı bot `main`'i izler; `mqtp`'deki hiçbir şey laptopa otomatik inmez.
- Kilometre taşında (MS-xx): `mqtp` → `main` birleştirme, kullanıcı onayıyla. CI yeşil olmadan birleştirme yok.
  **İstisna:** bot yeni masaüstü PC'ye taşınana kadar hiç birleştirme yapılmaz (`MQTP_DONANIM.md`).
- **DATA fazı kapısı:** DATA, hedef PC'de gerçek veriyle tam doğrulanmadan kapanmaz; o zamana kadar başka faza geçilmez.
- `main`'e acil hata düzeltmesi gelirse `mqtp`'ye geri alınır (merge main → mqtp).

## Görev akışı
Her görevde önce botta ne olduğu kaynak koddan tespit edilir, sonra karar verilir:
`TUT` (zaten yapıyor) · `GELİŞTİR` · `DEĞİŞTİR` · `SİL` · `YENİ` · `ERTELE`.
Karar, mevcut durum, sonuç, commit ve testler görev kaydına yazılır.

## Test ve token düzeni
- Yerelde yalnız hedefli test; tüm testler GitHub Actions'ta (`.github/workflows/ci.yml`): Python 3.12
  (laptop botunun sürümü) her yerde; Linux + Windows zorunlu. Bot makinesi **yalnız Windows**; Linux işi, bulut
  backtest/optimizasyon `ubuntu-latest` üzerinde koştuğu için (aynı kod) korunur. Windows'a özgü davranış Windows işinde test edilir.
- **Donanım ve kaynak bütçesi: `MQTP_DONANIM.md`** (hedef: i7-14700F, 32 GB, RTX 3060 Ti; hisse botuyla paylaşılır).
  Her görevde okunur. `mqtp` bu hedef makineye göre geliştirilir; bot taşınana kadar `mqtp` -> `main` birleştirmesi yok.
- Yeni yerel bileşen RAM/CPU/GPU ölçülmeden açılmaz. Bütçeye sığan, kısa işler yerelde; çok saatlik taramalar,
  uzun walk-forward, büyük Monte Carlo GitHub'da (çıktı şifreli kısa JSON özet). Canlı yol hiçbir ağır işle yarışmaz.
- Hazır kütüphane varsa bağlanır, yeniden yazılmaz (repo kaydındaki öneri: AL / DEĞERLENDİR / ALMA).

## Değişmez kurallar (plandan)
Yeni özellik ayar anahtarıyla KAPALI gelir ve önce gölge modda çalışır · ekonomik fayda kanıtlanmadan canlı yok ·
araştırma kodu emir gönderemez, canlı kodu / risk limitlerini / anahtarları değiştiremez · stop, kaldıraç, günlük
kayıp ve mevcut limitler korunur · birden fazla doğrulanmamış değişiklik canlıya aynı anda girmez · API anahtarı ve
işlem geçmişi public repoya girmez.
