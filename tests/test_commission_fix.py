"""Komisyon düzeltmeleri (01.12.2026).  FakeDemo yanıtları TEST FİKSTÜRÜDÜR (gerçek Binance verisi değildir).

1. çıkış dolumları yalnızca bu işlemin miktarı kadar ve başka işlemlerin emirleri hariç sayılır;
2. okunamayan / eksik dolum komisyonu sıfır veya OK görünmez, sonra yeniden okunur;
3. aynı coinde yeni girişten önce Binance'te kapanmış eski işlem kapatılır (dolumlar karışmaz);
4. coin bazlı komisyon oranı (GET /fapi/v1/commissionRate) tahminlerde kullanılır; okunamazsa ayardaki oran (kaynak yazılı).
"""
import pytest

from tests.test_testnet_exec import CAND, DEC, FakeDemo, _svc


class FeeDemo(FakeDemo):
    def __init__(self, **k):
        super().__init__(**k)
        self.rates = {"BTCUSDT": {"symbol": "BTCUSDT", "makerCommissionRate": "0.0002", "takerCommissionRate": "0.0004"}}
        self.hide_trades_of = set()          # order ids whose fills are not listed yet (Binance lists them later)
        self.fail_trades = False

    def route(self, m, p, q, mode):
        if p == "/fapi/v1/commissionRate":
            r = self.rates.get(q["symbol"])
            return r if r is not None else self._err(-1121, "Invalid symbol.")
        if p == "/fapi/v1/userTrades":
            if self.fail_trades:
                return 503, '{"code": -1007, "msg": "timeout"}'
            rows = super().route(m, p, q, mode)
            return [t for t in rows if t["orderId"] not in self.hide_trades_of]
        return super().route(m, p, q, mode)


SHORT = {**CAND, "signal_id": "sig-2", "direction": "SHORT", "stop_price": 61000.0, "target_price": None}


def _open(fake):
    sv = _svc(fake)
    ex = sv.testnet
    ex._do_entry(cand=CAND, dec=DEC, symbol="BTCUSDT")
    return sv, ex, next(iter(ex.trades.values()))


def test_new_entry_on_the_same_symbol_settles_the_closed_trade_first_and_fills_are_not_mixed():
    fake = FeeDemo()
    sv, ex, old = _open(fake)
    fake.trigger(old["stop"]["client_id"], price=59500.0)          # stop filled on Binance, not polled yet
    stop_fill = fake.trades[-1]
    fake.now += 10
    ex._do_entry(cand=SHORT, dec=DEC, symbol="BTCUSDT")             # next signal: a SELL entry on the same coin
    new = [t for t in ex.trades.values() if t["signal_id"] == "sig-2"][0]
    assert old["state"] == "CLOSED" and old["exit_reason"] == "STOP"
    assert old["exit_qty"] == pytest.approx(0.023)                 # only the stop fill, not the new SELL entry
    assert old["exit_commission_usdt"] == pytest.approx(float(stop_fill["commission"]))
    assert old["exit_commission_status"] == "OK"
    assert new["state"] == "OPEN" and new["direction"] == "SHORT"
    assert any(x["step"] == "SETTLED_BEFORE_ENTRY" for x in ex.log)


def test_exit_fills_stop_at_this_trades_quantity_and_skip_other_trades_orders():
    fake = FeeDemo()
    sv, ex, tr = _open(fake)
    fake.trigger(tr["stop"]["client_id"], price=59500.0)
    stop_fill = fake.trades[-1]
    # a later manual SELL on the same coin (not a Memobot order) and a bigger fill that would cross the quantity
    fake.trades.append({"orderId": 999, "id": 5001, "price": "59400", "side": "SELL", "qty": "0.010",
                        "commission": "0.237600", "commissionAsset": "USDT", "realizedPnl": "0", "time": fake.now + 5})
    ex.poll()
    ex_fills = [x for x in tr["fills"] if x["role"] == "EXIT"]
    assert [x["trade_id"] for x in ex_fills] == [stop_fill["id"]]
    assert tr["exit_commission_usdt"] == pytest.approx(float(stop_fill["commission"]))


def test_a_fill_crossing_the_trades_quantity_is_split_pro_rata():
    fake = FeeDemo()
    sv, ex, tr = _open(fake)
    tr["fills"] = [x for x in tr["fills"] if x["role"] == "ENTRY"]
    fake.trades.append({"orderId": 777, "id": 6001, "price": "59000", "side": "SELL", "qty": "0.046",
                        "commission": "1.000000", "commissionAsset": "USDT", "realizedPnl": "-46", "time": fake.now + 2})
    rows = ex._exit_fills(ex.client(), tr)
    assert len(rows) == 1 and rows[0]["qty"] == pytest.approx(0.023) and rows[0]["split_of_qty"] == pytest.approx(0.046)
    assert rows[0]["commission"] == pytest.approx(0.5) and rows[0]["realized_pnl"] == pytest.approx(-23)


def test_unreadable_fills_are_unknown_not_zero_and_are_read_again_later():
    fake = FeeDemo()
    fake.fail_trades = True
    sv, ex, tr = _open(fake)
    assert tr["state"] == "OPEN"
    assert tr["entry_commission_usdt"] is None and tr["entry_commission_status"] == "UNKNOWN"
    fake.fail_trades = False
    assert ex.refill_due()
    ex.refill()
    assert tr["entry_commission_status"] == "OK" and tr["entry_commission_usdt"] > 0
    assert not ex.refill_due()


def test_fills_listed_late_make_the_commission_incomplete_until_they_add_up():
    fake = FeeDemo()
    real_new = fake._new_order

    def new_order(q):                        # the entry order's fills are listed only later
        o = real_new(q)
        if isinstance(o, dict) and not o.get("reduceOnly") and q["type"] == "MARKET":
            fake.hide_trades_of.add(o["orderId"])
        return o
    fake._new_order = new_order
    sv, ex, tr = _open(fake)
    assert tr["entry_commission_usdt"] is None and tr["entry_commission_status"] == "NO_FILLS"
    fake.hide_trades_of.clear()
    ex.refill()
    assert tr["entry_commission_status"] == "OK"
    assert tr["entry_commission_usdt"] == pytest.approx(0.023 * 60000 * 0.0005)


def test_commission_status_rules():
    from binance_link.testnet_exec import _commission
    ok = [{"role": "ENTRY", "qty": 1.0, "commission": 0.4, "commission_asset": "USDT"}]
    assert _commission(ok, "ENTRY", 1.0) == (0.4, "OK")
    assert _commission(ok, "ENTRY", 2.0) == (None, "INCOMPLETE")
    assert _commission(ok + [{"role": "ENTRY", "commission": None, "note": "dolum ayrıntısı okunamadı"}],
                       "ENTRY") == (None, "UNKNOWN")
    assert _commission([{**ok[0], "commission_asset": "BNB"}], "ENTRY")[1] == "NON_USDT:BNB"
    assert _commission([], "ENTRY") == (None, "NO_FILLS")


# ------------------------------------------------------------------ per-symbol commission rate
def test_commission_rate_is_read_per_symbol_and_an_unreadable_rate_stays_unknown():
    fake = FeeDemo()
    sv = _svc(fake)
    ex = sv.testnet
    ex.fee_symbols = lambda: ["BTCUSDT", "WLFIUSDT"]
    assert ex.taker_rate("BTCUSDT") is None and ex.fees_due()
    ex.refresh_fees()
    assert ex.taker_rate("BTCUSDT") == pytest.approx(0.0004)
    assert ex.taker_rate("WLFIUSDT") is None and "WLFIUSDT" in ex.fees.view()["errors"]   # error: not 0, not guessed
    assert not ex.fees_due()                                                               # retried after 10 min
    assert ex.view()["commission_rates"]["rates"]["BTCUSDT"]["maker"] == pytest.approx(0.0002)


def test_invalid_rate_answers_are_rejected():
    from binance_link.fees import FeeBook
    fb = FeeBook()
    assert fb.put_response("X", {"symbol": "X", "makerCommissionRate": "0.0002", "takerCommissionRate": "0.5"}) is None
    assert fb.put_response("X", {"symbol": "Y", "makerCommissionRate": "0", "takerCommissionRate": "0"}) is None
    assert fb.put_response("X", {}) is None and fb.taker("X") is None
    assert fb.put_response("X", {"symbol": "X", "makerCommissionRate": "0", "takerCommissionRate": "0"})["taker"] == 0.0
    assert fb.taker("X") == 0.0                                       # a real 0 % rate (e.g. WLFI) is kept as 0


def test_risk_cost_estimate_uses_the_symbol_rate_and_says_so():
    from data_agent.config import load_config
    from risk_agent.manager import RiskManager
    rm = RiskManager(load_config("config.yaml"), mode="PAPER")
    base, src = rm.sym_costs("BTCUSDT")
    assert src == rm.cost_source and base["taker_fee_bps"] == rm.costs["taker_fee_bps"]
    rm.fee_rate_fn = {"BTCUSDT": 0.0004, "WLFIUSDT": 0.0}.get
    c, src = rm.sym_costs("BTCUSDT")
    assert src == "BINANCE_COMMISSION_RATE" and c["taker_fee_bps"] == pytest.approx(4.0)
    assert c["cost_ratio"] == pytest.approx(base["cost_ratio"] - 2 * (base["taker_fee_bps"] - 4.0) / 10000)
    assert rm.sym_costs("WLFIUSDT")[0]["taker_fee_bps"] == 0.0
    assert rm.sym_costs("HYPEUSDT") == (rm.costs, rm.cost_source)    # unknown -> configured model
    assert rm.costs["taker_fee_bps"] == base["taker_fee_bps"]        # the configured model itself is unchanged


def test_execution_estimates_and_break_even_follow_the_symbol_rate_and_late_entry_commission():
    from types import SimpleNamespace
    from execution_agent.demo import DemoMixin

    class A(DemoMixin):
        def _dirty(self, **k):
            self.dirty = True
    a = A()
    a.x = SimpleNamespace(taker_fee_rate=0.0005)
    a.exchange = SimpleNamespace(taker_rate={"BTCUSDT": 0.0004}.get)
    a.risk = None
    assert a.demo_fee_rate("BTCUSDT") == (0.0004, "BINANCE_COMMISSION_RATE")
    assert a.demo_fee_rate("HYPEUSDT") == (0.0005, "CONFIG")
    pos = {"symbol": "BTCUSDT", "entry_fees": 0.69, "exchange": {"entry_commission_usdt": None, "commission_status": "NO_FILLS",
                                                                  "funding_usdt": 0.0, "funding_status": "OK"}}
    assert a.demo_costs(pos)["fee_rate"] == 0.0004 and a.demo_costs(pos)["fee_rate_source"] == "BINANCE_COMMISSION_RATE"
    assert "ENTRY_COMMISSION_NO_FILLS" in a.demo_costs(pos)["missing"]    # entry commission not known yet: no BE
    tr = {"state": "OPEN", "entry_commission_usdt": 0.552, "entry_commission_status": "OK"}
    a._demo_follow(pos, tr, 1000)
    assert pos["exchange"]["entry_commission_usdt"] == 0.552 and pos["entry_fees"] == 0.552 and a.dirty
    assert not any(m.startswith("ENTRY_COMMISSION") for m in a.demo_costs(pos)["missing"])


def test_ledger_cross_checks_the_adapter_commission_and_the_report_shows_the_result():
    from binance_link.ledger import reconcile_cycle
    from reports.daily import reconcile_summary, _adapter_line
    legs = [{"role": "ENTRY", "trade_id": 1, "qty": 1.0, "price": 100.0, "time_ms": 1, "realized_pnl": 0.0,
             "commission": 0.04, "commission_asset": "USDT", "share": 1.0},
            {"role": "EXIT", "trade_id": 2, "qty": 1.0, "price": 101.0, "time_ms": 2, "realized_pnl": 1.0,
             "commission": 0.0404, "commission_asset": "USDT", "share": 1.0}]
    c = {"symbol": "XUSDT", "status": "CLOSED", "opened_ms": 1, "closed_ms": 2, "legs": legs, "origin": "BOT",
         "entry_avg": 100.0, "entry_qty": 1.0}
    bot = {"entry_qty": 1.0, "entry_commission_usdt": 0.04, "entry_commission_status": "OK",
           "exit_commission_usdt": 0.0808, "exit_commission_status": "OK"}        # adapter counted a foreign fill
    reconcile_cycle(c, [], None, None, None, 10, bot_trade=bot)
    assert c["income_checks"]["adapter_commission_diff_usdt"] == pytest.approx(-0.0404)
    assert c["signed_commission_usdt"] == pytest.approx(-0.0804)                  # the report keeps the ledger value
    rows = [{"symbol": "XUSDT", "cycle_id": "c1", "reconciliation": "COMPLETE", "gross_pnl_usdt": 1.0,
             "commission_usdt": -0.0804, "funding_usdt": 0.0, "net_pnl_usdt": 0.9196, "adapter_commission_diff_usdt": -0.0404},
            {"symbol": "YUSDT", "cycle_id": "c2", "reconciliation": "COMPLETE", "gross_pnl_usdt": 1.0,
             "commission_usdt": -0.08, "funding_usdt": 0.0, "net_pnl_usdt": 0.92, "adapter_commission_diff_usdt": 0.0}]
    f = reconcile_summary(rows)
    assert f["adapter_commission_checked_n"] == 2 and f["adapter_commission_mismatch_n"] == 1
    assert "1 tanesinde FARK" in _adapter_line(f) and "XUSDT" in _adapter_line(f)
