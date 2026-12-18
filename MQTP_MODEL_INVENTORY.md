# MQTP AUD-002 — 35 istatistik modeli envanteri (08.12.2026, `mqtp` dalı)

Kaynak: `python tools/model_inventory.py` → `MQTP_MODEL_INVENTORY.json` (modül başına formül, girdi, parametre
sınırları, min. örneklem, maliyet, yetenekler, bağımlılıklar, durumlar, doğrudan çağıranlar, testler, plan görevi).
Kayıt: `statlib/registry.py` (statlib-1.1.0). Motor: `statlib/engine.py` (`data/stat_models.json`).

## Özet
- 35/35 **MATHEMATICALLY_VALIDATED** (bilinen değerlere karşı birim testli), 35/35 ekonomik doğrulama **NOT_EVALUATED**.
- 31 bar başı (önbellekli), 4 çevrimdışı (SM25 Monte Carlo, SM29 VAR, SM30 Granger, SM32 PBO).
- Motor varsayılanı: genel anahtar KAPALI, her model `OFF`. Modlar OFF/OBSERVE/SHADOW; ACTIVE reddedilir.
  Karar modları (SCORE_MODIFIER, ENTRY_FILTER, EXIT_ASSIST, RISK_ASSIST) kodda **bağlı değil**
  (`WIRED_DECISION_MODES = ()`): motor üzerinden hiçbir model işlem kararını değiştiremez.
- Her modelin en az 1 testi var (`test_opt003_statlib.py`, `test_opt0031_models.py`, `test_opt0031_registry.py`).

## Önemli bulgu: motoru atlayan doğrudan kullanım
Motorun OFF/OBSERVE/SHADOW modu yalnız motor üzerinden çalışmayı yönetir. 12 modelin fonksiyonu başka kodda
**doğrudan** çağrılıyor; bu kullanımlar motor modundan bağımsızdır:

| Kullanım | Model | Karara etkisi |
|---|---|---|
| S17 çiftler (`s17_19.py`, `pairs_s17.py`) | SM02, SM10, SM12 | **Karar yolu** — sinyalin kendisi. `multileg.enabled: false` (varsayılan) ile kapalı |
| S19 kesitsel momentum (`s17_19.py`) | SM24 | **Karar yolu** — sıralama. Aynı `multileg` kapısı |
| Strateji filtreleri (`optfilters.py`) | SM02, SM06 | **Karar yolu** — filtre açılırsa girişi engeller (`OPT_FILTER_BLOCKED`); hepsi varsayılan OFF |
| Koordinatör puanı (`coordinator/scoring.py`) | SM20, SM21 | Yok — yalnız gösterim (`used_in_score: False`) |
| Orkestratör gölgesi (`stat_shadow.py`) | SM16, SM20, SM21, SM35 | Yok — SHADOW/OBSERVE kayıt (`applied_to_decision: False`) |
| Optimizer kapıları (`optimizer/validate.py`) | SM31, SM32 | Araştırma → `tuner` kapısı (canlıya yalnız kullanıcı onayıyla) |
| Backtest kanıt (`backtest/proof.py`) | SM18 | Araştırma raporu (rejim kırılımı) |

Not: "35 model gölgede" ifadesi motor için doğru; S17/S19 açılırsa SM10/SM12/SM24 matematiği doğrudan karar verir.
H01 adaptif rejim (`statlib.core.AdaptiveRegime`, `H01_MODE="OBSERVE"`) kayıtta model değil; skorda kullanılmıyor.

## Mükerrer kod (teknik borç → AUD-005 / VAL-004–005)
- `backtest/proof.py` kendi `monte_carlo` (SM25'in eşi) ve `deflated_sharpe` (SM31'in eşi) fonksiyonlarını taşıyor.
  Optimizer SM31'i statlib'den kullanıyor → aynı ölçü iki ayrı kodla hesaplanıyor. VAL'de tek koda indirilmeli.

## 23 modelin hiçbir çalışma zamanı kullanıcısı yok
SM01, 03, 04, 05, 07, 08, 09, 11, 13, 14, 15, 17, 19, 22, 23, 25, 26, 27, 28, 29, 30, 33, 34 — yalnız motor
(varsayılan OFF) ve testler üzerinden çalışıyor. Önemlileri: SM27 GARCH (VOL), SM28 HMM (REG), SM22/23 kalibrasyon
(PROB), SM33 CUSUM (RISK). Bunlar fazlarında deneylere bağlanacak; hiçbiri silinmiyor (matematik + test var).

## Model tablosu
| Kod | Model | Çalışma | Doğrudan çağıran | Test dosyası | Plan görevi |
|---|---|---|---|---|---|
| SM01 | Rolling Mean & Standard Deviation | bar | — | 1 | ALPHA-004 |
| SM02 | Standard Z-score | bar | optfilters, s17_19 | 1 | STAT-001 |
| SM03 | Robust Z-score & MAD | bar | — | 1 | ALPHA-004 |
| SM04 | Percentile Analysis | bar | — | 1 | ALPHA-004 |
| SM05 | OLS Rolling Regression | bar | — | 1 | STAT-003 |
| SM06 | Regression Slope & R² | bar | optfilters | 1 | REG-002 |
| SM07 | Pearson Correlation | bar | — | 1 | RISK-002 |
| SM08 | Spearman Correlation | bar | — | 1 | ALPHA-005 |
| SM09 | Cross-Correlation & Lead-Lag | bar | — | 1 | STAT-002 |
| SM10 | Engle-Granger Cointegration | bar | pairs_s17, s17_19 | 2 | STAT-001 |
| SM11 | ADF Stationarity Test | bar | — | 1 | STAT-002 |
| SM12 | AR(1) & Half-life | bar | pairs_s17 | 1 | STAT-002 |
| SM13 | Historical Volatility | bar | — | 4 | VOL-002 |
| SM14 | EWMA Volatility | bar | — | 1 | VOL-002 |
| SM15 | Covariance Matrix | bar | — | 1 | RISK-001 |
| SM16 | Ledoit-Wolf Covariance | bar | stat_shadow | 2 | RISK-001 |
| SM17 | BTC Beta | bar | — | 1 | RISK-006 |
| SM18 | Market Regime Detection | bar | proof | 2 | REG-001 |
| SM19 | Conditional Probability | bar | — | 1 | PROB-001 |
| SM20 | Bayesian Shrinkage | bar | scoring, stat_shadow | 1 | PROB-005 |
| SM21 | Confidence Interval Estimation | bar | scoring, stat_shadow | 1 | PROB-005 |
| SM22 | Logistic Probability Calibration | bar | — | 1 | PROB-002 |
| SM23 | Isotonic Probability Calibration | bar | — | 1 | PROB-002 |
| SM24 | Cross-Sectional Ranking | bar | s17_19 | 1 | ALPHA-007 |
| SM25 | Monte Carlo Risk Simulation | çevrimdışı | — | 1 | RISK-004 |
| SM26 | Block Bootstrap | bar | — | 1 | VAL-005 |
| SM27 | GARCH Volatility | bar | — | 2 | VOL-002 |
| SM28 | Hidden Markov Model | bar | — | 1 | REG-001 |
| SM29 | VAR | çevrimdışı | — | 1 | STAT-002 |
| SM30 | Granger Causality | çevrimdışı | — | 1 | STAT-002 |
| SM31 | Deflated Sharpe Ratio | bar | validate | 1 | VAL-004 |
| SM32 | Probability of Backtest Overfitting | çevrimdışı | validate | 2 | VAL-004 |
| SM33 | CUSUM / Change Point Detection | bar | — | 1 | RISK-007 |
| SM34 | Mahalanobis Distance / Anomaly Detection | bar | — | 1 | DATA-007 |
| SM35 | Portfolio Risk Contribution | bar | stat_shadow | 1 | RISK-002 |

## RES-001 çıktı sözleşmesi (`statlib-output-1`, 19.12.2026)
Her `StatEngine.run` sonucu (OK, yetersiz örneklem, kapalı, hata, bilinmeyen model dahil) aynı biçimdedir:
- `status` ∈ {OK, INSUFFICIENT_SAMPLE, INVALID_INPUT, FIT_FAILED, ERROR, MODEL_OFF, NOT_IMPLEMENTED, UNKNOWN_MODEL,
  RESOURCE_POLICY_BLOCKED}; fonksiyon bunun dışında bir durum dönerse `ERROR` (`UNKNOWN_STATUS:...`).
- Kimlik: `model_id`, `model_version`, `config_hash`, `mode`, `latency_ms` (+ `contract`).
- Tek başlık çıktı: `headline_field` → `headline` (kayıtta `HEADLINE`; ör. SM07 `r`, SM18 `market_regime`,
  SM22/23 `test.brier`, SM27 `forecast_vol.0`).
- Örneklem: `sample_size` (kayıtta `sample_basis`) ve `minimum_sample_size`; eşik **motorda, fonksiyondan önce**
  zorlanır (`min_samples` ayarı olan modelde ayardaki değer). Düzeltilen hata: SM07/SM08/SM16 (min 10) 3 gözlemle OK.
- `status` OK değilse tahmin sayısı yok: yalnız `status` / `reason` / `error` / `note` + kimlik ve örneklem alanları.
- Test: `tests/test_mqtp_res001.py` (35 modelin tamamı). Envanter JSON'unda `output_contract` ve model başına
  `headline` / `sample_basis`. Not: S17/S19/optfilters modelleri motoru atlayıp fonksiyonu doğrudan çağırıyor
  (kapılarla kapalı); sözleşme onlara uygulanmaz -> RES-004 (MQTP_DEVIR.md).

## RES-002 girdi / çıktı / parametre / sürüm kayıtları (19.12.2026)
- **Sürüm:** `registry.code_hash(mid)` = modelin fonksiyonu + aynı modüldeki yardımcılarının anlamsal kaynağı (yorum,
  docstring, boşluk, satır sonu sayılmaz). Defter `statlib/model_versions.json` yalnız eklenir: {model: {sürüm: kod izi}}.
  Kural: bir sürüm = bir kod izi. Matematik değişip sürüm yükseltilmezse CI kırılır (`tests/test_mqtp_res002.py`).
  Yeni sürüm: registry'de `version` yükselt -> `python -m tools.model_versions --add`. Defter 19.12.2026'daki kodla başladı
  (önceki 1.0.0 kodlarının izi yok).
- **Sonuçta:** `code_hash` kimlik alanlarına eklendi (`model_id, model_version, code_hash, config_hash, mode, latency_ms`).
- **Çalıştırma kaydı** (`statlib/runlog.py`, varsayılan KAPALI; `stat_models.json` -> `run_log`): her hesaplanan sonuç
  bir JSONL satırı, `data/stat_runs/stat_runs_YYYYMMDD.jsonl` (UTC). Kimlik + `params` + `input_ref` (cache_key) +
  girdi şekli/türü + `input_hash` + durum/başlık/örneklem + `output_hash`; `store_output: full` ise sonucun tamamı
  (satır tavanı `max_full_output_kb`). **Ham girdi yazılmaz.** Gün tavanı `max_mb_per_day` (50), `keep_days` (30) sonrası silinir
  (NVMe yazma ömrü). Önbellekten dönen sonuç yeniden yazılmaz; test ekranı `source: test`. Yazma hatası çalıştırmayı bozmaz.
- **Parametre değişiklikleri:** zaten vardı (TUT): `stat_models_audit.jsonl` (kim, ne zaman, değişiklik, önce/sonra hash);
  `run_log` değişiklikleri de buraya düşer.
- **Ertelenen:** motoru atlayan doğrudan çağıranlar (S17/S19/optfilters canlıda KAPALI; `coordinator/scoring` canlı yolda;
  `orchestrator/stat_shadow` hiçbir yerden çağrılmıyor - 19.12 düzeltmesi) kaydedilmez. Canlı koda dokunulmadı (araştırma kodu canlıyı değiştiremez) -> RES-004 gölge mod çağrıları
  motor üzerinden yapılacak.
