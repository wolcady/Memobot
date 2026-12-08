# CLAUDE_NOTLAR — Memobot çalışma notu (06.12.2026, OPT-004 T32 sonrası)

Yeni bir sohbet açıldığında ilk okunacak dosya bu. Botun tamamını okuma: yalnızca o işe gereken dosyaları aç.
Dosya iki bölüm: **SABİT** (nadiren değişir, kendin güncelleme) ve **DİNAMİK** (her oturum sonunda burayı güncelle).

---
# SABİT (değişmez — nadiren güncellenir)
---

## Ortam
- Kurulum: `D:\memobot_tam_2026-11-28_portfoy\tradebot` (Windows laptop, Python 3.12.10 — 08.12.2026 ölçümü; CI ve bulut da 3.12).
- Botu başlat: `MEMOBOT_BASLAT.bat` (testsiz: `MEMOBOT_BASLAT.bat hizli`). Durdur: `MEMOBOT_DURDUR.bat`.
- Arayüz: http://127.0.0.1:8787/. Uzaktan erişim Tailscale serve ile; manuel kapatma için izinli hesap `remote_control.tailscale_logins`.
- Mod: BINANCE_DEMO. LIVE kilitli. Checkpoint klasörleri: `D:\memobot_tam_2026-11-28_portfoy\CHECKPOINT_*`.
- Yama teslimi: Claude `diff -ru` (patch -p1) ve/veya zip verir; kullanıcı kendisi uygular. `config.yaml` ve `data\` asla zip'e girmez.
- Testler: Claude yalnızca değişen dosyaların testlerini çalıştırır. Tam paketi kullanıcı koşar: `python -m pytest -q -p no:cacheprovider` (≈770 test).

## Mimari (dosya haritası)
- Akış: Veri Ajanı → Haber → Strateji Ajanı → Koordinatör → Orkestratör → Risk Ajanı → kill-switch / giriş kapıları → Yürütme (Binance Demo).
- Veri: `data_agent/` (runner, engine, feedproc, config, main). Haber: `newshub/`, `news_agent/`.
- Strateji: `strategy_agent/suite/` (strategies.py S01–S16, s17_19.py, pairs_s17.py, xs_s19.py, optfilters.py, settings.py, agent.py).
- Koordinatör: `coordinator/`. Orkestratör: `orchestrator/orchestrator.py`, `signal_score.py`, `decision_snapshot.py`, `stat_shadow.py`.
- Risk: `risk_agent/manager.py` (limitler, rezervasyon, `reserve_group`), `guards.py` (giriş korumaları), `trailing.py`, `trail_methods.py`.
- Yürütme: `execution_agent/` (agent.py, demo.py, group_engine.py, multileg.py). Binance: `binance_link/` (testnet_exec.py, ledger.py, lifecycle.py, fees.py, group_adapter.py).
- Raporlar: `reports/daily.py`, `reports/diagnostic.py`. Backtest: `backtest/` (engine.py, proof.py, multileg_bt.py) + `memobot/backtest_service.py`.
- İstatistik: `statlib/` (35 model, hepsi OFF/OBSERVE/SHADOW). API: `memobot/api.py`. Arayüz: `ui/index.html` (6 bölüm: Pano, İşlemler, Stratejiler, Araştırma, Piyasa, Ayarlar).

## Subagent kullanımı (geliştirme ajanları, Memobot'un 5 ajanından ayrı)
`tradebot/.claude/agents/`: **architect** (opus, plan/mimari/zor hata ayıklama),
**coder** (sonnet, standart kod/test, varsayılan), **grunt** (haiku, saf mekanik iş).
Akış: plan → architect, onay sonrası kod/test → coder; emin değilsen coder'dan başla.
Değişmez kurallar hangi subagent çalışırsa çalışsın geçerli.

## Değişmez kurallar (kısa)
- Mainnet'e / LIVE'a emir yok; LIVE kilidi kalır. Demo'ya test emri yalnızca kullanıcı onayıyla.
- Risk Ajanı onayı olmadan emir yok. Kill-switch yeni girişleri durdurur, kapanışları engellemez, kendiliğinden sıfırlanmaz.
- Stratejiler Risk / Haber kontrollerini aşamaz. İkinci risk / emir / stop / backtest motoru kurulmaz.
- S01–S16 kuralları, risk limitleri ve kullanıcının kayıtlı ayarları onaysız değişmez; limitler asla gevşetilmez; stop genişlerse miktar azalır.
- Yeni filtre / model varsayılan OFF / OBSERVE / SHADOW. S17–S19 kapalı (`multileg.enabled: false`).
- Sentetik veri yalnızca testlerde (etiketli). Eksik veri sıfır sayılmaz → UNRATED + gerekçe. Fiyat, sonuç, test sonucu uydurulmaz; çalıştırılmayan test "geçti" denmez.
- Anahtarlar / secret / token loglara, arayüze, raporlara yazılmaz. Önceki raporların üzerine yazılmaz. Kârlılık iddiası yok.
- Veri akışı durum alanı (Veri Ajanı paneli, Veri / Ajan Durumu sayfası) değiştirilmez.
- Botu yeniden başlatma kararı kullanıcınındır.

---
# DİNAMİK (çalışma geçmişi — her oturum sonunda güncelle)
---

## OPT durumu
- **OPT-004: DURAKLATILDI** (karar: kullanıcı, 06.12.2026). Kalan T19–T24, T28/29, T33–T34 işleri şimdilik yapılmayacak.
  Kullanıcı açıkça "OPT-004'e dön" demedikçe bu işe tekrar başlanmaz. Aşağıdaki yamalar/açık konular/sıradaki-iş
  geçmiş kayıt olarak kalır; yeni bir OPT başlarsa bu bölüm yeni OPT için sıfırdan güncellenir.

## Uygulanan son yamalar (05.12)
- **ADIM1:** S17/S19 grupları standart hatta (Orkestratör → haber → `reserve_group` → kill-switch → bacaklar); paralel RiskBook yok; `multileg_bt.py` ana veri yolunda. `/api/backtest/multileg`.
- **ADIM2:** T06 `risk_status`, T14 ekonomik filtre (SHADOW), T16/T17 puan monotonluğu, T30 `lifecycle.error_class`.
- **ADIM4:** CUTOFF_IN_FUTURE düzeltmeleri; yeniden bağlanınca `RECONNECT_RECONCILIATION_PENDING`; korumalar `base_revision` ile 409; rapor `eod_reconciliation`, `cycle_funnel`.
- **OPT-004 T07/T08:** `decision_snapshot.integrity()`; `StrategyStore.put` farklı içeriği reddeder; `reports/eod_snapshot.py` (hash + `verify`). UI → T31.
- **OPT-004 T02–T05, T09:** cutoff testleri (saha örneklemi küçük → yeniden denetle), reconcile/SENDING, guards kapsam yeniden hesabı, stop sayaçları, `latency_report`, `RiskAgentBook` ana döngüde. Ayrıntı: `OPT004_TASKS.md`.
- Bilinen not: `data/entry_guards.json` `enabled: false` kayıtlı; `test_opt0031_guards_enforced.py::test_saved_settings_file_is_valid_and_enabled` bu yüzden kalıyor. Karar kullanıcının.

- **T10–T18 (06.12):** T10 stop yeniden boyutlama/`UNVERIFIED`/`CLOSE_INTERRUPTED`; T12 maliyet dahil başabaş; T13 `profit_protection`; T15 `AdaptiveRegime` `H01_MODE="OBSERVE"`; T11 `trail_methods.excursions`; T18 `optfilters.py` 1.2.0 (hepsi OFF, S01 hash sabit). Testler `test_opt004_t10…t18.py`.
- **OPT-004 T26/T27/T31 (06.12):** T26 `reports/signal_diag.py` (salt okunur 8 aşamalı huni); T27 `memobot/cohorts.py` + hash zincirli `strategy_settings_history.jsonl` (cohort = strateji+kod+config_hash+market; n<20 INSUFFICIENT_SAMPLE); T31 UI Rapor özeti + Strateji/Backtest ayarı sekmeleri (override ayrı `data/backtest_strategy_settings.json`, yalnız fark; canlı ayar değişmez). Testler `test_opt004_t26/t27/t31.py`.
- **OPT-004 T32 (06.12):** `backtest/opt004.py` (saf yardımcılar, çalışma zamanı kodunu çağırır): maliyet (yarı-spread kaymaya bir kez), config hash/sürümler, SM modları (giriş etkilenmez), evren kapsamı (arşiv yoksa UNRATED), MFE/MAE + maliyet başabaş, kâr koruma, cohort, H04 SHADOW, STOP_FIRST belirsizliği, S18 alt-modları. `multileg_bt` 1.2.0 tarihsel üyelik + group_id/bacak/recovery. Proof `FABL` filtre ablasyonu. Yeni isteğe bağlı alanlar `spread_bps/include_spread/entry_fill/opt004_report` (UI'da). `test_opt004_t32.py` (20). Ayrıntı `OPT004_TASKS.md`.
## Açık konular (T10–T13, T15, T18, T26, T27, T31, T32)
- T32: backtest KOŞULMADI; kısmi TP aday mum motorunda YOK (not_simulated); Entry Guards backtestte yalnız Kanıt Masası 'olsaydı'; S17/S19 ayrı 1h simülasyon (Demo recovery yok); S18 alt-mod eşleşmesi gerçek koşuyla doğrulanmadı; arşiv eski dönemi kapsamaz (UNRATED); override'lı koşu karşılaştırması / matches_current_settings / override→canlı kopya yok.
- T31: UI tarayıcıda görülmedi; HTTP rotaları denenmedi; maliyet live-eşdeğer UNRATED (T29 kodu YOK); immutable_conflicts süreç ömürlü.
- T26: UI/gerçek depo denenmedi; koordinatör kaybeden nedenini kaydetmiyor; S11 `NOT_BAR_DRIVEN`, S17/S19 grup ve API yürütme aşaması UNRATED. Tam paket T33'te.
- T11: `group_id` ledger'da yok (grup yalnız gross); intrabar belirsiz; `trigger_basis` doğrulanmadı. T18: `stop_mult` `target_r`'yi ayarlamaz; bekleyen `confirm` yeniden başlayınca kaybolur; canlı/UI doğrulanmadı.
- T13: MFE 15m mum; gerçek depoyla denenmedi. T15: OBSERVE yeniden başlayınca CPU ekler; snapshot `statistics.market_regime` hep null.
- `reconcile_orphans` bellekte; `STOP_UNVERIFIED`/`CLOSE_INTERRUPTED` mesaj/UI doğrulanmadı; Demo'da denenmedi.
- T12: funding tamponu yok; giriş ücreti qty azalınca orantılanmıyor (muhafazakâr); kısmi TP grup başabaşı bağlı değil; gerçek depoyla denenmedi.

## Sıradaki iş
OPT-004 **duraklatıldı** — yukarıdaki "OPT durumu"na bak. Kalanlar (tamamlanmadıysa, ileride OPT-004 yeniden açılırsa
bakılacak): T05, T07–T13, T15, T18, T25–T27, T31 tamam; T19–T24 strateji filtreleri (hepsi OFF), T28 (kısmi) / T29
(yok) funnel / maliyet raporu, T33–T34 testler ve final rapor. Ayrıntı: `OPT004_TASKS.md`.
OPT-005 başladı. T01 (filtre veri eksikliği teşhisi) tamam: yeniden başlatma geçmişi artık filtre ısınmasını da
kapsar (warm_need), eksik değer WARMUP / DATA_MISSING olarak ayrılır (optfilters 1.3.0). Laptop kayıtlarıyla
doğrulanmadı (cihaz bağlı değildi): 07.12 sayıları yeni etiketlerle bir sonraki raporda kontrol edilmeli.
