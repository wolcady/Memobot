"""MQTP DATA-007: kapanan barda kline (Binance: hacim, işlem sayısı, taker alış) ile alınan aggTrade toplamlarının
mutabakatı - eksik / fazla işlem akışı yakalanır; onarılan işlemler sayılır; yalnız gözlem."""
from decimal import Decimal as D

from data_agent import common as C

from .helpers import BASE, IV, SYM, Feed, agg, candle, prepared_engine, ws_kline


def _bar(n_trades=10, kline_n=None, kline_v=None, first_t=None, skip_ids=(), next_bar_trade=True):
    f = Feed()
    eng = prepared_engine(f, BASE - IV)
    st = eng.syms[SYM]
    t0 = BASE if first_t is None else first_t
    if first_t is None:                                     # stream already running in the previous bar
        eng.process(f.rec("ws.aggTrade", agg(0, q="1", t=BASE - 1000), BASE - 1000))
    buy = D(0)
    for i in range(1, n_trades + 1):
        t = t0 + i * 1000
        m = i % 3 == 0
        if i in skip_ids:
            continue
        eng.process(f.rec("ws.aggTrade", agg(i, q="2", t=t, m=m), t))
        if not m:
            buy += 2
    c = candle(BASE, "100")
    c.v_base = D(2 * n_trades) if kline_v is None else D(kline_v)
    c.trades = n_trades if kline_n is None else kline_n
    c.taker_buy_base = buy if not skip_ids else D(2) * sum(1 for i in range(1, n_trades + 1) if i % 3)
    t_close = BASE + IV + 50
    if next_bar_trade:                                      # trade stream has passed the bar end (normal case)
        eng.process(f.rec("ws.aggTrade", agg(n_trades + 1, q="1", t=BASE + IV + 20), BASE + IV + 20))
    eng.process(f.rec("ws.kline", ws_kline(c), t_close))
    eng.tick(t_close + eng.cfg.close_grace_ms + 10)
    return eng, st


def test_match_when_every_trade_arrived():
    eng, st = _bar()
    assert st.recon["MATCH"] == 1 and st.recon["MISMATCH"] == 0 and BASE not in st.bar_trades


def test_mismatch_when_trades_missing_or_extra():
    eng, st = _bar(kline_n=11, kline_v="22")                # Binance counted one trade we never received
    assert st.recon["MISMATCH"] == 1
    d = st.recon_last[-1]["diff"]
    assert d["trades"] == ("10", "11") and d["volume"] == ("20", "22")


def test_gap_in_ids_is_repair_pending_then_repaired_trades_count():
    eng, st = _bar(skip_ids={4})                            # id 4 missed -> REST repair requested
    assert st.recon["REPAIR_PENDING"] == 1 and st.agg_missing == 1
    acts = [a for a in eng.drain_actions() if a["kind"] == "fetch_aggtrades"]
    assert acts and acts[0]["from_id"] == 4 and acts[0]["upto"] == 4


def test_rest_repaired_trade_enters_the_bar():
    f = Feed()
    eng = prepared_engine(f, BASE - IV)
    st = eng.syms[SYM]
    eng.process(f.rec("ws.aggTrade", agg(0, q="1", t=BASE - 1000), BASE - 1000))
    for i in (1, 3):
        eng.process(f.rec("ws.aggTrade", agg(i, q="1", t=BASE + i * 1000), BASE + i * 1000))
    assert st.agg_missing == 1
    eng.process(f.rec("rest.aggTrades", [agg(2, q="1", t=BASE + 2000)], BASE + 5000,
                      meta={"from_id": 2, "upto": 2}))
    assert st.agg_missing == 0 and st.bar_trades[BASE][1] == 3 and st.bar_trades[BASE][0] == D(3)


def test_session_started_mid_bar_is_partial():
    eng, st = _bar(first_t=BASE + 60_000)              # first trade ever is inside this bar
    assert st.recon["PARTIAL"] == 1 and st.recon["MATCH"] == 0


def test_view_totals():
    from types import SimpleNamespace
    from memobot.metrics_view import _recon
    eng, st = _bar(kline_n=11, kline_v="22")
    r = _recon(SimpleNamespace(syms={SYM: st}))
    assert r["MISMATCH"] == 1 and r["match_ratio"] == 0.0 and r["mismatch_by_symbol"] == {SYM: 1}
    assert r["last_mismatches"][0]["symbol"] == SYM
    assert C.INTERVAL_MS == IV


def test_trade_stream_not_past_bar_end_is_agg_behind_not_mismatch():
    eng, st = _bar(next_bar_trade=False)
    assert st.recon["AGG_BEHIND"] == 1 and st.recon["MISMATCH"] == 0 and st.recon["MATCH"] == 0
