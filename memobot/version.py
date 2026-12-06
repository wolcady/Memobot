"""Uygulama sürümü (raporlarda ve tanılamada gösterilir)."""
APP_VERSION = "memobot 2026-12-05 (OPT-003.1)"

# Applied improvement packages, newest last.  Every daily JSON / Markdown report carries this list so a trade or
# a signal can be traced to the software that produced it (OPT-002 'sürüm bilgileri', OPT-003 W14).
# Full description: CHANGELOG_OPT.md
CHANGES = [
    {"id": "MEMOBOT-OPT-001", "date": "2026-11-30",
     "summary": "PnL mutabakatı (komisyon/funding alanları), işlem defteri bölünme hatası (58R), gün sınırları, "
                "manuel/bot ayrımı, veri saat tabanı (CUTOFF_IN_FUTURE 15m)"},
    {"id": "MEMOBOT-OPT-002", "date": "2026-12-02",
     "summary": "giriş anlık görüntüsü Binance Demo kaydına taşınıyor (strategy_version/signal_score null kök nedeni); "
                "PROTECTION_FAILED kök nedeni (tick yuvarlamalı stop); kayma bps alanları"},
    {"id": "MEMOBOT-OPT-003", "date": "2026-12-02",
     "summary": "koruma gecikmesi metrikleri ve zaman çizelgesi, önce-stop sırası, karar snapshot hash düzeltmesi, "
                "CUTOFF teşhisi, emir yaşam döngüsü, giriş korumaları kapsam/sayım seçenekleri + Telegram, istatistik "
                "model kütüphanesi (gözlem/gölge), trailing seçenekleri, strateji opsiyonel filtreleri (kapalı), "
                "S17–S19 (kapalı), walk-forward/rejim/diğer coin kapıları, universe arşivi"},
    {"id": "MEMOBOT-OPT-003.1", "date": "2026-12-05",
     "summary": "35/35 model matematiksel testli (ekonomik doğrulama yok), MacKinnon p + BH FDR, S17 kointegrasyon, "
                "S18 adaptif z, S19 çok ufuklu XS momentum (üçü de kapalı, gerçek adaptöre bağlı değil), grup motoru "
                "(mock), yeni filtreler (kapalı), trailing/kısmi TP hesapları (bağlı değil), gölge skor ve portföy riski"},
    {"id": "MEMOBOT-OPT-003.1-eksikler", "date": "2026-12-05",
     "summary": "grup motoru gerçek Binance Demo adaptörüne bağlandı (kapı kapalı, emir gönderilmedi), yeni trailing "
                "yöntemleri ve kısmi TP emir yoluna bağlandı (varsayılan kapalı), S17/S19 çok sembollü 1h backtest "
                "(sonuç olumsuz: S17 PF 0,228 / S19 PF 0,80 → kapalı kalmalı), giriş korumaları kaydedildi ve "
                "uygulanıyor (enforced)"},
]

# component versions written next to the app version (daily report software section)
COMPONENTS = {"statlib": "statlib-1.1.0", "optfilters": "optfilters-1.1.0",
              "s17": "s17-1.0.1 (Demo adaptörüne bağlı, strateji KAPALI, backtest olumsuz)", "s18": "1.0.0",
              "s19": "s19-1.0.1 (Demo adaptörüne bağlı, strateji KAPALI, backtest olumsuz)",
              "multileg": "group-engine-1.0.1 + demo-adapter-1.0.0 (multileg.enabled KAPALI)",
              "stat_shadow": "stat-shadow-1.0.0", "signal_score": "signal-score-1.1",
              "multileg_backtest": "multileg-bt-1.0.0 (1h, funding yok, spread 2 bps varsayım)",
              "entry_guards": "guards-1.1.0 (kayıtlı ayar, enforced)",
              "trailing": "trailing-3 (6 yöntem + kısmi TP, yeniler varsayılan kapalı)"}


def software_info() -> dict:
    return {"app_version": APP_VERSION, "changes": [dict(c) for c in CHANGES], "components": dict(COMPONENTS)}
