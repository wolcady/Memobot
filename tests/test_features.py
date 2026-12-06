"""Test 4: feature formulas, units and zero denominators."""
import math
from decimal import Decimal

from data_agent import common as C
from data_agent.features import basis_bps, book_bands, kline_features, mid_spread, validate_candle

from .helpers import BASE, IV, candle, history, snapshot


def test_log_returns_and_window_vol():
    n = 100
    cl = [Decimal("100") * (Decimal("1.01") ** i) for i in range(n)]
    cs = {}
    for i in range(n):
        c = candle(BASE - (n - 1 - i) * IV, close=str(cl[i]))
        cs[c.open_time_ms] = c
    kf = kline_features(cs, BASE)
    r = kf["returns"]["value"]
    assert math.isclose(r["log_return_1"]["value"], math.log(1.01), rel_tol=1e-9)
    assert math.isclose(r["log_return_4"]["value"], 4 * math.log(1.01), rel_tol=1e-9)
    assert math.isclose(r["log_return_96"]["value"], 96 * math.log(1.01), rel_tol=1e-9)
    v = kf["volatility"]["value"]
    assert math.isclose(v["window_vol_16"]["value"], math.sqrt(16) * math.log(1.01), rel_tol=1e-9)
    assert math.isclose(v["window_vol_96"]["value"], math.sqrt(96) * math.log(1.01), rel_tol=1e-9)
    assert "not annualised" in v["window_vol_16"]["unit"]


def test_volume_ratio_excludes_current_bar_and_zero_median():
    cs = {c.open_time_ms: c for c in history(BASE, 100, vol_fn=lambda i: "1000")}
    cs[BASE] = candle(BASE, vol_quote="2500")
    kf = kline_features(cs, BASE)
    assert math.isclose(kf["volume_ratio"]["value"], 2.5)      # median of previous 96 = 1000
    zero = {c.open_time_ms: c for c in history(BASE, 100, vol_fn=lambda i: "0")}
    zero[BASE] = candle(BASE, vol_quote="10")
    z = kline_features(zero, BASE)["volume_ratio"]
    assert z["value"] is None and z["reason"] == C.ZERO_DENOMINATOR


def test_taker_imbalance_and_zero_volume():
    cs = {c.open_time_ms: c for c in history(BASE, 100)}
    cs[BASE] = candle(BASE, vol_quote="1000", taker_buy_quote="700")
    ti = kline_features(cs, BASE)["taker_imbalance"]
    assert math.isclose(ti["value"], (700 - 300) / 1000) and ti["taker_sell_quote"] == Decimal("300")
    cs[BASE] = candle(BASE, vol_quote="0", taker_buy_quote="0")
    z = kline_features(cs, BASE)["taker_imbalance"]
    assert z["value"] is None and z["reason"] == C.ZERO_DENOMINATOR


def test_mid_spread_basis_and_invalid_inputs():
    mid, bps = mid_spread(Decimal("99.99"), Decimal("100.01"))
    assert mid == Decimal("100") and math.isclose(bps, 10000 * 0.02 / 100)
    assert mid_spread(Decimal("101"), Decimal("100")) is None          # crossed -> invalid
    assert math.isclose(basis_bps(Decimal("100.02"), Decimal("100")), 2.0)
    assert basis_bps(Decimal("1"), Decimal("0")) is None


def test_book_bands_and_coverage():
    s = snapshot(100, levels=100)
    bids = [(Decimal(p), Decimal(q)) for p, q in s["bids"]]
    asks = [(Decimal(p), Decimal(q)) for p, q in s["asks"]]
    out = book_bands(bids, asks, [10, 25])
    mid = Decimal("100")
    b10 = sum((p * q for p, q in bids if p >= mid * Decimal("0.999")), Decimal(0))
    a10 = sum((p * q for p, q in asks if p <= mid * Decimal("1.001")), Decimal(0))
    v = out["10"]["value"]
    assert v["bid_notional_usdt"] == b10 and v["ask_notional_usdt"] == a10
    assert math.isclose(v["book_imbalance"], float((b10 - a10) / (b10 + a10)))
    shallow = book_bands(bids[:5], asks[:5], [10, 25])                  # snapshot does not reach the band
    assert not shallow["25"]["valid"] and shallow["25"]["reason"] == C.BOOK_COVERAGE
    assert shallow["25"]["value"] is None
    assert book_bands([], [], [10])["10"]["value"] is None


def test_invalid_ohlc_detected_not_deleted():
    c = candle(BASE, close="100", h="99")            # high below close
    assert C.OHLC_INVALID in validate_candle(c)
    neg = candle(BASE)
    neg.v_quote = Decimal("-1")
    assert C.OHLC_INVALID in validate_candle(neg)


def test_json_never_contains_nan():
    import json
    out = C.dumps({"a": float("nan"), "b": float("inf"), "c": Decimal("1.50")})
    assert json.loads(out) == {"a": None, "b": None, "c": "1.50"}
