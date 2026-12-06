"""Execution adapters that APPLY a protective stop level computed by the common Risk Manager trailing
policy (risk_agent/trailing.py).  The level is the same in every mode; only how it reaches the venue
differs.

    BINANCE_DEMO (the only live execution mode)
        DemoStopAdapter: queues the new level to the Binance Demo adapter (binance_link/testnet_exec.py,
        TestnetExecutor._do_stop): a NEW reduce-only STOP_MARKET (algo API, deterministic clientAlgoId) is created,
        confirmed OPEN with a GET, and only then is the old stop cancelled (and the cancel confirmed).  Timeouts are
        reconciled by client id before any resend.  The position's stop changes only after that confirmation
        (Execution Agent sync); a rejected / unconfirmed level keeps the old stop and is recorded + notified.

    BACKTEST / replay / tests (CANDLE_APPROXIMATION / HISTORICAL_REPLAY / TEST_FIXTURE / PAPER_REALTIME)
        PaperStopAdapter: moves the simulated reduce-only stop order of the position (Execution Agent
        update_stop); a trigger is filled by the existing simulator fill / slippage model.  Never reaches Binance.

    LIVE
        ExchangeStopAdapter: NOT CONNECTED.  Every call returns NOT_CONNECTED and changes nothing.
"""
from __future__ import annotations

PAPER_MODES = ("PAPER_REALTIME", "HISTORICAL_REPLAY", "CANDLE_APPROXIMATION", "TEST_FIXTURE")


class PaperStopAdapter:
    name = "PAPER_SIMULATED_STOP"
    connected = True

    def __init__(self, execution):
        self.ex = execution

    def replace_stop(self, pos: dict, new_stop: float, t: int, why: str, trail_state: dict, meta=None) -> dict:
        recs = self.ex.update_stop(pos["symbol"], new_stop, t, strategy_id=None, source=why, trail_state=trail_state)
        ok = abs(float(pos["stop"]) - float(new_stop)) <= 1e-12
        return {"status": "APPLIED" if ok else "REFUSED", "adapter": self.name, "records": recs,
                "live_stop": pos["stop"]}

    def save_state(self, pos: dict, trail_state: dict, t: int) -> list[dict]:
        return self.ex.set_trail_state(pos["position_id"], trail_state, t)


class ExchangeStopAdapter:
    """TESTNET / LIVE contract (see module doc).  Not connected: nothing is sent anywhere."""
    connected = False

    def __init__(self, mode: str):
        self.name = f"{mode}_EXCHANGE_STOP"
        self.mode = mode

    def replace_stop(self, pos, new_stop, t, why, trail_state, meta=None) -> dict:
        return {"status": "NOT_CONNECTED", "adapter": self.name, "records": [], "live_stop": None,
                "detail": f"{self.mode} için borsa stop emri adaptörü bu sürümde yok; hiçbir istek gönderilmedi"}

    def save_state(self, pos, trail_state, t) -> list[dict]:
        return []


class DemoStopAdapter:
    name = "BINANCE_DEMO_ALGO_STOP"
    connected = True

    def __init__(self, execution):
        self.ex = execution

    def replace_stop(self, pos, new_stop, t, why, trail_state, meta=None) -> dict:
        r = self.ex.demo_stop(pos, new_stop, t, why, meta)
        return {"status": r["status"], "adapter": self.name, "records": [], "live_stop": pos["stop"],
                "blockers": r.get("blockers")}

    def save_state(self, pos, trail_state, t) -> list[dict]:
        return self.ex.set_trail_state(pos["position_id"], trail_state, t)


def adapter_for(mode: str, execution):
    if mode == "BINANCE_DEMO":
        return DemoStopAdapter(execution)
    if mode in PAPER_MODES:
        return PaperStopAdapter(execution)
    return ExchangeStopAdapter(mode)


def adapters_view() -> list[dict]:
    return [{"mode": "BINANCE DEMO", "adapter": DemoStopAdapter.name, "available": True,
             "detail": "Binance Demo hesabındaki reduce-only algo stop: yenisi oluşturulup Binance'te açık emir olarak "
                       "doğrulanır, ancak ondan sonra eskisi iptal edilir; doğrulanmayan seviye uygulanmış gösterilmez "
                       "(binance_link/testnet_exec.py)"},
            {"mode": "Backtest", "adapter": PaperStopAdapter.name, "available": True,
             "detail": "backtest simülasyonu: aynı kural, kapanmış 15 dk mumla hesaplanır ve sonraki mumdan uygulanır; "
                       "Binance'e emir gitmez"},
            {"mode": "LIVE", "adapter": "LIVE_EXCHANGE_STOP", "available": False,
             "detail": "bağlı değil ve kapalı: canlı emir yürütme yok"}]
