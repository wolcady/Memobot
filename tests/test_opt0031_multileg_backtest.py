"""OPT-003.1 O: the multi-symbol backtest for S17 / S19 - no look-ahead, costs charged, no invented bars.
Synthetic data only (no network, no order)."""
import numpy as np
import pytest

from backtest import multileg_bt as M

H = M.H
T0 = 1_700_000_000_000 // H * H


def _bars(n=1000, seed=7, total=1040):
    """The SAME path every time (generated at `total` length, then truncated to n) so two runs differ only by the
    extra bars at the end - that is what the look-ahead check needs."""
    rng = np.random.default_rng(seed)
    base = 100 * np.exp(np.cumsum(rng.normal(0, 0.006, total)))
    sp = np.zeros(total)
    for i in range(1, total):
        sp[i] = 0.93 * sp[i - 1] + rng.normal(0, 0.0015)
    out = {}
    for s, px in (("AAAUSDT", base * np.exp(sp)), ("BBBUSDT", base)):
        out[s] = {T0 + i * H: (px[i], px[i] * 1.002, px[i] * 0.998, px[i], 5e7) for i in range(n)}
    for k in range(4):
        p = 50 * np.exp(np.cumsum(rng.normal(0, 0.006, total)))
        out[f"C{k}USDT"] = {T0 + i * H: (p[i], p[i] * 1.003, p[i] * 0.997, p[i], 4e7) for i in range(n)}
    return out


def test_s17_backtest_finds_the_cointegrated_pair_and_charges_costs():
    b = _bars()
    r = M.run_s17(b, T0 + 760 * H, T0 + 1000 * H, {"universe_size": 6, "training_days": 30, "max_active_pairs": 2})
    assert all(d["selected"] in ([], ["AAAUSDT/BBBUSDT"]) for d in r["discovery"])
    assert r["metrics"]["trades"] > 0
    for x in r["trades"]:
        assert x["cost_usdt"] > 0 and x["net_usdt"] == pytest.approx(x["gross_usdt"] - x["cost_usdt"], abs=1e-3)
        assert x["exit_ms"] > x["entry_ms"] and x["risk_usdt"] > 0
    assert r["metrics"]["net_usdt"] == pytest.approx(sum(x["net_usdt"] for x in r["trades"]), abs=0.02)


def test_no_lookahead_future_bars_cannot_change_a_decision():
    """Running with 40 extra bars appended must not change any trade that closed before them."""
    b, b2 = _bars(1000), _bars(1040)
    a = M.run_s17(b, T0 + 760 * H, T0 + 1000 * H, {"universe_size": 6, "training_days": 30})
    c = M.run_s17(b2, T0 + 760 * H, T0 + 1000 * H, {"universe_size": 6, "training_days": 30})
    assert [x for x in a["trades"] if x["exit_reason"] != "END_OF_DATA"] == \
           [x for x in c["trades"] if x["exit_reason"] != "END_OF_DATA"]


def test_s19_backtest_runs_and_every_fill_is_the_next_bar_open():
    b = _bars()
    p = {"min_universe": 5, "universe_size": 8, "max_long": 2, "max_short": 2, "min_history_bars": 200,
         "min_quote_volume_usdt": 1e6}
    r = M.run_s19(b, T0 + 300 * H, T0 + 1000 * H, p)
    assert r["metrics"]["trades"] > 0 and r["evaluations"].get("OK")
    for x in r["trades"]:
        assert x["entry"] == pytest.approx(b[x["symbol"]][x["entry_ms"]][0])     # NEXT bar's open, not a close
        assert x["cost_usdt"] > 0


def test_missing_bars_are_never_filled():
    b = _bars()
    drop = sorted(b["AAAUSDT"])[850:860]
    for t in drop:
        del b["AAAUSDT"][t]
    r = M.run_s17(b, T0 + 760 * H, T0 + 1000 * H, {"universe_size": 6, "training_days": 30})
    for x in r["trades"]:
        assert not any(x["entry_ms"] == t for t in drop)
    assert any("survivorship" in x for x in M.LIMITATIONS)


def test_15m_candles_make_only_complete_hours_and_funding_is_charged_signed():
    """OPT-UNIFIED: the data comes from the main Backtest Lab loader (15m Candle objects) - SYNTHETIC FIXTURE."""
    from types import SimpleNamespace as NS
    cs = [NS(open_time_ms=T0 + i * M.Q, o=10.0 + i, h=11.0 + i, l=9.0 + i, c=10.5 + i, v_quote=100.0) for i in range(8)
          if i != 6]                                                         # hour 2 misses one 15m bar
    b = M.bars_from_candles(cs)
    assert list(b) == [T0] and b[T0] == (10.0, 14.0, 9.0, 13.5, 400.0)
    f = {"AUSDT": [{"t": T0 + 8 * H, "rate": 0.0001, "mark_price": 100.0}, {"t": T0 + 99 * H, "rate": 0.5, "mark_price": 1}]}
    assert M.funding_usdt(f, "AUSDT", 1, 2.0, T0, T0 + 10 * H) == (pytest.approx(0.02), True)     # long pays +rate
    assert M.funding_usdt(f, "AUSDT", -1, 2.0, T0, T0 + 10 * H) == (pytest.approx(-0.02), True)   # short receives
    assert M.funding_usdt(f, "BUSDT", 1, 2.0, T0, T0 + 10 * H) == (None, False)                  # never zero
    h = {"side": "LONG", "qty": 2.0, "entry": 100.0, "entry_ms": T0, "risk_usdt": 4.0}
    x = M._close_leg("AUSDT", h, 101.0, T0 + 10 * H, "TARGET", 0.0, f)
    assert x["funding_usdt"] == pytest.approx(0.02) and x["net_usdt"] == pytest.approx(2.0 - 0.02)
    y = M._close_leg("BUSDT", h, 101.0, T0 + 10 * H, "TARGET", 0.0, f)
    assert y["funding_included"] is False and y["funding_usdt"] is None


def test_module_downloads_nothing():
    import inspect
    src = inspect.getsource(M)
    assert "urllib" not in src and "fapi.binance.com" not in src and not hasattr(M, "fetch_1h")
