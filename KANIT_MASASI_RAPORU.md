# Kanıt Masası ve giriş korumaları (01.12.2026)

Seçilen maddeler: 2, 3, 5, 6, 7, 9, 11 (+ maliyet ×2 karta eklendi).

Strateji giriş/çıkış kuralları, emir davranışı, risk limitleri ve açık pozisyon yönetimi **değişmedi**. Giriş korumaları varsayılan olarak **KAPALI**. LIVE kilitli; Mainnet'e bağlantı yok. İkinci bir backtest sistemi kurulmadı: tüm varyantlar mevcut `backtest/engine.run_one` ile, aynı mumlarla koşar.

## Nasıl kullanılır

Backtest Laboratuvarı → **Kanıt Masası** kutusunu işaretle → Başlat. Sonuç sayfasında her strateji için bir kanıt kartı çıkar.

Ek koşular süreyi uzatır. Örnek: 2 strateji ve 20 varyant, bu ortamda yaklaşık 1 dakika sürdü. Ek koşu sayısının üst sınırı `performance.proof_max_variants` ayarıdır (varsayılan 40). Bütçeye sığmayan varyantlar kartta "ölçülmedi" olarak görünür; geçti sayılmaz.

## Kart: 6 kapı

| Kapı | Ne ölçer | Geçme ölçütü |
|---|---|---|
| Örneklem | Kapanan işlem sayısı | ≥ 100 (4h ve daha yavaş stratejilerde ≥ 50) |
| Maliyet ×2 | Komisyon ve kayma iki katına çıkınca net sonuç | > 0 |
| Kıyas (madde 2) | Rastgele giriş: aynı coin, yön, stop/hedef mesafesi ve tutma süresi, 300 çekiliş. Al-tut: eşit paylı, kaldıraçsız. | p ≤ 0,10 ve net > al-tut |
| Şüpheci (madde 3) | Bir mum geç giriş, en iyi 5 işlem çıkarılmış hâli, başı kısaltılmış dönem, sonu kısaltılmış dönem (%10, en az 1 gün) | Dördü de > 0 |
| Sağlamlık (madde 5) | Her sayısal parametre +%20 ve −%20 (sınırlara ve adıma uyar) | Komşuların ≥ %75'i pozitif ve medyan ≥ ana sonucun yarısı |
| Şans (madde 9) | Monte Carlo (1000 bootstrap, en kötü %5 düşüş) ve düzeltilmiş Sharpe (Bailey–López de Prado) | En kötü %5 düşüş ≤ düşüş kilidi ve DSR ≥ 0,95 |

Kapılara ek olarak kartta şunlar da var:
- **Kural çıkarma (madde 3):** bir evet/hayır ayarı ters çevrilir, bir seçimli ayarın diğer seçeneği denenir ya da sabit hedef kaldırılır. Kural çıkarılınca sonuç iyileşiyorsa kartta "kural katkı vermiyor" yazar.
- **Sıralama (madde 7):** kartta ve sonuç sayfasının üst satırında önce maks. düşüş, sonra maliyet sonrası net, getiri en sonda. Strateji karşılaştırma tablosunda Maks. DD sütunu Net getiriden önce gelir.
- **Varyant günlüğü (madde 9):** `data/backtests/variant_log.jsonl` dosyasına her koşu bir satır olarak eklenir; dosyanın üzerine yazılmaz. Düzeltilmiş Sharpe, bir strateji için şimdiye kadar denenen tüm varyantları sayar. Ne kadar çok deneme yapılırsa geçme çıtası o kadar yükselir.
- **Örneklem içi uyarısı:** parametreler aynı veride seçildiyse kart örneklem içi sonuçtur. Kaydırmalı (walk-forward) test bu işin dışında kaldı (tablodaki madde 8).

Hangi stratejinin kapanacağına sen karar verirsin; kart hiçbir şeyi otomatik değiştirmez.

**Kapsam dışı:** S11 kendi saat ve modeliyle çalıştığı için varyantlara girmez. Kartının işlem düzeyi testleri yine çıkar; şüpheci ve sağlamlık kapıları "ölçülmedi" görünür.

## Giriş korumaları (madde 11)

Bu kısım freqtrade'in "protections" fikrinden alındı ve Risk Ajanının içine eklendi. Ayrı bir risk motoru kurulmadı.

| Kural | Varsayılan | Etkisi |
|---|---|---|
| Art arda stop sonrası bekleme | aynı coinde 3 stop → 120 dk | O coinde yeni giriş yok |
| Günlük stop sınırı | günde 8 stop (İstanbul günü) | Ertesi güne kadar yeni giriş yok |
| Kârsız coin geçici dışlama | coinin son 6 işlemi toplamda net zararda → 12 saat | O coinde yeni giriş yok |

- Korumalar yalnızca **yeni girişi** durdurur. Stop, çıkış, açık pozisyon ve kill-switch'e dokunmaz. Red nedeni `ENTRY_GUARD_STOPS_IN_ROW`, `ENTRY_GUARD_DAILY_STOP_LIMIT` ya da `ENTRY_GUARD_LOW_PROFIT_SYMBOL` olarak yazılır.
- Neti bilinmeyen işlem sıfır sayılmaz; kârsız coin kuralı o işlem için çalışmaz.
- **"Olsaydı" raporu:** günlük raporda "Giriş korumaları olsaydı (son 7 gün)" tablosu çıkar. Tabloda üç kural birlikte ve ayrı ayrı görünür: kaç işlem açılmazdı, bunlardan kaçı kazançlıydı, net nasıl değişirdi, ne kadar komisyondan kaçınılırdı. Aynı tablo kanıt kartında backtest işlemleri için de var. Rapor ve canlı kural aynı kodu kullanır.
- **Açmak senin kararın.** En kolayı: Komuta Merkezi → Risk paneli → **Giriş korumaları** → "Korumaları aç…". Ayar `data/entry_guards.json` dosyasına yazılır, yeniden başlatmada da geçerli kalır ve `config.yaml`'ın önüne geçer. Aynı yerden sayıları değiştirebilir ve korumaları kapatabilirsin (yalnızca bu bilgisayardan). Bot açılışta son 2 günün kapanmış bot işlemlerini defterden yükler; yeniden başlatma bugünkü stopları unutturmaz. Alternatif: `config.yaml` dosyasına şunu eklemek:
  ```yaml
  entry_guards:
    enabled: true
  ```
  Bir kuralı kapatmak için ilgili sayıyı 0 yap. Bu ayar `risk` bölümünün dışında tutuldu; böylece risk ayar özeti ve koşu kimlikleri değişmedi.
- **Yaklaşım:** olsaydı hesabında atlanan işlemin sermayesinin başka bir işlemde kullanılmayacağı varsayılır. Bu varsayım raporda yazılıdır.

## Dosyalar

| Dosya | Durum |
|---|---|
| `backtest/proof.py` | yeni: varyantlar, testler, kart, varyant günlüğü |
| `backtest/engine.py` | `run_proof`, `entry_fill` seçeneği (varsayılan aynı: `NEXT_BAR_OPEN`) |
| `memobot/backtest_service.py` | `proof_desk` seçeneği, varyant işleri, günlük |
| `risk_agent/guards.py` | yeni: kurallar, `simulate`, `whatif` |
| `risk_agent/manager.py` | korumalar açıksa giriş reddi; kapanışlar her zaman kaydedilir |
| `data_agent/config.py` | `entry_guards` (kapalı), `performance.proof_max_variants: 40`, doğrulama |
| `reports/daily.py` | "Giriş korumaları olsaydı" bölümü |
| `ui/index.html` | Kanıt Masası kutusu, kanıt kartları, düşüş önce sıralaması |

## Testler

- Yeni: `tests/test_proof_desk.py`, 16 test.
  - Varyant bütçesi ve sırası; geç giriş, kaydırma ve parametre varyantları; sınırdaki parametre.
  - Maliyet ×2 ve en iyi 5 işlem çıkarma.
  - Rastgele kıyasın tekrarlanabilirliği ve p değeri; al-tut.
  - Monte Carlo.
  - Düzeltilmiş Sharpe: 1 denemede PSR'ye eşit, deneme arttıkça düşer.
  - Ölçülmeyen kapının "ölçülmedi" görünmesi.
  - Varyant günlüğü.
  - Servis uçtan uca (sentetik test mumlarıyla).
  - Üç koruma kuralı; ayar doğrulaması; olsaydı hesabı.
  - Risk reddi yalnızca korumalar açıkken.
  - Günlük rapor bölümü.
- Tüm paket: **577 geçti, 1 atlandı** (`python -m pytest -q`, bu ortamda).
- Kartın görünümü bu ortamda tarayıcıda açılarak kontrol edildi. Kontrolde kullanılan sonuç **sentetik test mumlarından** üretildi; bir strateji başarısı ya da başarısızlığı göstermez. Gerçek kartlar senin Backtest Laboratuvarı koşularında, gerçek Binance mumlarıyla oluşur.
