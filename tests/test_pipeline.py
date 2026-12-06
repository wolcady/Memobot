"""Tests 7, 10, 11: idempotence/restart, replay determinism, failure visibility."""
import asyncio
import copy
import json

import pytest

from data_agent import common as C
from data_agent.engine import Engine
from data_agent.pipeline import Pipeline
from data_agent.rawstore import RawRecorder, iter_raw
from data_agent.replay import replay_files, replay_records
from data_agent.rest import RateGate, RestClient, RestError
from data_agent.storage import Storage

from .helpers import (BASE, IV, SYM, Feed, book_ticker, candle, cfg, history, mark, agg, rest_row,
                      ws_kline, depth_ev, snapshot)


def script(feed, start_bar, bars=2):
    """A deterministic list of records covering `bars` bars (test data only)."""
    recs = []
    # The REST history response must be *received after* the last historical bar has
    # closed (close_time = start_bar - 1).  The earlier fixture used start_bar - IV + 3,
    # i.e. before that bar closed, so the engine correctly rejected it as not yet closed
    # and the 97-close window had a hole -> INSUFFICIENT_HISTORY/KLINE_GAP.
    t0 = start_bar
    recs.append(feed.rec("rest.exchangeInfo", {"symbols": [{
        "symbol": SYM, "contractType": "PERPETUAL", "status": "TRADING", "quoteAsset": "USDT",
        "marginAsset": "USDT", "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"}]}],
        "rateLimits": []}, t0 + 1, symbol=None))
    recs.append(feed.rec("rest.time", {"serverTime": t0 + 2}, t0 + 2, symbol=None, meta={"send_ms": t0 + 2}))
    recs.append(feed.rec("rest.klines", [rest_row(c) for c in history(start_bar - IV, 100)], t0 + 3,
                         meta={"backfill": True, "final": True}))
    recs.append(feed.rec("rest.fundingRate", [{"symbol": SYM, "fundingRate": "0.0001",
                                               "fundingTime": t0 - 3600_000, "markPrice": "100"}],
                         t0 + 4, meta={"initial": True}))
    for b in range(bars):
        bo = start_bar + b * IV
        t = bo + 5
        recs.append(feed.rec("ws.depth", depth_ev(99 + b * 1000, 101 + b * 1000, 98 + b * 1000, t=t), t))
        while t <= bo + IV + 500:
            recs.append(feed.rec("ws.bookTicker", book_ticker(t=t), t))
            recs.append(feed.rec("ws.markPrice", mark(t=t), t))
            recs.append(feed.rec("ws.aggTrade", agg(t // 1000, t=t), t))
            t += 1000
        recs.append(feed.rec("ws.kline", ws_kline(candle(bo)), bo + IV + 100))
    return recs


def run_direct(cfgx, recs, storage=None):
    eng = Engine(cfgx, "LIVE")
    pipe = Pipeline(cfgx, eng, storage=storage)
    out = []
    for r in recs:
        out += pipe.handle(r)
        eng.drain_actions()
    out += pipe.tick(max(r.recv_ms for r in recs) + cfgx.close_grace_ms + 1)
    return out, eng, pipe


def bar_pkts(out):
    return [p for p in out if p["event_type"] == "bar_closed"]


def test_7_idempotent_records_and_restart(tmp_path):
    c = cfg()
    recs = script(Feed(), BASE, bars=1)
    db = str(tmp_path / "agent.db")
    st = Storage(db)
    out, eng, pipe = run_direct(c, recs, st)
    assert len(bar_pkts(out)) == 1
    pk = bar_pkts(out)[0]
    assert st.count_packets(SYM, "bar_closed") == 1
    # same snapshot_id saved again is a no-op
    assert st.save_packet(copy.deepcopy(pk)) is False
    assert st.count_packets(SYM, "bar_closed") == 1
    # restart: new engine + storage on the same file; repeated close records do not duplicate
    st.db.close()
    st2 = Storage(db)
    eng2 = Engine(c, "LIVE")
    pipe2 = Pipeline(c, eng2, storage=st2)
    info = pipe2.restore()
    assert info[SYM]["last_closed_bar"] == BASE
    assert st2.get_checkpoint("ingest_seq", 0) >= 1
    out2 = []
    for r in recs[-3:]:
        out2 += pipe2.handle(r)
    out2 += pipe2.tick(BASE + IV + 60_000)
    assert bar_pkts(out2) == []
    assert st2.count_packets(SYM, "bar_closed") == 1
    assert st2.all_packets(SYM, "bar_closed")[0]["snapshot_id"] == pk["snapshot_id"]


def strip_mode(p):
    q = copy.deepcopy(p)
    q.pop("data_mode", None)
    return q


def test_10_replay_equals_live_run(tmp_path):
    c = cfg()
    recs = script(Feed(), BASE, bars=2)
    rec = RawRecorder(str(tmp_path / "raw"), start_seq=1)
    live_eng = Engine(c, "LIVE")
    live = Pipeline(c, live_eng, recorder=rec)
    direct = []
    for r in recs:
        direct += live.handle(r)
        live_eng.drain_actions()
    direct += live.tick(max(r.recv_ms for r in recs) + c.close_grace_ms + 1)
    rec.close()
    replayed, eng = replay_files(c, str(tmp_path / "raw"))
    a = [strip_mode(p) for p in direct if p["event_type"] in ("bar_closed", "historical_backfill")]
    b = [strip_mode(p) for p in replayed if p["event_type"] in ("bar_closed", "historical_backfill")]
    assert a and json.dumps(a, sort_keys=True, default=str) == json.dumps(b, sort_keys=True, default=str)
    assert all(p["data_mode"] == "REPLAY" for p in replayed)
    # second replay is identical (deterministic, no wall clock)
    again, _ = replay_files(c, str(tmp_path / "raw"))
    assert [p["snapshot_id"] for p in again] == [p["snapshot_id"] for p in replayed]


def sysrec(feed, channel, payload, t, symbol=None):
    return feed.rec(channel, payload, t, symbol=symbol)


def test_11a_connection_and_rate_limit_visible():
    from .helpers import prepared_engine
    f = Feed()
    eng = prepared_engine(f, BASE - IV)
    t = BASE + 10
    eng.process(sysrec(f, "sys.ws_state", {"conn": "market", "state": "down", "detail": "ConnectionResetError"}, t))
    q = eng.health(eng.syms[SYM], t + 1)
    assert C.SOURCE_UNAVAILABLE in q["reason_codes"] and q["state"] != C.READY
    assert eng.conn_state["market"]["detail"] == "ConnectionResetError"
    eng.process(sysrec(f, "sys.error", {"kind": "rate_limited", "retry_after_s": 30, "status": 429}, t + 2))
    q = eng.health(eng.syms[SYM], t + 3)
    assert C.RATE_LIMITED in q["reason_codes"]
    assert C.RATE_LIMITED not in eng.health(eng.syms[SYM], t + 40_000)["reason_codes"]   # window expires
    eng.process(sysrec(f, "sys.error", {"kind": "source_unavailable", "stage": "source_http", "http_status": 451, "detail": "HTTP 451 from source; body: x"}, t + 5))
    assert eng.source_error["http_status"] == 451 and eng.source_error["stage"] == "source_http" and eng.source_error["proxy_status"] is None


def test_11b_storage_failure_is_not_silent(tmp_path):
    c = cfg()
    recs = script(Feed(), BASE, bars=1)
    st = Storage(":memory:")
    st.fail_writes = True
    out, eng, pipe = run_direct(c, recs, st)
    assert bar_pkts(out), "packet is still produced and delivered"
    assert pipe.persist_errors >= 1 and eng.storage_failed
    assert C.STORAGE_FAILURE in bar_pkts(out)[0]["quality"]["reason_codes"] or \
        C.STORAGE_FAILURE in eng.health(eng.syms[SYM], BASE + 2 * IV)["reason_codes"]
    assert st.count_packets(SYM, "bar_closed") == 0


class FakeRest(RestClient):
    def __init__(self, resp):
        super().__init__("http://x", 1, RateGate(1000, 0.5))
        self.resp = resp

    def _fetch(self, url):
        return self.resp


def test_11c_rest_429_and_451_are_classified():
    r = FakeRest((429, {"Retry-After": "17"}, "slow down", 0, 1))
    with pytest.raises(RestError) as e:
        asyncio.run(r.get("/fapi/v1/time"))
    assert e.value.kind == "rate_limited" and e.value.retry_after_s == 17.0
    r = FakeRest((451, {}, "restricted", 0, 1))
    with pytest.raises(RestError) as e:
        asyncio.run(r.get("/fapi/v1/time"))
    assert e.value.kind == "source_unavailable" and e.value.status == 451 and "451" in e.value.detail
    r = FakeRest((200, {}, "not json", 0, 1))
    with pytest.raises(RestError) as e:
        asyncio.run(r.get("/fapi/v1/time"))
    assert e.value.kind == "malformed"


def test_packet_matches_schema_and_has_no_trading_fields():
    import jsonschema
    schema = json.loads(open("schema/data_packet.schema.json", encoding="utf-8").read())
    out, _, _ = run_direct(cfg(), script(Feed(), BASE, 1))
    pk = bar_pkts(out)[0]
    jsonschema.validate(json.loads(C.dumps(pk)), schema)
    assert not any(k in pk for k in ("signal", "confidence", "score", "action"))
