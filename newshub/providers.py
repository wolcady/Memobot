"""Provider registry.  Adding a source = adding one entry here (or an official source in the asset registry).

kind:  rss  - RSS / Atom feed                     page - public HTML listing (link extraction; NOT an official API)
       api  - JSON API (key may be required)      ws   - WebSocket stream (key required)
shared: id of the news agent source whose fetch is re-used (no second request to the same URL).
'verified' says what was checked while writing the code; live reachability is the provider status in the UI.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    publisher: str
    tier: str                    # OFFICIAL | SECONDARY | AGGREGATOR | ONCHAIN
    kind: str
    url: str
    interval_s: int = 300
    shared: str | None = None
    key_name: str | None = None  # secret name (encrypted store) / environment variable
    terms: str = ""
    verified: str = ""


PROVIDERS = (
    Provider("binance_announcements", "Binance resmî duyuruları", "Binance", "OFFICIAL", "page",
             "https://www.binance.com/en/support/announcement", 300, shared="binance_announcements",
             terms="Herkese açık sayfa; resmî bir API değildir (Binance duyuru WebSocket'i API anahtarıyla haber ajanında).",
             verified="haber ajanının mevcut sayfa ayrıştırıcısı (/support/announcement/detail/ bağlantıları)"),
    Provider("binance_newsroom", "Binance Newsroom", "Binance", "OFFICIAL", "page", "https://www.binance.com/en/press", 900,
             terms="Herkese açık sayfa; yapısı belgelenmemiş: bağlantı çıkarılamazsa PARSER_ERROR gösterilir.",
             verified="adres kullanıcı tarafından verildi; sayfa yapısı bu ortamdan doğrulanamadı"),
    Provider("cryptopanic", "CryptoPanic API", "CryptoPanic (toplayıcı)", "AGGREGATOR", "api",
             "https://cryptopanic.com/api/developer/v2/posts/", 300, key_name="CRYPTOPANIC_API_KEY",
             terms="API anahtarı (auth_token) gerekir; ücretsiz geliştirici planının kaldırıldığı bildiriliyor. Uç nokta "
                   "dokümantasyon sayfası JS ile yüklendiği için bu ortamdan okunamadı: adres ayarlardan değiştirilebilir.",
             verified="uç nokta ve parametreler (auth_token, currencies, public) yayımlanmış SDK'lardan; canlı doğrulama yok"),
    Provider("coindesk", "CoinDesk RSS", "CoinDesk", "SECONDARY", "rss", "https://www.coindesk.com/arc/outboundfeeds/rss/", 300,
             shared="coindesk", terms="Herkese açık RSS; içerik kullanım koşulları yayıncıya aittir (başlık + bağlantı saklanır)."),
    Provider("cointelegraph", "Cointelegraph RSS", "Cointelegraph", "SECONDARY", "rss", "https://cointelegraph.com/rss", 300,
             shared="cointelegraph", terms="Herkese açık RSS; başlık + bağlantı saklanır."),
    Provider("sec_press", "SEC basın bültenleri", "U.S. SEC", "OFFICIAL", "rss", "https://www.sec.gov/news/pressreleases.rss",
             900, shared="sec_press", terms="Resmî regülatör RSS (haber ajanında mevcut)."),
    Provider("fed_monetary", "Fed para politikası", "Federal Reserve", "OFFICIAL", "rss",
             "https://www.federalreserve.gov/feeds/press_monetary.xml", 900, shared="fed_monetary",
             terms="Resmî makro kaynak (haber ajanında mevcut)."),
    Provider("whale_alert_status", "Whale Alert desteklenen zincirler", "Whale Alert", "ONCHAIN", "api",
             "https://leviathan.whale-alert.io/status", 6 * 3600,
             terms="GET /status anahtarsız: zincir ve sembol listesi (kapsam hesabı).",
             verified="developer.whale-alert.io/api-account/documentation"),
    Provider("whale_alert", "Whale Alert canlı transfer uyarıları", "Whale Alert", "ONCHAIN", "ws",
             "wss://leviathan.whale-alert.io/ws", 0, key_name="WHALE_ALERT_API_KEY",
             terms="Alerts API planı + API anahtarı gerekir (saatte en fazla 100 uyarı, anahtar başına 2 bağlantı); "
                   "abonelik: subscribe_alerts, min_value_usd ≥ 100.000.",
             verified="developer.whale-alert.io/api-account/documentation"),
)
BY_ID = {p.id: p for p in PROVIDERS}
