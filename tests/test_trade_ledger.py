"""Persistent Binance Demo trade ledger.  FakeCl is a TEST FIXTURE of the documented REST shapes
(userTrades, income, order, positionRisk, accountConfig, account, klines) - nothing leaves the machine."""
import math

import pytest

from binance_link import ledger as L
from memobot import portfolio as PF

T0 = 1_790_000_000_000
H = 3_600_000


class FakeCl:
    def __init__(self):
        self.trades, self.income, self.orders, self.pos, self.klines = [], [], {}, [], {}
        self.hedge = False
        self.calls = []

    def get(self, path, params=None, signed=False):
        p = params or {}
        self.calls.append(path)
        if path == "/fapi/v1/userTrades":
            return [x for x in self.trades if x["symbol"] == p["symbol"] and p["startTime"] <= x["time"] <= p["endTime"]]
        if path == "/fapi/v1/income":
            return [x for x in self.income if p["startTime"] <= x["time"] <= p["endTime"]][:p.get("limit", 1000)]
        if path == "/fapi/v1/order":
            o = self.orders.get(p["orderId"])
            if o is None:
                raise RuntimeError("order not found")
            return o
        if path == "/fapi/v3/positionRisk":
            return list(self.pos)
        if path == "/fapi/v1/accountConfig":
            return {"dualSidePosition": self.hedge}
        if path == "/fapi/v3/account":
            return {"totalWalletBalance": "5000", "totalUnrealizedProfit": "3.5", "totalMarginBalance": "5003.5",
                    "availableBalance": "4800"}
        if path == "/fapi/v1/klines":
            k = self.klines.get((p["symbol"], p["startTime"]))
            return [[p["startTime"], "0", "0", "0", str(k), "0", p["startTime"] + 59_999]] if k else []
        raise AssertionError(path)

    def fill(self, tid, oid, side, qty, price, t, rp=0.0, comm=0.01, asset="USDT", sym="BTCUSDT", ps="BOTH"):
        self.trades.append({"symbol": sym, "id": tid, "orderId": oid, "side": side, "positionSide": ps, "price": str(price),
                            "qty": str(qty), "quoteQty": str(qty * price), "realizedPnl": str(rp), "commission": str(comm),
                            "commissionAsset": asset, "maker": False, "time": t})

    def order(self, oid, cid, typ="MARKET", sym="BTCUSDT"):
        self.orders[oid] = {"symbol": sym, "orderId": oid, "clientOrderId": cid, "type": typ, "origType": typ}

    def inc(self, tran, typ, amount, t, sym="BTCUSDT", trade_id="", asset="USDT"):
        self.income.append({"symbol": sym, "incomeType": typ, "income": str(amount), "asset": asset, "info": "",
                            "time": t, "tranId": tran, "tradeId": trade_id})


def bot(tid="tn-1", sym="BTCUSDT", d="LONG", oid=100, stop=99.0, sid="S02_EMA_TREND", ver="1.0+abc", state="CLOSED", **kw):
    return {tid: {"trade_id": tid, "symbol": sym, "direction": d, "strategy_id": sid, "strategy_version": ver,
                  "signal_id": "sig-" + tid, "entry_order_id": oid, "state": state, "created_ms": T0 - 60_000,
                  "initial_stop": stop, "exit_reason": kw.get("exit_reason"), "exit_client_ids": kw.get("exit_cids", []),
                  "stop": {"client_id": kw.get("stop_cid")}, "entry_scores": {"signal_score": 71.5,
                                                                             "strategy_confidence": None}}}


def ledger(tmp_path=None, now=T0 + 10 * H):
    clk = {"t": now}
    lg = L.TradeLedger(":memory:" if tmp_path is None else str(tmp_path / "trade_ledger.db"), clock=lambda: clk["t"])
    lg.set_contracts({"BTCUSDT": {"contract_type": "PERPETUAL", "quote_asset": "USDT"},
                      "ETHUSDT": {"contract_type": "PERPETUAL", "quote_asset": "USDT"}})
    return lg, clk


def test_bot_trade_partial_closes_net_pnl_r_score_and_close_source():
    cl = FakeCl()
    cl.order(100, "mbe-entry")
    cl.fill(1, 100, "BUY", 2.0, 100.0, T0, comm=0.08)
    cl.order(101, "mbs-stop-1", "STOP_MARKET")
    cl.fill(2, 101, "SELL", 0.5, 104.0, T0 + H, rp=2.0, comm=0.02)               # partial
    cl.order(102, "mbx-close-1")
    cl.fill(3, 102, "SELL", 1.5, 106.0, T0 + 2 * H, rp=9.0, comm=0.06)          # final, Memobot UI close
    cl.inc(11, "FUNDING_FEE", -0.4, T0 + 1.5 * H)
    cl.inc(12, "REALIZED_PNL", 2.0, T0 + H, trade_id="2")                       # cross-check only, never added
    cl.inc(13, "COMMISSION", -0.02, T0 + H, trade_id="2")
    cl.inc(14, "TRANSFER", 1000.0, T0 + 3 * H, sym="")                          # deposit: never trading PnL
    lg, _ = ledger()
    bt = bot(exit_reason="MANUAL_CLOSE", stop_cid="mbs-stop-1", exit_cids=["mbx-close-1"])
    assert lg.sync(cl, bt)
    [c] = lg.db.cycles(lg.env)
    assert c["status"] == "CLOSED" and c["origin"] == "BOT" and c["strategy_id"] == "S02_EMA_TREND"
    assert len(c["reductions"]) == 2 and c["reductions"][0]["close_source"] == "STOP_LOSS"
    assert c["close_source"] == "MEMOBOT_MANUAL"
    assert c["realized_pnl_usdt"] == pytest.approx(11.0) and c["funding_net_usdt"] == pytest.approx(-0.4)
    assert c["signed_commission_usdt"] == pytest.approx(-0.16)
    net = 11.0 - 0.4 - 0.16
    assert c["net_pnl_usdt"] == pytest.approx(net) and c["outcome"] == "WIN"
    risked = abs(100.0 - 99.0) * 2.0 * 1.0
    assert c["risked_amount_usdt"] == pytest.approx(risked) and c["r_multiple"] == pytest.approx(net / risked)
    assert c["realized_trade_score"] == max(1, min(100, round(50 + 25 * net / risked)))
    assert c["return_on_risk_pct"] == pytest.approx(100 * net / risked)
    assert c["reconciliation"] == "COMPLETE" and c["rating_status"] == "RATED"
    assert c["income_checks"]["realized_pnl_vs_income"] == 0


def test_stream_and_rest_fill_are_counted_once():
    cl = FakeCl()
    cl.order(100, "mbe")
    cl.fill(1, 100, "BUY", 1.0, 100.0, T0)
    lg, _ = ledger()
    lg.on_stream({"e": "ORDER_TRADE_UPDATE", "E": T0, "o": {"s": "BTCUSDT", "i": 100, "c": "mbe", "o": "MARKET", "ot": "MARKET",
                                                           "S": "BUY", "ps": "BOTH", "X": "FILLED", "x": "TRADE", "t": 1,
                                                           "L": "100", "l": "1", "rp": "0", "n": "0.01", "N": "USDT",
                                                           "T": T0}})
    lg.sync(cl, bot(state="OPEN"))
    lg.sync(cl, bot(state="OPEN"))
    assert len(lg.db.fills(lg.env, "BTCUSDT")) == 1
    [c] = lg.db.cycles(lg.env)
    assert c["entry_qty"] == 1.0 and c["status"] == "OPEN"


def test_manual_binance_position_is_unassigned_and_unrated():
    cl = FakeCl()
    cl.order(500, "web_abc123")
    cl.fill(1, 500, "SELL", 1.0, 200.0, T0, sym="ETHUSDT")
    cl.order(501, "web_def456")
    cl.fill(2, 501, "BUY", 1.0, 190.0, T0 + H, rp=10.0, sym="ETHUSDT")
    lg, _ = ledger()
    lg.sync(cl, {}, extra_symbols=("ETHUSDT",))
    [c] = lg.db.cycles(lg.env)
    assert c["origin"] == "MANUAL_UNASSIGNED" and c["strategy_id"] is None and c["direction"] == "SHORT"
    assert c["close_source"] == "BINANCE_MANUAL" and c["rating_status"] == "UNRATED_MISSING_RISK"
    assert c["realized_trade_score"] is None and c["net_pnl_usdt"] == pytest.approx(10.0 - 0.02)


def test_one_way_flip_closes_one_cycle_and_opens_a_new_one_and_liquidation_source():
    cl = FakeCl()
    cl.order(100, "mbe")
    cl.fill(1, 100, "BUY", 1.0, 100.0, T0)
    cl.order(200, "web_x")
    cl.fill(2, 200, "SELL", 3.0, 101.0, T0 + H, rp=1.0, comm=0.03)              # closes 1, opens short 2
    cl.order(300, "autoclose-123")
    cl.fill(3, 300, "BUY", 2.0, 110.0, T0 + 2 * H, rp=-18.0, comm=0.02)          # liquidation
    lg, _ = ledger()
    lg.sync(cl, bot(state="CLOSED"))
    cs = sorted(lg.db.cycles(lg.env), key=lambda c: c["opened_ms"])
    assert len(cs) == 2 and cs[0]["cycle_id"] != cs[1]["cycle_id"]
    assert cs[0]["direction"] == "LONG" and cs[0]["close_source"] == "BINANCE_MANUAL" and cs[0]["exit_qty"] == 1.0
    assert cs[0]["signed_commission_usdt"] == pytest.approx(-(0.01 + 0.01))       # flip fill: commission pro rata
    assert cs[1]["direction"] == "SHORT" and cs[1]["origin"] == "MANUAL_UNASSIGNED"
    assert cs[1]["close_source"] == "LIQUIDATION" and cs[1]["close_reason"] == "LIQUIDATION"


def test_hedge_mode_sides_are_separate_cycles():
    cl = FakeCl()
    cl.hedge = True
    cl.order(1, "web1")
    cl.fill(1, 1, "BUY", 1.0, 100.0, T0, ps="LONG")
    cl.order(2, "web2")
    cl.fill(2, 2, "SELL", 1.0, 100.0, T0 + 1, ps="SHORT")
    cl.order(3, "web3")
    cl.fill(3, 3, "SELL", 1.0, 102.0, T0 + H, rp=2.0, ps="LONG")
    cl.pos = [{"symbol": "BTCUSDT", "positionSide": "SHORT", "positionAmt": "-1", "entryPrice": "100", "markPrice": "101",
               "unRealizedProfit": "-1", "positionInitialMargin": "33.3", "isolatedMargin": "0", "liquidationPrice": "150",
               "notional": "-101", "updateTime": T0 + H}]
    lg, _ = ledger()
    lg.sync(cl, {}, extra_symbols=("BTCUSDT",))
    cs = {c["position_side"]: c for c in lg.db.cycles(lg.env)}
    assert cs["LONG"]["status"] == "CLOSED" and cs["SHORT"]["status"] == "OPEN"
    assert lg.position_mode == "HEDGE" and lg.positions[0]["direction"] == "SHORT" and lg.positions[0]["margin_usdt"] == 33.3


def test_bnb_commission_converted_with_recorded_rate_or_marked_incomplete():
    cl = FakeCl()
    cl.order(100, "mbe")
    cl.fill(1, 100, "BUY", 1.0, 100.0, T0, comm=0.0001, asset="BNB")
    cl.order(101, "mbx-1")
    cl.fill(2, 101, "SELL", 1.0, 103.0, T0 + 5 * 60_000 + 7, rp=3.0, comm=0.0001, asset="BNB")
    m1 = (T0 // 60_000) * 60_000
    cl.klines[("BNBUSDT", m1)] = 600.0                                           # second minute missing
    lg, _ = ledger()
    lg.sync(cl, bot(exit_cids=["mbx-1"]))
    [c] = lg.db.cycles(lg.env)
    assert "COMMISSION_RATE_MISSING:BNB" in c["missing"] and c["rating_status"] == "UNRATED_INCOMPLETE_RECONCILIATION"
    assert c["realized_trade_score"] is None
    m2 = ((T0 + 5 * 60_000 + 7) // 60_000) * 60_000
    cl.klines[("BNBUSDT", m2)] = 610.0
    lg.full_resync = True
    lg.sync(cl, bot(exit_cids=["mbx-1"]))
    [c] = lg.db.cycles(lg.env)
    assert c["reconciliation"] == "COMPLETE"
    assert c["signed_commission_usdt"] == pytest.approx(-(0.0001 * 600 + 0.0001 * 610))
    assert c["commission_by_asset"] == {"BNB": pytest.approx(0.0002)}


def _closed_cycle(i, score, net, sid="S02", ver="v1"):
    return {"cycle_id": f"c{i}", "strategy_id": sid, "strategy_version": ver, "status": "CLOSED", "rating_status": "RATED",
            "realized_trade_score": score, "net_pnl_usdt": net, "r_multiple": (score - 50) / 25, "closed_ms": T0 + i,
            "origin": "BOT"}


def test_strategy_confidence_geometric_mean_sample_factor_versions_and_classes():
    cs = [_closed_cycle(i, s, (s - 50) / 10) for i, s in enumerate([90, 10, 75, 60])]
    r = L.strategy_confidence(cs, "S02", "v1", T0 + 100)
    G = math.exp(sum(math.log(s) for s in (90, 10, 75, 60)) / 4)
    assert r["geometric_mean"] == pytest.approx(G) and r["confidence"] == round(50 + (G - 50) * 4 / 24)
    assert r["classification"] == "YETERSİZ ÖRNEKLEM" and r["n"] == 4
    assert L.strategy_confidence(cs, "S02", "v2", T0)["status"] == "UNRATED"                 # other version: own pool
    win = [_closed_cycle(i, 70, 4.0) for i in range(15)] + [_closed_cycle(100 + i, 40, -2.0) for i in range(5)]
    assert L.strategy_confidence(win, "S02", "v1")["classification"] == "GEÇMİŞTE KÂRLI"
    lose = [_closed_cycle(i, 30, -4.0) for i in range(15)] + [_closed_cycle(100 + i, 60, 2.0) for i in range(5)]
    assert L.strategy_confidence(lose, "S02", "v1")["classification"] == "GEÇMİŞTE ZARARLI"
    mixed = [_closed_cycle(i, 70, -1.0) for i in range(20)]          # net < 0 but avg R > 0 -> not consistent
    assert L.strategy_confidence(mixed, "S02", "v1")["classification"] == "KARMA/NET DEĞİL"


def test_entry_snapshot_is_write_once_and_ledger_survives_restart(tmp_path):
    cl = FakeCl()
    cl.order(100, "mbe")
    cl.fill(1, 100, "BUY", 1.0, 100.0, T0)
    lg, _ = ledger(tmp_path)
    b = bot(state="OPEN")
    lg.sync(cl, b)
    cid = lg.db.cycles(lg.env)[0]["cycle_id"]
    b["tn-1"]["entry_scores"]["signal_score"] = 5.0                              # later change: ignored
    b["tn-1"]["initial_stop"] = 50.0
    lg.sync(cl, b)
    snap = lg.db.entry_snapshot(cid)
    assert snap["signal_score"] == 71.5 and snap["initial_stop"] == 99.0
    v = lg.db.version
    lg.db.db.close()
    lg2, _ = ledger(tmp_path)                                                    # restart: nothing cleared
    assert lg2.db.version == v == max(m[0] for m in L.MIGRATIONS)
    assert lg2.db.entry_snapshot(cid)["signal_score"] == 71.5 and len(lg2.db.fills(lg2.env, "BTCUSDT")) == 1


def test_portfolio_view_aggregates_filters_drilldown_and_excludes_transfers():
    cl = FakeCl()
    cl.order(100, "mbe")
    cl.fill(1, 100, "BUY", 1.0, 100.0, T0, comm=0.0)
    cl.order(101, "mbx-1")
    cl.fill(2, 101, "SELL", 1.0, 102.0, T0 + H, rp=2.0, comm=0.0)
    cl.order(500, "web")
    cl.fill(3, 500, "SELL", 1.0, 200.0, T0 + 2 * H, sym="ETHUSDT", comm=0.0)
    cl.order(501, "web2")
    cl.fill(4, 501, "BUY", 1.0, 203.0, T0 + 3 * H, rp=-3.0, sym="ETHUSDT", comm=0.0)
    cl.inc(14, "TRANSFER", 1000.0, T0 + 3 * H, sym="")
    lg, clk = ledger()
    lg.sync(cl, bot(exit_cids=["mbx-1"]), extra_symbols=("ETHUSDT",))
    v = PF.portfolio_view(lg, {}, clk["t"])
    a = v["realized"]["all"]
    assert a["trades"] == 2 and a["wins"] == 1 and a["losses"] == 1 and a["net_pnl_usdt"] == pytest.approx(-1.0)
    assert len(a["cycle_ids"]) == 2 and v["non_trading_movements"]["total"] == 1000.0
    assert v["account"]["wallet"] == 5000.0 and v["env_label"].startswith("BINANCE DEMO")
    [s] = v["strategies"]
    assert s["strategy_id"] == "S02_EMA_TREND" and s["rated_trades"] == 1 and s["classification_all_time"] == "YETERSİZ ÖRNEKLEM"
    assert v["manual_unassigned"]["closed_trades"] == 1
    only = PF.portfolio_view(lg, {"symbol": "ETHUSDT"}, clk["t"])["realized"]["all"]
    assert only["trades"] == 1 and only["net_pnl_usdt"] == pytest.approx(-3.0)
    tv = PF.trades_view(lg, {"ids": set(a["cycle_ids"][:1])})
    assert tv["total"] == 1 and tv["items"][0]["close_source_tr"]
    assert PF.trades_view(lg, {"close_source": "BINANCE_MANUAL"})["total"] == 1


def test_positions_view_marks_unassigned_and_bot_rows():
    cl = FakeCl()
    cl.pos = [{"symbol": "BTCUSDT", "positionSide": "BOTH", "positionAmt": "0.5", "entryPrice": "100", "markPrice": "101",
               "unRealizedProfit": "0.5", "positionInitialMargin": "16.8", "isolatedMargin": "0", "liquidationPrice": "60",
               "notional": "50.5", "updateTime": T0},
              {"symbol": "ETHUSDT", "positionSide": "BOTH", "positionAmt": "-1", "entryPrice": "200", "markPrice": "199",
               "unRealizedProfit": "1", "positionInitialMargin": "66", "isolatedMargin": "0", "liquidationPrice": "300",
               "notional": "-199", "updateTime": T0}]
    lg, clk = ledger()
    lg.refresh_positions(cl)

    class TN:
        trades = {"tn-1": {"trade_id": "tn-1", "symbol": "BTCUSDT", "direction": "LONG", "state": "OPEN",
                           "strategy_id": "S04_DONCHIAN", "stop": {"price": 98.0, "verified_ms": T0, "status": "NEW"},
                           "target": None, "entry_scores": {"signal_score": 64.0}}}
        marks = {}

    class Link:
        testnet = TN()
        ledger = lg
    v = PF.positions_view(Link(), clk["t"])
    rows = {r["symbol"]: r for r in v["positions"]}
    assert rows["BTCUSDT"]["origin"] == "BOT" and rows["BTCUSDT"]["strategy_id"] == "S04_DONCHIAN"
    assert rows["BTCUSDT"]["stop_loss"] == 98.0 and rows["BTCUSDT"]["margin_usdt"] == 16.8
    assert rows["ETHUSDT"]["origin"] == "MANUAL_UNASSIGNED" and rows["ETHUSDT"]["strategy_id"] is None
    assert rows["ETHUSDT"]["direction"] == "SHORT" and v["synced_at_ms"] == clk["t"]
