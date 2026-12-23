"""DATA-011 2. dilim adım 1: işçi özeti -> ana süreç aynası, ajanların okuduğu alanlar motorla aynı."""
import pickle
from types import SimpleNamespace as NS

from data_agent.mirror import BOOK_DEPTH, EngineMirror, engine_snapshot, snapshot

from .helpers import BASE, IV, SYM, Feed, drive_bar, prepared_engine


def _live_engine():
    f = Feed()
    eng = prepared_engine(f, BASE - IV)
    eng.process(f.rec("sys.ws_state", {"conn": "market", "state": "up"}, BASE - 1000, symbol=None))
    eng.process(f.rec("sys.ws_state", {"conn": "public", "state": "up"}, BASE - 1000, symbol=None))
    drive_bar(f, eng, BASE, step=5000, until=BASE + 60_000)
    return eng


def _mirror(eng, now):
    snaps = [snapshot(eng, st, now) for st in eng.syms.values()]
    es = engine_snapshot(eng, now)
    snaps, es = pickle.loads(pickle.dumps((snaps, es)))          # crosses a process boundary as pickle
    m = EngineMirror()
    m.apply(snaps, es)
    return m


def test_fields_read_by_agents_are_identical():
    eng = _live_engine()
    now = BASE + 60_500
    m = _mirror(eng, now)
    st, ms = eng.syms[SYM], m.syms[SYM]
    for k in ("info", "bt", "last_trade", "mark", "funding_history_ready", "conn_market", "conn_public"):
        assert getattr(ms, k) == getattr(st, k), k
    assert ms.funding_hist == st.funding_hist
    assert m.health(ms, now) == eng.health(st, now)
    assert m.conn_state == eng.conn_state and m.clock_offset_ms == eng.clock_offset_ms
    assert m.clock_synced == eng.clock_synced


def test_book_view_matches_top_levels_and_state():
    eng = _live_engine()
    now = BASE + 60_500
    bk, mb = eng.syms[SYM].book, _mirror(eng, now).syms[SYM].book
    assert bk.state == "SYNCED" and mb.state == bk.state and mb.last_u == bk.last_u
    assert mb.last_event_recv_ms == bk.last_event_recv_ms and mb.synced_at_ms == bk.synced_at_ms
    b, a = bk.levels()
    mb_b, mb_a = mb.levels()
    assert mb_b == b[:BOOK_DEPTH] and mb_a == a[:BOOK_DEPTH]
    assert mb.truncated == (len(b) > BOOK_DEPTH or len(a) > BOOK_DEPTH)


def test_execution_agent_reads_the_same_through_the_mirror():
    from execution_agent.agent import ExecutionAgent
    eng = _live_engine()
    now = BASE + 60_500
    m = _mirror(eng, now)
    x = NS(book_max_age_ms=10**9, quote_max_age_ms=10**9, trigger_price_source="MARK_PRICE",
           trigger_price_max_age_ms=10**9)
    real, mir = NS(data=eng, x=x), NS(data=m, x=x)
    for fn in ("_quote", "trigger_price", "_quality"):
        f = getattr(ExecutionAgent, fn)
        bind = lambda o: (lambda *a: f(o, *a))
        real._st = lambda s, o=real: ExecutionAgent._st(o, s)
        mir._st = lambda s, o=mir: ExecutionAgent._st(o, s)
        assert bind(mir)(SYM, now) == bind(real)(SYM, now), fn
    rb, _ = ExecutionAgent._book(real, SYM, now)
    mbk, _ = ExecutionAgent._book(mir, SYM, now)
    assert mbk["bids"] == rb["bids"][:BOOK_DEPTH] and mbk["u"] == rb["u"]


def test_unknown_symbol_is_not_ready_never_ready():
    m = EngineMirror()
    m.apply([{"symbol": "XUSDT"}])
    assert m.health(m.syms["XUSDT"], 0)["state"] == "NOT_READY"


def test_symbol_rows_reads_out_of_order_from_a_mirror_without_attributeerror():
    """23.12.2026 canli: memobot/pipeline_view.py:symbol_rows() st.out_of_order'i kosulsuz okuyor (Veri/Ajan
    Durumu > Sembol/Veri Tazeligi paneli); out_of_order SYM_FIELDS'de olmadigindan bir SymMirror'da bu alan hic
    yoktu -> AttributeError("'SymMirror' object has no attribute 'out_of_order'") performance.data_worker_transport:
    process altinda (uretimde aktif mimari). out_of_order artik mirror edilen alanlardan biri (data_agent/mirror.py
    SYM_FIELDS); bu test gercek symbol_rows()'u bir mirror uzerinde calistirip hatanin bir daha cikmadigini kanitlar."""
    from memobot.pipeline_view import symbol_rows

    eng = _live_engine()
    now = BASE + 60_500
    eng.syms[SYM].out_of_order["ws.market"] = 2
    real_bo = max(eng.syms[SYM].candles)                         # the real engine's own answer, for comparison
    m = _mirror(eng, now)
    assert m.syms[SYM].out_of_order == {"ws.market": 2}          # mirrored exactly, not dropped/None
    assert not hasattr(m.syms[SYM], "candles")                   # deliberately NOT mirrored whole (see mirror.py)
    assert m.syms[SYM].last_closed_candle_open_ms == real_bo
    rows = symbol_rows(m, NS(agg_skipped=None), now)             # would raise AttributeError before the fix
    row = next(r for r in rows if r["symbol"] == SYM)
    assert row["out_of_order"] == {"ws.market": 2}
    assert row["last_closed_candle_open_ms"] == real_bo
    real_rows = symbol_rows(eng, NS(agg_skipped=None), now)      # same function against the real engine: unchanged
    real_row = next(r for r in real_rows if r["symbol"] == SYM)
    assert real_row["last_closed_candle_open_ms"] == real_bo


def test_book_top_equals_levels_prefix_and_unchanged_book_is_kept():
    eng = _live_engine()
    bk = eng.syms[SYM].book
    b, a = bk.levels()
    tb, ta = bk.top(3)
    assert tb == b[:3] and ta == a[:3]
    m = _mirror(eng, BASE + 60_500)
    keep = m.syms[SYM].book
    d = snapshot(eng, eng.syms[SYM], BASE + 60_600)
    d["book"] = None                                            # worker: book unchanged since last snapshot
    m.apply([d])
    assert m.syms[SYM].book is keep
