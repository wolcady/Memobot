"""MQTP DATA-011: EventBus - tek yayın, çok abone; hata yalıtımı, sıra, düşürmeme, thread abone, geriye uyum."""
import threading
import time

import pytest

from data_agent.eventbus import EventBus


def test_every_subscriber_gets_every_record_in_order_and_errors_are_isolated():
    bus, a, b = EventBus(), [], []

    def bad(r):
        if r["n"] == 1:
            raise RuntimeError("boom")
        b.append(r["n"])
    bus.subscribe("a", lambda r: a.append(r["n"]))
    bus.subscribe("b", bad)
    bus.publish([{"event_type": "x", "n": i} for i in range(4)])
    assert a == [0, 1, 2, 3] and b == [0, 2, 3]
    v = {s["name"]: s for s in bus.view()["subscribers"]}
    assert v["b"]["errors"] == 1 and "boom" in v["b"]["last_error"] and v["a"]["delivered"] == 4


def test_kind_filter_and_duplicate_name():
    bus, got = EventBus(), []
    bus.subscribe("bars", got.append, kinds={"bar_closed"})
    bus.publish([{"event_type": "bar_closed"}, {"event_type": "strategy_evaluation"}])
    assert len(got) == 1
    with pytest.raises(ValueError):
        bus.subscribe("bars", got.append)


def test_thread_subscriber_never_blocks_publisher_and_drops_nothing():
    bus, got, gate = EventBus(), [], threading.Event()

    def slow(r):
        gate.wait(5)
        got.append(r["n"])
    bus.subscribe("slow", slow, mode="thread")
    t0 = time.monotonic()
    bus.publish([{"n": i} for i in range(5000)])
    assert time.monotonic() - t0 < 0.5                     # publisher did not wait for the slow consumer
    gate.set()
    bus.close()
    assert got == list(range(5000))                        # nothing dropped, order kept
    assert bus.view()["subscribers"][0]["max_queue"] >= 1


def test_pipeline_listener_backward_compatible_and_replaceable():
    from data_agent.config import load_config
    from data_agent.engine import Engine
    from data_agent.pipeline import Pipeline
    cfg = load_config(None)
    p = Pipeline(cfg, Engine(cfg))
    first, second = [], []
    p.listener = first.append
    p._notify([{"event_type": "x"}])
    p.listener = second.append                             # replacing keeps ONE listener subscriber
    p._notify([{"event_type": "y"}])
    assert len(first) == 1 and len(second) == 1
    assert [s["name"] for s in p.bus.view()["subscribers"]] == ["listener"]
    p.listener = None
    p._notify([{"event_type": "z"}])
    assert p.bus.view()["subscribers"] == []
