"""Statistical Model Registry (MEMOBOT-OPT-003 M2-M4).  Model ids SM01-SM35 are permanent and are NOT strategy ids.

implementation_status:
  IMPLEMENTED_NOT_VALIDATED  the mathematics is implemented and unit-tested against known values; its contribution
                             to trading results is NOT proven - it can only run in OBSERVE / SHADOW mode
  NOT_IMPLEMENTED            listed for completeness; cannot be enabled, never shown as ready
No model is VALIDATED: none may change a trading decision (ACTIVE mode is refused).
"""
from __future__ import annotations

import ast
import hashlib
import inspect
import textwrap
import types

from . import core as K
from . import core2 as K2

VERSION = "statlib-1.2.0"                 # 1.2.0: MQTP RES-001 output contract (headline, sample basis, enforced min n)
                                          #        + RES-002 code_hash, run log, version ledger
                                          # 1.1.0: OPT-003.1 - SM22/23/25/27/28/29/30/32 implemented; 3 status fields

CATEGORIES = ("Descriptive Statistics", "Trend & Regression", "Mean Reversion & Stationarity",
              "Correlation & Dependence", "Volatility Forecasting", "Probability & Calibration", "Market Regime",
              "Portfolio & Risk", "Cross-Asset Ranking", "Model Validation & Research", "Anomaly & Structural Change")

# OPT-003.1 G4: three SEPARATE status fields
#   implementation_status: NOT_IMPLEMENTED | PARTIAL | IMPLEMENTED | MATHEMATICALLY_VALIDATED | INTEGRATION_VALIDATED
#   runtime health (engine): READY | DEGRADED | TRAINING | STALE | ERROR | DISABLED | INSUFFICIENT_SAMPLE | UNSUPPORTED_DATA
#   economic_validation: NOT_EVALUATED | INSUFFICIENT_SAMPLE | IN_SAMPLE_ONLY | OOS_VALIDATED | OOS_FAILED | UNSTABLE
# MATHEMATICALLY_VALIDATED = unit-tested against known values / simulated ground truth (tests/test_opt003_statlib.py,
# tests/test_opt0031_models.py).  It says nothing about profitability (economic_validation stays NOT_EVALUATED).
IMPL = "MATHEMATICALLY_VALIDATED"
NI = "NOT_IMPLEMENTED"
IMPL_STATES = ("NOT_IMPLEMENTED", "PARTIAL", "IMPLEMENTED", "MATHEMATICALLY_VALIDATED", "INTEGRATION_VALIDATED")
ECON_STATES = ("NOT_EVALUATED", "INSUFFICIENT_SAMPLE", "IN_SAMPLE_ONLY", "OOS_VALIDATED", "OOS_FAILED", "UNSTABLE")
# G5 connection modes; a model may only be linked in the modes its capability allows
CONNECTION_MODES = ("DISABLED", "REQUIRED", "OBSERVE_ONLY", "SHADOW_SCORE", "SCORE_MODIFIER", "ENTRY_FILTER",
                    "EXIT_ASSIST", "RISK_ASSIST")
BAR_CAPS = ("REQUIRED", "OBSERVE_ONLY", "SHADOW_SCORE", "SCORE_MODIFIER", "ENTRY_FILTER", "EXIT_ASSIST")
OFFLINE_CAPS = ("OBSERVE_ONLY",)                            # research / validation models: never per-bar filters

# MQTP RES-001: how StatEngine.run measures the sample size n of a call (checked against minimum_sample_size)
#   args_min_len  min first-dimension length of the positional array arguments (rows for a matrix)
#   arg1_value    the 2nd positional argument is the count itself (SM21 wins, n)
#   arg1_rows     rows of the 2nd positional argument (SM34 vector, history_matrix)
#   dict_len      number of keys of the 1st positional argument (SM24 values_by_symbol)
#   none          not measured (minimum_sample_size is None or 0)
SAMPLE_BASES = ("args_min_len", "arg1_value", "arg1_rows", "dict_len", "none")
HEADLINE_KINDS = ("number", "bool", "label", "list", "map", "matrix")
# one headline output per model: (field path, kind).  "a.b" = nested field, "a.0" = first list item.  Shown alone in compact views.
HEADLINE = {"SM01": ("mean", "number"), "SM02": ("z", "number"), "SM03": ("robust_z", "number"),
            "SM04": ("percentile", "number"), "SM05": ("r2", "number"), "SM06": ("slope_pct_per_bar", "number"),
            "SM07": ("r", "number"), "SM08": ("rho", "number"), "SM09": ("best_lag", "number"),
            "SM10": ("adf_stat", "number"), "SM11": ("adf_stat", "number"), "SM12": ("phi", "number"),
            "SM13": ("vol", "number"), "SM14": ("vol", "number"), "SM15": ("cov", "matrix"),
            "SM16": ("shrinkage", "number"), "SM17": ("beta", "number"), "SM18": ("market_regime", "label"),
            "SM19": ("p_win_given", "number"), "SM20": ("shrunk", "number"), "SM21": ("p", "number"),
            "SM22": ("test.brier", "number"), "SM23": ("test.brier", "number"), "SM24": ("ranks", "map"),
            "SM25": ("prob_ruin", "number"), "SM26": ("mean", "number"), "SM27": ("forecast_vol.0", "number"),
            "SM28": ("state_now", "number"), "SM29": ("lag", "number"), "SM30": ("any_significant", "bool"),
            "SM31": ("dsr", "number"), "SM32": ("pbo", "number"), "SM33": ("alarms", "list"),
            "SM34": ("distance", "number"), "SM35": ("portfolio_vol", "number")}
SAMPLE_BASIS = {"SM20": "none", "SM21": "arg1_value", "SM24": "dict_len", "SM34": "arg1_rows", "SM35": "none"}


def _m(mid, name, cats, status, fn=None, formula="", interp="", params=None, deps=(), strategies=(), min_n=None,
       cost="LOW", inputs=("close",), academic="", caps=None, offline=False):
    caps = tuple(caps or (OFFLINE_CAPS if offline else BAR_CAPS))
    return {"capabilities": list(caps), "run_schedule": "OFFLINE_ON_DEMAND" if offline else "PER_BAR_CACHED",
            "economic_validation": "NOT_EVALUATED","model_id": mid, "model_name": name, "category": list(cats), "implementation_status": status,
            "fn": fn, "mathematical_formula": formula, "interpretation": interp, "params": params or {},
            "dependencies": list(deps), "compatible_strategies": list(strategies), "minimum_sample_size": min_n,
            "resource_cost_class": cost, "required_input_fields": list(inputs), "academic_basis": academic,
            "version": "1.0.0" if status != NI else None,
            "supported_timeframes": ["1m", "5m", "15m", "1h", "4h", "1d"]}


# params: {name: (default, lo, hi)}
MODELS = [
    _m("SM01", "Rolling Mean & Standard Deviation", [CATEGORIES[0]], IMPL, K.rolling_mean_std,
       "mean = Σx/n, s = sqrt(Σ(x-mean)²/(n-1))", "pencerenin ortalaması ve dağılımı", {"window": (96, 5, 5000)},
       min_n=5, strategies=("S05", "S17", "S18")),
    _m("SM02", "Standard Z-score", [CATEGORIES[0], CATEGORIES[2]], IMPL, K.zscore, "z = (x_t - mean) / s",
       "ortalamadan kaç standart sapma uzakta", {"window": (96, 5, 5000)}, deps=("SM01",), min_n=5,
       strategies=("S05", "S17", "S18")),
    _m("SM03", "Robust Z-score & MAD", [CATEGORIES[0], CATEGORIES[10]], IMPL, K.robust_zscore,
       "z = (x_t - median) / (1.4826·MAD)", "aykırı değerlere dayanıklı uzaklık", {"window": (96, 5, 5000)},
       min_n=5, strategies=("S05", "S19")),
    _m("SM04", "Percentile Analysis", [CATEGORIES[0]], IMPL, K.percentile_rank, "rank(x_t) / n · 100",
       "değerin geçmiş dağılımdaki yüzdeliği", {"window": (480, 5, 10000)}, min_n=5),
    _m("SM05", "OLS Rolling Regression", [CATEGORIES[1]], IMPL, K.ols, "β = (XᵀX)⁻¹Xᵀy",
       "doğrusal ilişki katsayıları, standart hata, t", {"window": (240, 20, 10000)}, min_n=20, cost="LOW",
       inputs=("y", "x"), strategies=("S11", "S17")),
    _m("SM06", "Regression Slope & R²", [CATEGORIES[1]], IMPL, K.slope_r2, "x_t = a + b·t; R² = 1 - SSE/SST",
       "trend eğimi ve trendin ne kadar düzgün olduğu", {"window": (96, 4, 5000)}, deps=("SM05",), min_n=4,
       strategies=("S01", "S02", "S04", "S18", "S20", "S21")),
    _m("SM07", "Pearson Correlation", [CATEGORIES[3]], IMPL, K.pearson, "r = cov(x,y)/(s_x s_y); Fisher-z CI",
       "doğrusal birlikte hareket", {"window": (240, 10, 10000)}, min_n=10, inputs=("x", "y"),
       strategies=("S11", "S17")),
    _m("SM08", "Spearman Correlation", [CATEGORIES[3]], IMPL, K.spearman, "ρ = Pearson(rank x, rank y)",
       "sıra (monoton) ilişkisi", {"window": (240, 10, 10000)}, min_n=10, inputs=("x", "y")),
    _m("SM09", "Cross-Correlation & Lead-Lag", [CATEGORIES[3]], IMPL, K.cross_correlation,
       "r_k = corr(x_t, y_{t+k})", "hangi varlık kaç bar önde", {"max_lag": (10, 1, 120)}, min_n=30,
       inputs=("x", "y"), strategies=("S11",), cost="MEDIUM"),
    _m("SM10", "Engle-Granger Cointegration", [CATEGORIES[2], CATEGORIES[3]], IMPL, K.engle_granger,
       "y = a + βx + u; ADF(u) vs MacKinnon(2010) N=2", "iki fiyat uzun vadede birlikte mi", {"lags": (1, 0, 12)},
       deps=("SM05", "SM11"), min_n=60, inputs=("y", "x"), strategies=("S17",), cost="MEDIUM",
       academic="Engle & Granger (1987); MacKinnon (2010)"),
    _m("SM11", "ADF Stationarity Test", [CATEGORIES[2]], IMPL, K.adf, "Δx_t = a + γx_{t-1} + Σc_iΔx_{t-i}",
       "seri durağan mı (ortalamaya dönüyor mu)", {"lags": (1, 0, 12)}, deps=("SM05",), min_n=30,
       strategies=("S17",), academic="Dickey & Fuller (1979); MacKinnon (2010)"),
    _m("SM12", "AR(1) & Half-life", [CATEGORIES[2]], IMPL, K.ar1_half_life, "φ = 1+γ; HL = -ln2/ln φ",
       "sapmanın yarısının kapanma süresi (bar)", {}, deps=("SM05",), min_n=20, strategies=("S05", "S17")),
    _m("SM13", "Historical Volatility", [CATEGORIES[4]], IMPL, K.historical_vol, "σ = std(ln P_t/P_{t-1})",
       "gerçekleşmiş oynaklık", {"window": (96, 5, 10000)}, min_n=6),
    _m("SM14", "EWMA Volatility", [CATEGORIES[4]], IMPL, K.ewma_vol, "σ²_t = λσ²_{t-1} + (1-λ)r²_{t-1}",
       "yakın geçmişe ağırlık veren oynaklık", {"lambda": (0.94, 0.5, 0.999)}, min_n=21, inputs=("returns",),
       academic="J.P. Morgan RiskMetrics (1996)"),
    _m("SM15", "Covariance Matrix", [CATEGORIES[7]], IMPL, K.covariance, "S = XcᵀXc/(n-1)", "getiri kovaryansı",
       {"window": (240, 10, 10000)}, min_n=10, inputs=("returns_matrix",), cost="MEDIUM"),
    _m("SM16", "Ledoit-Wolf Covariance", [CATEGORIES[7]], IMPL, K.ledoit_wolf, "Σ̂ = δμI + (1-δ)S",
       "az veride daha kararlı kovaryans", {"window": (240, 10, 10000)}, deps=("SM15",), min_n=10,
       inputs=("returns_matrix",), cost="MEDIUM", academic="Ledoit & Wolf (2004)"),
    _m("SM17", "BTC Beta", [CATEGORIES[7], CATEGORIES[3]], IMPL, K.beta, "r_i = α + β r_BTC + e",
       "coin'in BTC'ye duyarlılığı", {"window": (240, 20, 10000)}, deps=("SM05",), min_n=20,
       inputs=("returns", "btc_returns"), strategies=("S11", "S19")),
    _m("SM18", "Market Regime Detection", [CATEGORIES[6]], IMPL, K.market_regime,
       "trend: R²(log P ~ t) ≥ eşik; oynaklık: yüzdelik", "TREND/RANGE + oynaklık rejimi (kural tabanlı)",
       {"window": (96, 20, 2000), "trend_r2": (0.3, 0.05, 0.95)}, deps=("SM06", "SM13"), min_n=577,
       strategies=("S18", "S19", "S20"), cost="MEDIUM"),
    _m("SM19", "Conditional Probability", [CATEGORIES[5]], IMPL, K.conditional_probability, "P(win | koşul)",
       "koşul varken başarı oranı (ham)", {}, min_n=1, inputs=("outcomes", "condition")),
    _m("SM20", "Bayesian Shrinkage", [CATEGORIES[5]], IMPL, K.beta_binomial_shrink, "p̂ = (w + m·k)/(n + k)",
       "az örneklemli başarı oranını ortalamaya çeker", {"prior_strength": (20, 0, 1000)}, min_n=0,
       inputs=("wins", "n", "prior_mean"), strategies=("ALL",), academic="Efron & Morris (1975)"),
    _m("SM21", "Confidence Interval Estimation", [CATEGORIES[5], CATEGORIES[9]], IMPL, K.wilson_interval,
       "Wilson skor aralığı; bootstrap ortalama aralığı", "tahminin belirsizliği", {}, min_n=1,
       inputs=("wins", "n"), academic="Wilson (1927)"),
    _m("SM22", "Logistic Probability Calibration", [CATEGORIES[5]], IMPL, K2.logistic_calibration,
       "P(Y=1|s) = 1/(1+exp(-(a+b·s)))", "puanın gerçekleşen net kâr olasılığına kalibrasyonu (kronolojik ayrım)",
       {"train_frac": (0.7, 0.5, 0.9), "min_samples": (60, 20, 100000), "min_class_samples": (15, 5, 10000),
        "l2": (1.0, 0.0, 1000.0)}, min_n=60, inputs=("scores", "outcomes"), academic="Platt (1999)",
       caps=("OBSERVE_ONLY", "SHADOW_SCORE", "SCORE_MODIFIER"), offline=False),
    _m("SM23", "Isotonic Probability Calibration", [CATEGORIES[5]], IMPL, K2.isotonic_calibration,
       "PAV monoton uyum", "puan → olasılık, monoton; lojistik ile karşılaştırılır",
       {"train_frac": (0.7, 0.5, 0.9), "min_samples": (100, 20, 100000), "min_class_samples": (20, 5, 10000)},
       min_n=100, inputs=("scores", "outcomes"), academic="Zadrozny & Elkan (2002)",
       caps=("OBSERVE_ONLY", "SHADOW_SCORE", "SCORE_MODIFIER")),
    _m("SM24", "Cross-Sectional Ranking", [CATEGORIES[8]], IMPL, K.cross_sectional_rank,
       "robust z = (x - median)/(1.4826·MAD) kesitte", "coin'lerin birbirine göre sırası", {}, min_n=3,
       inputs=("values_by_symbol",), strategies=("S19",)),
    _m("SM25", "Monte Carlo Risk Simulation", [CATEGORIES[7]], IMPL, K2.monte_carlo,
       "IID / hareketli blok / durağan bootstrap; satır bazlı (korelasyon koruyan)", "son sermaye, düşüş, kayıp serisi dağılımı",
       {"simulation_count": (1000, 100, 100000), "block_length": (5, 1, 500), "starting_equity": (1000.0, 1.0, 1e9),
        "random_seed": (11, 0, 2 ** 31 - 1), "ruin_threshold": (0.5, 0.01, 1.0), "confidence_level": (0.95, 0.5, 0.999)},
       min_n=10, inputs=("pnls",), cost="HIGH", offline=True, caps=("OBSERVE_ONLY", "RISK_ASSIST")),
    _m("SM26", "Block Bootstrap", [CATEGORIES[9]], IMPL, K.mean_ci_bootstrap, "blok yeniden örnekleme",
       "getiri ortalamasının güven aralığı", {"n_boot": (2000, 100, 20000), "block": (5, 1, 200)}, min_n=10,
       inputs=("returns",), cost="HIGH", academic="Künsch (1989)"),
    _m("SM27", "GARCH Volatility", [CATEGORIES[4]], IMPL, K2.garch11,
       "σ²_t = ω + α·ε²_(t-1) + β·σ²_(t-1); ω>0, α,β≥0, α+β<1 (Gauss MLE)", "kümelenen volatilite tahmini",
       {"min_samples": (250, 100, 100000), "forecast_horizon": (1, 1, 100), "max_iter": (3000, 100, 20000)},
       min_n=250, inputs=("returns",), cost="HIGH", academic="Bollerslev (1986)",
       caps=("OBSERVE_ONLY", "SHADOW_SCORE", "RISK_ASSIST", "EXIT_ASSIST")),
    _m("SM28", "Hidden Markov Model", [CATEGORIES[6]], IMPL, K2.hmm_gaussian,
       "Gauss HMM (diyagonal), Baum-Welch; karar için yalnızca filtrelenmiş olasılık", "gizli rejim olasılığı",
       {"n_states": (2, 2, 4), "max_iter": (200, 10, 2000), "random_seed": (7, 0, 2 ** 31 - 1), "min_samples": (200, 50, 100000)},
       min_n=200, inputs=("feature_matrix",), cost="HIGH", academic="Rabiner (1989); Hamilton (1989)",
       caps=("OBSERVE_ONLY", "SHADOW_SCORE")),
    _m("SM29", "VAR", [CATEGORIES[3]], IMPL, K2.var_fit, "Y_t = c + Σ A_i Y_(t-i) + e_t; AIC/BIC gecikme; arkadaş matrisi kararlılığı",
       "çok değişkenli öncü-gecikmeli ilişki (S11 araştırma)", {"max_lag": (4, 1, 24), "test_frac": (0.2, 0.0, 0.5)},
       min_n=100, inputs=("return_matrix",), cost="HIGH", strategies=("S11",), academic="Sims (1980)", offline=True,
       caps=("OBSERVE_ONLY",)),
    _m("SM30", "Granger Causality", [CATEGORIES[3]], IMPL, K2.granger, "F = ((RSS_r−RSS_u)/p)/(RSS_u/(n−k)); BH FDR",
       "x geçmişi y tahminini iyileştiriyor mu (nedensellik değil)", {"max_lag": (4, 1, 24), "fdr_threshold": (0.05, 0.001, 0.2)},
       min_n=60, inputs=("y", "x"), cost="MEDIUM", strategies=("S11",), academic="Granger (1969); Benjamini & Hochberg (1995)",
       offline=True, caps=("OBSERVE_ONLY",)),
    _m("SM31", "Deflated Sharpe Ratio", [CATEGORIES[9]], IMPL, K.deflated_sharpe,
       "DSR = Φ((SR-SR₀)√(T-1)/√(1-γ₃SR+(γ₄-1)SR²/4))", "çok deneme sonrası Sharpe'ın şans olma ihtimali",
       {"n_trials": (10, 1, 100000)}, min_n=10, inputs=("returns",), academic="Bailey & López de Prado (2014)"),
    _m("SM32", "Probability of Backtest Overfitting", [CATEGORIES[9]], IMPL, K2.pbo_cscv,
       "CSCV: λ = logit(OOS göreli sıra); PBO = P(λ ≤ 0)", "parametre seçiminin aşırı uyum olasılığı (çoklu konfigürasyon gerekir)",
       {"n_partitions": (8, 4, 16), "min_configurations": (4, 2, 1000)}, min_n=40, inputs=("perf_matrix",), cost="HIGH",
       academic="Bailey, Borwein, López de Prado & Zhu (2016)", offline=True, caps=("OBSERVE_ONLY",)),
    _m("SM33", "CUSUM / Change Point Detection", [CATEGORIES[10]], IMPL, K.cusum, "S⁺ = max(0, S⁺ + z - k)",
       "ortalamada kalıcı kayma alarmı", {"k": (0.5, 0.0, 5.0), "h": (5.0, 0.5, 50.0)}, min_n=35,
       strategies=("S21",), academic="Page (1954)"),
    _m("SM34", "Mahalanobis Distance / Anomaly Detection", [CATEGORIES[10]], IMPL, K.mahalanobis,
       "d = √((x-μ)ᵀS⁺(x-μ))", "çok boyutlu aykırılık", {}, min_n=10, inputs=("vector", "history_matrix"),
       cost="MEDIUM"),
    _m("SM35", "Portfolio Risk Contribution", [CATEGORIES[7]], IMPL, K.risk_contribution, "RC_i = w_i(Σw)_i/σ_p",
       "her pozisyonun portföy riskine katkısı", {}, deps=("SM15",), min_n=None, inputs=("weights", "cov")),
]

BY_ID = {m["model_id"]: m for m in MODELS}
assert len(BY_ID) == 35
for _x in MODELS:                                         # RES-001 contract fields (one table, checked at import)
    _x["headline_field"], _x["headline_kind"] = HEADLINE[_x["model_id"]]
    _x["sample_basis"] = SAMPLE_BASIS.get(_x["model_id"], "args_min_len")
    assert _x["headline_kind"] in HEADLINE_KINDS and _x["sample_basis"] in SAMPLE_BASES
    assert (_x["sample_basis"] == "none") == (not _x["minimum_sample_size"]), _x["model_id"]


_CODE_HASH: dict = {}


def _fn_source_norm(fn) -> str:
    """Semantic source of one function: docstrings removed, comments / spacing / line endings ignored (ast.unparse)."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(fn)).replace("\r\n", "\n"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body \
                and isinstance(node.body[0], ast.Expr) and isinstance(getattr(node.body[0], "value", None), ast.Constant) \
                and isinstance(node.body[0].value.value, str):
            node.body = node.body[1:] or [ast.Pass()]
    return ast.unparse(tree)


def _closure(fn) -> list:
    """fn + every function of the same module it calls by name, recursively (helpers such as _check, ols)."""
    seen, todo, out = set(), [fn], []
    while todo:
        f = todo.pop()
        if f.__qualname__ in seen:
            continue
        seen.add(f.__qualname__)
        out.append(f)
        g = f.__globals__
        names = set(f.__code__.co_names)
        for c in f.__code__.co_consts:                       # nested functions / lambdas
            if isinstance(c, types.CodeType):
                names |= set(c.co_names)
        for n in names:
            v = g.get(n)
            if isinstance(v, types.FunctionType) and v.__module__ == fn.__module__:
                todo.append(v)
    return sorted(out, key=lambda f: f.__qualname__)


def code_hash(mid: str) -> str | None:
    """MQTP RES-002: fingerprint of the code that computes a model (its function + same-module helpers).
    Changes when the mathematics changes, not when a comment or docstring does.  Recorded per version in
    statlib/model_versions.json: a version maps to exactly one code hash (tests/test_mqtp_res002.py)."""
    if mid in _CODE_HASH:
        return _CODE_HASH[mid]
    fn = BY_ID[mid]["fn"]
    h = None
    if fn is not None:
        src = "\n".join(f"# {f.__qualname__}\n{_fn_source_norm(f)}" for f in _closure(fn))
        h = hashlib.sha256(src.encode("utf-8")).hexdigest()[:16]
    _CODE_HASH[mid] = h
    return h


def counts() -> dict:
    """G1: counts are computed from the registry, never typed into a report."""
    out = {}
    for m in MODELS:
        out[m["implementation_status"]] = out.get(m["implementation_status"], 0) + 1
    return {"total": len(MODELS), "by_implementation_status": out,
            "by_economic_validation": {"NOT_EVALUATED": sum(1 for m in MODELS if m["economic_validation"] == "NOT_EVALUATED")}}


def public(m) -> dict:
    """Registry entry without the function object (API / JSON)."""
    return {k: v for k, v in m.items() if k != "fn"} | {"code_hash": code_hash(m["model_id"]),
        "params": {k: {"default": d, "min": lo, "max": hi} for k, (d, lo, hi) in m["params"].items()},
        "dependents": [x["model_id"] for x in MODELS if m["model_id"] in x["dependencies"]]}
