# MQTP model aileleri (RES-006; üretilir: `python -m tools.res_families`)

Bu belge veri içermez. Tahmin/mükerrerlik ailelerinin kanıtı hedef PC'de gerçek göl verisiyle üretilir ve `data/research/families/` altına yazılır:

`python -m tools.res_families --lake G:\BotArchive\Kripto\lake --symbols BTCUSDT,ETHUSDT --interval 15m --start 2025-01-01 --end 2026-12-01`

35 model 15 ailede. Öneri **karar değildir**: model silinmez/kapatılmaz; karar kullanıcıyla (RES-007).
Kanıt türleri: tahmin (kayıp + Model Confidence Set), mükerrerlik (çıktı sıra korelasyonu), yapısal, hedef gerekli.

| Aile | Modeller | Kanıt | Öneri | Not |
|---|---|---|---|---|
| descriptive | SM01, SM02, SM03, SM04 | redundancy | gerçek veri bekleniyor | kanıt hedef PC'de üretilecek |
| trend | SM05, SM06, SM17 | structural | yapısal (tamamlayıcı) | SM06 (eğim) ve SM17 (beta) SM05 OLS'nin ince sarmalayıcıları; farklı soru (zamana / BTC'ye eğim) |
| correlation | SM07, SM08 | redundancy | gerçek veri bekleniyor | kanıt hedef PC'de üretilecek |
| lead_lag | SM09, SM29, SM30 | need_target | hedef gerekli | çapraz korelasyon, VAR, Granger: öncü-gecikmeli ilişki; değerlendirme hedefi S11 araştırmasında -> STAT-002 |
| mean_reversion | SM10, SM11, SM12 | structural | yapısal (tamamlayıcı) | zincir: SM10 Engle-Granger = OLS + SM11 ADF; SM12 yarı ömür farklı soru |
| volatility | SM13, SM14, SM27 | forecast | gerçek veri bekleniyor | kanıt hedef PC'de üretilecek |
| covariance | SM15, SM16 | forecast | gerçek veri bekleniyor | kanıt hedef PC'de üretilecek |
| regime | SM18, SM28 | need_target | hedef gerekli | kural tabanlı rejim (etiket) ve HMM (gizli durum olasılığı): çıktılar aynı türde değil; rejimin faydası strateji sonucuyla ölçülür -> REG-001 |
| probability | SM19, SM20, SM21 | structural | yapısal (tamamlayıcı) | zincir: ham koşullu oran -> Bayes büzme -> güven aralığı |
| calibration | SM22, SM23 | need_target | hedef gerekli | lojistik ve izotonik kalibrasyon; hedef işlem sonucu (kâr/zarar) etiketi; SM23 zaten lojistikle test Brier karşılaştırması verir -> PROB-002 |
| cross_section | SM24 | structural | yapısal (tamamlayıcı) | tek üye |
| risk_simulation | SM25, SM26 | need_target | hedef gerekli | Monte Carlo (sermaye yolu) ve blok bootstrap (ortalama GA): farklı soru; backtest/proof.py kopyaları (AUD-005 T3) VAL-004/005'te -> VAL-005 |
| validation | SM31, SM32 | structural | yapısal (tamamlayıcı) | DSR (tek strateji) ve PBO (çoklu konfigürasyon) birbirini tamamlar |
| anomaly | SM33, SM34 | structural | yapısal (tamamlayıcı) | CUSUM (tek seride kalıcı kayma) ve Mahalanobis (çok boyutlu aykırılık): farklı soru |
| portfolio_risk | SM35 | structural | yapısal (tamamlayıcı) | tek üye |

## Kullanım (envanter)

| Model | Ad | Maliyet | Doğrudan çağıran | Plan görevi |
|---|---|---|---|---|
| SM01 | Rolling Mean & Standard Deviation | LOW | — | ALPHA-004 |
| SM02 | Standard Z-score | LOW | strategy_agent/suite/optfilters.py, strategy_agent/suite/s17_19.py | STAT-001 |
| SM03 | Robust Z-score & MAD | LOW | — | ALPHA-004 |
| SM04 | Percentile Analysis | LOW | — | ALPHA-004 |
| SM05 | OLS Rolling Regression | LOW | — | STAT-003 |
| SM06 | Regression Slope & R² | LOW | strategy_agent/suite/optfilters.py | REG-002 |
| SM17 | BTC Beta | LOW | — | RISK-006 |
| SM07 | Pearson Correlation | LOW | — | RISK-002 |
| SM08 | Spearman Correlation | LOW | — | ALPHA-005 |
| SM09 | Cross-Correlation & Lead-Lag | MEDIUM | — | STAT-002 |
| SM29 | VAR | HIGH | — | STAT-002 |
| SM30 | Granger Causality | MEDIUM | — | STAT-002 |
| SM10 | Engle-Granger Cointegration | MEDIUM | strategy_agent/suite/pairs_s17.py, strategy_agent/suite/s17_19.py | STAT-001 |
| SM11 | ADF Stationarity Test | LOW | — | STAT-002 |
| SM12 | AR(1) & Half-life | LOW | strategy_agent/suite/pairs_s17.py | STAT-002 |
| SM13 | Historical Volatility | LOW | — | VOL-002 |
| SM14 | EWMA Volatility | LOW | — | VOL-002 |
| SM27 | GARCH Volatility | HIGH | — | VOL-002 |
| SM15 | Covariance Matrix | MEDIUM | — | RISK-001 |
| SM16 | Ledoit-Wolf Covariance | MEDIUM | orchestrator/stat_shadow.py | RISK-001 |
| SM18 | Market Regime Detection | MEDIUM | backtest/proof.py | REG-001 |
| SM28 | Hidden Markov Model | HIGH | — | REG-001 |
| SM19 | Conditional Probability | LOW | — | PROB-001 |
| SM20 | Bayesian Shrinkage | LOW | coordinator/scoring.py, orchestrator/stat_shadow.py | PROB-005 |
| SM21 | Confidence Interval Estimation | LOW | coordinator/scoring.py, orchestrator/stat_shadow.py | PROB-005 |
| SM22 | Logistic Probability Calibration | LOW | — | PROB-002 |
| SM23 | Isotonic Probability Calibration | LOW | — | PROB-002 |
| SM24 | Cross-Sectional Ranking | LOW | strategy_agent/suite/s17_19.py | ALPHA-007 |
| SM25 | Monte Carlo Risk Simulation | HIGH | — | RISK-004 |
| SM26 | Block Bootstrap | HIGH | — | VAL-005 |
| SM31 | Deflated Sharpe Ratio | LOW | optimizer/validate.py | VAL-004 |
| SM32 | Probability of Backtest Overfitting | HIGH | optimizer/validate.py | VAL-004 |
| SM33 | CUSUM / Change Point Detection | LOW | — | RISK-007 |
| SM34 | Mahalanobis Distance / Anomaly Detection | MEDIUM | — | DATA-007 |
| SM35 | Portfolio Risk Contribution | LOW | orchestrator/stat_shadow.py | RISK-002 |
