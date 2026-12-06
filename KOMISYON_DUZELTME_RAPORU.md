# Komisyon hesabı düzeltmesi (01.12.2026)

Strateji giriş/çıkış kuralları, risk limitleri ve açık pozisyon yönetimi **değişmedi**. LIVE kilitli; Mainnet'e bağlantı yok.

## Ne kontrol edildi

**Günlük rapor (İşlem Defteri)** — 30.11 raporundaki işlemler, Binance Demo "İşlem Geçmişi" satırlarıyla dolum dolum karşılaştırıldı (NEAR, HYPE, ETH, XRP, BTC, WLFI). Komisyon ve brüt kâr/zarar **birebir aynı**. Defter hesabında hata yok.

**Gerçek oranlar** — aynı 47 işlemden ölçülen taraf başı komisyon oranları:

| Coin | Oran |
|---|---|
| BTC, ETH, SOL, XRP, NEAR, ZEC | %0,04 |
| HYPE, PORTAL | %0,05 |
| WLFI | %0 |

Bot ise henüz gerçekleşmemiş maliyetleri tahmin ederken her coinde ayardaki tek oranı (%0,05) kullanıyordu.

**Günün asıl tablosu** — brüt +2,14 USDT, komisyon −18,74 USDT, net −16,76 USDT. Ortalama bir giriş-çıkış turunun komisyonu ~0,40 USDT, ortalama kazanç 1,92 USDT. Bu bir hesap hatası değil; işlem ekonomisinin kendisi. Takip eden stop ayarlanırken net (komisyon sonrası) sonuca bakılmalı.

## Bulunan hatalar: Binance Demo adaptörü

Bu hatalar raporu etkilemiyor. Etkiledikleri yerler: Yürütme Ajanı ve pozisyon ekranlarındaki ücretler, Risk Ajanının günlük kâr/zarar takibi, takip eden stopun başabaş seviyesi.

1. **Çıkış dolumları sınırsızdı.** Stop ya da hedef Binance'te tetiklenince, işlem açıldığından beri o coinde kapanış yönündeki **tüm** dolumlar bu işlemin çıkışı sayılıyordu. Aynı coinde, adaptör kapanışı fark etmeden önce açılan yeni işlemin girişi ya da elle verilen emirler de bunlara karışıyordu.
2. **Okunamayan dolum sessizce atlanıyordu.** Dolum listesi okunamazsa o satır toplamdan düşüyor, durum yine "OK" görünüyordu. Ayrıca alanı eksik komisyon 0 sayılıyordu.
3. **Giriş komisyonu erken okunuyordu.** Binance dolumu birkaç an sonra listeleyebiliyor. Dolumların toplam miktarı, emrin dolan miktarıyla karşılaştırılmadığı için eksik komisyon "OK" görünebiliyordu.
4. **Bir yarış durumu vardı.** Eski işlemin stopu Binance'te dolduktan sonra, sonraki yoklamadan önce aynı coinde yeni bir giriş gelirse, eski işlem yeni pozisyonu kendisininmiş gibi görebiliyordu.

## Düzeltmeler

| # | Değişiklik | Dosya |
|---|---|---|
| 1 | Çıkış dolumları zaman sırasıyla, yalnızca kapanış yönünde ve **bu işlemin miktarı kadar** alınır. Başka Memobot işlemlerinin emirleri hariç tutulur. Miktarı aşan bir dolum orantılı bölünür ve işaretlenir (`split_of_qty`). | `binance_link/testnet_exec.py` |
| 2 | Okunamayan dolum → durum `UNKNOWN`. Miktarı tutmayan dolum listesi → `INCOMPLETE`. Komisyon alanı yoksa değer `None` (0 değil). | aynı dosya |
| 3 | Eksik ya da okunamayan komisyon 60 sn arayla (en çok 10 kez, 2 gün içinde) yeniden okunur. Miktar tutunca `OK` olur. Yürütme Ajanı güncel giriş komisyonunu pozisyona yansıtır; başabaş hesabı gerçek değeri kullanır. | `testnet_exec.py`, `execution_agent/demo.py` |
| 4 | Aynı coinde yeni girişten önce, Binance'te kapanmış ama yerelde hâlâ açık görünen eski işlem **önce kapatılır** (günlükte `SETTLED_BEFORE_ENTRY`). | `testnet_exec.py` |
| 5 | **Coin bazlı komisyon oranı:** `GET /fapi/v1/commissionRate` ile her takip edilen coin için okunur (6 saatte bir yenilenir, 24 saatten eski değer kullanılmaz). Okunamazsa ayardaki oran kullanılır ve kaynak (`BINANCE_COMMISSION_RATE` / `CONFIG`) kayda yazılır. Geçersiz yanıt reddedilir. Gerçek %0 (WLFI) 0 olarak tutulur. | `binance_link/fees.py` (yeni), `testnet_exec.py`, `data_agent/runner.py` |
| 6 | Tahminler coin oranını kullanır: Risk Ajanının maliyet oranı (boyutlandırma ve işlem başı ücret tahmini), takip eden stopun başabaş seviyesi, gerçek komisyon gelmeden yazılan geçici ücret. **Risk limitleri aynı;** yalnızca maliyet tahmini daha doğru. Ayardaki maliyet modeli değişmedi. | `risk_agent/manager.py`, `execution_agent/demo.py` |
| 7 | **Çapraz kontrol:** her kapanmış bot işlemi için defterin komisyonu, adaptörün kendi komisyonuyla karşılaştırılır. Günlük raporun özetine "Komisyon çapraz kontrolü (defter ↔ adaptör)" satırı eklendi; fark varsa coin ve tutarla yazılır. Raporda her zaman defter değeri kullanılır. | `binance_link/ledger.py`, `reports/daily.py` |

**Davranış notu:** Risk boyutlandırmasında maliyet oranı artık coine göre değişiyor. Örneğin %0,04'lük bir coinde tahmini maliyet işlem başına 2 baz puan azalıyor. Bu yüzden aynı risk bütçesiyle pozisyon büyüklüğü çok az artabilir (tipik stop mesafesinde yaklaşık %1–3). İşlem başına risk yüzdesi ve diğer limitler aynı kaldı.

**Backtest:** backtestler hâlâ Backtest Laboratuvarı'ndaki ücret ayarını kullanıyor. Gerçek oranlara yaklaştırmak için oradaki değeri 4 bps yapabilirsin; bu ayar otomatik değiştirilmedi.

## Testler

- Yeni: `tests/test_commission_fix.py`, 11 test.
  - Yeni giriş öncesi eski işlemin kapatılması; dolumların karışmaması.
  - Miktar sınırı; başka işlemin ve elle verilen emrin hariç tutulması.
  - Bölünen dolum.
  - Okunamayan komisyonun `UNKNOWN` görünmesi ve sonra düzelmesi.
  - Geç listelenen dolum.
  - Durum kuralları.
  - Coin bazlı oran okuma; okunamayan oranın bilinmiyor kalması.
  - Geçersiz yanıt reddi.
  - Risk maliyet tahmini.
  - Başabaş ve geç gelen giriş komisyonu.
  - Defter ↔ adaptör çapraz kontrolü ve rapor satırı.
- Tüm paket: **561 geçti, 1 atlandı** (`python -m pytest -q`, bu ortamda).
- Binance'in `/fapi/v1/commissionRate` uç noktası buradan çağrılamadı (bu ortam Binance'e erişemiyor). Testlerde belgelenmiş yanıt biçimi taklit edildi. Laptopta ilk çalıştırmada oranlar **Binance Bağlantısı** sayfasının arka uç verisinde (`commission_rates`) görünmeli. Okunamazsa hata orada yazar ve ayardaki oran kullanılır.
