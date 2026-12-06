"""Long-history regression: 90 full days (8 640 closed 15m candles) per symbol.

Synthetic data is generated here only (fixture), never by the agent.  Closes follow
C[t] = C0 * exp(g * t), so the expected values are known independently of the code:
    log_return_k        = k * g
    window_vol_N        = sqrt(N) * |g|          (sqrt of the sum of N squared 1-bar returns)
"""
import math

from data_agent import common as C
from data_agent.engine import Engine
from data_agent.features import Candle, kline_features
from data_agent.pipeline import Pipeline

from .helpers import Feed, cfg, rest_row

T0 = 1767225600000                       # 2026-01-01T00:00:00Z, fixed UTC
IV = C.INTERVAL_MS
N_BARS = 90 * 96                         # 8 640
PARAMS = {"BTCUSDT": (50000.0, 0.0004), "ETHUSDT": (3000.0, -0.0003)}
TOL = 1e-9


def close_at(c0, g, t):
    return c0 * math.exp(g * t)


def make_candle(c0, g, t):
    from decimal import Decimal
    c = Decimal(format(close_at(c0, g, t), ".10f"))
    o = Decimal(format(close_at(c0, g, t - 1), ".10f"))
    bo = T0 + t * IV
    q = Decimal("1000000")
    return Candle(bo, bo + IV - 1, o, max(o, c), min(o, c), c, q / c, q, 100, q / c / 2, q / 2, True, "test")


def history_records(feed, sym, n=N_BARS, skip=()):
    c0, g = PARAMS[sym]
    rows = [rest_row(make_candle(c0, g, t)) for t in range(n) if t not in skip]
    recv = T0 + n * IV + 1000                          # every bar has closed before receipt
    recs = []
    for i in range(0, len(rows), 1500):                # REST klines limit per request
        chunk = rows[i:i + 1500]
        recs.append(feed.rec("rest.klines", chunk, recv + i // 1500, symbol=sym,
                             meta={"backfill": True, "final": i + 1500 >= len(rows)}))
    return recs


def assert_expected(features, g):
    r = features["returns"]["value"]
    for k in (1, 4, 16, 96):
        f = r[f"log_return_{k}"]
        assert f["valid"] is True and math.isfinite(f["value"]), (k, f)
        assert abs(f["value"] - k * g) < TOL, (k, f["value"], k * g)
    v = features["volatility"]["value"]
    for n in (16, 96):
        f = v[f"window_vol_{n}"]
        assert f["valid"] is True and math.isfinite(f["value"]), (n, f)
        assert abs(f["value"] - math.sqrt(n) * abs(g)) < TOL, (n, f["value"])
    assert features["returns"]["valid"] and features["volatility"]["valid"]


def run(network_down=True, skip=()):
    c = cfg(symbols=list(PARAMS))
    eng = Engine(c, "LIVE")
    pipe = Pipeline(c, eng)
    f = Feed()
    out = []
    out += pipe.handle(f.rec("rest.time", {"serverTime": T0}, T0, symbol=None, meta={"send_ms": T0}))
    if network_down:                                   # live sources unreachable
        for conn in ("market", "public"):
            out += pipe.handle(f.rec("sys.ws_state", {"conn": conn, "state": "down",
                                                      "detail": "test: no network"}, T0 + 1, symbol=None))
    for sym in PARAMS:
        for r in history_records(f, sym, skip=skip):
            out += pipe.handle(r)
    return out, eng, pipe, f


def test_90_days_produce_exact_numeric_features_for_both_symbols():
    out, eng, _, _ = run()
    for sym, (c0, g) in PARAMS.items():
        st = eng.syms[sym]
        assert st.backfill_done
        bf = [p for p in out if p["symbol"] == sym and p["event_type"] == "historical_backfill"]
        assert len(bf) == N_BARS                       # one per closed bar, none dropped
        last = bf[-1]
        assert last["bar_open_time_ms"] == T0 + (N_BARS - 1) * IV
        assert last["bar_open_time_utc"] == "2026-03-31T23:45:00.000Z"
        assert_expected(last["features"], g)
        # the first bar that has 97 closes is index 96; index 95 has only 96
        assert bf[96]["features"]["returns"]["value"]["log_return_96"]["valid"]
        f95 = bf[95]["features"]["returns"]["value"]["log_return_96"]
        assert not f95["valid"] and f95["reason"] == C.INSUFFICIENT_HISTORY and f95["required_closes"] == 97
        assert last["quality"]["state"] == C.READY and last["quality"]["scope"] == "historical_kline_only"
        assert len(st.candles) <= eng.cfg.storage.memory_klines   # bounded memory


def test_live_close_after_history_keeps_numbers_but_agent_not_ready_without_network():
    out, eng, pipe, f = run(network_down=True)
    from .helpers import ws_kline
    for sym, (c0, g) in PARAMS.items():
        c = make_candle(c0, g, N_BARS)                 # next bar, closed live
        pipe.handle(f.rec("ws.kline", ws_kline(c, sym=sym), c.close_time_ms + 1 + 100, symbol=sym))
    pk = pipe.tick(T0 + (N_BARS + 1) * IV + 100 + eng.cfg.close_grace_ms + 1)
    bars = {p["symbol"]: p for p in pk if p["event_type"] == "bar_closed"}
    assert set(bars) == set(PARAMS)
    for sym, (c0, g) in PARAMS.items():
        p = bars[sym]
        assert_expected(p["features"], g)              # history-derived numbers are correct ...
        q = p["quality"]
        assert q["scope"] == "live"
        assert q["state"] == C.STALE                   # ... but the live packet is not READY
        assert C.SOURCE_UNAVAILABLE in q["reason_codes"]
        assert q["state"] not in q["reason_codes"]     # state and reason code never mixed
        h = eng.health(eng.syms[sym], T0 + (N_BARS + 1) * IV + 5000)
        assert h["state"] != C.READY and C.SOURCE_UNAVAILABLE in h["reason_codes"]


def test_exactly_96_closes_is_insufficient_for_96_bar_windows():
    c0, g = PARAMS["BTCUSDT"]
    cs = {T0 + t * IV: make_candle(c0, g, t) for t in range(96)}
    kf = kline_features(cs, T0 + 95 * IV)
    assert not kf["returns"]["value"]["log_return_96"]["valid"]
    assert kf["returns"]["value"]["log_return_96"]["reason"] == C.INSUFFICIENT_HISTORY
    assert not kf["volatility"]["value"]["window_vol_96"]["valid"]
    assert abs(kf["returns"]["value"]["log_return_16"]["value"] - 16 * g) < TOL      # shorter windows fine
    cs[T0 + 96 * IV] = make_candle(c0, g, 96)                                          # 97th close
    kf = kline_features(cs, T0 + 96 * IV)
    assert_expected(kf, g)


def test_missing_candle_inside_history_is_a_gap_not_valid():
    hole = N_BARS - 10
    out, eng, _, _ = run(skip={hole})
    bf = {p["bar_open_time_ms"]: p for p in out
          if p["symbol"] == "BTCUSDT" and p["event_type"] == "historical_backfill"}
    assert T0 + hole * IV not in bf                    # no synthetic candle invented
    last = bf[T0 + (N_BARS - 1) * IV]["features"]
    r = last["returns"]["value"]
    assert r["log_return_1"]["valid"] and r["log_return_4"]["valid"]      # windows not touching the hole
    assert not r["log_return_16"]["valid"] and r["log_return_16"]["reason"] == C.KLINE_GAP
    assert not r["log_return_96"]["valid"] and r["log_return_96"]["reason"] == C.KLINE_GAP
    assert not last["volatility"]["valid"] and last["volatility"]["reason"] == C.KLINE_GAP
    assert bf[T0 + (N_BARS - 1) * IV]["quality"]["state"] != C.READY
