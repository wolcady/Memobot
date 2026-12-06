"""Regression: funding records after start-up must be fetched (and retried if Binance publishes
late), and a closed simulated position's PnL must complete once the record arrives.
All values are SYNTHETIC TEST FIXTURES."""
from data_agent.engine import Engine

from .helpers import BASE, SYM, Feed, cfg, mark

F = BASE + 3600_000                     # a funding time one hour after BASE
H8 = 8 * 3600_000


def fetches(eng):
    return [a for a in eng.drain_actions() if a["kind"] == "fetch_funding"]


def test_passed_funding_time_is_fetched_and_retried_until_received():
    f, eng = Feed(), Engine(cfg(), "LIVE")
    eng.clock_offset_ms = 0
    eng.process(f.rec("ws.markPrice", mark(nxt=F, t=F - 2000), F - 2000))
    eng.process(f.rec("ws.markPrice", mark(nxt=F + H8, t=F + 1000), F + 1000))   # stream moved on at F
    fetches(eng)
    eng.tick(F + 6000)
    a = fetches(eng)
    assert len(a) == 1 and a[0]["start"] == F - 1 and a[0]["symbol"] == SYM
    eng.process(f.rec("rest.fundingRate", [], F + 7000))                       # not published yet
    eng.tick(F + 30_000)
    assert fetches(eng) == []                                                   # no hammering
    eng.tick(F + 67_000)
    assert len(fetches(eng)) == 1                                               # retried
    eng.process(f.rec("rest.fundingRate", [{"symbol": SYM, "fundingTime": F, "fundingRate": "0.0001",
                                            "markPrice": "100.5"}], F + 68_000))
    eng.tick(F + 200_000)
    assert fetches(eng) == [] and eng.syms[SYM].funding_due == {}
    assert eng.syms[SYM].funding_hist[F]["mark_price"] is not None


def test_closed_position_pnl_completes_when_the_record_arrives_later():
    import tests.test_execution as X
    nf = X.T0 + 3600_000
    r = X.rig()
    for s in r.m.syms:
        r.m.px(s, 100.0, X.TD, nf=nf)
    assert r.ex.on_candidate(X.cand(), X.NORMAL, X.TS)[0]
    X.step(r, X.TS + X.LAT + 1)
    t = nf + 10_000
    X.step(r, t, lambda: r.m.fresh(t, "BTCUSDT", 100.0))
    def drop():
        r.m.snap("BTCUSDT", t + 1000, bids=[(97.89, 50)], asks=[(97.91, 50)], u=900)
        r.m.px("BTCUSDT", 97.9, t + 1000, nf=nf + 8 * 3600_000)
    X.step(r, t + 1000, drop)
    X.step(r, t + 1000 + X.LAT + 1)
    v = r.ex.view(t + 2000)
    assert v["closed_positions"][0]["pnl"]["funding_status"] == "INCOMPLETE"
    r.m.syms["BTCUSDT"].funding_hist[nf] = {"rate": X.D("0.0001"), "mark_price": X.D("100"), "recv_ms": t + 3000}
    r.ex.now = t + 4000
    v = r.ex.view(t + 4000)
    p = v["closed_positions"][0]
    assert p["pnl"]["funding_status"] == "COMPLETE" and v["totals"]["net_pnl_status"] == "COMPLETE"
    assert p["pnl"]["funding_usdt"] == X.pytest.approx(-0.0001 * p["entry_qty"] * 100)
