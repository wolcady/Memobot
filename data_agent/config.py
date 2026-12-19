"""Configuration loading.  Every threshold here is an engineering starting
value, not a scientifically optimised one."""
from __future__ import annotations

import copy
import os
from types import SimpleNamespace

DEFAULTS = {
    "symbols": ["BTCUSDT", "ETHUSDT"],
    "data_mode": "LIVE",
    "history_days": 90,
    "close_grace_ms": 2000,
    "kline_close_wait_ms": 15000,
    "live_close_window_ms": 60000,
    "freshness_ms": {            # engineering starting values
        "book_ticker": 5000,
        "mark_price": 5000,
        "open_interest": 180000,
        "depth": 5000,
        "kline_stream": 60000,
        "agg_trade": 60000,
    },
    "poll": {
        "open_interest_s": 60,
        "oi_hist_s": 300,
        "time_sync_s": 300,
        "exchange_info_s": 3600,
        "funding_check_s": 300,
        "concurrency": 4,                       # sembol başına yoklama (OI, OI geçmişi) en fazla bu kadar paralel
    },
    "book": {"snapshot_limit": 1000, "buffer_max": 20000, "bands_bps": [10, 25]},
    "spread": {"min_coverage": 0.9},
    "required_features": [
        "ohlcv", "returns", "volatility", "volume_ratio", "taker_imbalance",
        "quote", "book_bands", "spread_bar", "mark_basis", "funding_current",
        "funding_settled", "open_interest",
    ],
    "review": {"large_move_log_ret_1": 0.03},
    "clock": {"max_skew_ms": 1000},
    "ws": {
        "market_url": "wss://fstream.binance.com/market",
        "public_url": "wss://fstream.binance.com/public",
        "proactive_reconnect_s": 82800,
        "backoff_initial_s": 1.0,
        "backoff_max_s": 60.0,
        "stall_timeout_s": 30.0,
        "max_message_bytes": 4194304,
        # Belge (WebSocket Market Streams / Connect): bağlantı 24 saat geçerli, sunucu 3 dk'da bir ping, 10 dk
        # pong yoksa kopar, bağlantı başına <=1024 stream, gelen kontrol mesajı <=10/sn.  Akışlar bağlantı
        # adresinde (combined /stream?streams=...) verilir; bağlantı açıkken coin değişince yalnız değişen akışlar
        # SUBSCRIBE/UNSUBSCRIBE ile (DATA-003, live_subscribe) - yeniden bağlanırken toplu kontrol mesajı yok.
        "proactive_reconnect_jitter_s": 3600,   # bağlantılar aynı anda yenilenmesin: 23 sa - [0..1 sa] rastgele
        "connect_stagger_s": 1.0,               # tarama grupları sırayla bağlanır (aynı anda N bağlantı açılmaz)
        "ingest_queue_max": 20000,              # WS okuyucu -> işleyici arası sınırlı kuyruk (dolunca ölçülür)
        # DATA-003: tarama coin seti değişince bağlantı yeniden açılmaz; canlı bağlantıda SUBSCRIBE/UNSUBSCRIBE
        # (<= 4 kontrol mesajı/sn, mesaj başına <= 100 akış). Bağlantı kopunca adres zaten güncel listeyi taşır.
        "live_subscribe": True,
        # DATA-008: geri çekilme yalnız bu kadar ayakta kalan bağlantıdan sonra başa döner (art arda kopmada büyür);
        # süreç başına 5 dk'da en çok bağlantı denemesi (Binance IP sınırı 300 / 5 dk)
        "stable_after_s": 60.0,
        "max_connects_per_5m": 100,
    },
    "rest": {
        "base_url": "https://fapi.binance.com",
        "timeout_s": 10.0,
        "weight_budget_ratio": 0.5,
        # DATA-008 REST yedeği: piyasa WS bağlantısı düşük ve mark fiyatı 3 sn'den eskiyse premiumIndex ile 5 sn'de bir
        # mark çekilir (motor taze WS mark'ını her zaman tercih eder); risk değerlemesi ve çıkışlar körleşmesin
        "mark_fallback": True,
        "mark_fallback_s": 5.0,
        "mark_fallback_after_ms": 3000,
        # exchangeInfo rateLimits (REQUEST_WEIGHT) gelene kadar kullanılan başlangıç sınırı; gelince onun değeri
        # kullanılır ve kaynak arayüzde gösterilir.  Sunucunun X-MBX-USED-WEIGHT-1M başlığı da bütçeye işlenir.
        "default_weight_limit_1m": 2400,
        "max_concurrent_requests": 8,          # aynı anda ağda olan REST isteği (ayrı iş parçacığı havuzu)
        "max_retries": 5,                      # geçici hata (ağ / 5XX / 429) için bir geçişteki deneme sayısı
        "retry_base_s": 1.0,                   # üstel bekleme tabanı (+ jitter), tavan retry_cap_s
        "retry_cap_s": 60.0,
        "backfill_pass_delay_s": 300,          # deneme hakkı biten geçmiş yüklemesi bu süre sonra tekrar denenir
        "funding_page_limit": 200,             # fundingRate limit<=200 -> 500/5dk paylaşımlı sınır (>200 -> 100/5dk)
        # uç nokta istek pencereleri (Binance USDⓈ-M REST belgesi): ad -> {requests, window_s}
        "endpoint_limits": {
            "funding": {"requests": 500, "window_s": 300},        # fundingRate (limit<=200) + fundingInfo
            "funding_large": {"requests": 100, "window_s": 300},  # fundingRate limit>200
            "oihist": {"requests": 1000, "window_s": 300},        # /futures/data/openInterestHist
        },
        # aggTrade kimlik boşluğu REST ile (ağırlık 20) doldurulsun mu?  Doldurulan işlemler HİÇBİR özellikte
        # kullanılmıyor (yalnızca sayaç); boşluk her durumda sayılır ve gösterilir.
        "agg_trade_repair": False,
        "verify_spread_s": 20,                 # 15m kapanış doğrulama isteği semboller arasında bu süreye yayılır
        "premium_bulk": "auto",                # auto: sembolsüz premiumIndex (ağırlık 10) sembol başına toplamdan ucuzsa
        "symbolless_cache_s": {"/fapi/v1/fundingInfo": 3600, "/fapi/v1/exchangeInfo": 60},
    },
    # Piyasa verisinin geldiği ortam AÇIKÇA yazılır; emir ortamından farklıysa arayüzde etiketlenir.
    # MAINNET_PUBLIC: fapi.binance.com / fstream.binance.com halka açık piyasa verisi (anahtarsız, salt okunur).
    # Emirler binance_link.environments.TESTNET (Binance Demo) ortamına gider; ana ağa emir yoktur.
    "market_data": {
        "source_environment": "MAINNET_PUBLIC",
        "order_environment": "BINANCE_DEMO",
        "allow_cross_environment": True,       # mainnet verisi + demo emir: bilinçli seçim (etiketli)
        # DATA-010: tüm piyasa likidasyon akışı (!forceOrder@arr, tek akış) -> pakette "liquidations" (alt sınır)
        "liquidations": True,
        "order_env_info_refresh_s": 3600,      # Demo exchangeInfo (sembol kapsamı) yenileme
    },
    "storage": {
        "dir": "data",
        "raw_rotate_s": 3600,
        "raw_rotate_bytes": 134217728,
        "memory_klines": 400,
        "memory_packets": 50,
        "queue_max": 50000,
        # DATA-006 katmanlar (MQTP_DONANIM.md 'Disk rolleri'): ham kayıt önce SSD (dir/raw); raw_hot_days günden eski
        # gün klasörleri raw_cold_dir'e (kopyala + SHA-256 doğrula + sil).  backup_dir (USB harici): ham dosyalar
        # artımlı + *.db günlük tutarlı anlık görüntü; ayarlıysa yedekte olmayan gün soğuğa TAŞINMAZ.  Boş = kapalı.
        "raw_hot_days": 14,
        "raw_cold_dir": None,
        "backup_dir": None,
        "backup_keep_days": 14,
        "tiering_interval_s": 3600,
    },
    "archive": {
        "enabled": True,
        "base_url": "https://data.binance.vision",
        # path layout supplied in the task; not confirmed on a reachable official page
        "monthly_template": "data/futures/um/monthly/klines/{symbol}/15m/{symbol}-15m-{period}.zip",
        "daily_template": "data/futures/um/daily/klines/{symbol}/15m/{symbol}-15m-{period}.zip",
        "timeout_s": 30.0,
        # DATA-004: toplu indirilmiş (python -m data_agent.bulk) doğrulanmış arşiv klasörü; boşsa yalnız ağ.
        # Hedef PC: 1,8 TB HDD üzerinde bir klasör (MQTP_DONANIM.md).
        "cache_dir": None,
    },
    "server": {"host": "127.0.0.1", "port": 8787},
    # Performans: bol RAM / disk olan bilgisayar için önbellekler ve paralellik.  Dayanıklılık
    # (WAL günlükleme) değişmez; yalnızca bellek kullanımı artar.
    "performance": {
        "sqlite_cache_mb": 256,          # SQLite bağlantısı başına sayfa önbelleği
        "sqlite_mmap_mb": 1024,          # SQLite bellek eşlemeli okuma
        "sqlite_temp_store_memory": True,
        "backtest_workers": "auto",      # paralel backtest süreci; auto = CPU çekirdeği - 1 (1..16)
        "agent_record_window": 50000,    # ajan başına bellekte tutulan son kayıt (Ajan Kayıtları sayfası)
        "ingest_chunk_bars": 50,         # geçmiş mum sayfası bu kadarlık parçalarla işlenir (olay döngüsü bloklanmaz)
        "sqlite_synchronous": "NORMAL",  # ajan kayıt veritabanları (WAL): her yazımda fsync yok; Yürütme deposu FULL kalır
        # Çok çekirdek: WebSocket okuma (TLS, çerçeve, JSON ayrıştırma) ayrı bir "ağ sürecinde".  scan = taranan
        # coinlerin bağlantıları, all = çekirdek coinler dahil hepsi, off = eski davranış (tek süreç).  Veri atlanmaz.
        "feed_process": "scan",
        # GC: scheduled = otomatik tam toplama kapalı, her barın ortasında (açılış + gc_full_offset_s) bir tam toplama;
        # auto = Python varsayılanı.  Hedef PC ölçümü: tam toplama ort ~1 sn, rastgele anda karar yolunu durduruyordu.
        # DATA-011 2. dilim: veri işçileri.  0 = tek motor (bugünkü davranış).  N > 0: semboller N motora bölünür
        # (çekirdek coinler işçi 0'da).  transport: inproc (aynı süreç; arayüz testi) | process (ayrı çekirdekler).
        "data_workers": int(os.environ.get("MEMOBOT_DATA_WORKERS", "0") or 0),
        "data_worker_transport": os.environ.get("MEMOBOT_DATA_WORKER_TRANSPORT", "inproc"),
        "gc_mode": "scheduled",
        "gc_full_offset_s": 450,
        "raw_writer_thread": True,       # ham kayıt sıkıştırma + diske yazma ayrı iş parçacığında
        "proof_max_variants": 40,        # Kanıt Masası: bir backtest işinde en fazla bu kadar ek varyant koşusu
    },
    # Top-100 tarayıcı: stratejilerde seçilen (çekirdek BTC/ETH dışındaki) coinler için gerçek
    # Binance public verisi.  Liste = doğrulanmış ilk 100 USDⓈ-M perpetual (24s quoteVolume).
    # Bütün değerler mühendislik başlangıç değeridir; açıkça yazılır, sessizce seçilmez.
    "scanner": {
        "enabled": True,
        "max_symbols": 100,                  # çekirdek dışı en fazla taranan coin
        "skip_order_env_unsupported": True,  # Demo'da işlem görmeyen (listede yok / TRADING değil) coin taranmaz
        "symbols_per_connection": 20,        # WS bağlantısı başına coin (market: 3, public: 2 akış/coin)
        "depth_speed": "500ms",              # diff depth hızı (çekirdek: 100ms)
        "snapshot_limit": 100,               # REST /fapi/v1/depth seviye sayısı (ağırlık 5)
        "history": "WARM_NEED",              # geri doldurma = stratejilerin ısınma ihtiyacı (+1 gün)
        "use_archive": False,                # taranan coinlerde Public Data arşivi kullanılmaz (REST)
        "record_raw_streams": False,         # yüksek frekanslı akışlar ham kayda yazılmaz -> bu coinler REPLAY edilemez
        "policy_refresh_ms": 5000,           # haber politikası yeniden değerlendirme aralığı (taranan coin)
        "change_debounce_s": 5,              # seçim değişince bağlantı yenileme gecikmesi
        "remove_grace_s": 900,               # DATA-003: ilk-100 / üst sınır kenarındaki coin hemen çıkarılmaz (dalgalanma)
        "backfill_concurrency": 2,           # aynı anda geçmişi yüklenen coin (kuyruk; açık pozisyonlu coin önce)
        # Bakım marjı kademeleri Binance'ten (imzalı uç) alınmaz.  Taranan coinler için KONSERVATİF
        # VARSAYIM: yüksek MMR + düşük nominal tavan -> tasfiye fiyatı gerçekte olacağından YAKIN hesaplanır.
        "default_liquidation_brackets": [{"notional_cap": 5000, "mmr": 0.05, "maint_amount": 0},
                                         {"notional_cap": 25000, "mmr": 0.10, "maint_amount": 0}],
        "default_liquidation_bracket_source": "KONSERVATIF VARSAYIM (Binance tablosu degil) - taranan coinler",
        # haber kapsamı: coin'e özel kaynak yok; yalnızca makro / piyasa geneli kaynaklar gerekir
        "news_required_sources": ["fed_monetary", "fomc_calendar", "bls_calendar", "bls_cpi", "bls_empsit",
                                  "sec_press", "binance_announcements", "tether_news"],
    },
    # Strateji Koordinatörü (coordinator/).  Deterministik; LLM kullanılmaz.  Puan = kalite puanı, olasılık DEĞİL.
    # Common trailing stop (Risk Manager policy, risk_agent/trailing.py) - all strategies, every mode; only the
    # stop adapter differs per mode.  Starting candidate values, NOT optimal values; editable in the UI.
    "trailing_stop": {"enabled": True, "activation_r": 0.5, "atr_mult": 0.75, "atr_period": 14,
                      "management_interval": "15m", "settings_file": "trailing_stop.json"},
    # OPT-003.1 C8: multi-leg (PAIR / BASKET) execution - S17 / S19.  DEFAULT OFF.  While off, a PAIR / BASKET signal
    # is refused with MULTI_LEG_EXECUTION_NOT_ENABLED and nothing is sent.  Turning it on only makes the group engine
    # reachable; each strategy still has its own on/off switch.
    "multileg": {"enabled": False, "max_leg_execution_delay_ms": 3000, "max_partial_fill_duration_ms": 10000,
                 "max_leg_price_deviation_bps": 30.0, "max_hedge_error_pct": 5.0, "max_recovery_attempts": 2,
                 "max_unhedged_notional": 500.0, "max_recovery_cost": 5.0, "max_group_risk_usdt": 10.0,
                 "max_active_groups": 1},
    "coordinator": {
        "enabled": True,                    # SUITE10 ile; LEGACY motorda kullanılmaz
        "policy": {                         # arayüzden değiştirilebilir -> data/coordinator_policy.json (sürümlü)
            "position_policy": "HOLD_EXISTING",      # HOLD_EXISTING | SCORE_BASED_REPLACE
            "min_score_margin": 10.0,       # pozisyon yokken karşıt sinyallerde kazanan için asgari puan farkı
            "replace_score_margin": 15.0,   # SCORE_BASED_REPLACE: challenger, sahipten en az bu kadar yüksek olmalı
            "replace_confirm_bars": 2,      # challenger'ın kendi mum aralığında ardışık kapanmış sinyal sayısı
            "replace_cooldown_minutes": 240,
            "replace_allowed_in_live": False,
            "allow_same_direction_add": False,   # desteklenmiyor (sembol başına tek paper pozisyonu)
            "max_adds_per_position": 0,
            "unrated_single_signal": "ALLOW",    # ALLOW: çakışmasız tek sinyal puansızsa da Risk'e gider | BLOCK
            "min_score_to_open": None,      # None = kullanılmaz
            "signal_max_age_ms": 120000,    # mum kapanışından sonra sinyal en fazla bu kadar eski olabilir
        },
        "scoring": {
            "source": "BACKTEST",           # BACKTEST | PAPER (ayrı tutulur; LIVE sonucu yok)
            "require_funding": True,        # net sonuç funding dahil değilse UNRATED
            "cost_stress_bps_per_side": 5.0,  # maliyet dayanıklılığı: işlem başına ek (giriş+çıkış) maliyet
            "weights": {"expectancy_r": 0.30, "cost_robustness": 0.15, "drawdown": 0.20, "tail": 0.10,
                        "consistency": 0.15, "sample": 0.10},
            "normalization": {"expectancy_r_min": -0.20, "expectancy_r_max": 0.50,
                              "drawdown_r_best": 3.0, "drawdown_r_worst": 20.0,
                              "tail_r_best": -1.0, "tail_r_worst": -3.0},
            "gates": {"min_trades": 30, "min_windows": 3, "min_period_days": 60, "full_sample_trades": 150,
                      "windows": 4, "min_trades_per_window": 3},
            "confidence": {"medium_trades": 60, "high_trades": 120},
            "refresh_minutes": 10,
        },
    },
    # Binance Bağlantısı sayfası (binance_link/).  Adresler Binance USDⓈ-M resmi belgelerinden; ortamlar
    # birbirine karışmaz (koddaki sabit izin listesiyle de sınırlanır).  Emir gönderme kodu YOK.
    "binance_link": {
        "secrets_dir": "secrets",           # storage.dir altında; yalnızca şifreli kayıt (DPAPI / AES-GCM)
        # Bu aşamada ana ağ (LIVE) anahtarları kabul edilmez ve kullanılmaz: kaydetme, test, senkron kapalı.
        "live_keys_accepted": False,
        "testnet_exec_db": "testnet_exec.db",   # TESTNET/DEMO emir / işlem kayıtları (PAPER'dan ayrı)
        "recv_window_ms": 5000,
        "timeout_s": 10.0,
        "environments": {
            "TESTNET": {
                # General Info sayfası: REST https://demo-fapi.binance.com, WS wss://demo-fstream.binance.com.
                # Bazı belge sayfaları hâlâ testnet.binancefuture.com gösteriyor; ikisi de yalnızca TESTNET'te izinli.
                "rest_url": "https://demo-fapi.binance.com",
                "sapi_url": None,
                "allowed_hosts": ["demo-fapi.binance.com", "testnet.binancefuture.com"],
                "ws_private_template": "wss://demo-fstream.binance.com/private/ws?listenKey={listenKey}"
                                       "&events=ORDER_TRADE_UPDATE/ACCOUNT_UPDATE/ALGO_UPDATE",
                # yalnızca AYNI demo WS sunucusunda sırayla denenen yollar (ana ağa geçiş yok): üretimdeki yeni
                # /private biçimi (2026-03), olaysız biçimi ve eski /ws/<listenKey> biçimi.  Hangisinin bağlandığı
                # durum ekranında gösterilir; demo için belge yolu belirtmiyor (doğrulanmadı).
                "ws_private_templates": ["wss://demo-fstream.binance.com/private/ws?listenKey={listenKey}"
                                         "&events=ORDER_TRADE_UPDATE/ACCOUNT_UPDATE/ALGO_UPDATE",
                                         "wss://demo-fstream.binance.com/private/ws?listenKey={listenKey}",
                                         "wss://demo-fstream.binance.com/ws/{listenKey}"],
                "allowed_ws_hosts": ["demo-fstream.binance.com", "fstream.binancefuture.com"],
                "ws_verified": False,
                "note": "Testnet/Demo REST adresi Binance USDⓈ-M General Info sayfasından (https://demo-fapi.binance.com; "
                        "WS wss://demo-fstream.binance.com). Kullanıcı veri akışı yolu demo için belgede yazmıyor: "
                        "bağlanan yol durum ekranında gösterilir.",
            },
            "LIVE": {
                "rest_url": "https://fapi.binance.com",
                "sapi_url": "https://api.binance.com",       # yalnızca API anahtarı izinlerini OKUMAK için
                "allowed_hosts": ["fapi.binance.com", "api.binance.com"],
                "ws_private_template": "wss://fstream.binance.com/private/ws?listenKey={listenKey}"
                                       "&events=ORDER_TRADE_UPDATE/ACCOUNT_UPDATE",
                "allowed_ws_hosts": ["fstream.binance.com"],
                "ws_verified": True,
                "note": "Binance USDⓈ-M üretim adresleri; özel akış yeni /private yolu (eski /ws 2026-04-23'te kapandı).",
            },
        },
    },
    "risk": {
        "enabled": True,
        # paper capital allocated to the bot; None = unknown -> no new entries (ACCOUNT_STATE_UNKNOWN)
        "bot_capital_usdt": None,
        "normal": {"risk_per_trade_pct": 0.25, "total_reserved_risk_pct": 0.50},
        "reduced": {"enter_drawdown_pct": 3.0, "exit_drawdown_pct": 2.0,
                    "risk_per_trade_pct": 0.125, "total_reserved_risk_pct": 0.25},
        "max_positions": 2,                  # open positions + pending entries
        "max_per_symbol": 1,
        "max_gross_notional_x_equity": 1.0,
        "margin_mode": "ISOLATED",
        "max_leverage": 20.0,                # hard cap for the Risk Ayarları leverage field
        "leverage": 3.0,                     # simulated isolated leverage (<= max_leverage)
        "max_margin_per_trade_usdt": 0,      # işlem başı azami teminat (USDT); 0 = kapalı (arayüzden ayarlanır)
        "daily_loss_limit_pct": 1.50,
        "day_timezone": "Europe/Istanbul",
        "drawdown_lock_pct": 6.0,
        "manual_reset_enabled": True,
        "stop_trigger": None,                # MARK_PRICE | CONTRACT_PRICE; must be chosen explicitly
        "valuation_price": "MARK_PRICE",     # unrealised PnL valuation
        "price_max_age_ms": 5000,
        "approval_ttl_ms": 60000,            # an approval is usable for the simulated order only this long
        "costs": {"taker_fee_bps": 5.0, "entry_slippage_bps": 2.0, "stop_slippage_bps": 5.0,
                  "funding_allowance_bps": 1.0,
                  "conservative_defaults": {"taker_fee_bps": 5.0, "entry_slippage_bps": 5.0,
                                            "stop_slippage_bps": 10.0, "funding_allowance_bps": 3.0}},
        "liquidation": {"min_buffer_pct_of_price": 0.5, "brackets": {}, "brackets_source": None},
    },
    # Giriş korumaları (risk_agent/guards.py): yalnızca YENİ girişi engeller; stop / çıkış / açık pozisyon etkilenmez.
    # Varsayılan KAPALI: önce Backtest Laboratuvarı ve günlük rapordaki "olsaydı" raporuna bakılır, sonra açılır.
    "entry_guards": {"enabled": False, "stops_in_row": 3, "stops_in_row_cooldown_min": 120, "daily_stop_limit": 8,
                     "low_profit_lookback": 6, "low_profit_block_h": 12},
    # Uzaktan (Tailscale Serve) yapılabilecek işlemler: yalnızca MANUEL POZİSYON KAPATMA, yalnızca burada yazılı
    # Tailscale hesapları için.  Boş liste = kapalı (yalnızca bu bilgisayardan).  Kimlik, Tailscale Serve'ün eklediği
    # Tailscale-User-Login başlığından okunur (Serve istemciden gelen kopyayı siler; Funnel trafiğinde yoktur).
    "remote_control": {"tailscale_logins": []},
    "orchestrator": {
        "enabled": True,
        "mode": None,                       # BINANCE_DEMO for the live runner (must be explicit); the
                                            # replay command runs HISTORICAL_REPLAY explicitly
        "rank_window_ms": 1500,             # simultaneous candidates ranked by coordinator score before Risk
        "allow_test_fixture": False,        # TEST_FIXTURE only in test configuration
        "timeouts_ms": {"data": 2000, "news": 2000, "strategy": 2000, "risk": 1000, "execution": 1000,
                        "coordinator": 1000},
        "agent_error_hold_ms": 60000,       # after a Data/News agent error: no new entries for this long
    },
    "execution": {
        "enabled": True,
        # PAPER ONLY.  Every value below is a simulation assumption, not a measurement.
        "simulated_latency_ms": 250,        # order / cancel travel time assumed by the simulator
        "taker_fee_rate": None,             # fraction (0.0005 = 5 bps); Binance fee depends on the account tier:
                                            # unset -> SIM_CONFIG_INCOMPLETE (no new paper entries)
        "fee_rate_source": None,            # where the configured fee rate comes from (free text)
        "max_entry_slippage_bps": 10.0,     # worst entry price vs the touch at order arrival; never exceeded
        "entry_remainder": "WORK_UNTIL_WINDOW",   # or CANCEL (IOC-like): unfilled remainder handling
        "entry_fill_window_ms": 2000,       # remainder sweeps (taker, on NEW book updates) only this long
        "book_max_age_ms": 2000,            # local order book older than this -> no entry / no exit fill
        "quote_max_age_ms": 5000,
        "trigger_price_source": None,       # MARK_PRICE | CONTRACT_PRICE for stop AND target; must be explicit
        "trigger_price_max_age_ms": 5000,
        "candle": {"slippage_bps": 2.0,     # CANDLE_APPROXIMATION only (no spread / depth data)
                   "entry_fill": "NEXT_BAR_CLOSE"},   # or NEXT_BAR_OPEN (Backtest Laboratuvarı)
    },
    "strategy": {
        "enabled": True,
        "warmup_bars": 500,                 # contiguous closed bars before any evaluation
        "engine": "LEGACY",                 # LEGACY (3 strategies) | SUITE10 (Memobot 10-strategy suite)
        "settings_file": "strategy_settings.json",   # SUITE10 per-strategy settings, inside storage.dir
        "strategies": ["S1_EMA_PULLBACK", "S2_EMA_CROSS", "S4_TD9_PULLBACK"],
        "owner_priority": ["S1_EMA_PULLBACK", "S4_TD9_PULLBACK", "S2_EMA_CROSS"],
        "target_r": 2.0,
        "signal_valid_bars": 1,             # valid until the next 15m bar close
        "s1": {"distance_filter": True, "max_entry_distance_atr": 1.0, "confirm_bars": 4,
               "stop_atr_buffer": 0.25},
        "s2": {"adx_filter": True, "adx_min": 18.0, "adx_rising_bars": 3, "stop_atr": 1.5},
        "s4": {"structural_invalidation": True, "perfected_only": False, "confirm_bars": 4,
               "stop_atr_buffer": 0.25},
        "news_policy": "EVENT_GATED_V1",    # TECHNICAL_ONLY | CALENDAR_ONLY | CALENDAR_DIRECTIONAL | EVENT_GATED_V1
        "policy": {
            "pre_event_wait_min": 15,
            "press_conference_assumed_min": 45,
            "scheduled_topics": ["fomc_decision", "fomc_press", "cpi", "empsit"],
            "scheduled_overrides": [],      # [{topic, start_utc, end_utc|null, source_url, note}] user supplied
            "direction_effect_min": 30,
            "direction_min_wait_min": 5,
            "direction_confirm_atr": 0.25,
            "direction_allow": ["ETF_EVENT", "REGULATORY_DECISION"],
            "quote_max_age_ms": 5000,
            "halt_max_age_h": 24,
            "halt_accept_secondary_reported": False,
            "coverage_required": True,
        },
        "sim": {
            "fill_model_quotes": "FIRST_QUOTE_AFTER_AVAILABLE",
            "fill_model_ohlc": "NEXT_BAR_CLOSE",
            "taker_fee_bps": 5.0,           # assumption; check Binance's current USDⓈ-M fee schedule
            "slippage_bps_ohlc": 2.0,       # OHLC-only fills (no spread data); quote fills use bid/ask
            "slippage_bps_quotes": 0.0,     # bid/ask already contains the spread; not counted twice
            "max_fill_delay_ms": 60000,
            "same_bar_rule": "STOP_FIRST",
            "funding": "REALIZED_FROM_RECORDS",
        },
    },
    "news": {
        "enabled": True,
        "user_agent": "tradebot-news-agent/1.0 (paper trading research; contact: set news.contact)",
        "contact": "",
        "rss_interval_s": 60,            # default RSS poll interval (task requirement)
        "calendar_interval_s": 21600,    # calendars change rarely
        "page_interval_s": 300,          # keyless Binance / Tether pages: controlled, slower
        "timeout_s": 15.0,
        "backoff_initial_s": 30.0,
        "backoff_max_s": 1800.0,
        "history_load_age_s": 21600,     # items older than this at first sight = history load
        "retention_days": 21,
        "llm": {"provider": "none", "model": "", "required": False, "timeout_s": 30.0},
        # healthy = last successful check not older than max(3 x interval, 300 s)
        "required_sources": {
            "BTCUSDT": ["fed_monetary", "fomc_calendar", "bls_calendar", "bls_cpi", "bls_empsit",
                        "sec_press", "binance_announcements", "bitcoincore_announcements", "tether_news"],
            "ETHUSDT": ["fed_monetary", "fomc_calendar", "bls_calendar", "bls_cpi", "bls_empsit",
                        "sec_press", "binance_announcements", "ef_blog", "tether_news"],
        },
        "disabled_sources": [],
    },
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def to_ns(d):
    if isinstance(d, dict):
        return SimpleNamespace(**{k: to_ns(v) for k, v in d.items()})
    return d


def load_config(path: str | None = None, overrides: dict | None = None) -> SimpleNamespace:
    data = copy.deepcopy(DEFAULTS)
    if path:
        import yaml
        with open(path, "r", encoding="utf-8") as fh:
            data = _merge(data, yaml.safe_load(fh) or {})
        # Makineye özel ayar (disk yolları vb.): config.yaml'ın yanındaki config.local.yaml, Git'e girmez.
        local = os.path.join(os.path.dirname(os.path.abspath(path)), "config.local.yaml")
        if os.path.isfile(local):
            with open(local, "r", encoding="utf-8") as fh:
                data = _merge(data, yaml.safe_load(fh) or {})
    if overrides:
        data = _merge(data, overrides)
    _check_perf(data)
    ns = to_ns(data)
    ns.raw = data
    return ns


ENV_HOSTS = {"MAINNET_PUBLIC": {"rest": {"fapi.binance.com"}, "ws": {"fstream.binance.com"}},
             "BINANCE_DEMO": {"rest": {"demo-fapi.binance.com", "testnet.binancefuture.com"},
                              "ws": {"demo-fstream.binance.com", "fstream.binancefuture.com"}}}


def _check_market_data(data: dict) -> list[str]:
    """The data source environment must be written down and must match the hosts actually used
    (no silent mix of environments)."""
    from urllib.parse import urlsplit
    md = data.get("market_data") or {}
    env = md.get("source_environment")
    if env not in ENV_HOSTS:
        return [f"market_data.source_environment {sorted(ENV_HOSTS)} değerlerinden biri olmalı (yazılmamış / {env!r})"]
    errs = []
    host = urlsplit(str((data.get("rest") or {}).get("base_url", ""))).hostname
    if host not in ENV_HOSTS[env]["rest"]:
        errs.append(f"rest.base_url ({host}) market_data.source_environment={env} ile uyuşmuyor")
    for k in ("market_url", "public_url"):
        h = urlsplit(str((data.get("ws") or {}).get(k, ""))).hostname
        if h not in ENV_HOSTS[env]["ws"]:
            errs.append(f"ws.{k} ({h}) market_data.source_environment={env} ile uyuşmuyor")
    if md.get("order_environment") not in ENV_HOSTS:
        errs.append("market_data.order_environment yazılmalı (BINANCE_DEMO)")
    elif md["order_environment"] != env and not md.get("allow_cross_environment"):
        errs.append("piyasa verisi ortamı emir ortamından farklı: market_data.allow_cross_environment açıkça true olmalı")
    return errs


def _check_perf(data: dict) -> None:
    """The performance keys added for the data-flow stage: a wrong value is an error, never a silent default."""
    perf, sc = data.get("performance") or {}, data.get("scanner") or {}
    errs = []
    if str(perf.get("sqlite_synchronous", "NORMAL")).upper() not in ("NORMAL", "FULL"):
        errs.append("performance.sqlite_synchronous NORMAL veya FULL olmalı")
    v = perf.get("ingest_chunk_bars", 50)
    if isinstance(v, bool) or not isinstance(v, int) or not 10 <= v <= 1500:
        errs.append("performance.ingest_chunk_bars 10..1500 arası tam sayı olmalı")
    from risk_agent.guards import validate as _vg
    errs += _vg(data.get("entry_guards") or {}) if isinstance(data.get("entry_guards", {}), dict) else \
        ["entry_guards bir bölüm (anahtar: değer) olmalı"]
    ml = data.get("multileg")
    if ml is not None and not isinstance(ml, dict):
        errs.append("multileg bir bölüm (anahtar: değer) olmalı")
    elif isinstance(ml, dict):
        if not isinstance(ml.get("enabled", False), bool):
            errs.append("multileg.enabled true/false olmalı")
        for k, lo, hi in (("max_leg_execution_delay_ms", 100, 60_000), ("max_partial_fill_duration_ms", 100, 600_000),
                          ("max_leg_price_deviation_bps", 1, 1000), ("max_hedge_error_pct", 0.1, 50),
                          ("max_recovery_attempts", 0, 10), ("max_unhedged_notional", 0, 1e6),
                          ("max_recovery_cost", 0, 1e5), ("max_group_risk_usdt", 0, 1e5),
                          ("max_active_groups", 0, 20)):
            v = ml.get(k, lo)
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
                errs.append(f"multileg.{k} {lo:g}–{hi:g} arası sayı olmalı")
    rc = data.get("remote_control") or {}
    lg = rc.get("tailscale_logins", []) if isinstance(rc, dict) else None
    if not isinstance(lg, list) or not all(isinstance(x, str) and "@" in x and x.strip() == x and x for x in lg):
        errs.append("remote_control.tailscale_logins Tailscale hesap adreslerinin listesi olmalı (örn. [\"ad@gmail.com\"])")
    if str(perf.get("gc_mode", "scheduled")) not in ("scheduled", "auto"):
        errs.append("performance.gc_mode scheduled / auto olmalı")
    if not 60 <= float(perf.get("gc_full_offset_s", 450)) <= 840:
        errs.append("performance.gc_full_offset_s 60..840 olmalı (karar anlarından uzak)")
    if str(perf.get("feed_process", "scan")) not in ("scan", "all", "off"):
        errs.append("performance.feed_process scan / all / off olmalı")
    if not isinstance(perf.get("raw_writer_thread", True), bool):
        errs.append("performance.raw_writer_thread true / false olmalı")
    v = sc.get("backfill_concurrency", 2)
    if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 16:
        errs.append("scanner.backfill_concurrency 1..16 arası tam sayı olmalı")
    errs += _check_market_data(data)
    rest = data.get("rest") or {}
    for k, lo, hi in (("max_concurrent_requests", 1, 64), ("max_retries", 0, 20), ("funding_page_limit", 1, 1000)):
        v = rest.get(k)
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            errs.append(f"rest.{k} {lo}..{hi} arası tam sayı olmalı")
    if str(rest.get("premium_bulk")) not in ("auto", "always", "never"):
        errs.append("rest.premium_bulk auto / always / never olmalı")
    if errs:
        raise ValueError("config.yaml: " + "; ".join(errs))
