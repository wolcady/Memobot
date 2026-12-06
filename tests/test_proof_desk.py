"""Kanıt Masası (backtest/proof.py) + giriş korumaları (risk_agent/guards.py).

Every candle, price and trade here is a SYNTHETIC TEST FIXTURE (no Binance data, no account, no orders)."""
import asyncio
import json
import os
import tempfile
from types import SimpleNamespace

import pytest

from backtest import proof as PF
from risk_agent import guards as G

H = 3_600_000
T = 1767225600000                     # 2026-01-01T00:00Z (FIXTURE clock)


def tr(i, net, sym="BTCUSDT", why="TARGET", entry=None, hold=H, fees=0.1, pos=None):
    e = T + i * 2 * H if entry is None else entry
    return {"position_id": pos or f"p{i}", "symbol": sym, "status": "CLOSED", "entry_ms": e, "exit_ms": e + hold,
            "exit_reason": why, "net_usdt": net, "fees_usdt": fees, "slippage_effect_usdt": 0.05,
            "gross_usdt": net + fees, "direction": "LONG", "entry_price": 100.0, "initial_stop": 98.0, "target": 104.0,
            "notional_usdt": 1000.0}


# ----------------------------------------------------------------------------------------- variant jobs
def _p(**kw):
    p = {"proof_desk": True, "strategies": ["S01_ALPHATREND", "S02_EMA_TREND"], "start_ms": T, "end_ms": T + 30 * 86_400_000,
         "capital": 10000, "fee_bps": 5, "slippage_bps": 2, "include_fees": True, "include_slippage": True, "symbols": ["BTCUSDT"]}
    p.update(kw)
    return p


def test_jobs_off_by_default_and_budget_round_robin():
    assert PF.jobs(_p(proof_desk=False), {}) == []
    js = PF.jobs(_p(), {}, budget=6)
    assert len(js) == 6
    sids = [s[0] for _, s in js]
    assert sids.count("S01_ALPHATREND") == 3 and sids.count("S02_EMA_TREND") == 3
    # the most informative tests come first for every strategy
    kinds = [PF.parse(lab)[1] for lab, _ in js]
    assert kinds[:2] == ["LATE", "LATE"]
    full = PF.planned(_p(), {})
    assert all(len(v) > 6 for v in full.values())
    assert all(lab.startswith(PF.PREFIX) for v in full.values() for lab in v)


def test_variant_late_shift_param_and_ablation():
    p, e = _p(), {"S01_ALPHATREND": {"params": {}}}
    p2, _ = PF.variant(p, e, "PROOF|S01_ALPHATREND|LATE||")
    assert p2["entry_fill"] == "NEXT_BAR_CLOSE" and p2["strategies"] == ["S01_ALPHATREND"]
    assert "entry_fill" not in p                                   # the original job is not touched
    cut = PF.shift_ms(p)
    assert cut == 3 * 86_400_000
    assert PF.variant(p, e, "PROOF|S01_ALPHATREND|SHIFT_S||")[0]["start_ms"] == p["start_ms"] + cut
    assert PF.variant(p, e, "PROOF|S01_ALPHATREND|SHIFT_E||")[0]["end_ms"] == p["end_ms"] - cut
    from strategy_agent.suite.strategies import CLASSES
    cls = CLASSES["S01_ALPHATREND"]
    labs = PF.planned(p, e)["S01_ALPHATREND"]
    par = [lab for lab in labs if PF.parse(lab)[1] == "PARAM"]
    assert par
    sid, _, key, sg = PF.parse(par[0])
    d = cls.PARAMS[key]
    _, e2 = PF.variant(p, e, par[0])
    nv = e2[sid]["params"][key]
    assert nv != d["default"]
    assert (d.get("min") is None or nv >= d["min"]) and (d.get("max") is None or nv <= d["max"])
    assert e == {"S01_ALPHATREND": {"params": {}}}                 # settings entries are copied, not changed


def test_param_at_its_limit_is_not_planned_and_raises():
    d = {"type": "int", "min": 2, "max": 50, "default": 2}
    assert PF._moved(d, 2, "-") == 2
    assert PF._moved(d, 10, "+") == 12 and PF._moved(d, 10, "-") == 8
    assert PF._moved({"type": "int", "default": 3}, 3, "+") == 4          # int that would round back moves by one
    assert PF._moved({"type": "float", "step": 0.5, "default": 2.0}, 2.0, "+") == 2.5
    with pytest.raises(ValueError):
        PF.variant(_p(), {"S01_ALPHATREND": {"params": {}}}, "PROOF|S01_ALPHATREND|NOPE|x|y")


# ----------------------------------------------------------------------------------------- trade-level tests
def test_cost_x2_and_drop_best():
    ts = [tr(i, v) for i, v in enumerate([10, -2, 3, 8, 1, -1, 5, 7])]
    assert PF.cost_x2(ts) == pytest.approx(sum([10, -2, 3, 8, 1, -1, 5, 7]) - 8 * 0.15)
    assert PF.drop_best(ts) == pytest.approx(-2 + 1 - 1)
    open_t = dict(tr(99, 50), status="OPEN")
    assert PF.cost_x2(ts + [open_t]) == PF.cost_x2(ts)             # open trades are not counted


class Bar:
    """FIXTURE candle."""
    def __init__(self, t, o, h, l, c):
        self.open_time_ms, self.o, self.h, self.l, self.c = t, o, h, l, c


def _bars(n=400, drift=0.0):
    out, px = [], 100.0
    for i in range(n):
        o = px
        px = px * (1 + drift) + (0.3 if i % 2 else -0.3)
        out.append(Bar(T + i * PF.IV, o, max(o, px) + 0.2, min(o, px) - 0.2, px))
    return out


def test_random_baseline_is_deterministic_and_p_value_in_range():
    c = {"BTCUSDT": _bars()}
    p = _p(end_ms=T + 400 * PF.IV)
    ts = [tr(i, 5.0, hold=4 * PF.IV, entry=T + i * 20 * PF.IV) for i in range(10)]
    a, b = PF.random_baseline(ts, c, p, draws=50), PF.random_baseline(ts, c, p, draws=50)
    assert a == b
    assert 0 < a["p_value"] <= 1 and a["draws"] == 50 and a["trades"] == 10
    # a strategy that made far more than any random entry gets a small p
    big = [dict(t, gross_usdt=500.0) for t in ts]
    assert PF.random_baseline(big, c, p, draws=50)["p_value"] < 0.05
    assert PF.random_baseline([], c, p) is None


def test_buy_hold_uses_first_open_last_close_and_fees():
    c = {"BTCUSDT": _bars(100, drift=0.001)}
    p = _p(end_ms=T + 100 * PF.IV, capital=1000)
    bh = PF.buy_hold(c, ["BTCUSDT", "XXXUSDT"], p)
    bs = c["BTCUSDT"]
    q = 1000 / bs[0].o
    assert bh["symbols"] == ["BTCUSDT"]                             # a coin without candles is left out, not zeroed
    assert bh["net_usdt"] == pytest.approx(q * (bs[-1].c - bs[0].o) - 0.0005 * q * (bs[0].o + bs[-1].c))
    assert PF.buy_hold({}, ["BTCUSDT"], p) is None


def test_monte_carlo_drawdown():
    assert PF._max_dd([-100, 50, -100], 1000) == pytest.approx(15.0)
    ts = [tr(i, v) for i, v in enumerate([20, -10, 15, -30, 25, 5, -5, 10])]
    mc = PF.monte_carlo(ts, 1000, draws=200)
    assert mc == PF.monte_carlo(ts, 1000, draws=200)
    assert mc["dd_p95_pct"] >= mc["dd_median_pct"] >= 0
    assert 0 <= mc["p_end_negative"] <= 1
    assert PF.monte_carlo(ts[:1], 1000) is None


def test_deflated_sharpe_one_trial_equals_psr_and_more_trials_lower_it():
    ts = [tr(i, v) for i, v in enumerate([3, -1, 2, 4, -2, 3, 1, 2, -1, 3])]
    st = PF.sharpe_stats(ts, 1000)
    one = PF.deflated_sharpe(st, 1)
    assert one["sr0"] == 0.0
    import math
    from statistics import NormalDist
    se = math.sqrt((1 - st["skew"] * st["sr"] + (st["kurt"] - 1) / 4 * st["sr"] ** 2) / (st["n"] - 1))
    assert one["dsr"] == pytest.approx(NormalDist().cdf(st["sr"] / se))          # N = 1: probabilistic Sharpe
    many = PF.deflated_sharpe(st, 40, [0.1, 0.3, -0.2, 0.5, 0.0])
    assert many["dsr"] < one["dsr"] and many["trials"] == 40
    assert PF.deflated_sharpe(PF.sharpe_stats(ts[:2], 1000), 5) is None


def test_card_gates_unrated_when_not_measured():
    base = {"trades": [tr(i, 2.0) for i in range(8)], "metrics": {"max_drawdown_pct": -1.5, "net_return_pct": 0.1}}
    c = PF.card("S01_ALPHATREND", base, {}, {}, _p(), {"S01_ALPHATREND": {"timeframe": "15m", "symbols": ["BTCUSDT"]}},
                6.0, 1, [], ["PROOF|S01_ALPHATREND|LATE||", "PROOF|S01_ALPHATREND|PARAM|x|+"], "Europe/Istanbul")
    g = {x["id"]: x["status"] for x in c["gates"]}
    assert g["SAMPLE"] == "FAIL"                      # 8 < 100
    assert g["COST_X2"] == "PASS"
    assert g["BASELINE"] == "UNRATED"                 # no candles: never shown as passed
    assert g["SKEPTIC"] == "UNRATED"                  # late / shift variants not run
    assert g["ROBUST"] == "UNRATED"
    assert c["headline"]["max_drawdown_pct"] == 1.5   # magnitude, DD-first headline
    assert list(c["headline"])[0] == "max_drawdown_pct"
    assert c["variants_not_run"] == ["PROOF|S01_ALPHATREND|LATE||", "PROOF|S01_ALPHATREND|PARAM|x|+"]
    assert c["passed"] + c["unrated"] <= c["total"]
    # a measured skeptic failure is a FAIL even when another part was not measured
    c2 = PF.card("S01_ALPHATREND", base, {"PROOF|S01_ALPHATREND|LATE||": {"trades": [tr(0, -3.0)]}}, {}, _p(),
                 {}, 6.0, 2, [], [], "Europe/Istanbul")
    assert {x["id"]: x["status"] for x in c2["gates"]}["SKEPTIC"] == "FAIL"


def test_variant_log_rows_and_ledger_count_trials(tmp_path):
    p = _p()
    singles = {"S01_ALPHATREND": {"trades": [tr(i, v) for i, v in enumerate([1, 2, -1, 3])]}}
    var = {"PROOF|S01_ALPHATREND|LATE||": {"trades": [tr(0, 1.0)]}}
    rows = PF.log_rows("job1", p, singles, var, T)
    assert [r["label"] for r in rows] == ["BASE", "PROOF|S01_ALPHATREND|LATE||"]
    assert rows[1]["sharpe_per_trade"] is None                      # under 3 trades: not computed, not zero
    f = tmp_path / "variant_log.jsonl"
    f.write_text("".join(json.dumps(r) + "\n" for r in rows) + "kırık satır\n", encoding="utf-8")
    led = PF.read_ledger(str(f))
    assert led["S01_ALPHATREND"]["n"] == 2 and len(led["S01_ALPHATREND"]["srs"]) == 1
    assert PF.read_ledger(str(tmp_path / "yok.jsonl")) == {}
    out = PF.build(p, {}, singles, var, {}, 6.0, led, {"S01_ALPHATREND": {"params": {}}})
    assert out["cards"]["S01_ALPHATREND"]["deflated_sharpe"]["trials"] == 2 + 1 + 1


# ----------------------------------------------------------------------------------------- service end-to-end
def test_service_runs_proof_desk_and_writes_variant_log():
    from tests.test_backtest_ledger import C, series, FakeRest, T0, IV, _day
    from memobot.backtest_service import BacktestService
    from strategy_agent.suite.settings import SettingsStore
    from data_agent.storage import Storage
    tmp = tempfile.mkdtemp()
    cfg = C()
    cfg.performance.proof_max_variants = 6
    cs = series(5, 3000, 60000, T0)                 # SYNTHETIC FIXTURE candles
    now = T0 + 3000 * IV + 5
    svc = BacktestService(cfg, FakeRest(candles={"BTCUSDT": cs}, now=now), Storage(tmp + "/a.db"), None,
                          SettingsStore(None), tmp, clock=lambda: now, use_process=False)
    body = {"symbols": ["BTCUSDT"], "start": _day(T0 + 1000 * IV), "end": _day(T0 + 2900 * IV),
            "strategies": ["S01_ALPHATREND"], "capital": 100000, "fee_bps": 5, "slippage_bps": 2,
            "include_fees": True, "include_slippage": True, "include_funding": False, "proof_desk": True}

    async def go():
        code, r = svc.start(body)
        assert code == 202, r
        await svc.task
        return svc.status_view()
    s = asyncio.new_event_loop().run_until_complete(go())
    assert s["state"] == "DONE", s.get("error")
    res = svc.result(s["id"])
    pr = res["proof"]
    assert pr["variants_run"] == 6 and pr["variants_planned"] > 6
    card = pr["cards"]["S01_ALPHATREND"]
    assert {g["id"] for g in card["gates"]} == {"SAMPLE", "COST_X2", "BASELINE", "SKEPTIC", "ROBUST", "LUCK",
                                               "WALK_FORWARD", "REGIME", "OTHER_COINS"}          # OPT-003 U6/U7
    assert card["variants_not_run"]                                    # budget: shown as not measured
    assert not any(k.startswith(PF.PREFIX) for k in res.get("singles", {}))
    log = os.path.join(tmp, "backtests", "variant_log.jsonl")
    assert sum(1 for _ in open(log, encoding="utf-8")) == 7            # base + 6 variants
    code, _ = svc.start(dict(body, proof_desk="evet"))
    assert code == 400


# ----------------------------------------------------------------------------------------- entry guards
def test_guard_rules():
    g = G.EntryGuards({"enabled": True, "stops_in_row": 2, "stops_in_row_cooldown_min": 60, "daily_stop_limit": 0,
                       "low_profit_lookback": 0})
    g.on_close("BTCUSDT", T, "STOP_HIT", -1)
    assert g.blocked("BTCUSDT", T + 1) is None
    g.on_close("BTCUSDT", T + 10, "TRAIL_STOP", -1)
    assert g.blocked("BTCUSDT", T + 11) == ("STOPS_IN_ROW", T + 10 + 60 * 60_000)
    assert g.blocked("ETHUSDT", T + 11) is None                        # per coin
    assert g.blocked("BTCUSDT", T + 10 + 60 * 60_000) is None          # cooldown over
    assert not G.is_stop("STRATEGY_EXIT_STOP_RULE") and G.is_stop("STOP_LOSS") and not G.is_stop("TARGET")
    d = G.EntryGuards({"enabled": True, "stops_in_row": 0, "daily_stop_limit": 2, "low_profit_lookback": 0})
    d.on_close("A", T, "STOP", -1)
    d.on_close("B", T + 1, "STOP", -1)
    assert d.blocked("C", T + 2)[0] == "DAILY_STOP_LIMIT"
    assert d.blocked("C", T + 86_400_000) is None                      # next (Istanbul) day
    lp = G.EntryGuards({"enabled": True, "stops_in_row": 0, "daily_stop_limit": 0, "low_profit_lookback": 3,
                        "low_profit_block_h": 2})
    for i, v in enumerate([1, -2, 0.5]):
        lp.on_close("X", T + i, "TARGET", v)
    assert lp.blocked("X", T + 3)[0] == "LOW_PROFIT_SYMBOL"
    nn = G.EntryGuards({"enabled": True, "stops_in_row": 0, "daily_stop_limit": 0, "low_profit_lookback": 2})
    nn.on_close("X", T, "TARGET", None)
    nn.on_close("X", T + 1, "TARGET", -5)
    assert nn.blocked("X", T + 2) is None                              # unknown net is not taken as zero


def test_guard_config_defaults_and_validation():
    assert G.DEFAULTS["enabled"] is False
    assert G.validate({}) == []
    assert G.validate({"enabled": "evet"}) and G.validate({"stops_in_row": -1}) and G.validate({"daily_stop_limit": True})
    from data_agent import config as DCF
    assert DCF.DEFAULTS["entry_guards"]["enabled"] is False
    assert "entry_guards" not in DCF.DEFAULTS["risk"]                   # risk hash / run id unchanged
    with pytest.raises(ValueError, match="entry_guards.stops_in_row"):
        DCF.load_config(overrides={"entry_guards": {"stops_in_row": -1}})
    assert DCF.load_config().entry_guards.enabled is False


def test_simulate_skips_only_blocked_entries():
    s = {"stops_in_row": 2, "stops_in_row_cooldown_min": 600, "daily_stop_limit": 0, "low_profit_lookback": 0}
    ts = [tr(0, -1, why="STOP"), tr(1, -1, why="STOP"), tr(2, 4, why="TARGET"), tr(3, 2, sym="ETHUSDT")]
    r = G.simulate(ts, s)
    assert r["trades"] == 4 and r["skipped"] == 1 and r["skipped_winners"] == 1
    assert r["net_before_usdt"] == pytest.approx(4) and r["net_after_usdt"] == pytest.approx(0)
    assert r["difference_usdt"] == pytest.approx(-4) and r["by_rule"]["STOPS_IN_ROW"]["trades"] == 1
    w = G.whatif(ts, s)
    assert set(w["each"]) == set(G.LABEL) and w["each"]["DAILY_STOP_LIMIT"]["skipped"] == 0
    # an open trade (still running at the next entry) does not feed the guard yet
    ov = [tr(0, -1, why="STOP", hold=10 * H), tr(1, -1, why="STOP", hold=10 * H), tr(2, 4)]
    assert G.simulate(ov, s)["skipped"] == 0


def _risk(enabled):
    from tests.test_risk import C, rm, cand, approve, T0
    c = C()
    c.entry_guards = SimpleNamespace(enabled=enabled, stops_in_row=2, stops_in_row_cooldown_min=120, daily_stop_limit=0,
                                     low_profit_lookback=0, low_profit_block_h=12)
    m, _ = rm(c)
    m.guards.on_close("BTCUSDT", T0, "STOP_LOSS", -1.0)
    m.guards.on_close("BTCUSDT", T0 + 1, "STOP_LOSS", -1.0)
    return approve(m, cand(sid="g" + str(enabled)))


def test_risk_rejects_with_entry_guard_reason_only_when_enabled():
    ok, dec = _risk(True)
    assert not ok and dec["decision"] == "REJECT"
    assert "ENTRY_GUARD_STOPS_IN_ROW" in dec["reason_codes"] and dec["entry_guard"]["rule"] == "STOPS_IN_ROW"
    ok2, dec2 = _risk(False)
    assert ok2 and dec2["decision"] == "APPROVE"                      # default OFF: behaviour unchanged


def test_daily_report_guards_whatif_uses_complete_bot_trades_only():
    from reports import daily as D
    ctx = SimpleNamespace(cfg=SimpleNamespace(entry_guards=SimpleNamespace(enabled=False, stops_in_row=2,
                                                                              stops_in_row_cooldown_min=600,
                                                                              daily_stop_limit=0, low_profit_lookback=0,
                                                                              low_profit_block_h=12),
                                              risk=SimpleNamespace(day_timezone="Europe/Istanbul")))
    to = T + 86_400_000

    def cy(i, net, src="STOP_LOSS", origin="BOT", sym="BTCUSDT"):        # FIXTURE ledger cycles
        return {"cycle_id": f"c{i}", "origin": origin, "status": "CLOSED", "symbol": sym, "opened_ms": T + i * H,
                "closed_ms": T + i * H + 60_000, "close_source": src, "net_pnl_usdt": net, "signed_commission_usdt": -0.2}
    cycles = [cy(0, -1), cy(1, -1), cy(2, 3, src="TAKE_PROFIT"), cy(3, None), cy(4, 9, origin="MANUAL")]
    w = D.guards_whatif(ctx, cycles, {}, to)
    c = w["combined"]
    assert w["enabled_now"] is False and w["excluded_incomplete"] == 1
    assert c["trades"] == 3 and c["skipped"] == 1 and c["difference_usdt"] == pytest.approx(-3)
    assert c["fees_avoided_usdt"] == pytest.approx(0.2)
    md = "\n".join(D._guards_lines(w))
    assert "Giriş korumaları olsaydı" in md and "KAPALI" in md and "Üçü birlikte" in md


def test_local_shutdown_needs_the_token_file_value():
    from memobot import api as A
    hits = []
    srv = SimpleNamespace(shutdown_token="abc123", request_stop=lambda: hits.append(1))
    ctx = A.Ctx(srv)
    assert A.local_shutdown(ctx, {"token": "yanlis"})[0] == 403 and not hits
    assert A.local_shutdown(ctx, {})[0] == 403 and not hits
    code, body = A.local_shutdown(ctx, {"token": "abc123"})
    assert code == 200 and hits == [1] and "abc123" not in json.dumps(body)
    assert A.local_shutdown(A.Ctx(SimpleNamespace()), {"token": "x"})[0] == 503


def test_risk_page_turns_guards_on_persists_and_survives_restart(tmp_path):
    from tests.test_risk import C, Data, cand, approve, T0
    from risk_agent.manager import RiskManager
    lp = str(tmp_path / "risk_limits.json")

    def mk():
        d = Data()
        for s in ("BTCUSDT", "ETHUSDT"):
            d.px(s, 100.0, T0)
        m = RiskManager(C(), "REPLAY", run_id="g-fixture", data=d, limits_path=lp)
        m.update(T0, force=True)
        return m
    m = mk()
    assert m.guards.enabled is False and m.guards_view(T0)["info"]["source"] == "config.yaml"
    assert m.guards_post({"enabled": True}, T0)[0] == 400                    # confirm required
    assert m.guards_post({"enabled": True, "stops_in_row": -2, "confirm": True}, T0)[0] == 400
    assert m.guards.enabled is False and not os.path.exists(tmp_path / "entry_guards.json")
    code, out, recs = m.guards_post({"enabled": True, "stops_in_row": 2, "confirm": True}, T0, by="test")
    assert code == 200 and m.guards.enabled and recs[0]["kind"] == "ENTRY_GUARDS_CHANGED"
    saved = json.loads((tmp_path / "entry_guards.json").read_text(encoding="utf-8"))
    assert saved["settings"]["enabled"] is True and saved["settings"]["stops_in_row"] == 2
    # restart: the file wins over config.yaml; history comes back from the ledger seed
    m2 = mk()
    assert m2.guards.enabled and m2.guards.s["stops_in_row"] == 2
    assert m2.seed_guards([("BTCUSDT", T0 - 10, "STOP", -1.0), ("BTCUSDT", T0 - 5, "STOP", -1.0)]) == 2
    ok, dec = approve(m2, cand(sid="seeded"))
    assert not ok and "ENTRY_GUARD_STOPS_IN_ROW" in dec["reason_codes"]
    # turning it off again: no block, closes still recorded
    m2.guards_post({"enabled": False, "confirm": True}, T0)
    ok, dec = approve(m2, cand(sid="off"))
    assert ok and dec["decision"] == "APPROVE"
    # a broken file is reported, config.yaml settings are used
    (tmp_path / "entry_guards.json").write_text("{bozuk", encoding="utf-8")
    m3 = mk()
    assert m3.guards.enabled is False and m3.guards_view(T0)["info"]["load_error"]


def test_entry_guards_api_is_local_only():
    from memobot import api as A
    srv = SimpleNamespace(risk=SimpleNamespace(guards_post=lambda b, t, by=None: (200, {"ok": True}, [])),
                          cfg=SimpleNamespace(server=SimpleNamespace(host="127.0.0.1")))
    ctx = A.Ctx(srv)
    ctx.req = {"headers": {"host": "192.168.1.5:8787"}, "peer": "100.64.0.2"}
    assert A.entry_guards_post(ctx, {"enabled": True, "confirm": True}, T)[0] == 403


def _rc_ctx(headers, logins, peer="127.0.0.1"):
    from memobot import api as A
    hits = []
    ex = SimpleNamespace(mode="BINANCE_DEMO", positions={},
                         manual_close=lambda pid, t, by, note: (hits.append(by) or True, "CLOSE_REQUESTED", []))
    srv = SimpleNamespace(execution=ex, orchestrator=None,
                          cfg=SimpleNamespace(server=SimpleNamespace(host="127.0.0.1"),
                                              remote_control=SimpleNamespace(tailscale_logins=logins)))
    ctx = A.Ctx(srv)
    ctx.req = {"headers": headers, "peer": peer}
    return A, ctx, hits


def test_manual_close_through_tailscale_only_for_listed_login():
    body = {"position_id": "p1", "confirm": True, "by": "Memo"}
    ts = {"host": "laptop.tail1234.ts.net", "origin": "https://laptop.tail1234.ts.net", "tailscale-user-login": "memo@gmail.com"}
    A, ctx, hits = _rc_ctx(ts, [])                                     # default: nobody
    code, out = A.manual_close(ctx, body, T)
    assert code == 403 and out["code"] == "REMOTE_NOT_ALLOWED" and "memo@gmail.com" in out["error"] and not hits
    A, ctx, hits = _rc_ctx(ts, ["Memo@Gmail.com"])
    code, out = A.manual_close(ctx, body, T)
    assert code == 200 and hits and "Tailscale: memo@gmail.com" in hits[0]
    # no identity header (not through Serve, or Funnel): refused
    A, ctx, hits = _rc_ctx({k: v for k, v in ts.items() if k != "tailscale-user-login"}, ["memo@gmail.com"])
    assert A.manual_close(ctx, body, T)[0] == 403 and not hits
    # cross-site origin or a non-tailnet host: refused
    A, ctx, hits = _rc_ctx(dict(ts, origin="https://kotu.example"), ["memo@gmail.com"])
    assert A.manual_close(ctx, body, T)[0] == 403
    A, ctx, hits = _rc_ctx(dict(ts, host="192.168.1.20:8787", origin=None), ["memo@gmail.com"])
    assert A.manual_close(ctx, body, T)[0] == 403
    # not from loopback (Serve always connects from loopback)
    A, ctx, hits = _rc_ctx(ts, ["memo@gmail.com"], peer="100.64.0.7")
    assert A.manual_close(ctx, body, T)[0] == 403 and not hits
    # the same identity does NOT open other local-only endpoints
    A, ctx, _ = _rc_ctx(ts, ["memo@gmail.com"])
    assert A._local_request(ctx) is False


def test_remote_control_config_validation():
    from data_agent import config as DCF
    assert DCF.load_config().remote_control.tailscale_logins == []
    with pytest.raises(ValueError, match="remote_control"):
        DCF.load_config(overrides={"remote_control": {"tailscale_logins": "memo@gmail.com"}})
    assert DCF.load_config(overrides={"remote_control": {"tailscale_logins": ["memo@gmail.com"]}}).remote_control.tailscale_logins == ["memo@gmail.com"]
