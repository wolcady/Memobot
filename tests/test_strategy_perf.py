"""Strateji Performansı: groups, progress to 20, scores only when ready, unrated trades never scored, settings groups
never pooled, dynamic cards from the registry.  Trade cycles here are TEST FIXTURES (no Binance)."""
import math

from binance_link.ledger import classify_close
from memobot import strategy_perf as SP

V1, V2 = "1.0.0+aaaa", "1.0.0+bbbb"


def cyc(i, sid="S02_EMA_TREND", ver=V1, status="CLOSED", score=75, net=1.0, r=1.0, outcome="WIN", rating="RATED",
        sym="BTCUSDT", tf="15m", closed=1_000_000):
    return {"cycle_id": f"c{i}", "origin": "BOT", "strategy_id": sid, "strategy_version": ver, "status": status,
            "symbol": sym, "opened_ms": closed - 1000, "closed_ms": closed if status == "CLOSED" else None,
            "realized_trade_score": score if rating == "RATED" else None, "net_pnl_usdt": net if rating == "RATED" else None,
            "r_multiple": r if rating == "RATED" else None, "outcome": outcome if rating == "RATED" else None,
            "rating_status": rating if status == "CLOSED" else "OPEN",
            "entry_snapshot": {"strategy_config": {"market": "BINANCE_USDM_PERP", "timeframe": tf, "params": {"x": 1}}}}


def strategies():
    return [{"strategy_id": "S02_EMA_TREND", "name": "EMA trend", "number": 2, "active": True, "version": V1,
             "timeframe": "15m", "symbols": ["BTCUSDT"], "params": {"x": 1}},
            {"strategy_id": "S04_DONCHIAN", "name": "Donchian", "number": 4, "active": False, "version": "1.0.0+cccc",
             "timeframe": "1h", "symbols": [], "params": {}}]


def test_progress_before_20_scores_after_and_unrated_excluded():
    cs = [cyc(i) for i in range(7)] + [cyc(100 + i, rating="UNRATED_MISSING_RISK") for i in range(3)] + \
         [cyc(200, status="OPEN")]
    v = SP.performance(cs, strategies(), {}, 0)
    g = v["cards"][0]["primary"]
    assert g["progress"] == {"scoreable": 7, "required": 20, "remaining": 13, "ready": False}
    assert g["performance_score"] is None and g["confidence_score"] is None and g["status"] == "INSUFFICIENT_SAMPLE"
    assert g["status_reason"] == "13 puanlanabilir kapanmış işlem daha gerekli"
    assert (g["opened_trades"], g["open_trades"], g["closed_trades"]) == (11, 1, 10)
    assert g["excluded"] == [{"code": "UNRATED_MISSING_RISK", "count": 3, "reason": SP.UNRATED_TR["UNRATED_MISSING_RISK"]}]
    # 20 scoreable -> scores shown; the formulas are the spec's
    scores = [75] * 10 + [25] * 9 + [100]
    cs2 = [cyc(i, score=s, net=(s - 50) / 25, r=(s - 50) / 25, outcome="WIN" if s > 50 else "LOSS")
           for i, s in enumerate(scores)]
    g2 = SP.performance(cs2, strategies(), {}, 0)["cards"][0]["primary"]
    G = math.exp(sum(math.log(s) for s in scores) / 20)
    assert g2["progress"]["ready"] and g2["status"] == "READY"
    assert g2["performance_score"] == round(sum(scores) / 20, 1)
    assert g2["confidence_score"] == round(50 + (G - 50) * 20 / 40)
    assert (g2["wins"], g2["losses"], g2["breakeven"]) == (11, 9, 0)
    # a correction drops the sample below 20 again -> progress is back
    cs2[0]["rating_status"] = "UNRATED_INCOMPLETE_RECONCILIATION"
    g3 = SP.performance(cs2, strategies(), {}, 0)["cards"][0]["primary"]
    assert not g3["progress"]["ready"] and g3["progress"]["remaining"] == 1 and g3["performance_score"] is None


def test_settings_groups_are_never_pooled_and_cards_are_dynamic():
    cs = [cyc(i, ver=V1) for i in range(3)] + [cyc(10 + i, ver=V2, tf="1h") for i in range(2)]
    v = SP.performance(cs, strategies(), {}, 0)
    ids = [c["strategy_id"] for c in v["cards"]]
    assert ids == ["S02_EMA_TREND", "S04_DONCHIAN"] and v["strategies_total"] == 2       # every registered strategy
    groups = {g["strategy_version"]: g for g in v["cards"][0]["groups"]}
    assert groups[V1]["scoreable_trades"] == 3 and groups[V2]["scoreable_trades"] == 2
    assert groups[V2]["timeframe"] == "1h" and v["cards"][0]["primary"]["is_current"]
    don = v["cards"][1]["primary"]
    assert don["opened_trades"] == 0 and don["progress"]["remaining"] == 20 and don["status"] == "UNRATED"
    f = SP.performance(cs, strategies(), {"interval": "1h"}, 0)
    assert [g["strategy_version"] for g in f["cards"][0]["groups"]] == [V2]
    assert SP.performance(cs, strategies(), {"symbol": "ETHUSDT"}, 0)["cards"][0]["primary"]["opened_trades"] == 0


def test_manual_unassigned_never_scored_and_registry_has_all_strategies():
    cs = [cyc(1), {**cyc(2), "origin": "MANUAL_UNASSIGNED", "strategy_id": None}]
    v = SP.performance(cs, strategies(), {}, 0)
    assert v["cards"][0]["primary"]["opened_trades"] == 1 and v["manual_unassigned"]["opened"] == 1
    from strategy_agent.suite.settings import SettingsStore
    from strategy_agent.suite.strategies import ORDER
    st = SettingsStore(None, ("BTCUSDT", "ETHUSDT"))
    reg = SP.strategies_from_registry(st, SP.version_key_fn(None, st))
    assert [s["strategy_id"] for s in reg] == ORDER and all(s["version"] for s in reg)


def test_liquidation_is_its_own_close_source():
    assert classify_close({"client_order_id": "autoclose-123", "type": "MARKET"}, None) == ("LIQUIDATION", "LIQUIDATION")
    assert classify_close({"client_order_id": "adl_autoclose", "type": "MARKET"}, None)[0] == "ADL"
    assert classify_close({"client_order_id": "web_abc", "type": "MARKET"}, None)[0] == "BINANCE_MANUAL"


def test_api_route_without_ledger_lists_every_strategy_without_scores():
    import asyncio
    from types import SimpleNamespace
    from memobot import api as A
    from strategy_agent.suite.settings import SettingsStore
    from strategy_agent.suite.strategies import ORDER
    ctx = SimpleNamespace(link=None, settings=SettingsStore(None, ("BTCUSDT", "ETHUSDT")), orchestrator=None)
    code, body = asyncio.run(A.handle(ctx, "GET", "/api/strategy-performance", {"sort": ["confidence"]}, None, 1))
    assert code == 200 and len(body["cards"]) == len(ORDER) and "işlem defteri" in body["ledger_note"]
    assert all(c["primary"]["progress"]["remaining"] == 20 and c["primary"]["confidence_score"] is None for c in body["cards"])
    assert "kazanma olasılığı DEĞİLDİR" in body["formulas"]["confidence_note"]
    code, _ = asyncio.run(A.handle(ctx, "GET", "/api/strategy-performance", {"sort": ["x"]}, None, 1))
    assert code == 400


def test_old_trades_recovered_from_decision_record_and_shown_first_and_manual_closes_counted():
    old = []
    for i in range(5):
        c = cyc(300 + i, ver=None)
        c["entry_snapshot"] = {}
        c["signal_id"] = f"sig{i}"
        c["close_source"] = "MEMOBOT_MANUAL" if i < 2 else "BINANCE_MANUAL" if i == 2 else "STOP_LOSS"
        old.append(c)
    snaps = {f"sig{i}": {"scores": {}, "signal": {"strategy_config_version": "zzzz"},
                         "evaluation": {"strategy_versions": {"S02_EMA_TREND": "1.0.0"}}, "decision": {"timeframe": "15m"}}
             for i in range(4)}                                    # sig4 has no decision record -> stays unknown
    v = SP.performance(old, strategies(), {}, 0, recover=lambda c: snaps.get(c.get("signal_id")))
    card = v["cards"][0]
    g = card["primary"]                                            # the group WITH trades, not the empty current one
    assert g["strategy_version"] == "1.0.0+zzzz" and g["opened_trades"] == 4 and g["timeframe"] == "15m"
    assert "karar kaydından" in g["config_source"]
    assert g["manual_closes"] == 3 and g["manual_closes_scoreable"] == 3 and g["scoreable_trades"] == 4
    assert {x["strategy_version"] for x in card["groups"]} == {"1.0.0+zzzz", "SÜRÜM_YOK", V1}
    assert card["totals"]["opened_trades"] == 5 and card["totals"]["groups_with_trades"] == 2
    assert v["diagnostics"]["recovered_from_decision"] == 4 and v["diagnostics"]["bot_without_version"] == 1
    # positions the bot did NOT open are counted on their own card, never scored
    m = {**cyc(400), "origin": "MANUAL_UNASSIGNED", "strategy_id": None, "rating_status": "UNRATED_MISSING_RISK"}
    v2 = SP.performance([m], strategies(), {}, 0)
    assert v2["manual_unassigned"]["closed"] == 1 and all(c["primary"]["opened_trades"] == 0 for c in v2["cards"])
