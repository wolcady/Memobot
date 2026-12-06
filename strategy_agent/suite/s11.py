"""Strategy 11 registration in the suite (settings, UI, backtest list).  Model core: strategy_agent/leadlag.py;
1-minute universe feed: data_agent/minute.py; 10-minute clock + process-pool fitting: memobot/s11_service.py;
decision path: Strategy Agent on_rebalance -> Orchestrator on_s11 -> Coordinator -> Risk -> Execution (the same
path as every other strategy).  Not evaluated on 15m-built bars (bar_driven = False)."""
from __future__ import annotations

from strategy_agent.leadlag import NUMPY_OK

from .strategies import Base, P


class S11LeadLag(Base):
    sid, name = "S11_CROSS_CRYPTO_LEAD_LAG", "Çapraz Kripto Öncü-Gecikmeli Momentum"
    desc = ("Evrendeki diğer coinlerin geçmiş 1/5/10 dakikalık getirilerinden Adaptive LASSO ile sonraki 10 dakikalık getiri "
            "tahmini; 10 dakikada bir kesitsel sıralama (üst/alt beşte bir).")
    research = True
    bar_driven = False
    available = NUMPY_OK
    unavailable_reason = None if NUMPY_OK else "numpy kurulu değil (pip install numpy): model çekirdeği çalışamaz."
    version = "0.2.0"
    default_tf, tfs = "1m", ("1m",)
    methodology = [{"timeframe": "1m", "role": "veri: ilk 100 evreninin kapanmış 1 dakikalık mumları (ayrı 1m akışı)"},
                   {"timeframe": "10 dk", "role": "tahmin ufku ve yeniden dengeleme saati (UTC :00, :10, …)"}]
    data_needs = ["ohlc_1m_universe", "quote_volume_1m"]
    rules = ["Özellik evreni: doğrulanmış ilk 100 USDⓈ-M perpetual için 1 dakikalık kline akışı (ayrı bağlantı, REST geçmişi ve boşluk "
             "onarımı). Her karar anında evren, o ana kadar bilinen 24 saatlik kotasyon hacmiyle sıralanır (en fazla 100).",
             "Özellikler: diğer sembollerin karar anına kadar tamamlanmış 1, 5 ve 10 dakikalık getirileri. Hedef: sonraki 10 dakikalık getiri.",
             "Model: hedef sembol başına Adaptive LASSO; yalnızca etiketi tamamlanmış geçmiş satırlar; kronolojik validasyonla λ seçimi; "
             "eğitim/validasyon arasında 10 dk purge/embargo; standardizasyon yalnızca eğitimden. Model her sınırdan 5 dk önce o ana "
             "kadarki veriyle (ayrı işlemde) yenilenir; karar anında yalnızca tahmin yapılır.",
             "Her 10 dakikada: tahminler sıralanır; üst beşte bir LONG (tahmin > 0 ve > maliyet), alt beşte bir SHORT (tahmin < 0 ve "
             "|tahmin| > maliyet). Maliyet = 2 × taker ücreti + giriş ve stop kayması (Risk ayarları). Eksik veri veya yakınsamayan "
             "model → tahmin yok (sıfır sayılmaz).",
             "İşlem yalnızca bu stratejinin COİNLER listesinde seçili ve canlı verisi olan sembollerde açılır (seçilmeyen sembollerin "
             "sinyali kaydedilir, emir oluşmaz). Açık pozisyonu olan sembole ekleme / ters çevirme yok.",
             "Stop (yapısal tanım verilmediği için varsayım, ayarlanabilir): giriş ∓ max(1 tick, k × σ10dk × fiyat); σ10dk = eğitim "
             "penceresindeki örtüşmeyen 10 dakikalık getirilerin standart sapması. Sabit hedef yok: ortak takip eden stop. 10 dk ufuk "
             "zorunlu kapanış değildir.",
             "Koordinatör, Haber, Risk ve Yürütme diğer stratejilerle aynıdır; Risk reddi aşılamaz."]
    PARAMS = {"train_minutes": P(2880, "Eğitim penceresi (dakika)", 600, 10080, 60, "int"),
              "refit_minutes": P(60, "Model yenileme (dakika)", 10, 1440, 10, "int"),
              "val_frac": P(0.2, "Validasyon payı (eğitimin sonu)", 0.1, 0.4, 0.05),
              "n_lambda": P(12, "λ ızgarası (adet)", 3, 50, 1, "int"),
              "lambda_min_ratio": P(0.01, "En küçük λ / λmax", 0.001, 0.5, 0.001),
              "gamma": P(1.0, "Adaptive ağırlık üssü (γ)", 0.25, 3.0, 0.25),
              "ridge_alpha": P(1.0, "1. aşama ridge cezası", 0.001, 100.0, 0.1),
              "min_symbols": P(20, "En az uygun sembol", 5, 100, 1, "int"),
              "universe_size": P(100, "Evren üst sınırı (sembol)", 10, 100, 1, "int"),
              "stop_sigma10": P(2.0, "Stop mesafesi (σ10dk çarpanı; varsayım)", 0.5, 10.0, 0.25)}

    def on_bar(self, b, ctx):                  # never instantiated on bars (bar_driven = False)
        raise RuntimeError("S11 15 dakikalık mumla değerlendirilmez")
