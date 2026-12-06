"""Daily analysis #001 (29.11): position / PnL reconciliation and trade scoring.  FakeCl is the documented-REST
TEST FIXTURE from test_trade_ledger; nothing leaves the machine."""
import pytest

from binance_link import ledger as L

from .test_trade_ledger import H, T0, FakeCl, bot, ledger


def _pos(amount, sym="BTCUSDT"):
    return [{"symbol": sym, "positionSide": "BOTH", "positionAmt": str(amount), "entryPrice": "100", "markPrice": "100",
             "unRealizedProfit": "0", "updateTime": T0}]


def test_fill_after_the_position_read_does_not_create_a_seed_or_mis_split_later_cycles():
    """Root cause of 19 'open' ledger cycles vs 2 Binance positions, 'manual' cycles closed by BOT orders and the
    58R trade: positionRisk read while the trade was open, its exit fill fetched in the same sync -> a fake
    pre-ledger seed; every later cycle of the symbol was split at the wrong quantity."""
    cl = FakeCl()
    cl.order(100, "mbe1")
    cl.fill(1, 100, "BUY", 9.0, 100.0, T0)
    cl.order(101, "mbx1")
    cl.fill(2, 101, "SELL", 9.0, 101.0, T0 + 2 * H, rp=9.0)          # exit happens AFTER the position read below
    cl.order(102, "mbe2")
    cl.fill(3, 102, "SELL", 9.0, 101.0, T0 + 3 * H)                  # next trade: SHORT 9
    cl.order(103, "mbx2")
    cl.fill(4, 103, "BUY", 9.0, 100.0, T0 + 4 * H, rp=9.0)
    lg, clk = ledger()
    lg.positions, lg.positions_ms = [{"symbol": "BTCUSDT", "position_side": "BOTH", "amount": 9.0}], T0 + H
    bt = {**bot("tn-1", oid=100, exit_cids=["mbx1"], entry_qty=9.0), **bot("tn-2", d="SHORT", oid=102, stop=102.0,
                                                                          exit_cids=["mbx2"], entry_qty=9.0)}
    bt["tn-1"]["entry_qty"], bt["tn-2"]["entry_qty"] = 9.0, 9.0
    lg._sync_trades(cl, "BTCUSDT", T0 + 10 * H, bt)
    lg.db.set_cursor("income_ms", T0 + 10 * H)
    lg.rebuild(bt)
    cs = lg.db.cycles(lg.env)
    assert [(c["direction"], c["entry_qty"], c["status"], c["origin"]) for c in cs] == \
        [("LONG", 9.0, "CLOSED", "BOT"), ("SHORT", 9.0, "CLOSED", "BOT")]
    assert all(c["rating_status"] == "RATED" for c in cs) and not [c for c in cs if c.get("pre_ledger")]


def test_stale_cycles_from_an_earlier_split_are_superseded_not_counted():
    cl = FakeCl()
    cl.order(100, "mbe1")
    cl.fill(1, 100, "BUY", 2.0, 100.0, T0)
    lg, clk = ledger()
    bt = bot(oid=100, state="OPEN")
    lg.positions, lg.positions_ms = [{"symbol": "BTCUSDT", "position_side": "BOTH", "amount": 5.0}], T0 + H
    lg.db.add_fill({"env": lg.env, "symbol": "BTCUSDT", "trade_id": 1, "order_id": 100, "side": "BUY", "position_side": "BOTH",
                    "price": 100.0, "qty": 2.0, "realized_pnl": 0.0, "commission": 0.01, "commission_asset": "USDT",
                    "time_ms": T0, "source": "REST"})
    lg.rebuild(bt)                                                    # seed 3.0 (position larger than fills)
    first = {c["cycle_id"] for c in lg.db.cycles(lg.env)}
    lg.positions = [{"symbol": "BTCUSDT", "position_side": "BOTH", "amount": 2.0}]
    lg.rebuild(bt)                                                    # consistent now: no seed
    now = lg.db.cycles(lg.env)
    assert len(now) == 1 and now[0]["entry_qty"] == 2.0 and now[0]["exchange_check"]["state"] == "MATCH"
    assert first - {c["cycle_id"] for c in now}
    assert all(c["status"] == "SUPERSEDED" for c in lg.db.cycles(lg.env, "SUPERSEDED"))


def test_open_cycle_on_a_flat_exchange_is_flagged():
    lg, _ = ledger()
    lg.db.add_fill({"env": lg.env, "symbol": "BTCUSDT", "trade_id": 1, "order_id": 100, "side": "BUY", "position_side": "BOTH",
                    "price": 100.0, "qty": 1.0, "realized_pnl": 0.0, "commission": 0.01, "commission_asset": "USDT",
                    "time_ms": T0, "source": "REST"})
    lg.positions, lg.positions_ms = [], T0 + H                         # Binance: flat (exit fill missing)
    lg.rebuild(bot(oid=100, state="OPEN"))
    [c] = lg.db.cycles(lg.env)
    assert c["status"] == "OPEN" and c["exchange_check"]["state"] == "EXCHANGE_FLAT"


def test_stream_copy_with_another_id_is_dropped_when_rest_has_the_order():
    fills = [{"trade_id": 1, "order_id": 100, "source": "REST", "qty": 1.0},
             {"trade_id": 99, "order_id": 100, "source": "STREAM", "qty": 1.0},
             {"trade_id": 2, "order_id": 101, "source": "STREAM", "qty": 1.0}]
    assert [f["trade_id"] for f in L.dedupe_fills(fills)] == [1, 2]


def test_missing_initial_stop_is_completed_only_from_the_verified_bot_record_and_qty_mismatch_is_unrated():
    cl = FakeCl()
    cl.order(100, "mbe")
    cl.fill(1, 100, "BUY", 2.0, 100.0, T0)
    cl.order(101, "mbx")
    cl.fill(2, 101, "SELL", 2.0, 102.0, T0 + H, rp=4.0)
    lg, _ = ledger()
    bt = bot(oid=100, stop=None, exit_cids=["mbx"])
    bt["tn-1"]["stop"] = {"client_id": "mbsX", "version": 1, "price": 99.0, "verified_ms": T0 + 1}
    # an old write-once snapshot without an initial stop (taken during the entry, before the stop existed)
    lg.db.add_fill({"env": lg.env, "symbol": "BTCUSDT", "trade_id": 1, "order_id": 100, "side": "BUY",
                    "position_side": "BOTH", "price": 100.0, "qty": 2.0, "realized_pnl": 0.0, "commission": 0.01,
                    "commission_asset": "USDT", "time_ms": T0, "source": "REST"})
    cid = "cy-" + L.sha(lg.env, "BTCUSDT", "BOTH", 1, "fill")
    lg.db.put_entry_snapshot(cid, {"origin": "BOT", "initial_stop": None})
    assert lg.sync(cl, bt)
    [c] = lg.db.cycles(lg.env)
    assert c["entry_snapshot"]["initial_stop"] == 99.0 and c["entry_snapshot"]["supplemented"]
    assert "sürüm 1 stop" in c["entry_snapshot"]["initial_stop_source"] and c["rating_status"] == "RATED"
    assert lg.db.entry_snapshot(cid)["initial_stop"] is None                     # the original stays as written
    # unverifiable -> stays unrated
    lg2, _ = ledger()
    bt2 = bot(oid=100, stop=None, exit_cids=["mbx"])
    bt2["tn-1"]["stop"] = {"client_id": "mbsX", "version": 1, "price": 99.0, "verified_ms": None}
    lg2.db.put_entry_snapshot(cid, {"origin": "BOT", "initial_stop": None})
    lg2.sync(cl, bt2)
    assert lg2.db.cycles(lg2.env)[0]["rating_status"] == "UNRATED_MISSING_RISK"
    # the cycle's quantity does not match the bot trade's filled entry -> not scored (no 58R)
    lg3, _ = ledger()
    bt3 = bot(oid=100, exit_cids=["mbx"])
    bt3["tn-1"]["entry_qty"] = 9.0
    lg3.sync(cl, bt3)
    c3 = lg3.db.cycles(lg3.env)[0]
    assert c3["r_multiple"] is None and "uyuşmuyor" in c3["unrated_reason"]
