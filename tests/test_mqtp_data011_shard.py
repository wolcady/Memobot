"""DATA-011 2. dilim altın test: aynı kayıt akışı tek motorda ve işçilere bölünmüş motorlarda AYNI paketleri üretir."""
import copy
import json

from data_agent.config import load_config
from data_agent.engine import Engine
from data_agent.normalize import Rec
from data_agent.shard import assign, targets

from .helpers import BASE, IV, SYM, Feed, agg, book_ticker, depth_ev, history, mark, snapshot, ws_kline, candle

SYMS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT"]


def _swap(rec, sym, seq):
    if rec.symbol is None:
        return None
    txt = rec.payload_text.replace(SYM, sym)
    return Rec(seq, rec.source, rec.channel, sym, rec.recv_ms, payload=json.loads(txt), payload_text=txt,
               meta=copy.deepcopy(rec.meta), event_ms=rec.event_ms, trade_ms=rec.trade_ms)


def _stream():
    """Setup + 2 live bars for 4 symbols, interleaved by receive time (synthetic, deterministic)."""
    f = Feed()
    base = []
    t0 = BASE
    base.append(f.rec("rest.exchangeInfo", {"symbols": [{
        "symbol": s, "contractType": "PERPETUAL", "status": "TRADING", "quoteAsset": "USDT", "marginAsset": "USDT",
        "filters": [{"filterType": "PRICE_FILTER", "tickSize": "0.01"}]} for s in SYMS],
        "rateLimits": [{"rateLimitType": "REQUEST_WEIGHT", "interval": "MINUTE", "intervalNum": 1, "limit": 2400}]},
        t0 + 1, symbol=None))
    base.append(f.rec("rest.time", {"serverTime": t0 + 2}, t0 + 2, symbol=None, meta={"send_ms": t0 + 2}))
    for conn in ("market", "public"):
        base.append(f.rec("sys.ws_state", {"conn": conn, "state": "up"}, t0 + 3, symbol=None))
    per = [f.rec("rest.fundingRate", [{"symbol": SYM, "fundingRate": "0.0001", "fundingTime": t0 - 3600_000,
                                       "markPrice": "100"}], t0 + 4, meta={"initial": True})]
    per.append(f.rec("ws.depth", depth_ev(99, 101, 98, t=t0 + 5), t0 + 5))
    per.append(f.rec("rest.depth", snapshot(100), t0 + 6, meta={}))
    a, u = 0, 101
    for bo in (BASE, BASE + IV):
        t = bo + 10
        while t < bo + IV + 2600:                            # sparse, then dense around the close (fresh quote)
            per.append(f.rec("ws.bookTicker", book_ticker(t=t), t))
            per.append(f.rec("ws.markPrice", mark(t=t), t))
            a += 1
            per.append(f.rec("ws.aggTrade", agg(a, t=t), t))
            per.append(f.rec("ws.depth", depth_ev(u + 1, u + 1, u, a=[("100.50", str(1 + a % 3))], t=t), t))
            u += 1
            t += 30_000 if t < bo + IV - 6000 else 500
            if bo + IV + 50 - 500 < t <= bo + IV + 50:
                per.append(f.rec("ws.kline", ws_kline(candle(bo, "100")), bo + IV + 50))
    out, seq = list(base), len(base)
    for i, s in enumerate(SYMS):
        for r in per:
            seq += 1
            x = _swap(r, s, seq)
            x.recv_ms += i                                   # distinct but interleaved receive times
            out.append(x)
    out.sort(key=lambda r: (r.recv_ms, r.seq))
    return out, BASE + 2 * IV + 5000


def _engine(symbols, backfill_done=True):
    e = Engine(load_config(None, {"symbols": symbols}), "LIVE")
    for s in symbols:
        e.seed_closed_candles(s, history(BASE - IV, 100))
        e.syms[s].backfill_done = backfill_done
    return e


def _run_single(stream, end, backfill_done=True):
    e = _engine(SYMS, backfill_done)
    pk = []
    for r in stream:
        pk += e.process(r)
    pk += e.tick(end)
    return pk


def _run_sharded(stream, end, workers):
    asg = assign(SYMS, ["BTCUSDT", "ETHUSDT"], workers)
    engs = [_engine([s for s in SYMS if asg[s] == w]) for w in range(workers)]
    pk = []
    for r in stream:
        for w in targets(r, asg, workers):
            pk += engs[w].process(copy.copy(r))
    for e in engs:
        pk += e.tick(end)
    return pk, asg


def _by_sym(pk):
    out = {}
    for p in pk:
        if p.get("event_type") == "bar_closed":
            out.setdefault(p["symbol"], []).append(p)
    return out


def test_assignment_core_on_worker0_and_balanced():
    a = assign(["BTCUSDT", "ETHUSDT", "A", "B", "C", "D"], ["BTCUSDT", "ETHUSDT"], 3)
    assert a["BTCUSDT"] == a["ETHUSDT"] == 0
    assert sorted(a[x] for x in "ABCD") == [1, 1, 2, 2]


def test_sharded_engines_publish_identical_packets():
    stream, end = _stream()
    single = _by_sym(_run_single(stream, end))
    assert all(p["features"]["quote"]["valid"] for v in single.values() for p in v)   # real content, not empty
    for workers in (2, 3):
        sharded, asg = _run_sharded(stream, end, workers)
        sh = _by_sym(sharded)
        assert set(sh) == set(single) == set(SYMS)
        for s in SYMS:
            assert len(sh[s]) == len(single[s]) >= 2, s
            for a, b in zip(sh[s], single[s]):
                assert a == b, (s, workers, {k for k in a if a.get(k) != b.get(k)})
