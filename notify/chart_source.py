"""Chart request -> render context, from RECORDED data only (called in the notification worker thread).

  * SIGNAL   : the plan copied from the strategy_evaluation record when the notification was queued
               (identical to what the decision snapshot freezes);
  * REJECTED : the decision snapshot of that signal (orchestrator store);
  * OPENED / STOP / CLOSED : the decision snapshot of the position's signal + the position record AS OF the
               event (the record carried by the event, or - for a verified stop change - the live record with
               every history entry after the event time removed) + stored closed 15m candles between the
               decision bar and the event, aggregated to the strategy time frame (complete buckets only).

A missing snapshot / chart payload raises ChartUnavailable (the message goes out as text with the reason).
"""
from __future__ import annotations

import copy

from .chart import ChartUnavailable
from .messages import sname


def make_source(orchestrator=None, execution=None, storage=None, find=None):
    def get_orch():
        return orchestrator() if callable(orchestrator) else orchestrator

    def snapshot_plan(signal_id):
        from memobot.decision import find_snapshot
        snap = (find or find_snapshot)(get_orch(), signal_id)
        if not snap:
            raise ChartUnavailable("karar kaydı (decision snapshot) bulunamadı")
        plan = ((snap.get("strategy_result") or {}).get("plan")) or {}
        if not plan.get("chart"):
            raise ChartUnavailable("bu karar kaydında grafik verisi yok (grafik desteği eklenmeden önceki karar "
                                   "veya grafiği olmayan strateji)")
        return snap, plan

    def post_bars(symbol, plan, at_ms):
        ch = plan.get("chart") or {}
        tf_ms = int(ch.get("tf_ms") or 900_000)
        dec = ch.get("decision_bar_open_ms")
        if storage is None or dec is None or at_ms is None:
            return [], False
        from strategy_agent.suite.tf import IV, TF_MS, Agg, xbar_from_candle
        tf = next((k for k, v in TF_MS.items() if v == tf_ms), "15m")
        cs = storage.load_candles_between(symbol, dec + tf_ms, int(at_ms))
        ag, out = Agg(tf), []
        for c in cs:
            if c.close_time_ms + 1 > at_ms:              # only bars CLOSED by the event time
                break
            b = ag.add(xbar_from_candle(c))
            if b is not None:
                out.append([b.open_ms, b.o, b.h, b.l, b.c])
        return out, True

    def src(spec):
        stage = spec.get("stage")
        sym = spec.get("symbol")
        if stage == "SIGNAL":
            plan = spec.get("plan") or {}
            return {"stage": stage, "symbol": sym, "strategy_name": sname(spec.get("strategy_id")), "plan": plan,
                    "at_ms": spec.get("at_ms")}
        pos = copy.deepcopy(spec.get("position")) if spec.get("position") else None
        if stage == "STOP" and pos is None:
            live = (getattr(execution, "positions", None) or {}).get(spec.get("position_id")) if execution else None
            if live is None:
                raise ChartUnavailable("pozisyon kaydı bulunamadı")
            pos = {k: copy.deepcopy(live.get(k)) for k in ("position_id", "symbol", "direction", "state", "avg_entry",
                                                            "initial_stop", "stop", "target", "opened_ms", "candidate_id",
                                                            "strategy_id", "level_history", "trail")}
            at = spec.get("at_ms")
            if at is not None:                           # never show anything recorded after this event
                pos["level_history"] = [h for h in pos.get("level_history") or [] if (h.get("at_ms") or 0) <= at]
        sid_ = spec.get("signal_id") or (pos or {}).get("candidate_id")
        snap, plan = snapshot_plan(sid_)
        bars, ok = post_bars(sym or snap.get("symbol"), plan, spec.get("at_ms")) if stage != "REJECTED" else ([], True)
        owner = ((snap.get("decision") or {}).get("strategy_id")) or spec.get("strategy_id")
        return {"stage": stage, "symbol": sym or snap.get("symbol"), "strategy_name": sname(owner), "plan": plan,
                "position": pos, "post_bars": bars, "post_bars_available": ok, "event": spec.get("event"),
                "reasons": spec.get("reasons"), "at_ms": spec.get("at_ms")}

    return src
