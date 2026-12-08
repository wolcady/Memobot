# MQTP AUD-001 — Memobot sistem haritası (08.12.2026, `mqtp` dalı)

Kaynak: statik AST taraması (`python tools/system_map.py` → `MQTP_SYSTEM_MAP.json`) + kaynak kod okuması.
Kod çalıştırılmadı; laptoptaki `config.yaml` / `data\` görülmedi (durumlar repodaki config'e göre).
Yeniden üretmek için script'i çalıştır; JSON'da modül başına iç/dış import, geç (lazy) import, giriş noktası, sınıflar var.

## Boyut
17 paket · 191 modül · ~54,4 bin satır (tests/ hariç; tests/ 110 dosya, ~23 bin satır).

| Paket | Modül | Satır | Rol |
|---|---|---|---|
| data_agent | 35 | 8,3k | Veri Ajanı + **kompozisyon kökü** (`main.py`, `runner.LiveRunner`), WS/REST, arşiv, HTTP sunucu |
| strategy_agent | 27 | 8,5k | Strateji Ajanı; `suite/` S01–S21 (SUITE10 motoru), S11 lead-lag, S17 çiftler, S19 kesitsel |
| memobot | 22 | 6,7k | Servisler: API, backtest, optimizer, bulut senk., tuner, tarayıcı, piyasa |
| binance_link | 10 | 4,9k | Binance Demo/Testnet emir, defter, yaşam döngüsü, ücretler, anahtar saklama |
| reports | 9 | 3,9k | Günlük/teşhis rapor, EOD snapshot, sinyal hunisi |
| execution_agent | 13 | 3,5k | Yürütme (demo, grup/çok bacak, mum yaklaşımı) |
| risk_agent | 8 | 3,3k | Risk limitleri, rezervasyon, giriş korumaları, takip eden stop |
| orchestrator | 9 | 2,8k | Ajan sırası, karar snapshot, sinyal puanı, istatistik gölgesi |
| news_agent / newshub | 13 / 6 | 2,7k / 1,3k | Haber toplama, olay kapısı, FinBERT gölge |
| backtest | 7 | 2,3k | Mum motoru, kanıt (proof), çok bacak backtest |
| statlib | 5 | 1,8k | 35 istatistik modeli (SM01–SM35), **bağımsız** (iç bağımlılık yok) |
| notify | 7 | 1,5k | Telegram + grafik |
| coordinator | 3 | 1,2k | Stratejiler arası aday seçimi / puan |
| tools | 9 | 1,0k | Bekçi, supervisor, bulut optimizasyon, denetim script'leri |
| optimizer | 7 | 0,6k | Optuna arama, kapılar (`gates.py`), doğrulama |

## Çalışma zamanı akışı (canlı, BINANCE_DEMO)
```
Binance public WS/REST ──► data_agent (feedproc ayrı süreç → ingest → Engine → Pipeline)
   arşiv (Public Data) ─┘        │ bar_closed paketi (+ veri kalitesi, cutoff)
                                 ▼
Haber (news_agent/newshub) ──► Orkestratör._run_bar:
                                 WAITING_FOR_DATA → WAITING_FOR_NEWS → strategy.on_bar
                                 → coordinator.decide → signal_score / stat_shadow (gölge)
                                 → risk (reserve / reserve_group) → kill-switch + giriş korumaları
                                 → execution_agent → binance_link (Demo emir, OCO stop, takip stop)
                                 ▼
             SQLite depolar (agent, strategy, coordinator, orchestrator, risk, exec, news, reports, testnet_exec .db)
                                 ▼
     memobot.api + data_agent.server → ui/index.html  ·  reports → e-posta  ·  notify → Telegram
```
- Ek döngüler: S11 kendi 1m beslemesi + 10 dk saat (`memobot/s11_service`, ayrı süreç); top-100 tarayıcı (`memobot/scan`);
  takip eden stop her bar/mark fiyatında (orkestratör); haber duygu gölgesi (FinBERT, ayrı iş parçacığı).
- Araştırma hattı (canlıdan ayrı): `memobot/backtest_service` (ProcessPool) · `optimizer/` (Optuna) ·
  GitHub Actions `otomatik-backtest.yml` → şifreli sonuç → `memobot/cloud_sync` → `tuner` (kapılar → kullanıcı onayı).
- Operasyon: `tools/supervisor.py` + `bekci.py` (`main`'i çeker, yeniden başlatır), `.bat` başlatıcılar.

## Bağımlılık bulguları
- Dış kütüphaneler: yaml, jsonschema, defusedxml, numpy, optuna, cryptography, matplotlib, torch, transformers
  (+ referencing). pandas/scipy/sklearn/statsmodels **yok**; istatistik `statlib`'de numpy ile elle yazılmış.
- `data_agent` tüm ajanlara bağlı görünür, ama hepsi `LiveRunner/main` içinde **geç import** (kompozisyon kökü).
  Geç importlar sayılınca 16 paket çevrimi var; yalnız modül başı importlar sayılınca 2:
  - `data_agent.minute → strategy_agent.leadlag` (veri katmanı strateji koduna bağlı) — teknik borç (AUD-005).
  - `memobot.tuner → optimizer` ↔ `optimizer.runner → memobot.backtest_service` — teknik borç (AUD-005).
- `statlib` 16 modülde kullanılıyor (orchestrator.stat_shadow / signal_score, coordinator.scoring, backtest, optimizer,
  strategy_agent S17/regime/optfilters); kendisi hiçbir iç pakete bağlı değil → RES-001 için iyi temel.

## MQTP fazlarına bağlantı (nerede ne var)
| Faz | Mevcut yer |
|---|---|
| DATA | `data_agent/` (ws, rest, archive, engine, pipeline, feedproc, storage, rawstore) |
| RES / VAL | `optimizer/` (Optuna, `gates.py`, `validate.py`), `backtest/proof.py`, `memobot/tuner.py`, `memobot/cohorts.py` |
| VOL / REG / PROB / RISK | `statlib` (SM16 GARCH, SM18 HMM, SM22/23 kalibrasyon, SM30 Ledoit-Wolf, SM31, SM25), `strategy_agent/suite/regime.py`, `risk_agent/` |
| STAT | `strategy_agent/suite/pairs_s17.py`, `xs_s19.py`, `s17_19.py`, `execution_agent/multileg.py` (`multileg.enabled: false` varsayılan) |
| ORCH | `orchestrator/`, `coordinator/` |
| NEWS | `news_agent/` (sentiment gölge), `newshub/` |
| EXEC | `execution_agent/`, `binance_link/`, `risk_agent/trailing.py` |
| REP / INFRA | `reports/`, `notify/`, `ui/`, `tools/`, `.github/workflows/` |
