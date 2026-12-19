"""MQTP DATA-010: likidasyon akışı (normalize, motor, paket özelliği; alt sınır notu, kısmi bar, izlenmeyen coin)."""
import json
from decimal import Decimal as D

from data_agent import common as C
from data_agent.assemble import liquidations
from data_agent.normalize import ws_to_rec

from .helpers import BASE, IV, SYM, Feed, prepared_engine


def fo(sym, side, ap, z, t):
    return {"e": "forceOrder", "E": t + 5, "o": {"s": sym, "S": side, "o": "LIMIT", "f": "IOC", "q": z, "p": ap,
                                                  "ap": ap, "X": "FILLED", "l": z, "z": z, "T": t}}


def test_normalize_force_order():
    r = ws_to_rec(json.dumps({"stream": "!forceOrder@arr", "data": fo("BTCUSDT", "SELL", "100", "2", 7)}), 9, 1, "market")
    assert r.channel == "ws.forceOrder" and r.symbol == "BTCUSDT" and r.trade_ms == 7


def _eng():
    f = Feed()
    eng = prepared_engine(f, BASE - IV)
    eng.process(f.rec("sys.ws_state", {"conn": "market", "state": "up"}, BASE - 1000, symbol=None))
    return f, eng


def test_liquidations_aggregate_per_bar_and_feature():
    f, eng = _eng()
    st = eng.syms[SYM]
    for i, (side, ap, z) in enumerate((("SELL", "100", "2"), ("SELL", "101", "1"), ("BUY", "99", "3"))):
        t = BASE + 1000 * (i + 1)
        eng.process(f.rec("ws.forceOrder", fo(SYM, side, ap, z, t), t, symbol=SYM))
    eng.process(f.rec("ws.forceOrder", fo("DOGEUSDT", "SELL", "1", "1", BASE + 9), BASE + 9, symbol="DOGEUSDT"))
    feat = liquidations(eng, st, BASE)
    assert feat["valid"] and feat["value"]["long_liq_count"] == 2 and feat["value"]["long_liq_usdt"] == D("301")
    assert feat["value"]["short_liq_count"] == 1 and feat["value"]["short_liq_usdt"] == D("297")
    assert "LOWER BOUND" in feat["note"]
    empty = liquidations(eng, st, BASE + IV)
    assert empty["valid"] and empty["value"]["long_liq_count"] == 0          # observed zero is a real value


def test_partial_and_not_observed():
    f, eng = _eng()
    st = eng.syms[SYM]
    eng.process(f.rec("sys.ws_state", {"conn": "market", "state": "down"}, BASE + 10, symbol=None))
    assert liquidations(eng, st, BASE)["reason"] == C.NOT_OBSERVED
    eng.process(f.rec("sys.ws_state", {"conn": "market", "state": "up"}, BASE + 20, symbol=None))
    assert liquidations(eng, st, BASE)["reason"] == C.PARTIAL_INTERVAL      # reconnected inside the bar
    assert liquidations(eng, st, BASE + IV)["valid"]


def test_malformed_force_order_counted_not_crashing():
    f, eng = _eng()
    bad = {"e": "forceOrder", "E": BASE, "o": {"s": SYM, "S": "SIDEWAYS", "ap": "1", "z": "1", "T": BASE}}
    eng.process(f.rec("ws.forceOrder", bad, BASE, symbol=SYM))
    assert not eng.syms[SYM].liq_bars


def test_streams_include_all_market_liquidations():
    from types import SimpleNamespace
    from data_agent.runner import LiveRunner
    from data_agent.config import load_config
    cfg = load_config(None) if callable(load_config) else None
    r = SimpleNamespace(cfg=cfg)
    m = LiveRunner.streams(r)["market"][1]
    assert m.count("!forceOrder@arr") == 1


def test_trade_flow_delta_and_cvd_from_reconciled_bar():
    from data_agent.assemble import trade_flow
    from .test_mqtp_data007 import _bar
    eng, st = _bar()                                        # 10 trades x 2: 7 buyer-aggressive, 3 seller -> delta 8
    tf = trade_flow(st, BASE)
    assert tf["valid"] and tf["value"]["delta_base"] == D("8") and tf["value"]["cvd_base"] == D("8")
    assert tf["value"]["cvd_bars"] == 1


def test_trade_flow_invalid_and_cvd_reset_on_mismatch():
    from data_agent.assemble import trade_flow
    from .test_mqtp_data007 import _bar
    eng, st = _bar(kline_n=11, kline_v="22")
    tf = trade_flow(st, BASE)
    assert not tf["valid"] and "BOUNDARY" in tf["note"] and st.cvd is None and st.cvd_bars == 0
