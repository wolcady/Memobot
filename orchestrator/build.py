"""Builds the orchestrated agent stack (same code for PAPER_REALTIME, HISTORICAL_REPLAY, tests)."""
from __future__ import annotations

from execution_agent.agent import ExecutionAgent
from risk_agent.manager import RiskManager
from strategy_agent.agent import StrategyAgent

from .orchestrator import Orchestrator

AGENT_MODE = {"BINANCE_DEMO": "LIVE", "PAPER_REALTIME": "LIVE", "HISTORICAL_REPLAY": "REPLAY", "TEST_FIXTURE": "REPLAY"}


def build_strategy(cfg, am, run_id, news, data, store, risk, ex, settings=None):
    """LEGACY StrategyAgent or the SUITE10 agent (Memobot), chosen explicitly in config."""
    eng = getattr(cfg.strategy, "engine", "LEGACY")
    if eng == "SUITE10":
        from strategy_agent.suite.agent import SuiteStrategyAgent
        from strategy_agent.suite.settings import SettingsStore
        if settings is None:
            settings = SettingsStore(None, cfg.symbols)
        return SuiteStrategyAgent(cfg, am, run_id=run_id, news=news, data=data, store=store, settings=settings,
                                  risk=risk, execution=ex, orchestrated=True)
    if eng != "LEGACY":
        raise ValueError(f"strategy.engine must be LEGACY or SUITE10, got {eng!r}")
    return StrategyAgent(cfg, am, run_id=run_id, news=news, data=data, store=store, fill_model="none", risk=risk,
                         execution=ex, orchestrated=True)


def build_coordinator(cfg, mode, strat, ex, risk, store=None, run_id=None, data_dir=None):
    """Strategy Coordinator for the SUITE10 engine (None for LEGACY or when disabled)."""
    if getattr(cfg.strategy, "engine", "LEGACY") != "SUITE10" or not getattr(getattr(cfg, "coordinator", None),
                                                                            "enabled", False):
        return None
    from coordinator.agent import StrategyCoordinator
    co = StrategyCoordinator(cfg, mode, strat, execution=ex, risk=risk, store=store, run_id=run_id, data_dir=data_dir)
    return co


def build_stack(cfg, mode, data, news=None, stores=None, restore_ms=None, run_prefix=None, clock=None, risk=None,
                settings=None, data_dir=None):
    stores = stores or {}
    am = AGENT_MODE.get(mode, "REPLAY")
    rid = (lambda x: f"{run_prefix}-{x}") if run_prefix else (lambda x: None)
    if risk is None:
        risk = RiskManager(cfg, am, run_id=rid("risk"), data=data, store=stores.get("risk"))
    ex = ExecutionAgent(cfg, mode if mode in ("BINANCE_DEMO", "PAPER_REALTIME", "HISTORICAL_REPLAY", "TEST_FIXTURE")
                        else "TEST_FIXTURE",
                        run_id=rid("exec"), data=data, risk=risk, store=stores.get("exec"), restore_ms=restore_ms)
    strat = build_strategy(cfg, am, rid("strategy") if run_prefix else None, news, data, stores.get("strategy"), risk, ex,
                           settings)
    co = build_coordinator(cfg, mode, strat, ex, risk, store=stores.get("coordinator"),
                           run_id=rid("coord") if run_prefix else None, data_dir=data_dir)
    orch = Orchestrator(cfg, mode, data=data, news=news, strategy=strat, risk=risk, execution=ex,
                        store=stores.get("orchestrator"), run_id=rid("orch") if run_prefix else None,
                        restore_ms=restore_ms, clock=clock, coordinator=co)
    if co is not None:
        co.refresh_scores(int(restore_ms or 0))
    return orch
