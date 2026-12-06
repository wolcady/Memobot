"""REPLAY: feed recorded raw records through the very same Engine/Pipeline.

Time comes only from the recorded ``recv_ms`` values; the wall clock of the
day the replay runs is never read.  Network actions requested by the engine
are ignored because the recorded REST responses are already in the stream.
"""
from __future__ import annotations

from typing import Iterable

from .engine import Engine
from .normalize import Rec
from .pipeline import Pipeline
from .rawstore import iter_raw
from .storage import Storage


def replay_records(cfg, records: Iterable[Rec], storage: Storage | None = None, with_news: bool = True,
                   with_strategy: bool = False, run_id: str | None = None, strategy_store=None,
                   execution_store=None, with_execution: bool = True, orchestrator_store=None):
    eng = Engine(cfg, "REPLAY")
    news = None
    if with_news and getattr(getattr(cfg, "news", None), "enabled", False):
        from news_agent.engine import NewsEngine
        news = NewsEngine(cfg, "REPLAY")                    # recorded analyses only; no LLM calls
    pipe = Pipeline(cfg, eng, storage=storage, recorder=None, news=news)
    if with_strategy and getattr(getattr(cfg, "orchestrator", None), "enabled", False) and with_execution \
            and getattr(getattr(cfg, "execution", None), "enabled", False) \
            and getattr(getattr(cfg, "risk", None), "enabled", False):
        from orchestrator.build import build_stack            # HISTORICAL_REPLAY, explicitly
        stores = {"strategy": strategy_store, "exec": execution_store, "orchestrator": orchestrator_store}
        pipe.orchestrator = build_stack(cfg, "HISTORICAL_REPLAY", eng, news, stores, run_prefix=run_id or "replay")
        pipe.strategy = pipe.orchestrator.strategy
    elif with_strategy and getattr(getattr(cfg, "strategy", None), "enabled", False):
        from strategy_agent.agent import StrategyAgent       # same decision code, separate run id
        risk = None
        if getattr(getattr(cfg, "risk", None), "enabled", False):
            from risk_agent.manager import RiskManager           # same risk rules, separate run id
            risk = RiskManager(cfg, "REPLAY", run_id=(run_id or "replay") + "-risk", data=eng)
        ex = None
        if with_execution and getattr(getattr(cfg, "execution", None), "enabled", False):
            from execution_agent.agent import ExecutionAgent     # recorded events only, same code as paper
            ex = ExecutionAgent(cfg, "HISTORICAL_REPLAY", run_id=(run_id or "replay") + "-exec", data=eng, risk=risk,
                                store=execution_store)
            pipe.execution = ex
        pipe.strategy = StrategyAgent(cfg, "REPLAY", run_id=run_id, news=news, data=eng, store=strategy_store,
                                      fill_model="quotes", risk=risk, execution=ex)
    out: list[dict] = []
    last = 0
    for rec in records:
        out += pipe.handle(rec)
        eng.drain_actions()
        last = max(last, rec.recv_ms)
    out += pipe.tick(last + cfg.close_grace_ms + 1)          # freeze windows still open at the end
    eng.drain_actions()
    replay_records.last_pipeline = pipe
    return out, eng


def replay_files(cfg, source, storage: Storage | None = None):
    return replay_records(cfg, iter_raw(source), storage)
