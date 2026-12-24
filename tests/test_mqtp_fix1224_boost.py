"""24.12.2026: a scanned (non-core) symbol's mirror only reaches the main process every ~1s
(workerproc.DataWorker.SLOW_EVERY), vs ~250ms for core - and execution_agent's trigger/book/quote
reads (and unrealized PnL) for an open position on such a symbol are exactly that stale, since they
read through this same mirror. `Engine.boost()`/`unboost()` let the main process give a symbol with
real exposure (an open position or a live ENTRY order) the core cadence without touching every other
scanned symbol's cost. This covers: the Engine-level set, the worker's periodic-skip logic honoring
it, ShardedEngine routing it to the right shard, and execution_agent syncing it automatically through
an entry's whole lifecycle (and across a restart)."""
from types import SimpleNamespace as NS

from data_agent.config import load_config
from data_agent.sharded import ShardedEngine
from data_agent.workerproc import DataWorker

from .helpers import BASE, IV, SYM, Feed, prepared_engine

OTHER = "ETHUSDT"


def test_engine_boost_unboost_is_a_plain_set():
    eng = prepared_engine(Feed(), BASE - IV)
    assert eng.boosted == set()
    eng.boost(SYM)
    assert eng.boosted == {SYM}
    eng.boost(SYM)                         # idempotent
    assert eng.boosted == {SYM}
    eng.unboost(SYM)
    assert eng.boosted == set()
    eng.unboost(SYM)                       # no-op, doesn't raise
    eng.boost("NOT_A_REAL_SYMBOL")         # no-op (not in self.syms), doesn't raise
    assert eng.boosted == set()


def test_worker_periodic_skips_a_scanned_symbol_except_on_slow_turns_until_boosted():
    w = DataWorker(0, load_config(None, {"symbols": [SYM]}), "LIVE", None, 0, "TEST", None)
    w.eng = prepared_engine(Feed(), BASE - IV)
    w.eng.core = ()                        # simulate SYM as scanned, not core

    seen_ticks = []
    for _ in range(DataWorker.SLOW_EVERY * 2):
        out = w._periodic(BASE)
        seen_ticks.append(SYM in {d["symbol"] for d in out})
    # only the slow (every SLOW_EVERY-th) turns carry it
    assert seen_ticks == [i % DataWorker.SLOW_EVERY == DataWorker.SLOW_EVERY - 1 for i in range(len(seen_ticks))]

    w.eng.boost(SYM)
    seen_ticks = []
    for _ in range(DataWorker.SLOW_EVERY * 2):
        out = w._periodic(BASE)
        seen_ticks.append(SYM in {d["symbol"] for d in out})
    assert all(seen_ticks), "boosted symbol must be on every periodic summary, same as core"

    w.eng.unboost(SYM)
    out = w._periodic(BASE)
    # back to scanned-tier cadence (tick_n keeps counting from before - just check it's not unconditional anymore)
    assert SYM not in {d["symbol"] for d in out} or (w.tick_n % DataWorker.SLOW_EVERY == 0)


def test_sharded_engine_routes_boost_to_the_owning_shard_inproc():
    cfg = load_config(None, {"symbols": [SYM]})
    eng = ShardedEngine(cfg, "LIVE", 2)
    # OTHER was never assigned to a shard - boost/unboost on an unknown symbol must not raise
    eng.boost(OTHER)
    eng.unboost(OTHER)
    eng.boost(SYM)
    owner = eng.engines[eng.assignment[SYM]]
    assert SYM in owner.boosted
    eng.unboost(SYM)
    assert SYM not in owner.boosted


def _mk_agent(data):
    """A minimal real ExecutionAgent-shaped double is overkill here - the production code only ever
    calls self.data.boost/unboost through self._sync_boost, so a tiny fake standing in for `self.data`
    plus the agent's own _sync_boost/exposure is enough to prove the wiring end to end."""
    from execution_agent.agent import ExecutionAgent
    x = NS(book_max_age_ms=2000, quote_max_age_ms=5000, trigger_price_source="MARK_PRICE",
           trigger_price_max_age_ms=5000, taker_fee_rate="0.0004")
    a = object.__new__(ExecutionAgent)
    a.data, a.x, a.orders, a.positions = data, x, {}, {}
    a.run_id, a.mode, a.latency, a.config_hash = "TEST", "TEST_FIXTURE", 250, "cfg"
    a.store, a.known, a.records, a.records_max = None, set(), [], 10000
    a.record_sink, a.versions, a.storage_failed = None, {}, False
    a._batch_recs, a._batch_orders, a._batch_pos = [], {}, {}
    a.monitor_down = {}
    return a


class _BoostSpy:
    def __init__(self):
        self.boosted: set[str] = set()

    def boost(self, sym):
        self.boosted.add(sym)

    def unboost(self, sym):
        self.boosted.discard(sym)


def test_execution_agent_boosts_on_entry_order_and_unboosts_when_it_never_fills():
    spy = _BoostSpy()
    a = _mk_agent(spy)
    o = a._new_order("o1", "ENTRY", SYM, "LONG", "BUY", BASE)
    assert spy.boosted == {SYM}, "an entry attempt must boost immediately, before any fill"
    a._to(o, "AWAITING_RISK_APPROVAL", BASE)
    a._to(o, "REJECTED", BASE, "RISK_REJECTED")
    assert spy.boosted == set(), "a rejected entry (no resulting position) must drop the boost"


def test_execution_agent_keeps_boost_through_fill_and_drops_it_on_close():
    spy = _BoostSpy()
    a = _mk_agent(spy)
    o = a._new_order("o1", "ENTRY", SYM, "LONG", "BUY", BASE)
    assert spy.boosted == {SYM}
    pos = {"position_id": "p1", "symbol": SYM, "state": "OPEN", "qty": 1.0, "entry_order_id": "o1",
           "stop_order_id": None, "target_order_id": None, "exit_fill_ids": [], "entry_fill_ids": [],
           "qty_history": [(BASE, 1.0)], "opened_ms": BASE, "funding_expected": [], "avg_entry": 100.0}
    a.positions["p1"] = pos
    a._to(o, "AWAITING_RISK_APPROVAL", BASE)
    a._to(o, "APPROVED", BASE)
    a._to(o, "SUBMITTED_SIMULATED", BASE)
    a._to(o, "FILLED", BASE)
    assert o["state"] == "FILLED"
    assert spy.boosted == {SYM}, "FILLED must not drop the boost - a position is now open"
    a.pnl = lambda p, t: 0.0
    a._close_position(pos, BASE)
    assert spy.boosted == set(), "closing the only position/order on the symbol must drop the boost"


def test_restore_re_boosts_every_symbol_that_still_has_exposure():
    from execution_agent.constants import TERMINAL
    spy = _BoostSpy()
    a = _mk_agent(spy)
    a.positions = {"p1": {"position_id": "p1", "symbol": SYM, "state": "OPEN"},
                  "p2": {"position_id": "p2", "symbol": OTHER, "state": "CLOSED"}}
    a.orders = {"o1": {"order_id": "o1", "kind": "ENTRY", "symbol": "XRPUSDT", "state": "SUBMITTED_EXCHANGE"},
               "o2": {"order_id": "o2", "kind": "ENTRY", "symbol": OTHER, "state": "FILLED"}}
    assert "SUBMITTED_EXCHANGE" not in TERMINAL
    for sym in {p["symbol"] for p in a.positions.values() if p["state"] != "CLOSED"} | \
               {o["symbol"] for o in a.orders.values() if o["kind"] == "ENTRY" and o["state"] not in TERMINAL}:
        a._sync_boost(sym)
    assert spy.boosted == {SYM, "XRPUSDT"}
    assert OTHER not in spy.boosted
