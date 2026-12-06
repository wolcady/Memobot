# Arayüz düzeni (02.12.2026)

Menü 12 sekmeden 6 bölüme indi. **Hiçbir panel, düğme veya işlev silinmedi**; sadece yerleri değişti. Eski adresler (`#/komuta`, `#/backtest`, `#/baglanti` …) aynen çalışır.

| Bölüm | Alt sayfalar |
|---|---|
| **Pano** | Pozisyonlar · Günlük PnL · Risk paneli · Bekleyen sinyaller · Veri Ajanı (değişmedi) · Ajan akışı |
| **İşlemler** | Özsermaye ve işlemler (eski Portföy) · İşlem analizi |
| **Stratejiler** | Stratejiler (strateji kartları, takip eden stop, koordinatör) · Performans |
| **Araştırma** | Backtest ve Kanıt Masası · Raporlar |
| **Piyasa** | Grafik ve coinler (grafik, Haber Ajanı özeti, taranan coinler) · Haberler |
| **Ayarlar** | Risk ve giriş korumaları · Binance bağlantısı · Bildirimler (Telegram + Gmail) · Veri / Ajan durumu (değişmedi) · Ajan kayıtları (+ son strateji kararları ve orkestratör koşuları) |

- Telefonda (genişlik ≤ 720 px) 6 bölüm ekranın altında sabit bir menüde durur.
- Pano'daki açık pozisyonlarda **giriş puanı** görünür: girişte dondurulan sinyal puanı (0–100). Puan bir kalite puanıdır, kâr olasılığı değildir. Puan hesaplanmamışsa "puansız" yazar; sıfır gösterilmez.
- Giriş korumalarının ayarları Ayarlar → Risk ve giriş korumaları'nda; Pano'daki Risk panelinde tek satırlık durum ve bağlantı var.
- Değişen dosya: `ui/index.html`. Arka uçta değişiklik yok.
