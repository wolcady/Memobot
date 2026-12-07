"""Haber duygu analizi gölge modu: etiket, coin eşleme, ufuk ölçümü, isabet, 10 gün hatırlatma, rapor bölümü."""
from news_agent.sentiment import SentimentShadow, coins_in

UNI = {"BTCUSDT", "ETHUSDT", "SOLUSDT", "PEPEUSDT"}


class FakeModel:
    model_id = "fake"

    def load(self):
        pass

    def __call__(self, t):
        return ("BULLISH", 0.93, {}) if "surge" in t.lower() else ("BEARISH", 0.88, {})


class Clock:
    t = 1_000_000_000_000

    def __call__(self):
        return self.t


def _mk(tmp_path, prices, clock, model=None):
    return SentimentShadow(str(tmp_path), lambda s: prices.get(s), lambda: UNI, model=model or FakeModel(),
                           clock=clock, auto_install=False)


def test_coins_in_matches_names_and_tickers_only_in_universe():
    assert coins_in("Solana surges as ETH lags", UNI) == ["SOLUSDT", "ETHUSDT"]
    assert coins_in("PEPE rallies; SEC delays ETF", UNI) == ["PEPEUSDT"]
    assert coins_in("Fed holds rates", UNI) == [] and coins_in("Cardano jumps", UNI) == []


def test_label_measure_hit_rate_and_review(tmp_path):
    ck, px = Clock(), {"SOLUSDT": 100.0, "BTCUSDT": 50_000.0}
    se = _mk(tmp_path, px, ck)
    se.observe({"item_id": "a"}, {"title": "Solana surges", "available_ms": ck.t}, "coindesk")
    se.observe({"item_id": "b"}, {"title": "Market slides on Fed", "available_ms": ck.t}, "cointelegraph")
    se.observe({"item_id": "c", "history_load": True}, {"title": "old surge"}, "x")       # geçmiş yükü: atlanır
    while not se.q.empty():
        se.label_one(se.q.get())
    assert [r["scope"] for r in se.records] == ["COIN", "MARKET"] and list(se.records[1]["ref"]) == ["BTCUSDT"]
    ck.t += 15 * 60_000
    px.update(SOLUSDT=101.0, BTCUSDT=49_500.0)
    assert se.evaluate_due() == 2
    h = se.stats()["horizons"]["15m"]
    assert h["BULLISH"]["hit_rate"] == 1.0 and h["BEARISH"]["hit_rate"] == 1.0 and h["BULLISH"]["avg_ret_pct"] == 1.0
    ck.t += 10 * 3600_000                         # bot kapalıydı: 1sa/4sa ölçümü uydurulmaz
    se.evaluate_due()
    assert se.records[0]["out"]["1h"]["status"] == "MISSED"
    se2 = _mk(tmp_path, px, ck)                   # kalıcı
    assert len(se2.records) == 2 and se2.records[0]["out"]["15m"]["status"] == "OK"
    assert not se2.review()["due"]
    ck.t += 10 * 86_400_000
    assert se2.review()["due"]
    from reports.daily import _sentiment_lines
    txt = "\n".join(_sentiment_lines(se2.report_view(0, ck.t + 1)))
    assert "HABER DUYGU" in txt and "DEĞERLENDİRME ZAMANI" in txt and "100%" in txt


def test_missing_library_never_breaks_and_is_visible(tmp_path):
    class NoLib(FakeModel):
        def load(self):
            raise ImportError("torch", name="torch")
    ck = Clock()
    se = _mk(tmp_path, {}, ck, model=NoLib())
    r = se.label_one({"item_id": "x", "title": "BTC surge", "at_ms": ck.t, "source": "s"})
    assert r["label"] is None and se.status["model"] == "MODEL_UNAVAILABLE" and "torch" in se.status["reason"]
    assert se.evaluate_due() == 0
