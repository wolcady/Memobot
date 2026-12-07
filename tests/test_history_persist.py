"""Regression: history pages larger than the in-memory window must be persisted completely, and
a strategy warmed from a holed store must reach full warm-up after the store is repaired.
All candles are SYNTHETIC TEST FIXTURES."""
from data_agent.engine import Engine
from data_agent.pipeline import Pipeline
from data_agent.storage import Storage
from strategy_agent.agent import StrategyAgent

from .helpers import BASE, IV, SYM, Feed, cfg, history, rest_row


def test_history_page_larger_than_memory_window_is_fully_persisted():
    c = cfg()
    assert c.storage.memory_klines < 1500
    f, st = Feed(), Storage(":memory:")
    eng = Engine(c, "LIVE")
    pipe = Pipeline(c, eng, storage=st)
    rows = [rest_row(x) for x in history(BASE - IV, 1500, close_fn=lambda i: f"{100 + (i % 7) * 0.1:.2f}")]
    pipe.handle(f.rec("rest.klines", rows, BASE + 5000, meta={"backfill": True}))
    assert len(eng.syms[SYM].candles) == c.storage.memory_klines          # memory window unchanged
    assert st.count_candles(SYM) == 1500                                   # ... but every bar is stored
    assert st.count_candles_between(SYM, BASE - 1500 * IV, BASE) == 1500


def test_refetch_repairs_holes_left_by_an_older_version():
    c = cfg()
    f, st = Feed(), Storage(":memory:")
    candles = history(BASE - IV, 1500, close_fn=lambda i: f"{100 + (i % 7) * 0.1:.2f}")
    eng = Engine(c, "LIVE")
    pipe = Pipeline(c, eng, storage=st)
    pipe.handle(f.rec("rest.klines", [rest_row(x) for x in candles], BASE + 5000, meta={"backfill": True}))
    st._w("DELETE FROM klines WHERE open_time_ms < ?", (BASE - 400 * IV,))   # old-version store: packets, no candles
    assert st.count_candles(SYM) == 400
    eng2 = Engine(c, "LIVE")                                               # restart
    pipe2 = Pipeline(c, eng2, storage=st)
    pipe2.restore()
    pipe2.handle(f.rec("rest.klines", [rest_row(x) for x in candles], BASE + 9000, meta={"backfill": True}))
    assert st.count_candles(SYM) == 1500


def test_strategy_rewarms_after_holes_are_repaired():
    c = cfg()
    c.strategy.warmup_bars = 80                                            # 69 bars after the hole < 80
    bars = [x.to_dict() for x in history(BASE - IV, 100, close_fn=lambda i: f"{100 + (i % 5) * 0.2:.2f}")]
    ag = StrategyAgent(c, "LIVE", run_id="rw", fill_model="none")
    holed = bars[:30] + bars[31:]                                          # one missing bar
    ag.warm(SYM, holed)
    assert not ag.syms[SYM].last_snap["warm"]                              # gap reset the count
    assert ag.rewarm_if_cold(SYM, bars) == 100
    assert ag.syms[SYM].last_snap["warm"]
    assert ag.rewarm_if_cold(SYM, bars) == 0                               # a warm symbol is never rebuilt


def test_live_gap_cold_symbol_is_rewarmed_by_the_periodic_loop():
    """07.12: scan coins stuck in WARMUP for hours - a live gap reset the strategies and nothing re-warmed them from
    the (repaired) store.  The runner's periodic loop now re-warms cold symbols from storage."""
    import asyncio
    import types
    from data_agent.runner import LiveRunner
    c = cfg()
    c.strategy.warmup_bars = 80
    bars = [x.to_dict() for x in history(BASE - IV, 100, close_fn=lambda i: f"{100 + (i % 5) * 0.2:.2f}")]
    ag = StrategyAgent(c, "LIVE", run_id="rw2", fill_model="none")
    ag.warm(SYM, bars[:30] + bars[31:])                                    # live gap -> reset -> cold
    assert not ag.syms[SYM].last_snap["warm"]

    async def go():
        r = types.SimpleNamespace(pipeline=types.SimpleNamespace(strategy=ag), stop=asyncio.Event(),
                                  storage=types.SimpleNamespace(load_candles=lambda s, n: bars),
                                  warm_bars=lambda: 100, sys_rec=lambda *a, **k: None, REWARM_EVERY_S=0)
        r.cold_symbols = types.MethodType(LiveRunner.cold_symbols, r)
        assert r.cold_symbols() == [SYM]
        t = asyncio.ensure_future(LiveRunner._rewarm_loop(r))
        for _ in range(20):
            await asyncio.sleep(0)
            if ag.syms[SYM].last_snap["warm"]:
                break
        r.stop.set()
        await t
        return r.cold_symbols()
    assert asyncio.new_event_loop().run_until_complete(go()) == []
    assert ag.syms[SYM].last_snap["warm"]
