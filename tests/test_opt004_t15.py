"""OPT-004 T15 - H01 adaptive regime (OBSERVE only).  Price series, bars, snapshots and cycles are SYNTHETIC, LABELLED
TEST FIXTURES (no Binance, no orders).  The regime is never used by a score, gate or strategy."""
import copy
import json
import math
from datetime import date
from types import SimpleNamespace

import pytest

from orchestrator import decision_snapshot as DS
from orchestrator import signal_score as SS
from reports import daily as D
from statlib import core as SC
from strategy_agent.store import StrategyStore
from strategy_agent.suite.regime import Regime
from strategy_agent.suite.tf import IV, XBar

N = 700                                                       # > AdaptiveRegime.MIN_BARS (577)


def series_trend_up(n=N):
    """SYNTHETIC: steady exponential rise with a tiny deterministic wiggle -> slope R2 ~ 1"""
    return [100.0 * math.exp(0.001 * i + 0.0005 * math.sin(i * 1.7)) for i in range(n)]


def series_range(n=N):
    """SYNTHETIC: pure oscillation (period 48 bars) around 100 -> no trend in the last 96 bars"""
    return [100.0 * math.exp(0.01 * math.sin(2 * math.pi * i / 48)) for i in range(n)]


def bars(closes, t0=1_700_000_000_000):
    out, prev = [], closes[0]
    for i, c in enumerate(closes):
        out.append(XBar(t0 + i * IV, IV, prev, max(prev, c) * 1.0005, min(prev, c) * 0.9995, c, 10.0, 1000.0, 5.0))
        prev = c
    return out


@pytest.fixture
def mode(monkeypatch):
    def set_(m):
        monkeypatch.setattr(SC, "H01_MODE", m)
    return set_


# ------------------------------------------------------------------ AdaptiveRegime
def test_default_mode_is_observe_and_allowed_values():
    assert SC.H01_MODE == "OBSERVE" and SC.H01_MODES == ("OFF", "OBSERVE", "SHADOW")


def test_off_computes_nothing(mode):
    mode("OFF")
    a = SC.AdaptiveRegime()
    for c in series_trend_up():
        assert a.update(c) is False
    assert len(a.closes) == 0
    assert a.view() == {"mode": "OFF", "status": "UNRATED", "reasons": ["H01_MODE_OFF"]}


def test_observe_trend_up_and_range_on_labelled_series(mode):
    mode("OBSERVE")
    up, rg = SC.AdaptiveRegime(), SC.AdaptiveRegime()
    for c in series_trend_up():
        up.update(c)
    for c in series_range():
        rg.update(c)
    vu, vr = up.view(), rg.view()
    assert vu["status"] == "OK" and vu["market_regime"] == "TREND_UP" and vu["trend_r2"] >= 0.3 and vu["reasons"] == []
    assert vr["status"] == "OK" and vr["market_regime"] == "RANGE" and vr["trend_r2"] < 0.3
    assert vu["volatility_regime"] in ("LOW_VOL", "NORMAL_VOL", "HIGH_VOL") and 0 <= vu["vol_percentile"] <= 100
    assert vu["mode"] == "OBSERVE" and len(up.closes) <= SC.H01_MAXLEN
    # same numbers as the existing model (no second regime model)
    ref = SC.market_regime(list(up.closes))
    assert vu["market_regime"] == ref["market_regime"] and vu["vol_percentile"] == pytest.approx(ref["vol_percentile"])


def test_trend_down(mode):
    mode("SHADOW")
    a = SC.AdaptiveRegime()
    for c in reversed(series_trend_up()):
        a.update(c)
    assert a.view()["market_regime"] == "TREND_DOWN" and a.view()["mode"] == "SHADOW"


def test_short_history_is_insufficient_history_not_a_guess(mode):
    mode("OBSERVE")
    a = SC.AdaptiveRegime()
    assert a.MIN_BARS == 577
    for c in series_trend_up(a.MIN_BARS - 1):
        a.update(c)
    v = a.view()
    assert v["status"] == "INSUFFICIENT_HISTORY" and v["reasons"] == ["INSUFFICIENT_HISTORY"]
    assert v["market_regime"] is None and v["trend_r2"] is None and v["vol_percentile"] is None
    a.update(100.0)                                            # one more bar reaches the minimum
    assert a.view()["status"] == "OK"


def test_bad_closes_are_skipped_and_counted_never_filled(mode):
    mode("OBSERVE")
    a = SC.AdaptiveRegime()
    for bad in (None, float("nan"), 0, -1.0, "x"):
        assert a.update(bad) is False
    assert len(a.closes) == 0 and a.rejected == 5


# ------------------------------------------------------------------ Regime (market context) / score
def _feed(closes):
    r = Regime()
    for b in bars(closes):
        r.update(b)
    return r


def test_regime_existing_keys_unchanged_and_new_key_added(mode):
    cl = series_trend_up()
    mode("OFF")
    off = _feed(cl).view()
    mode("OBSERVE")
    on = _feed(cl).view()
    assert off["adaptive_regime"] == {"mode": "OFF", "status": "UNRATED", "reasons": ["H01_MODE_OFF"]}
    assert on["adaptive_regime"]["status"] == "OK" and on["adaptive_regime"]["market_regime"] == "TREND_UP"
    assert {k: v for k, v in off.items() if k != "adaptive_regime"} == {k: v for k, v in on.items() if k != "adaptive_regime"}


def _score(mc):
    return SS.compute(strategy_id="S02_EMA_TREND", direction="LONG", strategy_result={"result": "LONG", "conditions": []},
                      market_context=mc, entry=101.0, stop=99.0, news={"items": [], "available": True})


def test_signal_score_identical_on_off_and_regime_observe_is_not_used(mode):
    cl = series_trend_up()
    mode("OFF")
    mc_off = _feed(cl).view()
    s_off = _score(mc_off)
    mode("OBSERVE")
    mc_on = _feed(cl).view()
    s_on = _score(mc_on)
    for k in ("signal_score", "components", "weights", "contributions", "status", "rank_score"):
        assert s_off.get(k) == s_on.get(k), k
    assert "regime_observe" not in s_off["detail"]
    ro = s_on["detail"]["regime_observe"]
    assert ro["used_in_score"] is False and ro["blocks"] is False and ro["market_regime"] == "TREND_UP"
    assert SS.WEIGHTS == {"setup_quality": 0.40, "regime_fit": 0.20, "confirmation": 0.15, "entry_quality": 0.15,
                          "news_context": 0.10}
    # no adaptive_regime in the context at all -> recorded as UNRATED NOT_RECORDED, score unchanged
    mc_old = {k: v for k, v in mc_on.items() if k != "adaptive_regime"}
    s_old = _score(mc_old)
    assert s_old["signal_score"] == s_on["signal_score"]
    assert s_old["detail"]["regime_observe"]["status"] == "UNRATED" and s_old["detail"]["regime_observe"]["reasons"] == ["NOT_RECORDED"]


# ------------------------------------------------------------------ decision snapshot
AR_OK = {"mode": "OBSERVE", "status": "OK", "market_regime": "TREND_UP", "volatility_regime": "NORMAL_VOL",
         "trend_r2": 0.97, "vol_percentile": 50.0, "reasons": [], "bars": 600, "min_bars": 577}
CAND = {"signal_id": "s1", "symbol": "BTCUSDT", "direction": "LONG", "owner_strategy": "S02_EMA_TREND",
        "stop_price": 99.0, "target_price": 104.0, "target_r": 2.0, "signal_score": 61.5}


def _snap(ev):
    return DS.build(orch_run_id="r", mode="BINANCE_DEMO", run={"decision_cutoff_at_ms": 10}, cand=CAND, ev=ev,
                    data={"available_at_ms": 11, "quality": {"state": "READY"}}, news_run=None, news_ctx=None,
                    coord_dec=None, coord_full_score=None, scoring_explain=None, risk_dec=None, order=None, t=12)


def test_snapshot_has_separate_adaptive_regime_field_and_verifies():
    s = _snap({"market_context": {"adaptive_regime": AR_OK, "market_regime": None}})
    assert s["adaptive_regime"] == AR_OK
    assert s["statistics"]["market_regime"] is None                     # the existing field is NOT filled from H01
    stored = json.loads(json.dumps(s))
    assert DS.verify(stored) == (True, "CANONICAL") and DS.integrity([stored])["status"] == "OK"
    stored["adaptive_regime"]["market_regime"] = "RANGE"                # tampering is detected
    assert DS.verify(stored)[0] is False
    assert _snap({})["adaptive_regime"] == {"status": "NOT_RECORDED"}


def test_old_record_without_the_field_still_verifies():
    s = _snap({"market_context": {"adaptive_regime": AR_OK}})
    old = {k: v for k, v in copy.deepcopy(s).items() if k != "adaptive_regime"}
    old["content_hash"] = DS.content_hash(old)                          # what the code before T15 wrote
    old = json.loads(json.dumps(old))
    assert "adaptive_regime" not in old and DS.verify(old) == (True, "CANONICAL")
    new = json.loads(json.dumps(s))
    new["ref_id"] = "sig-other"                                         # (same signal twice would be flagged, by design)
    new["content_hash"] = DS.content_hash(new)
    r = DS.integrity([old, new])
    assert r["status"] == "OK" and r["canonical"] == 2 and r["mismatch"] == 0


# ------------------------------------------------------------------ report
def sn(i, ar="absent", at=0):
    d = {"record_id": f"d{i}", "ref_id": f"sig{i}", "at_ms": at, "decision": {"strategy_id": "S02_EMA_TREND"}}
    if ar != "absent":
        d["adaptive_regime"] = ar
    return d


def test_regime_summary_counts_and_unrated_reasons():
    snaps = [sn(1, AR_OK), sn(2, {**AR_OK, "market_regime": "RANGE", "volatility_regime": "LOW_VOL"}),
             sn(3, {"mode": "OFF", "status": "UNRATED", "reasons": ["H01_MODE_OFF"]}),
             sn(4), sn(5, {"status": "NOT_RECORDED"}),
             sn(6, {"mode": "OBSERVE", "status": "INSUFFICIENT_HISTORY", "reasons": ["INSUFFICIENT_HISTORY"]}),
             sn(7, AR_OK)]
    cycles = [{"cycle_id": "c1", "status": "CLOSED", "origin": "BOT", "signal_id": "sig1"},
              {"cycle_id": "c2", "status": "CLOSED", "origin": "BOT", "signal_id": "sig2"},
              {"cycle_id": "c3", "status": "CLOSED", "origin": "BOT", "signal_id": "sig3"},
              {"cycle_id": "c4", "status": "CLOSED", "origin": "BOT", "signal_id": "unknown"},
              {"cycle_id": "c5", "status": "OPEN", "origin": "BOT", "signal_id": "sig1"},
              {"cycle_id": "c6", "status": "CLOSED", "origin": "MANUAL", "signal_id": "sig1"}]
    r = D.regime_summary(snaps, cycles)
    d, t = r["decisions"], r["closed_trades"]
    assert r["status"] == "OK" and d["n"] == 7
    assert d["by_market_regime"] == {"TREND_UP": 2, "RANGE": 1} and d["by_volatility_regime"] == {"NORMAL_VOL": 2, "LOW_VOL": 1}
    assert d["unrated_reasons"] == {"H01_MODE_OFF": 1, "NOT_RECORDED": 2, "INSUFFICIENT_HISTORY": 1}
    assert t["n"] == 4 and t["by_market_regime"] == {"TREND_UP": 1, "RANGE": 1}            # n only, no result per regime
    assert t["unrated_reasons"] == {"H01_MODE_OFF": 1, "NOT_RECORDED": 1}
    assert set(r["reasons"]) == {"H01_MODE_OFF", "NOT_RECORDED", "INSUFFICIENT_HISTORY"}
    assert "net_pnl_usdt" not in json.dumps(r)


def test_regime_summary_unrated_when_all_off_or_none():
    r = D.regime_summary([sn(1, {"mode": "OFF", "status": "UNRATED", "reasons": ["H01_MODE_OFF"]})], [])
    assert r["status"] == "UNRATED" and r["reasons"] == ["H01_MODE_OFF"]
    r = D.regime_summary([], [])
    assert r["status"] == "UNRATED" and r["reasons"] == ["NOT_RECORDED"] and r["decisions"]["n"] == 0
    assert D.regime_summary(None, [])["status"] == "UNRATED"


def test_build_smoke_regime_section():
    day = date(2026, 11, 28)
    F, T = D.day_bounds(day)
    st = StrategyStore()
    st.put("decision_snapshot", {**sn(1, AR_OK, F + 3_600_000), "data": {"data_status": "READY"}})
    st.put("decision_snapshot", {**sn(2, at=F + 3_700_000), "data": {"data_status": "READY"}})
    ledger = SimpleNamespace(db=SimpleNamespace(cycles=lambda env: []), env="TESTNET", positions=[], positions_ms=None)
    ctx = SimpleNamespace(link=SimpleNamespace(ledger=ledger, testnet=SimpleNamespace(trades={})),
                          orchestrator=SimpleNamespace(store=st), engine=None, storage=None, cfg=None, runner=None, scan=None)
    body, md, _, _ = D.build(ctx, day, T + 1000)
    rs = body["summary"]["regime_summary"]
    assert rs["decisions"]["n"] == 2 and rs["decisions"]["by_market_regime"] == {"TREND_UP": 1}
    assert rs["decisions"]["unrated_reasons"] == {"NOT_RECORDED": 1}
    assert "### Adaptif rejim (H01, yalnızca gözlem)" in md and "NOT_RECORDED" in md
