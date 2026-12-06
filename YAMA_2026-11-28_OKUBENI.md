# Memobot yaması: 28.11.2026 (ölçeklenme + strateji performansı + haber kararı)

Bu yama `memobot_tam_2026-11-28_portfoy.zip` sürümünün üzerine kurulur. Yalnızca değişen ve yeni dosyaları içerir; hiçbir dosyayı silmez.

**Dokunmadığı yerler**
- `data\` klasörü: pozisyonlar, işlemler, puanlar, geçmiş ve şifreli anahtarlar.
- `config.yaml`: ayarların korunur. Yeni ayarların varsayılanları kodda tanımlıdır.

## Kurulum (Windows PowerShell)

1. Botu durdur: çalıştığı pencerede `Ctrl + C`.
2. `tradebot` klasörünün **bulunduğu** klasöre geç ve yedek al:
   ```powershell
   cd D:\memobot_tam_2026-11-28_portfoy
   Copy-Item .\tradebot .\tradebot_yedek_2811 -Recurse
   ```
3. Yama zip'ini bu klasöre koy; `tradebot` klasörünün yanına, içine değil.
4. Yamayı aç:
   ```powershell
   Expand-Archive -Path .\memobot_yama_2026-12-02_arayuz.zip -DestinationPath . -Force
   ```
5. Botu her zamanki komutla başlat.

## Kontrol

- Üst menüde **Strateji Performansı**, **Raporlar** ve **Veri / Ajan Durumu** sekmeleri görünmeli.
- **Raporlar** sayfasında Gmail ayarlarını doldurup **Bağlantıyı test et** düğmesine bas (e-posta göndermez). Ayrıntılar: `README.md` › "Raporlar ve Strateji Geliştirme", `RAPORLAR_MODULU_RAPORU.md`.
- İlk günlük rapor, modülün ilk çalıştığı günün ertesinde 00:05'te oluşur. Hemen görmek istersen Raporlar sayfasından dünün tarihini seçip "rapor oluştur"a bas.
- Haberler sayfasının altında **Haberin karara etkisi** paneli görünmeli.
- İstersen testleri çalıştır (gerçek emir göndermez):
  ```powershell
  cd .\tradebot
  python -m pytest -q
  ```

## Geri alma

1. Botu durdur.
2. `tradebot` klasörünü sil.
3. `tradebot_yedek_2811` klasörünün adını `tradebot` yap.

## İsteğe bağlı

Yeni veri hattı ayarlarını `config.yaml` içinde açıkça görmek istersen `config_ekleri_olcek.yaml` dosyasının içeriğini `config.yaml` içindeki `storage:` satırının hemen üstüne yapıştır. Bunu yapmasan da bot aynı varsayılanlarla çalışır.
