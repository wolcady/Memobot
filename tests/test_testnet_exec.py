"""TESTNET/DEMO execution adapter against a stateful FAKE Binance demo exchange (TEST FIXTURE).
No real Binance host is contacted; every price / balance here is fixture data."""
import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from binance_link.secret_store import SecretStore
from binance_link.service import LinkService
from binance_link.signed import LinkError, sign
from data_agent.config import load_config

KEY = "A" * 64
SECRET = "S" * 64
DEMO = "demo-fapi.binance.com"


class FakeDemo:
    """Answers like the documented USDⓈ-M endpoints the adapter uses (TEST FIXTURE)."""

    def __init__(self, mark=60000.0, leverage=3, margin="ISOLATED", dual=False, balance=5000.0):
        self.calls, self.mark, self.dual, self.balance = [], mark, dual, balance
        self.sym_cfg = {"BTCUSDT": {"leverage": leverage, "marginType": margin}}
        self.pos = {"BTCUSDT": 0.0}
        self.orders, self.algos, self.trades = {}, {}, []
        self.next_id = 100
        self.fail_next = {}           # path -> "timeout_created" | "timeout_absent"
        self.now = 1_795_000_000_000  # fixture exchange clock (order / trade times)

    def __call__(self, method, url, headers, timeout):
        u = urlsplit(url)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        self.calls.append((method, u.hostname, u.path, {k: v for k, v in q.items() if k != "signature"}))
        assert u.hostname == DEMO, f"non-demo host contacted: {u.hostname}"
        if "signature" in q:
            body = u.query.rsplit("&signature=", 1)[0]
            assert headers.get("X-MBX-APIKEY") == KEY and q["signature"] == sign(SECRET, body)
        mode = self.fail_next.pop((method, u.path), None)
        r = self.route(method, u.path, q, mode)
        if isinstance(r, tuple):
            return r
        return 200, json.dumps(r)

    def _err(self, code, msg, http=400):
        return http, json.dumps({"code": code, "msg": msg})

    def route(self, m, p, q, mode):
        if p == "/fapi/v1/time":
            return {"serverTime": 1_795_000_000_000}
        if p == "/fapi/v1/ping":
            return {}
        if p == "/fapi/v1/exchangeInfo":
            return {"symbols": [{"symbol": "BTCUSDT", "status": "TRADING", "contractType": "PERPETUAL", "filters": [
                {"filterType": "PRICE_FILTER", "tickSize": "0.10"},
                {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.001", "maxQty": "1000"},
                {"filterType": "MARKET_LOT_SIZE", "stepSize": "0.001", "minQty": "0.001", "maxQty": "120"},
                {"filterType": "MIN_NOTIONAL", "notional": "100"}]}]}
        if p == "/fapi/v1/premiumIndex":
            return {"markPrice": str(self.mark)}
        if p == "/fapi/v1/accountConfig":
            return {"canTrade": True, "dualSidePosition": self.dual, "multiAssetsMargin": False}
        if p == "/fapi/v3/account":
            return {"assets": [{"asset": "USDT", "walletBalance": str(self.balance)}], "positions": []}
        if p == "/fapi/v3/balance":
            return [{"asset": "USDT", "availableBalance": str(self.balance)}]
        if p == "/fapi/v1/symbolConfig":
            c = self.sym_cfg[q["symbol"]]
            return [{"symbol": q["symbol"], "marginType": "CROSSED" if c["marginType"] == "CROSSED" else c["marginType"],
                     "leverage": c["leverage"], "isAutoAddMargin": False, "maxNotionalValue": "1000000"}]
        if p == "/fapi/v3/positionRisk":
            syms = [q["symbol"]] if "symbol" in q else list(self.pos)
            return [{"symbol": s, "positionSide": "BOTH", "positionAmt": str(self.pos[s]),
                     "entryPrice": "60000", "markPrice": str(self.mark)} for s in syms]
        if p == "/fapi/v1/openOrders":
            return [o for o in self.orders.values() if o["status"] == "NEW"]
        if p == "/fapi/v1/listenKey":
            return {"listenKey": "LK" * 20}
        if p == "/fapi/v1/order" and m == "POST":
            cid = q["newClientOrderId"]
            if any(o["clientOrderId"] == cid and o["status"] == "NEW" for o in self.orders.values()):
                return self._err(-4116, "ClientOrderId is duplicated.")
            if mode == "timeout_absent":
                return 503, json.dumps({"code": -1007, "msg": "Timeout waiting for response from backend server."})
            o = self._new_order(q)
            if mode == "timeout_created":
                return 503, json.dumps({"code": -1007, "msg": "Timeout waiting for response from backend server."})
            return o
        if p == "/fapi/v1/order" and m == "GET":
            o = next((o for o in self.orders.values() if o["clientOrderId"] == q.get("origClientOrderId")), None)
            return o if o else self._err(-2013, "Order does not exist.")
        if p == "/fapi/v1/order" and m == "DELETE":
            o = next((o for o in self.orders.values() if o["clientOrderId"] == q.get("origClientOrderId")), None)
            if not o:
                return self._err(-2013, "Order does not exist.")
            o["status"] = "CANCELED"
            return o
        if p == "/fapi/v1/userTrades":
            if "orderId" in q:
                return [t for t in self.trades if t["orderId"] == int(q["orderId"])]
            return [t for t in self.trades if t["time"] >= int(q.get("startTime", 0))]
        if p == "/fapi/v1/income":
            return [x for x in getattr(self, "income", []) if x["symbol"] == q["symbol"]]
        if p == "/fapi/v1/algoOrder" and m == "POST":
            assert q["algoType"] == "CONDITIONAL" and q["type"] in ("STOP_MARKET", "TAKE_PROFIT_MARKET")
            assert "symbol" in q
            cid = q["clientAlgoId"]
            if cid in self.algos and self.algos[cid]["algoStatus"] == "NEW":       # documented: unique among OPEN orders
                return self._err(-4116, "ClientOrderId is duplicated.")
            if mode == "timeout_absent":
                return 503, json.dumps({"code": -1007, "msg": "timeout"})
            if mode == "reject":
                return self._err(-2021, "Order would immediately trigger.")
            if mode == "reject_other":
                return self._err(-1021, "Timestamp for this request was outside the recvWindow.")
            a = {"algoId": self._id(), "clientAlgoId": cid, "algoStatus": "NEW", "orderType": q["type"],
                 "symbol": q["symbol"], "side": q["side"], "quantity": q["quantity"], "triggerPrice": q["triggerPrice"],
                 "reduceOnly": q.get("reduceOnly") == "true", "workingType": q.get("workingType")}
            self.algos[cid] = a
            return a
        if p == "/fapi/v1/openAlgoOrders" and m == "GET":
            return [a for a in self.algos.values() if a["algoStatus"] == "NEW"]
        if p == "/fapi/v1/algoOrder" and m == "GET":
            assert "symbol" not in q                                   # documented: algoId or clientAlgoId only
            if mode == "status_unknown":
                return 503, json.dumps({"code": -1007, "msg": "timeout"})
            a = self.algos.get(q.get("clientAlgoId"))
            return a if a else self._err(-2013, "Order does not exist.")
        if p == "/fapi/v1/algoOrder" and m == "DELETE":
            assert "symbol" not in q
            a = self.algos.get(q.get("clientAlgoId"))
            if not a:
                return self._err(-2013, "Order does not exist.")
            a["algoStatus"] = "CANCELED"
            return a
        if p in ("/fapi/v1/marginType", "/fapi/v1/leverage"):
            c = self.sym_cfg[q["symbol"]]
            if p.endswith("marginType"):
                c["marginType"] = q["marginType"]
            else:
                c["leverage"] = int(q["leverage"])
            return {"ok": True}
        raise AssertionError(f"unexpected call {m} {p}")

    def _id(self):
        self.next_id += 1
        return self.next_id

    def _new_order(self, q):
        sym, side, qty = q["symbol"], q["side"], float(q["quantity"])
        o = {"orderId": self._id(), "clientOrderId": q["newClientOrderId"], "symbol": sym, "side": side,
             "type": q["type"], "origQty": q["quantity"], "reduceOnly": q.get("reduceOnly") == "true",
             "status": "NEW", "executedQty": "0", "avgPrice": "0", "updateTime": self.now}
        if q["type"] == "MARKET":
            sgn = 1 if side == "BUY" else -1
            if o["reduceOnly"]:
                cur = self.pos[sym]
                if cur == 0 or (cur > 0) == (sgn > 0):
                    return self._err(-2022, "ReduceOnly Order is rejected.")
                qty = min(qty, abs(cur))
            self.pos[sym] = round(self.pos[sym] + sgn * qty, 8)
            o.update(status="FILLED", executedQty=f"{qty:.3f}", avgPrice=str(self.mark))
            self.trades.append({"orderId": o["orderId"], "id": self._id(), "price": str(self.mark), "side": side,
                                "qty": f"{qty:.3f}", "commission": f"{qty * self.mark * 0.0005:.6f}",
                                "commissionAsset": "USDT", "realizedPnl": "0", "time": self.now})
        self.orders[o["orderId"]] = o
        return o

    def trigger(self, cid, price=None):
        """the demo market hits a protective order (TEST FIXTURE): the reduce-only market fill is recorded"""
        a = self.algos[cid]
        a["algoStatus"] = "TRIGGERED"
        qty = abs(self.pos[a["symbol"]])
        px = float(price if price is not None else a["triggerPrice"])
        self.trades.append({"orderId": self._id(), "id": self._id(), "price": str(px), "side": a["side"],
                            "qty": f"{qty:.3f}", "commission": f"{qty * px * 0.0005:.6f}", "commissionAsset": "USDT",
                            "realizedPnl": "0", "time": self.now + 1})
        self.pos[a["symbol"]] = 0.0

    def n(self, method, path):
        return sum(1 for c in self.calls if c[0] == method and c[2] == path)


CFG_PATH = __import__("os").path.join(__import__("os").path.dirname(__file__), "..", "config.yaml")


def _svc(fake, env="TESTNET", auto=True, ok=True, sync=True, dual=False):
    cfg = load_config(CFG_PATH)
    st = SecretStore(None, None, "test")
    st.load = lambda e: (KEY, SECRET) if e == "TESTNET" else None
    st.info = lambda e: {"stored": e == "TESTNET"}
    sv = LinkService(cfg, store=st, transport=fake)
    sv.testnet.sleep = lambda s: None
    sv.environment = env
    sv.testnet.auto = auto
    if ok:
        for k in ("server", "auth", "account"):
            sv.checks["TESTNET"][k]["state"] = "OK"
        sv.last_success_ms["TESTNET"] = __import__("time").time() * 1000
    if sync:
        sv.sync["TESTNET"].update(state="LIVE_SYNC", snapshot={"position_mode": "HEDGE" if dual else "ONE_WAY",
                                                               "multi_assets_margin": False, "can_trade": True})
    return sv


CAND = {"signal_id": "sig-1", "symbol": "BTCUSDT", "direction": "LONG", "owner_strategy": "S02_EMA_TREND",
        "stop_price": 59000.03, "target_price": None, "target_r": 2.0}
DEC = {"record_id": "rdec-1", "decision": "APPROVE", "quantity": 0.0237}


# ------------------------------------------------------------------ defaults and gates
def test_paper_default_and_auto_off_send_nothing():
    fake = FakeDemo()
    sv = _svc(fake, env="PAPER", auto=False)
    assert sv.environment == "PAPER" and sv.testnet.submit("entry", cand=CAND, dec=DEC, symbol="BTCUSDT") is None
    sv.environment = "TESTNET"
    assert sv.testnet.submit("entry", cand=CAND, dec=DEC, symbol="BTCUSDT") is None       # auto still off
    assert "AUTO_TRADING_OFF" in sv.testnet.base_blockers()
    assert fake.calls == []


def test_fresh_service_starts_binance_demo_with_entries_off_paper_removed_and_live_locked():
    sv = LinkService(load_config(CFG_PATH), store=SecretStore(None, None, "x"), transport=FakeDemo())
    assert sv.environment == "TESTNET" and sv.testnet.auto is False          # BINANCE DEMO, new entries OFF
    assert sv.set_environment("LIVE")[0] == 409
    code, r = sv.set_environment("PAPER")
    assert code == 409 and r["code"] == "PAPER_EXECUTION_REMOVED" and sv.environment == "TESTNET"
    assert sv.save({"env": "LIVE", "api_key": KEY, "api_secret": SECRET})[0] == 403
    assert sv.run_test({"env": "LIVE", "api_key": KEY, "api_secret": SECRET})[0] == 403
    assert sv.set_auto({"on": True})[0] == 400                                            # confirmation required
    assert sv.set_auto({"on": True, "confirm": True})[0] == 200 and sv.testnet.auto
    st = sv.status()
    assert st["mode_label"] == "BINANCE DEMO" and st["live_locked"] is True
    assert "ANA AĞ" in st["market_data_source"]["note"]


def test_gates_block_without_check_stream_or_with_hedge_mode():
    assert "CONNECTION_CHECK_REQUIRED" in _svc(FakeDemo(), ok=False).testnet.base_blockers()
    assert "USER_STREAM_NOT_CONNECTED" in _svc(FakeDemo(), sync=False).testnet.base_blockers()
    assert "POSITION_MODE_HEDGE" in _svc(FakeDemo(), dual=True).testnet.base_blockers()
    assert _svc(FakeDemo()).testnet.base_blockers() == []


def test_misconfigured_url_is_blocked_and_never_falls_back_to_main_network():
    fake = FakeDemo()
    sv = _svc(fake)
    sv.bl.environments.TESTNET.rest_url = "https://fapi.binance.com"
    assert "URL_NOT_VERIFIED" in sv.testnet.base_blockers()
    with pytest.raises(LinkError):
        sv.testnet.client()
    assert fake.calls == []


# ------------------------------------------------------------------ entry + protection
def test_entry_uses_filters_reduce_only_algo_protection_and_records_fills():
    fake = FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    ex._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT", paper_order_id="p1")
    tr = next(iter(ex.trades.values()))
    assert tr["state"] == "OPEN" and tr["qty_str"] == "0.023"                  # 0.0237 rounded DOWN to step 0.001
    assert fake.pos["BTCUSDT"] == pytest.approx(0.023)
    stop = fake.algos[tr["stop"]["client_id"]]
    assert stop["orderType"] == "STOP_MARKET" and stop["reduceOnly"] and stop["side"] == "SELL"
    assert stop["triggerPrice"] == "59000.1"                                   # tick 0.1, rounded toward the entry
    assert stop["workingType"] == "MARK_PRICE"
    tgt = fake.algos[tr["target"]["client_id"]]
    assert tgt["orderType"] == "TAKE_PROFIT_MARKET" and float(tgt["triggerPrice"]) == pytest.approx(61999.9, abs=0.2)
    assert tr["fills"] and tr["fills"][0]["commission"] > 0 and tr["entry_avg"] == 60000.0
    assert fake.n("POST", "/fapi/v1/order") == 1
    assert all(c[1] == DEMO for c in fake.calls)
    dump = json.dumps(ex.view(), default=str)
    assert KEY not in dump and SECRET not in dump and "signature" not in dump
    ex._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT")                        # same signal again: idempotent
    assert fake.n("POST", "/fapi/v1/order") == 1


def test_symbol_mismatch_or_small_qty_or_balance_skips_without_any_order():
    for fake, why in ((FakeDemo(leverage=20), "LEVERAGE_MISMATCH"), (FakeDemo(margin="CROSSED"), "MARGIN_TYPE_MISMATCH"),
                      (FakeDemo(balance=10.0), "DEMO_BALANCE_INSUFFICIENT"), (FakeDemo(mark=58000), "STOP_WRONG_SIDE")):
        sv = _svc(fake)
        sv.testnet._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT")
        tr = next(iter(sv.testnet.trades.values()))
        assert tr["state"] == "SKIPPED" and any(why in b for b in tr["blockers"]), (why, tr["blockers"])
        assert fake.n("POST", "/fapi/v1/order") == 0 and fake.n("POST", "/fapi/v1/algoOrder") == 0
    sv = _svc(FakeDemo())
    sv.testnet._do_entry(cand=CAND, dec={**DEC, "quantity": 0.0004}, symbol="BTCUSDT")
    assert any("QTY_BELOW_MIN" in b for b in next(iter(sv.testnet.trades.values()))["blockers"])


def test_timeout_is_reconciled_by_client_id_never_duplicated():
    fake = FakeDemo()
    fake.fail_next[("POST", "/fapi/v1/order")] = "timeout_created"            # created, but the answer was lost
    sv = _svc(fake)
    sv.testnet._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT")
    tr = next(iter(sv.testnet.trades.values()))
    assert tr["state"] == "OPEN" and len(fake.orders) >= 1
    assert sum(1 for o in fake.orders.values() if o["type"] == "MARKET" and not o["reduceOnly"]) == 1
    assert any(r["step"] == "RECONCILED" for r in sv.testnet.log)
    fake2 = FakeDemo()
    fake2.fail_next[("POST", "/fapi/v1/order")] = "timeout_absent"            # never reached the matching engine
    sv2 = _svc(fake2)
    sv2.testnet._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT")
    tr2 = next(iter(sv2.testnet.trades.values()))
    assert tr2["state"] == "NOT_OPENED" and fake2.n("POST", "/fapi/v1/order") == 1   # entries are never resent
    assert fake2.pos["BTCUSDT"] == 0


def test_stop_replacement_creates_new_before_cancelling_old_and_never_loosens():
    fake = FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    ex._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT")
    tr = next(iter(ex.trades.values()))
    old = tr["stop"]["client_id"]
    n0 = len(fake.calls)
    ex._do_stop(symbol="BTCUSDT", new_stop=59500.0, source="TRAILING_STOP")
    seq = [(c[0], c[2]) for c in fake.calls[n0:] if c[2] == "/fapi/v1/algoOrder"]
    assert seq.index(("POST", "/fapi/v1/algoOrder")) < seq.index(("DELETE", "/fapi/v1/algoOrder"))
    assert fake.algos[old]["algoStatus"] == "CANCELED" and tr["stop"]["price"] == 59500.0
    assert tr["stop"]["source"] == "TRAILING_STOP"
    n1 = fake.n("POST", "/fapi/v1/algoOrder")
    ex._do_stop(symbol="BTCUSDT", new_stop=59100.0, source="TRAILING_STOP")    # looser: ignored
    assert fake.n("POST", "/fapi/v1/algoOrder") == n1 and tr["stop"]["price"] == 59500.0
    fake.fail_next[("POST", "/fapi/v1/algoOrder")] = "timeout_absent"
    fake.fail_next[("POST", "/fapi/v1/algoOrder")] = "timeout_absent"
    cur = tr["stop"]["client_id"]
    fake.mark = 60000.0
    ex._do_stop(symbol="BTCUSDT", new_stop=59800.0, source="TRAILING_STOP")
    assert fake.algos[cur]["algoStatus"] in ("NEW", "CANCELED")


def test_exit_is_reduce_only_and_cancels_protection_never_reverses():
    fake = FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    ex._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT")
    tr = next(iter(ex.trades.values()))
    ex._do_exit(symbol="BTCUSDT", reason="STRATEGY_EXIT:X", strategy_id="S02_EMA_TREND")
    assert fake.pos["BTCUSDT"] == 0 and tr["state"] == "CLOSED" and tr["exit_reason"] == "STRATEGY_EXIT:X"
    closes = [o for o in fake.orders.values() if o["reduceOnly"]]
    assert len(closes) == 1 and closes[0]["side"] == "SELL"
    assert all(fake.algos[x["client_id"]]["algoStatus"] == "CANCELED" for x in (tr["stop"], tr["target"]))
    assert any(f["role"] == "EXIT" for f in tr["fills"])


def test_exchange_side_stop_trigger_is_detected_and_sibling_cancelled():
    fake = FakeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    ex._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT")
    tr = next(iter(ex.trades.values()))
    fake.trigger(tr["stop"]["client_id"])
    ex.poll()
    assert tr["state"] == "CLOSED" and tr["exit_reason"] == "STOP"
    assert fake.algos[tr["target"]["client_id"]]["algoStatus"] == "CANCELED"


def test_manual_close_only_in_testnet_and_align_needs_confirmation():
    fake = FakeDemo(leverage=20)
    sv = _svc(fake)
    assert sv.testnet.align_symbol("BTCUSDT", None)[0] == 400
    code, r = sv.testnet.align_symbol("BTCUSDT", True)
    assert code == 200 and fake.sym_cfg["BTCUSDT"]["leverage"] == 3
    sv.testnet._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT")
    tr = next(iter(sv.testnet.trades.values()))
    sv.environment = "PAPER"
    assert sv.testnet.manual_close(tr["trade_id"])[0] == 409
    sv.environment = "TESTNET"
    code, _ = sv.testnet.manual_close(tr["trade_id"])
    assert code == 200 and tr["exit_reason"] == "MANUAL_CLOSE" and fake.pos["BTCUSDT"] == 0


# ------------------------------------------------------------------ controlled test order
def test_test_order_requires_plan_and_confirmation_then_creates_queries_cancels():
    fake = FakeDemo()
    sv = _svc(fake, auto=False)                                       # works without auto-trading
    ex = sv.testnet
    assert ex.test_run("nope", True)[0] == 400
    code, plan = ex.test_plan("BTCUSDT", "LIMIT_CANCEL")
    assert code == 200 and plan["type"] == "LIMIT" and plan["side"] == "BUY" and float(plan["price"]) < fake.mark
    assert fake.n("POST", "/fapi/v1/order") == 0                       # showing the plan sends nothing
    assert ex.test_run(plan["plan_id"], False)[0] == 400
    code, res = ex.test_run(plan["plan_id"], True)
    assert code == 200 and res["ok"], res
    assert [s["step"] for s in res["steps"]] == ["oluştur", "sorgula", "iptal", "iptal doğrulama"]
    assert ex.test_run(plan["plan_id"], True)[0] == 400                 # a plan is used once
    code, plan = ex.test_plan("BTCUSDT", "ROUND_TRIP")
    code, res = ex.test_run(plan["plan_id"], True)
    assert res["ok"], res["steps"]
    assert fake.pos["BTCUSDT"] == 0 and any(s["step"] == "koruyucu stop (algo)" and s["ok"] for s in res["steps"])
    sv.environment = "PAPER"
    assert ex.test_plan("BTCUSDT", "LIMIT_CANCEL")[0] == 409


# ------------------------------------------------------------------ orchestrator routing
def test_orchestrator_forwards_the_same_approved_entry_and_paper_is_unchanged():
    from .test_orchestrator import bar, runs, stack
    S = stack()
    got = []
    S.o.exchange_mirror = SimpleNamespace(submit=lambda kind, **job: got.append((kind, job)) or {"queued": kind})
    bar(S)
    assert runs(S)[0]["outcome"] == "SIMULATED_ORDER_SUBMITTED"
    assert got and got[0][0] == "entry"
    job = got[0][1]
    dec = [x for x in S.rm.records if x["record_kind"] == "decision"][0]
    assert job["dec"]["record_id"] == dec["record_id"] and job["dec"]["quantity"] == dec["quantity"]
    assert job["cand"]["stop_price"] == S.ex.orders[job["paper_order_id"]]["stop_price"]
    S2 = stack()
    bar(S2)                                                            # no mirror: identical PAPER outcome
    assert runs(S2)[0]["outcome"] == runs(S)[0]["outcome"]


# ------------------------------------------------------------------ async queue + user stream
def test_queue_worker_runs_jobs_off_the_event_loop():
    import asyncio
    fake = FakeDemo()
    sv = _svc(fake)

    async def go():
        assert sv.testnet.submit("entry", cand=CAND, dec=DEC, symbol="BTCUSDT") == {"queued": "entry"}
        for _ in range(100):
            await asyncio.sleep(0.01)
            if sv.testnet.trades:
                break
        sv.testnet.worker.cancel()
        sv.testnet.poller.cancel()
    asyncio.run(go())
    assert next(iter(sv.testnet.trades.values()))["state"] == "OPEN"


def test_user_stream_tries_demo_paths_in_order_and_counts_connects(monkeypatch):
    import asyncio
    import data_agent.ws as W
    fake = FakeDemo()
    sv = _svc(fake, sync=False)
    tried = []

    class FakeWS:
        def __init__(self, url):
            self.url = url
            tried.append(url)
            self.n = 0

        async def connect(self):
            if "events=" in self.url:
                raise W.WSError("fixture: path not available")

        async def recv(self):
            self.n += 1
            if self.n == 1:
                return json.dumps({"e": "ALGO_UPDATE", "E": 1, "o": {"s": "BTCUSDT", "X": "NEW", "caid": "x"}})
            sv.sync["TESTNET"]["state"] = "STOPPED"
            await asyncio.sleep(0)
            return "{}"

        async def send_ping(self):
            pass

        async def close(self):
            pass
    monkeypatch.setattr(W, "WSClient", FakeWS)

    async def go():
        sv.testnet.ensure_worker()
        sv.sync["TESTNET"]["state"] = "CONNECTING"
        await sv._run_sync("TESTNET", KEY, SECRET)
        sv.testnet.worker.cancel()
        sv.testnet.poller.cancel()
    asyncio.run(go())
    from urllib.parse import urlsplit as us
    assert all(us(u).hostname == "demo-fstream.binance.com" for u in tried)
    assert "events=" in tried[0] and "events=" not in tried[1]
    st = sv.sync["TESTNET"]["stats"]
    assert st["connects"] == 1 and st["path_failures"] and st["path_used"].startswith("wss://demo-fstream.binance.com/private/ws")
    assert st["last_event_ms"] == 1 and any(e["kind"] == "ALGO" for e in sv.sync["TESTNET"]["events"])


# ------------------------------------------------------------------ errors are shown (safely), not hidden
def test_link_errors_reach_the_user_with_a_safe_message_and_partial_results_are_kept():
    import asyncio
    from memobot import api as A
    fake = FakeDemo()
    sv = _svc(fake)
    sv.store.load = lambda e: None                                   # key only tested from the form, never saved
    ctx = A.Ctx(SimpleNamespace(link=sv, cfg=sv.cfg))
    ctx.__dict__["req"] = {"peer": "127.0.0.1", "headers": {"host": "127.0.0.1:8787"}}
    ctx.cfg.server.host = "127.0.0.1"
    code, out = asyncio.run(A.binance(ctx, "POST", "/api/binance/testnet/test-plan", {"kind": "LIMIT_CANCEL"}))
    assert code == 409 and "kayıtlı anahtar yok" in out["error"] and "Güvenli Kaydet" in out["hint"]
    assert KEY not in json.dumps(out) and SECRET not in json.dumps(out)
    # symbolConfig not served by the demo host: entries blocked with a clear reason, test steps keep results
    sv2 = _svc(FakeDemo())
    orig = sv2.testnet.client

    def cl():
        c = orig()
        g = c.get

        def get(path, params=None, signed=False):
            if path == "/fapi/v1/symbolConfig":
                raise LinkError("binance", "fixture: endpoint not available", 404, -5000)
            return g(path, params, signed)
        c.get = get
        return c
    sv2.testnet.client = cl
    sv2.testnet._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT")
    tr = next(iter(sv2.testnet.trades.values()))
    assert tr["state"] == "SKIPPED" and any(b.startswith("SYMBOL_CONFIG_UNREADABLE") for b in tr["blockers"])
    code, plan = sv2.testnet.test_plan("BTCUSDT", "ROUND_TRIP")
    code, res = sv2.testnet.test_run(plan["plan_id"], True)
    assert code == 200 and res["steps"]                              # the run is reported, not a 500


def test_form_only_check_warns_that_the_key_is_not_saved():
    sv = _svc(FakeDemo())
    sv.store.info = lambda e: {"stored": False}
    code, out = sv.run_test({"env": "TESTNET", "api_key": KEY, "api_secret": SECRET})
    assert code == 200 and out["warnings"] and "KAYDEDİLMEDİ" in out["warnings"][0]


# ------------------------------------------------------------------ yama 2: hizalama, otomatik kontrol, ort. fiyat
def test_mismatch_skipped_without_auto_align_and_nothing_changed():
    fake = FakeDemo(leverage=20, margin="CROSSED")
    sv = _svc(fake)
    assert sv.testnet.auto_align is False
    sv.testnet._do_entry(CAND, DEC, "BTCUSDT")
    tr = next(iter(sv.testnet.trades.values()))
    assert tr["state"] == "SKIPPED" and any(b.startswith("LEVERAGE_MISMATCH") for b in tr["blockers"])
    assert fake.n("POST", "/fapi/v1/marginType") == 0 and fake.n("POST", "/fapi/v1/leverage") == 0
    assert fake.n("POST", "/fapi/v1/order") == 0


def test_auto_align_requires_confirmation_then_aligns_and_opens(tmp_path):
    fake = FakeDemo(leverage=20, margin="CROSSED")
    sv = _svc(fake)
    sv.testnet.prefs_path = str(tmp_path / "testnet_prefs.json")
    assert sv.testnet.set_auto_align({"on": True})[0] == 400 and sv.testnet.auto_align is False
    assert sv.testnet.set_auto_align({"on": True, "confirm": True})[0] == 200
    assert json.loads((tmp_path / "testnet_prefs.json").read_text()) == {"auto_align": True}
    sv.testnet._do_entry(CAND, DEC, "BTCUSDT")
    tr = next(iter(sv.testnet.trades.values()))
    assert tr["state"] == "OPEN" and tr["auto_aligned"]["ok"] is True
    assert fake.sym_cfg["BTCUSDT"] == {"leverage": 3, "marginType": "ISOLATED"}
    # alignment happened BEFORE the entry order
    order = [c[2] for c in fake.calls if c[0] == "POST"]
    assert order.index("/fapi/v1/leverage") < order.index("/fapi/v1/order")
    assert any(r["step"] == "AUTO_ALIGN" for r in sv.testnet.log)
    # standing approval survives a restart (same prefs file); auto trading itself does not
    from binance_link.testnet_exec import TestnetExecutor
    ex2 = TestnetExecutor(sv, prefs_path=sv.testnet.prefs_path)
    assert ex2.auto_align is True and ex2.auto is False
    assert sv.testnet.set_auto_align({"on": False})[0] == 200
    assert TestnetExecutor(sv, prefs_path=sv.testnet.prefs_path).auto_align is False


def test_auto_align_not_done_with_other_blockers_or_open_position():
    fake = FakeDemo(leverage=20, margin="CROSSED")
    sv = _svc(fake)
    sv.testnet.auto_align = True
    fake.pos["BTCUSDT"] = 0.01                                        # existing demo position on the symbol
    sv.testnet._do_entry(CAND, DEC, "BTCUSDT")
    tr = next(iter(sv.testnet.trades.values()))
    assert tr["state"] == "SKIPPED" and "POSITION_ALREADY_OPEN_ON_TESTNET" in tr["blockers"]
    assert fake.n("POST", "/fapi/v1/marginType") == 0 and fake.n("POST", "/fapi/v1/leverage") == 0


def test_auto_align_failure_keeps_entry_skipped():
    fake = FakeDemo(leverage=20, margin="CROSSED")
    orig = fake.route

    def route(m, p, q, mode):
        if p == "/fapi/v1/marginType":
            return fake._err(-4047, "Margin type cannot be changed if there exists open orders.")
        return orig(m, p, q, mode)
    fake.route = route
    sv = _svc(fake)
    sv.testnet.auto_align = True
    sv.testnet._do_entry(CAND, DEC, "BTCUSDT")
    tr = next(iter(sv.testnet.trades.values()))
    assert tr["state"] == "SKIPPED" and tr["auto_aligned"]["ok"] is False
    assert any(b.startswith("MARGIN_TYPE_MISMATCH") for b in tr["blockers"])
    assert fake.n("POST", "/fapi/v1/order") == 0


def test_stale_connection_check_refreshed_automatically_read_only():
    fake = FakeDemo()
    sv = _svc(fake)
    sv.last_success_ms["TESTNET"] = __import__("time").time() * 1000 - 7 * 3600_000     # older than 6 h
    assert "CONNECTION_CHECK_REQUIRED" in sv.testnet.base_blockers()
    assert sv.testnet.maintenance_due()
    assert sv.testnet.maintain() is True
    assert "CONNECTION_CHECK_REQUIRED" not in sv.testnet.base_blockers()
    assert not sv.testnet.maintenance_due()                                             # fresh: not again
    # read-only: no order / cancel / leverage call
    assert all(c[0] == "GET" for c in fake.calls), fake.calls
    assert sv.testnet.auto_checks[-1]["ok"] is True
    # auto trading off → no automatic check
    sv.last_success_ms["TESTNET"] = None
    sv.testnet._recheck_try_ms = 0
    sv.testnet.auto = False
    assert not sv.testnet.maintenance_due()


def test_failed_auto_check_retries_after_5_minutes_and_is_logged():
    fake = FakeDemo()
    orig = fake.route

    def route(m, p, q, mode):
        if p == "/fapi/v1/accountConfig":
            return fake._err(-2015, "Invalid API-key, IP, or permissions for action.", 401)
        return orig(m, p, q, mode)
    fake.route = route
    sv = _svc(fake)
    sv.last_success_ms["TESTNET"] = None
    assert sv.testnet.maintain() is False
    assert any(r["step"] == "AUTO_CHECK_FAILED" for r in sv.testnet.log)
    assert not sv.testnet.maintenance_due()                                             # retry wait
    sv.testnet._recheck_try_ms -= 5 * 60_000 + 1
    assert sv.testnet.maintenance_due()


def test_trade_permission_ok_after_accepted_demo_order():
    fake = FakeDemo()
    sv = _svc(fake)
    sv.run_test({"env": "TESTNET"})
    assert sv.checks["TESTNET"]["trade_permission"]["state"] == "NOT_VERIFIED"
    assert "Testnet emir kabul testi" not in sv.checks["TESTNET"]["trade_permission"]["detail"]
    sv.testnet._do_entry(CAND, DEC, "BTCUSDT")
    sv.run_test({"env": "TESTNET"})
    assert sv.checks["TESTNET"]["trade_permission"]["state"] == "OK"


def test_missing_avg_price_read_from_order_or_fills():
    fake = FakeDemo()
    orig = fake._new_order

    def no_avg(q):
        o = orig(q)
        if isinstance(o, dict):
            o = {k: v for k, v in o.items() if k != "avgPrice"}      # RESULT response without avgPrice
        return o
    fake._new_order = no_avg
    sv = _svc(fake)
    sv.testnet._do_entry(CAND, DEC, "BTCUSDT")
    tr = next(iter(sv.testnet.trades.values()))
    assert tr["state"] == "OPEN" and tr["entry_avg"] == 60000.0
    assert tr["target"] is not None                                   # target from R needs the demo fill price


def test_turning_auto_on_refreshes_stale_check_in_background():
    import asyncio

    async def run():
        fake = FakeDemo()
        sv = _svc(fake, auto=False)
        sv.last_success_ms["TESTNET"] = None
        code, out = sv.set_auto({"on": True, "confirm": True})
        assert code == 200 and "CONNECTION_CHECK_REQUIRED" in out["blockers"]
        for _ in range(100):
            await asyncio.sleep(0.02)
            if sv.last_success_ms["TESTNET"]:
                break
        assert sv.last_success_ms["TESTNET"] and sv.testnet.active()
        sv.testnet.worker.cancel()
        sv.testnet.poller.cancel()
    asyncio.run(run())
