"""DATA-001 düzeltmesi: tam GC barın sakin ortasına zamanlanır (otomatik tam toplama kapalı)."""
import asyncio
import gc
from types import SimpleNamespace as NS

import pytest

from data_agent import runner as R
from data_agent.config import load_config


def test_default_is_scheduled_and_validated():
    c = load_config(None)
    assert R.gc_scheduled(c) and c.performance.gc_full_offset_s == 450
    assert not R.gc_scheduled(load_config(None, {"performance": {"gc_mode": "auto"}}))
    with pytest.raises(ValueError):
        load_config(None, {"performance": {"gc_full_offset_s": 5}})       # too close to the decision moment


def test_scheduler_runs_a_full_collection_and_stops(monkeypatch):
    calls = []
    monkeypatch.setattr(gc, "collect", lambda gen=2: calls.append(gen) or 0)
    t = {"now": 900.0 * 1000 + 449.5}                                     # 0.5 s before the mid-bar slot
    monkeypatch.setattr(R.time, "time", lambda: t["now"])

    async def go():
        r = NS(cfg=load_config(None), stop=asyncio.Event())
        task = asyncio.create_task(R.LiveRunner._gc_full_scheduler(r))
        await asyncio.sleep(0.05)
        assert calls == []                                                # not yet: slot is in the next bar
        r.stop.set()
        await asyncio.wait_for(task, 1)
    asyncio.run(go())


def test_scheduler_collects_at_the_slot(monkeypatch):
    calls = []
    monkeypatch.setattr(gc, "collect", lambda gen=2: calls.append(gen) or 0)
    monkeypatch.setattr(R.time, "time", lambda: 900.0 * 1000 + 448.9)  # slot in 1.1 s

    async def go():
        r = NS(cfg=load_config(None), stop=asyncio.Event())
        task = asyncio.create_task(R.LiveRunner._gc_full_scheduler(r))
        for _ in range(40):
            await asyncio.sleep(0.05)
            if calls:
                break
        r.stop.set()
        await asyncio.wait_for(task, 2)
    asyncio.run(go())
    assert calls and calls[0] == 2
