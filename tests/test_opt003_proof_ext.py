"""MEMOBOT-OPT-003 U6/U7 - walk-forward (fixed params), regime / other-coin split, proof link, universe archive."""
from types import SimpleNamespace as NS

from backtest import proof as PF
from memobot import backtest_service as BS
from memobot.market import archive_universe, universe_on

DAY = 86_400_000
P = {"start_ms": 0, "end_ms": 100 * DAY}


def tr(day, net, sym="BTCUSDT"):
    return {"status": "CLOSED", "net_usdt": net, "entry_ms": day * DAY, "symbol": sym}


def test_walk_forward_folds_and_last_block():
    ts = [tr(d, 1.0) for d in range(0, 100, 4)]
    wf = PF.walk_forward(ts, P)
    assert wf["status"] == "PASS" and wf["folds_with_trades"] == 5 and sum(f["trades"] for f in wf["folds"]) == len(ts)
    bad = [tr(d, 1.0 if d < 80 else -5.0) for d in range(0, 100, 4)]
    assert PF.walk_forward(bad, P)["status"] == "FAIL"                 # stopped working in the last block
    assert PF.walk_forward([tr(1, 1.0)], P)["status"] == "UNRATED"
    assert PF.walk_forward([], P) is None


def test_coin_split_needs_two_judged_coins():
    one = [tr(d, 1.0) for d in range(12)]
    assert PF.coin_split(one)["status"] == "UNRATED"
    two = one + [tr(d, -1.0, "ETHUSDT") for d in range(12)]
    assert PF.coin_split(two)["status"] == "FAIL"
    assert PF.coin_split(one + [tr(d, 2.0, "ETHUSDT") for d in range(12)])["status"] == "PASS"


def test_regime_uses_only_bars_before_entry():
    import math
    cs = [NS(open_time_ms=i * PF.IV, c=100 * math.exp(0.001 * i + 0.002 * math.sin(i))) for i in range(800)]
    t = {"status": "CLOSED", "net_usdt": 1.0, "entry_ms": 700 * PF.IV, "symbol": "BTCUSDT"}
    r1 = PF._regime_at({"BTCUSDT": cs}, "BTCUSDT", t["entry_ms"])
    cs2 = cs[:700] + [NS(open_time_ms=i * PF.IV, c=1.0) for i in range(700, 800)]   # future bars changed
    assert r1 is not None and r1 == PF._regime_at({"BTCUSDT": cs2}, "BTCUSDT", t["entry_ms"])
    assert PF.regime_split([t], {"BTCUSDT": cs})["status"] == "UNRATED"


def test_proof_link_marks_config_version(tmp_path):
    entries = {"S02_EMA_TREND": {"timeframe": "15m", "params": {"ema_fast": 20}, "hours": {}}}
    out = {"cards": {"S02_EMA_TREND": {"passed": 3, "total": 9, "unrated": 2,
                                        "gates": [{"id": "SAMPLE", "status": "PASS"}], "headline": {}}}}
    BS.link_proof(str(tmp_path), "job1", {"start_ms": 1, "end_ms": 2, "symbols": ["BTCUSDT"]}, entries, out, 5)
    r = BS.proof_for(str(tmp_path), "S02_EMA_TREND", entries["S02_EMA_TREND"])
    assert r["passed"] == 3 and r["matches_current_settings"] is True and r["gates"] == {"SAMPLE": "PASS"}
    changed = {**entries["S02_EMA_TREND"], "params": {"ema_fast": 21}}
    assert BS.proof_for(str(tmp_path), "S02_EMA_TREND", changed)["matches_current_settings"] is False
    assert BS.proof_for(str(tmp_path), "S01_ALPHATREND", {}) is None


def test_universe_archive_only_on_membership_change(tmp_path):
    rows = [{"symbol": "AUSDT", "rank": 1}, {"symbol": "BUSDT", "rank": 2}]
    assert archive_universe(str(tmp_path), 10 * DAY, rows)
    assert archive_universe(str(tmp_path), 10 * DAY + 300_000, rows) is None          # unchanged: not re-written
    assert archive_universe(str(tmp_path), 11 * DAY, rows[:1] + [{"symbol": "CUSDT", "rank": 2}])
    assert universe_on(str(tmp_path), 10 * DAY + 1)["members"] == ["AUSDT", "BUSDT"]
    s = universe_on(str(tmp_path), 12 * DAY)
    assert s["members"] == ["AUSDT", "CUSDT"] and s["removed"] == ["BUSDT"] and s["added"] == ["CUSDT"]
    assert universe_on(str(tmp_path), 1) is None                                      # before the archive: unknown
