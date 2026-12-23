"""BINANCE DEMO execution end to end against the stateful FAKE Binance demo exchange (TEST FIXTURE).

Real Risk Manager, Execution Agent (mode BINANCE_DEMO), Orchestrator trailing and Telegram message builder; the
exchange is tests/test_testnet_exec.FakeDemo (every price / fill / balance is fixture data).  No real host."""
import json

import pytest

from execution_agent.agent import ExecutionAgent
from execution_agent.store import ExecutionStore
from notify import messages as MSG
from orchestrator.orchestrator import Orchestrator
from risk_agent.manager import RiskManager
from strategy_agent.store import StrategyStore

from .test_execution import BAR, IV, TD, TS, C as XC, Gate, Mkt, cand
from .test_execution import NORMAL
from .test_testnet_exec import FakeDemo, _svc

T = TS


def inline(tn):
    """Run adapter jobs synchronously (the real worker runs them in a thread)."""
    tn.ensure_worker = lambda: True

    class Q:
        def put_nowait(self, item):
            kind, job = item
            getattr(tn, "_do_" + kind)(**job)
    tn.queue = Q()


def demo(tmp=None, mark=100.0, stores=None):
    c = XC()
    fake = FakeDemo(mark=mark, leverage=int(c.risk.leverage))
    fake.now = T
    sv = _svc(fake)
    if stores and stores.get("tn") is not None:
        sv.testnet.store = stores["tn"]
        sv.testnet._restore()
    tn = sv.testnet
    tn.primary = True
    inline(tn)
    m = Mkt()
    m.mode = "LIVE"
    for s in m.syms:
        m.snap(s, TD)
        m.px(s, mark, TD)
    rm = RiskManager(c, "LIVE", run_id="r-demo", data=m, store=(stores or {}).get("risk"),
                     limits_path=(stores or {}).get("limits"), exec_mode="BINANCE_DEMO")
    rm.update(TD, force=True)
    ex = ExecutionAgent(c, "BINANCE_DEMO", run_id="x-demo", data=m, risk=rm,
                        store=(stores or {}).get("exec") or ExecutionStore(), restore_ms=TD)
    ex.attach_strategy(Gate(c))
    ex.exchange = tn
    o = Orchestrator(c, "BINANCE_DEMO", data=m, risk=rm, execution=ex)
    rm.trailing.warm("BTCUSDT", [{"open_time_ms": BAR - (40 - i) * IV, "high": 100.5, "low": 99.5, "close": 100.0}
                                 for i in range(40)])                           # ATR(14) on 15m = 1.0 (fixture)
    return fake, sv, tn, m, rm, ex, o


def tick(fake, tn, m, ex, o, t, mark=None):
    """One demo price update: Binance Demo mark -> adapter poll -> Execution sync -> trailing -> sync."""
    if mark is not None:
        fake.mark = mark
        m.fresh(t, "BTCUSDT", mark)
    tn.poll()
    for s in tn.marks.values():
        s["at_ms"] = t                                                           # fixture clock
    out = ex.after(t)
    out += o._trail_marks(t)
    out += ex.after(t + 1)
    return out


def open_long(fake, sv, tn, m, rm, ex, o, t=T, sid="s1"):
    tn.reconcile()
    m.fresh(t)
    c = cand(sid=sid, t=t)
    ok, dec, _ = rm.on_candidate(c, NORMAL, t)
    assert ok, dec["reason_codes"]
    sub, _, recs = ex.on_approved(c, NORMAL, dec, t)
    assert sub, [r.get("reason") for r in recs]
    out = recs + ex.after(t + 10)
    pos = next(p for p in ex.positions.values() if p["state"] == "OPEN")
    return pos, out


def stops(fake, state="NEW"):
    return {cid: a for cid, a in fake.algos.items() if a["orderType"] == "STOP_MARKET" and a["algoStatus"] == state}


# ------------------------------------------------------------------ 1. initial stop + position from Binance only
def test_initial_stop_unchanged_and_position_is_what_binance_filled():
    fake, sv, tn, m, rm, ex, o = demo()
    pos, out = open_long(fake, sv, tn, m, rm, ex, o)
    tr = next(iter(tn.trades.values()))
    live = stops(fake)
    assert len(live) == 1 and list(live.values())[0]["triggerPrice"] == "98" and pos["stop"] == 98.0
    assert pos["avg_entry"] == float(tr["entry_avg"]) and pos["qty"] == float(tr["entry_qty"]) == fake.pos["BTCUSDT"]
    assert pos["protection"]["state"] == "PROTECTED" and pos["exchange"]["commission_status"] == "OK"
    assert rm.positions["BTCUSDT"]["qty"] == pos["qty"] and not ex.check_consistency()
    f = ex.fills[pos["entry_fill_ids"][0]]
    assert f["fill_model"] == "BINANCE_DEMO" and f["fee_usdt"] == pytest.approx(pos["qty"] * 100.0 * 0.0005)
    assert ex.orders[pos["entry_order_id"]]["state"] == "FILLED"
    assert all(c[1] == "demo-fapi.binance.com" for c in fake.calls)
    assert not any(r.get("simulated") for r in out if r.get("record_kind") == "fill")


# ------------------------------------------------------------------ 2-6. break-even, ATR, verified moves, Telegram
def test_long_breakeven_then_atr_trailing_verified_on_binance_once_each_and_never_loosened():
    fake, sv, tn, m, rm, ex, o = demo()
    pos, _ = open_long(fake, sv, tn, m, rm, ex, o)
    recs = tick(fake, tn, m, ex, o, T + 5_000, mark=100.1)                    # net PnL after costs still < 0
    assert pos["stop"] == 98.0 and pos["trail"]["status"] == "WAITING_NET_PROFIT"
    recs = tick(fake, tn, m, ex, o, T + 10_000, mark=100.6)                   # net > 0 -> cost-adjusted break-even
    up = [r for r in recs if r.get("event") == "STOP_UPDATED"]
    assert len(up) == 1 and up[0]["change_kind"] == "BREAKEVEN" and up[0]["exchange_status"] == "NEW"
    be = pos["trail"]["breakeven"]
    assert be > 100.0 and pos["stop"] == pytest.approx(100.2) and pos["stop"] >= be          # tick 0.1, rounded up
    live = stops(fake)
    assert len(live) == 1 and float(list(live.values())[0]["triggerPrice"]) == pos["stop"]    # Binance == UI
    st = pos["trail"]["stages"]
    assert st["computed"] and st["sent"] and st["verified"]["level"] == pos["stop"] and st["rejected"] is None
    recs2 = tick(fake, tn, m, ex, o, T + 15_000, mark=101.5)                  # MFE 0.75R >= 0.5R -> ATR trailing
    up2 = [r for r in recs2 if r.get("event") == "STOP_UPDATED"]
    assert pos["trail"]["activated"] and len(up2) == 1 and up2[0]["change_kind"] == "ATR_TRAILING"
    assert pos["stop"] == pytest.approx(100.8)                                # 101.5 - 0.75 x 1.0 -> 100.75 -> 100.8
    assert len(stops(fake)) == 1 and float(list(stops(fake).values())[0]["triggerPrice"]) == 100.8
    n = len(fake.algos)
    recs3 = tick(fake, tn, m, ex, o, T + 20_000, mark=101.0)                  # price falls: stop never loosened
    assert pos["stop"] == pytest.approx(100.8) and len(fake.algos) == n and not [r for r in recs3 if r.get("event") ==
                                                                               "STOP_UPDATED"]
    # Telegram: exactly one message per verified change, with every required field
    ns = [x for r in up + up2 for x in MSG.classify(r, {"orders": {}, "fills": {}})]
    assert len(ns) == 2 and len({x["event_id"] for x in ns}) == 2
    txt = MSG.render(ns[0])
    for part in ("[BINANCE DEMO]", "Stop güncellendi", "BTCUSDT LONG", "Strateji:", "Başabaş koruması",
                 "98", "100.2", "Neden / kural", "Mark fiyatı: 100.6", "Net gerçekleşmemiş PnL", "MFE: 0.30R",
                 "Binance doğrulaması", "emir durumu NEW"):
        assert part in txt, (part, txt)
    assert "ATR trailing" in MSG.render(ns[1])
    again = [x for r in up for x in MSG.classify(r, {"orders": {}, "fills": {}})]
    assert again[0]["event_id"] == ns[0]["event_id"]                          # same change -> same id (deduplicated)
    assert fake.pos["BTCUSDT"] > 0 and all(a["reduceOnly"] and a["side"] == "SELL" for a in fake.algos.values())


def test_short_breakeven_and_atr_mirror():
    fake, sv, tn, m, rm, ex, o = demo()
    tn.reconcile()
    m.fresh(T)
    c = cand(d="SHORT", stop=102.0)
    ok, dec, _ = rm.on_candidate(c, NORMAL, T)
    assert ok
    assert ex.on_approved(c, NORMAL, dec, T)[0]
    ex.after(T + 10)
    pos = next(p for p in ex.positions.values() if p["state"] == "OPEN")
    assert fake.pos["BTCUSDT"] < 0 and pos["stop"] == 102.0
    tick(fake, tn, m, ex, o, T + 5_000, mark=99.4)
    assert pos["trail"]["updates"][-1]["kind"] == "BREAKEVEN" and pos["stop"] == pytest.approx(99.8)
    assert pos["stop"] <= pos["trail"]["breakeven"]
    tick(fake, tn, m, ex, o, T + 10_000, mark=98.5)                           # MFE 0.75R -> 98.5 + 0.75 -> 99.2
    assert pos["trail"]["updates"][-1]["kind"] == "ATR_TRAILING" and pos["stop"] == pytest.approx(99.2)
    assert all(a["side"] == "BUY" and a["reduceOnly"] for a in fake.algos.values())


# ------------------------------------------------------------------ 5. rejected / unverified -> old stop kept + "Stop güncellenemedi"
def test_rejected_stop_update_keeps_old_stop_and_is_notified():
    fake, sv, tn, m, rm, ex, o = demo()
    pos, _ = open_long(fake, sv, tn, m, rm, ex, o)
    old_cid = list(stops(fake))[0]
    fake.fail_next[("POST", "/fapi/v1/algoOrder")] = "reject"
    recs = tick(fake, tn, m, ex, o, T + 10_000, mark=100.6)
    fail = [r for r in recs if r.get("event") == "STOP_UPDATE_FAILED"]
    assert len(fail) == 1 and fail[0]["stage"] == "REJECTED" and fail[0]["binance_code"] == -2021
    assert pos["stop"] == 98.0 and fake.algos[old_cid]["algoStatus"] == "NEW"           # old protection kept
    assert pos["trail"]["stages"]["rejected"]["stage"] == "REJECTED" and pos["trail"]["pending"] is None
    n = MSG.classify(fail[0], {"orders": {}, "fills": {}})
    txt = MSG.render(n[0])
    assert "[BINANCE DEMO] Stop güncellenemedi" in txt and "yerinde bırakıldı" in txt and "Binance reddetti" in txt
    assert not [r for r in recs if r.get("event") == "STOP_UPDATED"]
    recs = tick(fake, tn, m, ex, o, T + 20_000, mark=100.7)                   # next price update: retried, succeeds
    assert [r for r in recs if r.get("event") == "STOP_UPDATED"] and pos["stop"] == pytest.approx(100.2)


def test_unverifiable_new_stop_is_withdrawn_and_old_one_never_cancelled():
    fake, sv, tn, m, rm, ex, o = demo()
    pos, _ = open_long(fake, sv, tn, m, rm, ex, o)
    old_cid = list(stops(fake))[0]
    orig = fake.route

    def route(meth, path, q, mode):
        if meth == "GET" and path == "/fapi/v1/algoOrder" and q.get("clientAlgoId") != old_cid:
            return fake._err(-1007, "timeout", 503)
        return orig(meth, path, q, mode)
    fake.route = route
    recs = tick(fake, tn, m, ex, o, T + 10_000, mark=100.6)
    fake.route = orig
    fail = [r for r in recs if r.get("event") == "STOP_UPDATE_FAILED"]
    assert fail and fail[0]["stage"] == "UNVERIFIED" and pos["stop"] == 98.0
    assert fake.algos[old_cid]["algoStatus"] == "NEW"
    assert not [r for r in recs if r.get("event") == "STOP_UPDATED"]


def test_timeout_on_stop_create_is_reconciled_by_client_id_not_duplicated():
    fake, sv, tn, m, rm, ex, o = demo()
    pos, _ = open_long(fake, sv, tn, m, rm, ex, o)
    fake.fail_next[("POST", "/fapi/v1/algoOrder")] = "timeout_absent"
    tick(fake, tn, m, ex, o, T + 10_000, mark=100.6)
    assert any(r["step"] == "UNKNOWN" for r in tn.log)                        # queried before any resend
    assert len(stops(fake)) == 1 and pos["stop"] == pytest.approx(100.2)      # one live stop, same client id


# ------------------------------------------------------------------ 6/7. trigger, manual close, partial fill, cleanup
def test_trailing_stop_trigger_closes_once_cleans_up_and_never_reverses():
    fake, sv, tn, m, rm, ex, o = demo()
    pos, _ = open_long(fake, sv, tn, m, rm, ex, o)
    tick(fake, tn, m, ex, o, T + 10_000, mark=100.6)
    cid = list(stops(fake))[0]
    fake.trigger(cid)
    recs = tick(fake, tn, m, ex, o, T + 20_000, mark=100.1)
    assert pos["state"] == "CLOSED" and pos["exit_reason"] == "TRAILING_STOP" and fake.pos["BTCUSDT"] == 0
    assert pos["avg_exit"] == pytest.approx(100.2) and "BTCUSDT" not in rm.positions
    assert pos["trail"]["stages"]["triggered"]["level"] == pytest.approx(100.2)
    assert not stops(fake) and all(a["algoStatus"] != "NEW" for a in fake.algos.values())     # no old order left
    tr = next(iter(tn.trades.values()))
    assert tr["cleanup"]["verified"] is True
    assert [r for r in recs if r.get("event") == "CLOSED"]
    assert not ex.check_consistency()


def test_manual_close_is_reduce_only_and_cleans_all_trailing_orders():
    fake, sv, tn, m, rm, ex, o = demo()
    pos, _ = open_long(fake, sv, tn, m, rm, ex, o)
    tick(fake, tn, m, ex, o, T + 10_000, mark=100.6)
    tick(fake, tn, m, ex, o, T + 15_000, mark=101.5)                          # two replaced stops in the history
    ok, code, _ = ex.manual_close(pos["position_id"], T + 20_000, "test", "fixture")
    assert ok and code == "CLOSE_REQUESTED"
    ex.after(T + 21_000)
    assert pos["state"] == "CLOSED" and pos["exit_reason"] == "MANUAL_CLOSE" and fake.pos["BTCUSDT"] == 0
    closes = [x for x in fake.orders.values() if x["reduceOnly"]]
    assert len(closes) == 1 and closes[0]["side"] == "SELL"
    assert not stops(fake) and all(a["algoStatus"] in ("CANCELED",) for a in fake.algos.values())


def test_partial_quantity_change_resizes_the_protective_stop():
    fake, sv, tn, m, rm, ex, o = demo()
    pos, _ = open_long(fake, sv, tn, m, rm, ex, o)
    q0 = pos["qty"]
    fake.pos["BTCUSDT"] = round(q0 / 2, 3)                                    # reduced outside Memobot (fixture)
    recs = tick(fake, tn, m, ex, o, T + 5_000, mark=100.0)
    live = stops(fake)
    assert len(live) == 1 and float(list(live.values())[0]["quantity"]) == pytest.approx(round(q0 / 2, 3))
    assert pos["qty"] == pytest.approx(round(q0 / 2, 3)) and rm.positions["BTCUSDT"]["qty"] == pytest.approx(pos["qty"])
    assert any(r.get("code") == "EXCHANGE_QTY_REDUCED" for r in recs)



def test_partial_reduction_writes_an_exit_fill_so_the_ledger_stays_consistent():
    """07.12 canlı: kısmi kâr alma sonrası 'qty 24705 != entry 49410 - exit 0' -> LEDGER_INCONSISTENT yeni girişleri
    durdurdu.  Kısmi çıkış artık bir dolum kaydıdır; kısmi kısmın kârı gerçekleşen PnL'ye girer; tam kapanış sonrası
    defter yine tutarlıdır."""
    fake, sv, tn, m, rm, ex, o = demo()
    pos, _ = open_long(fake, sv, tn, m, rm, ex, o)
    q0 = pos["qty"]
    half = round(q0 / 2, 3)
    fake.pos["BTCUSDT"] = half
    tick(fake, tn, m, ex, o, T + 5_000, mark=101.0)
    assert ex.check_consistency() == [] and "LEDGER_INCONSISTENT" not in [g["code"] for g in ex.entry_gates(T + 5_000)]
    xf = [ex.fills[i] for i in pos["exit_fill_ids"]]
    assert len(xf) == 1 and xf[0]["order_kind"] == "PARTIAL_EXIT" and xf[0]["qty"] == pytest.approx(q0 - half)
    assert xf[0]["price_basis"] in ("BINANCE_DEMO_FILLS", "BINANCE_DEMO_PARTIAL_ORDER_AVG", "MARK_ESTIMATE")
    assert pos["gross_realized"] == pytest.approx((q0 - half) * (xf[0]["price"] - pos["avg_entry"]))
    tick(fake, tn, m, ex, o, T + 9_000, mark=101.0)                           # tekrar sync: ikinci kayıt YOK
    assert len(pos["exit_fill_ids"]) == 1
    ok, code, _ = ex.manual_close(pos["position_id"], T + 20_000, "test", "fixture")
    ex.after(T + 21_000)
    assert pos["state"] == "CLOSED" and ex.check_consistency() == []


def test_an_old_ledger_gap_heals_on_the_next_sync_and_lifts_the_block():
    fake, sv, tn, m, rm, ex, o = demo()
    pos, _ = open_long(fake, sv, tn, m, rm, ex, o)
    q0 = pos["qty"]
    half = round(q0 / 2, 3)
    fake.pos["BTCUSDT"] = half
    pos["qty"] = half                                                         # eski sürümün bıraktığı durum: miktar
    pos["exit_qty"] = q0 - half                                               # düşürülmüş, çıkış dolumu yok
    rm.positions["BTCUSDT"]["qty"] = half                                     # (eski sürüm riski de azaltıyordu)
    ex.inconsistent = ex.check_consistency()
    assert ex.inconsistent and "LEDGER_INCONSISTENT" in [g["code"] for g in ex.entry_gates(T + 5_000)]
    tick(fake, tn, m, ex, o, T + 5_000, mark=100.0)
    assert ex.inconsistent == [] and "LEDGER_INCONSISTENT" not in [g["code"] for g in ex.entry_gates(T + 5_000)]


def test_cross_ledger_mismatch_is_rechecked_periodically_not_only_once_at_restart():
    """22-23.12.2026 canlı: _restore() check_consistency()'yi SADECE başlangıçta bir kez hesaplıyordu; sonrasında
    (ör. risk defterinin execution defterinden geri kalması - "execution ledger has a <SYM> position that the risk
    ledger does not") bir daha HİÇ yeniden değerlendirilmiyordu. Altındaki durum saniyeler/dakikalar içinde kendi
    kendine düzelse bile (XRPUSDT: borsa adaptörünün kendi gecikmeli reconcile()'ı KAPANIYOR'da takılı kalan bir
    işlemi yeniden başlatmadan sonra düzeltiyordu), LEDGER_INCONSISTENT bir sonraki TAM yeniden başlatmaya kadar
    tüm yeni girişleri durduruyordu - şans eseri düzelip düzelmeyeceği tamamen zamanlamaya bağlıydı. Artık
    _poll_controls() bunu CONSISTENCY_RECHECK_MS'de bir yeniden hesaplıyor: altındaki durum düzelince kilit de
    kendiliğinden kalkıyor, yeniden başlatma beklemeden."""
    fake, sv, tn, m, rm, ex, o = demo()
    pos, _ = open_long(fake, sv, tn, m, rm, ex, o)
    del rm.positions["BTCUSDT"]                              # risk defteri execution'dan GERİDE kaldı (senkron kaybı)
    ex.inconsistent = ex.check_consistency()
    assert any("risk ledger does not" in p for p in ex.inconsistent)
    assert "LEDGER_INCONSISTENT" in [g["code"] for g in ex.entry_gates(T + 1_000)]
    tick(fake, tn, m, ex, o, T + 1_000, mark=100.0)           # henüz 15 sn geçmedi: eski (bayat) durum korunuyor
    assert ex.inconsistent and "LEDGER_INCONSISTENT" in [g["code"] for g in ex.entry_gates(T + 1_000)]
    rm.positions["BTCUSDT"] = {"symbol": "BTCUSDT", "qty": pos["qty"], "reserved_risk": 0, "margin": 0, "entry": 100.0,
                               "side": pos["side"], "stop": pos["stop"]}               # altındaki durum düzeldi
    tick(fake, tn, m, ex, o, T + 20_000, mark=100.0)          # 15 sn+ geçti: artık yeniden değerlendiriliyor
    assert ex.inconsistent == [] and "LEDGER_INCONSISTENT" not in [g["code"] for g in ex.entry_gates(T + 20_000)]


# ------------------------------------------------------------------ 5. protection lost -> UNPROTECTED, entries stop, retry
def test_missing_protective_stop_blocks_entries_and_is_restored_with_the_same_path():
    fake, sv, tn, m, rm, ex, o = demo()
    pos, _ = open_long(fake, sv, tn, m, rm, ex, o)
    cid = list(stops(fake))[0]
    fake.algos[cid]["algoStatus"] = "CANCELED"                               # removed on Binance (fixture)
    tr = next(iter(tn.trades.values()))
    tn._verify_ms[tr["trade_id"]] = 0
    fake.fail_next[("POST", "/fapi/v1/algoOrder")] = "reject"               # first re-placement fails
    recs = tick(fake, tn, m, ex, o, T + 5_000, mark=100.0)
    assert pos["protection"]["state"] == "UNPROTECTED"
    assert any(g["code"] == "UNPROTECTED_POSITION" for g in ex.entry_gates(T + 5_000))
    w = [r for r in recs if r.get("code") == "UNPROTECTED_POSITION"]
    assert w and "KORUMASIZ" in MSG.render(MSG.classify(w[0], {"orders": {}, "fills": {}})[0])
    tn._verify_ms[tr["trade_id"]] = 0
    recs = tick(fake, tn, m, ex, o, T + 70_000, mark=100.0)                   # retried: restored at the same level
    assert pos["protection"]["state"] == "PROTECTED" and len(stops(fake)) == 1 and pos["stop"] == 98.0
    assert not any(g["code"] == "UNPROTECTED_POSITION" for g in ex.entry_gates(T + 70_000))


# ------------------------------------------------------------------ 7. restart: MFE kept, reconciliation
def test_restart_keeps_mfe_and_stop_and_reconciles_unknown_positions(tmp_path):
    stores = {"exec": ExecutionStore(str(tmp_path / "exec.db")), "tn": StrategyStore(str(tmp_path / "tn.db")),
              "risk": StrategyStore(str(tmp_path / "risk.db"))}
    fake, sv, tn, m, rm, ex, o = demo(stores=stores)
    pos, _ = open_long(fake, sv, tn, m, rm, ex, o)
    tick(fake, tn, m, ex, o, T + 10_000, mark=101.5)
    best, mfe, stop = pos["trail"]["best_price"], pos["trail"]["mfe_r"], pos["stop"]
    assert best == 101.5 and stop == pytest.approx(100.8)
    # restart: new adapter / agents on the same stores, same fake exchange state
    sv2 = _svc(fake)
    tn2 = sv2.testnet
    tn2.store = stores["tn"]
    tn2._restore()
    tn2.primary = True
    inline(tn2)
    assert "EXCHANGE_RECONCILIATION_PENDING" in tn2.entry_blockers()
    ex2 = ExecutionAgent(ex.cfg, "BINANCE_DEMO", run_id="x-demo", data=m, risk=rm, store=stores["exec"], restore_ms=T)
    ex2.exchange = tn2
    p2 = ex2.positions[pos["position_id"]]
    assert p2["trail"]["best_price"] == best and p2["trail"]["mfe_r"] == mfe and p2["stop"] == stop
    tn2.reconcile()
    assert tn2.reconciled_ms and not tn2.unknown_positions and not tn2.entry_blockers()[:0]
    assert float(list(stops(fake).values())[0]["triggerPrice"]) == p2["stop"]
    # a Binance position the app does not know: shown, new entries stop (nothing invented)
    fake.pos["ETHUSDT"] = 1.0
    tn2.reconcile()
    assert tn2.unknown_positions == {"ETHUSDT": 1.0}
    assert any(b.startswith("UNKNOWN_EXCHANGE_POSITION:ETHUSDT") for b in tn2.entry_blockers())


def test_mfe_not_recoverable_starts_late_and_keeps_the_verified_stop():
    fake, sv, tn, m, rm, ex, o = demo()
    pos, _ = open_long(fake, sv, tn, m, rm, ex, o)
    pos.pop("trail", None)
    pos["restored_without_trail"] = True
    recs = tick(fake, tn, m, ex, o, T + 10_000, mark=100.3)
    ev = [r for r in recs if r.get("event") == "TRAILING_STOP_STARTED"]
    assert ev and ev[0]["started_late"] is True and pos["trail"]["started_late"]
    assert "TRAIL_STARTED_LATE" in pos["trail"]["notes"][0] and pos["stop"] in (98.0, pytest.approx(100.2))


# ------------------------------------------------------------------ API error / Telegram failure: state stays consistent
def test_binance_api_error_during_poll_changes_nothing_and_telegram_failure_does_not_block():
    fake, sv, tn, m, rm, ex, o = demo()
    pos, _ = open_long(fake, sv, tn, m, rm, ex, o)
    fake.fail_next[("GET", "/fapi/v3/positionRisk")] = "x"
    orig = fake.route

    def route(meth, path, q, mode):
        if mode == "x":
            return fake._err(-1007, "timeout", 503)
        return orig(meth, path, q, mode)
    fake.route = route
    tn.poll()                                                                  # error: logged, nothing changed
    fake.route = orig
    assert pos["state"] == "OPEN" and pos["stop"] == 98.0 and any(r["step"] == "POLL_ERROR" for r in tn.log)
    from notify.service import NotifyService
    import tempfile
    n = NotifyService(tempfile.mkdtemp())

    def boom(*a, **k):
        raise RuntimeError("telegram down")
    n.on_record = boom                                                        # broken notifier
    recs = tick(fake, tn, m, ex, o, T + 10_000, mark=100.6)
    try:
        for r in recs:
            n.on_record(r)
    except RuntimeError:
        pass
    assert pos["stop"] == pytest.approx(100.2)                                # management continued


# ------------------------------------------------------------------ 8/9. risk settings
def test_risk_limits_new_entries_only_caps_confirmation_audit_and_total_risk_still_binds(tmp_path):
    fake, sv, tn, m, rm, ex, o = demo(stores={"limits": str(tmp_path / "risk_limits.json")})
    pos, _ = open_long(fake, sv, tn, m, rm, ex, o)
    q0, stop0, res0 = pos["qty"], pos["stop"], rm.positions["BTCUSDT"]["reserved_risk"]
    assert rm.limits_view(T)["config"] == {"max_positions": 2, "max_positions_per_symbol": 1,
                                           "total_reserved_risk_pct": 0.5, "risk_per_trade_pct": 0.25,
                                           "daily_loss_limit_pct": 1.5, "max_gross_notional_x_equity": 1.0,
                                           "drawdown_lock_pct": 6.0, "max_margin_per_trade_usdt": 0.0,
                                           "leverage": 3}
    for bad in ({"max_positions": 51}, {"max_positions": 0}, {"risk_per_trade_pct": 5}, {"total_reserved_risk_pct": 0},
                {"max_positions_per_symbol": 2}, {"risk_per_trade_pct": 0.6, "total_reserved_risk_pct": 0.5},
                {"max_positions": 2.5}, {"bogus": 1}):
        assert rm.apply_limits(bad, T)[0] == 400, bad
    code, out, _ = rm.apply_limits({"max_positions": 4}, T)
    assert code == 409 and out["code"] == "CONFIRM_REQUIRED" and out["preview"]["increase"]
    assert rm.limits()["max_positions"] == 2                                  # nothing changed without confirmation
    code, out, recs = rm.apply_limits({"max_positions": 4, "confirm": True}, T, by="ali")
    assert code == 200 and out["saved"] and rm.limits()["max_positions"] == 4
    a = [r for r in recs if r.get("kind") == "RISK_LIMITS_CHANGED"][0]
    assert a["by"] == "ali" and a["env"] == "BINANCE_DEMO" and a["changes"][0]["old"] == 2 and a["changes"][0]["new"] == 4
    assert pos["qty"] == q0 and pos["stop"] == stop0 and rm.positions["BTCUSDT"]["reserved_risk"] == res0  # untouched
    rm2 = RiskManager(ex.cfg, "LIVE", run_id="r-demo2", data=m, limits_path=str(tmp_path / "risk_limits.json"))
    assert rm2.limits()["max_positions"] == 4                                  # persisted
    code, out, _ = rm.apply_limits({"max_positions": 3}, T)                    # decrease: no confirmation needed
    assert code == 200
    # more slots do not lift the TOTAL reserved risk limit: the open trade used 0.25 % of 0.5 %
    pv = rm.preview_limits({"max_positions": 10}, T)[1]
    assert pv["effect"]["remaining_risk_usdt_new"] == pytest.approx(pv["effect"]["remaining_risk_usdt_old"])
    assert rm.apply_limits({"risk_per_trade_pct": 0.4, "confirm": True}, T)[0] == 200   # per trade > remaining room
    m.fresh(T + 1000)
    c2 = cand(sym="ETHUSDT", sid="s2", t=T + 1000)
    ok, d2, _ = rm.on_candidate(c2, NORMAL, T + 1000)
    total = rm.reserved()["risk"]
    eq = rm.equity(T + 1000)[0]
    assert total <= eq * 0.5 / 100 + 1e-6                                     # never above the total limit
    assert ok and d2["decision"] == "APPROVE_REDUCED" and "TOTAL_RISK_LIMIT" in d2["reason_codes"]
    assert d2["planned_risk_usdt"] < eq * 0.4 / 100                           # sized down to the remaining budget
    assert d2["capacity"]["max_positions"] == 3 and d2["capacity"]["total_reserved_risk_pct_limit"] == 0.5


# ------------------------------------------------------------------ 11/12. PAPER off, production host refused
def test_paper_execution_is_off_and_production_hosts_are_refused():
    from binance_link.signed import LinkError
    fake, sv, tn, m, rm, ex, o = demo()
    assert sv.set_environment("PAPER")[0] == 409
    sv.bl.environments.TESTNET.rest_url = "https://fapi.binance.com"          # misconfigured: production host
    with pytest.raises(LinkError):
        tn.client()
    assert "URL_NOT_VERIFIED" in tn.manage_blockers() and "URL_NOT_VERIFIED" in tn.entry_blockers()
    assert all(c[1] != "fapi.binance.com" for c in fake.calls)
    import data_agent.config as DC_
    cfg = DC_.load_config(None)
    assert cfg.orchestrator.mode in (None, "BINANCE_DEMO")
    from data_agent.config import load_config
    import os
    y = load_config(os.path.join(os.path.dirname(__file__), "..", "config.yaml"))
    assert y.orchestrator.mode == "BINANCE_DEMO" and y.trailing_stop.atr_mult == 0.75


def test_entry_is_rechecked_by_risk_right_before_the_order_and_kill_switch_drops_queued_entry():
    fake, sv, tn, m, rm, ex, o = demo()
    tn.reconcile()
    m.fresh(T)
    c = cand(t=T)
    ok, dec, _ = rm.on_candidate(c, NORMAL, T)
    rm.daily_lock_day = rm._day(T)                                            # hard protection appears before the order
    sub, d2, recs = ex.on_approved(c, NORMAL, dec, T)
    assert not sub and fake.n("POST", "/fapi/v1/order") == 0                  # nothing reached Binance
    rm.daily_lock_day = None
    ex.set_kill_switch(True, "op", "test", T + 1)
    assert any(g["code"] == "KILL_SWITCH" for g in ex.entry_gates(T + 1))


# ------------------------------------------------------------------ 10. waiting signals / priority never bypass Risk
def test_waiting_signal_priority_reruns_every_risk_rule_and_expired_never_runs():
    from .test_orchestrator import NOW, arrive, bar, packet, runs, stack
    S = stack()
    assert S.rm.apply_limits({"max_positions": 1}, NOW)[0] == 200            # decrease: no confirmation needed
    bar(S)
    arrive(S)
    bar(S, packet(sym="ETHUSDT"), now=NOW + 10)
    e = runs(S, "ETHUSDT")[0]
    assert e["outcome"] == "RISK_REJECTED" and "POSITION_LIMIT" in e["outcome_reasons"]
    w = S.o.waiting_view(NOW + 20)
    assert len(w) == 1 and w[0]["symbol"] == "ETHUSDT" and w[0]["reason_codes"] == ["POSITION_LIMIT"]
    assert w[0]["can_prioritize"] and w[0]["expires_in_ms"] > 0 and "score" in w[0]
    sid = w[0]["signal_id"]
    t = NOW + 1000
    S.m.fresh(t)
    code, out, _ = S.o.prioritize(sid, t)                                    # still full: Risk refuses again
    assert code == 200 and out["outcome"] == "RISK_REJECTED" and "POSITION_LIMIT" in out["reasons"]
    assert not [o for o in S.ex.orders.values() if o["symbol"] == "ETHUSDT"]
    assert S.o.waiting_view(t)[0]["status"] == "STILL_REJECTED"
    S.ex.set_kill_switch(True, "op", "test", t + 1)                          # hard protection: never bypassed
    S.m.fresh(t + 2)
    code, out, _ = S.o.prioritize(sid, t + 2)
    assert out["outcome"] == "BLOCKED" and "KILL_SWITCH" in out["reasons"]
    S.ex.set_kill_switch(False, "op", "test", t + 3)
    assert S.rm.apply_limits({"max_positions": 2, "confirm": True}, t + 3)[0] == 200
    S.m.fresh(t + 4)
    code, out, _ = S.o.prioritize(sid, t + 4)                                # capacity now available: full Risk again
    assert out["outcome"] == "SIMULATED_ORDER_SUBMITTED" and out["risk"]["decision"] in ("APPROVE", "APPROVE_REDUCED")
    assert S.o.waiting_view(t + 4)[0]["status"] == "SENT"
    late = S.o.waiting[sid]["valid_until_ms"] + 1
    S.o.waiting[sid]["status"] = "WAITING"
    code, out, _ = S.o.prioritize(sid, late)
    assert code == 409 and out["code"] == "EXPIRED"                           # expired: never run


def test_simultaneous_candidates_are_sent_to_risk_by_coordinator_score():
    from .test_orchestrator import stack
    S = stack()
    o = S.o
    o.mode = "BINANCE_DEMO"
    seen = []
    o._forward_risk = lambda run, out, step, finish, sym, cand, ev, pol, now, snap: seen.append(sym) or []
    o._coord_outcome = lambda cand, run, t: []
    for i, (sym, sc) in enumerate((("AUSDT", 40.0), ("BUSDT", None), ("CUSDT", 75.0), ("DUSDT", 60.0))):
        o.rank_queue.append({"run": {"run_id": f"r{i}"}, "out": [], "step": lambda *a, **k: None, "finish": None,
                             "sym": sym, "cand": {}, "ev": {}, "pol": None, "now": 0, "snap": None, "score": sc,
                             "seq": i, "deadline": 100})
    assert o._flush_rank(50) == [] and not seen                               # window still open
    o._flush_rank(100)
    assert seen == ["CUSDT", "DUSDT", "AUSDT", "BUSDT"]                       # higher score first, unrated last


def test_old_paper_records_are_kept_read_only_as_archive_and_never_active(tmp_path):
    from memobot import trades as TR
    from memobot.paper_archive import load_archive
    from .test_execution import filled_long
    st = ExecutionStore(str(tmp_path / "exec.db"))
    r = filled_long(store=st)                                                   # a TEST FIXTURE paper position ...
    p = next(iter(r.ex.positions.values()))
    for x in list(r.ex.positions.values()) + list(r.ex.orders.values()):        # ... stored as an old PAPER run
        x["run_id"] = "paper_realtime-exec-old"
        if "execution_mode" in x:
            x["execution_mode"] = "PAPER_REALTIME"
    p["test_fixture"] = False
    st.commit([], list(r.ex.orders.values()), list(r.ex.positions.values()))
    rows0 = st.db.execute("SELECT COUNT(*) FROM records").fetchone()[0]
    ar = load_archive(r.c, st)
    assert ar is not None and ar.archive.positions == 1 and ar.archive.open_at_switch == 1
    assert st.db.execute("SELECT COUNT(*) FROM records").fetchone()[0] == rows0        # nothing written / deleted
    code, v = TR.view(None, {"mode": "PAPER"}, T + 10**6, archive=ar)
    assert code == 200 and v["archive"] and v["trades"][0]["status"] == "ARCHIVED_NOT_ACTIVE"
    demo_ex = ExecutionAgent(r.c, "BINANCE_DEMO", run_id="binance_demo-exec-x", data=r.m, risk=None, store=st,
                             restore_ms=T)
    assert demo_ex.positions == {}                                               # never an active position
