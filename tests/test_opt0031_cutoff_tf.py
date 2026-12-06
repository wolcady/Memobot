"""OPT-003.1 B1 - time-frame boundaries: a higher-TF bar exists only after its LAST 15m bar closed, all its 15m bars
are present, and its close time is never later than the decision (cutoff) time.  1m / 5m are below the 15m base
resolution of the strategy engine and are not offered (a 1m/5m bar could only be guessed, never verified)."""
import pytest

from strategy_agent.suite.tf import IV, TF_MS, Agg, XBar


def _bars(start, n):
    return [XBar(start + i * IV, IV, 1, 2, 0.5, 1.5, 1.0) for i in range(n)]


@pytest.mark.parametrize("tf", ["30m", "1h", "4h"])
def test_htf_bar_emitted_only_at_its_last_15m_close_never_early(tf):
    ms = TF_MS[tf]
    a = Agg(tf)
    out = []
    for b in _bars(10 * ms, 3 * ms // IV):
        cutoff = b.open_ms + IV                          # the decision time of this closed 15m bar
        x = a.add(b)
        if x is not None:
            assert x.close_ms == cutoff                   # closed exactly now, not before / not after
            assert x.n == ms // IV and x.open_ms % ms == 0
            out.append(x)
    assert len(out) == 3


@pytest.mark.parametrize("tf", ["30m", "1h", "4h"])
def test_gap_or_mid_bucket_start_never_produces_a_partial_bar(tf):
    ms = TF_MS[tf]
    a = Agg(tf)
    bars = _bars(10 * ms, 2 * ms // IV)
    del bars[1]                                          # one 15m bar missing in the first bucket
    got = [x for x in (a.add(b) for b in bars) if x is not None]
    assert all(x.n == ms // IV for x in got) and len(got) == 1
    a2 = Agg(tf)
    got2 = [x for x in (a2.add(b) for b in _bars(10 * ms + IV, ms // IV)) if x is not None]
    assert got2 == []                                    # joined mid-bucket: skipped


def test_sub_15m_timeframes_are_not_offered():
    assert "1m" not in TF_MS and "5m" not in TF_MS and min(TF_MS.values()) == IV


def test_cutoff_check_rejects_future_for_each_timeframe():
    from orchestrator.orchestrator import Orchestrator
    o = Orchestrator.__new__(Orchestrator)
    for tf, ms in TF_MS.items():
        pkt = {"candle": {"closed": True, "open_time_ms": 0}, "quality": {"state": "READY"}, "bar_open_time_ms": 0,
               "decision_cutoff_at_ms": ms, "available_at_ms": ms}
        assert "CUTOFF_IN_FUTURE" in o.validate_packet(pkt, ms - 1), tf
        assert "CUTOFF_IN_FUTURE" not in o.validate_packet(pkt, ms + 5), tf
