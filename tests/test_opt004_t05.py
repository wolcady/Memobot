"""OPT-004 T05: daily stop counter view per scope, profitable-trade chain reset, trailing-stop counting.
Synthetic closes on in-memory guards only (tmp_path is used just for the static UI read); data/ is never touched."""
import os

from risk_agent import guards as G

T0 = 1_800_000_000_000
NOW = T0 + 60_000
_n = [0]


def _g(limit=3, scope="GLOBAL", **kw):
    s = {"enabled": True, "daily_stop_limit": limit, "scope": scope, "stops_in_row": 0, "low_profit_lookback": 0}
    s.update(kw)
    return G.EntryGuards(s)


def _close(g, sym, why, net, strategy="s1"):
    _n[0] += 1
    g.on_close(sym, T0 + _n[0] * 1000, why, net, strategy=strategy, key=f"t05-{_n[0]}-{sym}-{strategy}")


def _stops(g, n, sym="BTCUSDT", strategy="s1"):
    for _ in range(n):
        _close(g, sym, "STOP_LOSS", -1.0, strategy)


def test_profitable_trade_resets_chain_but_not_daily_counter():
    g = _g(limit=10, stops_in_row=3)
    _stops(g, 2)
    assert g.chain["sym:BTCUSDT"] == 2
    _close(g, "BTCUSDT", "TAKE_PROFIT", 2.0)
    assert g.chain["sym:BTCUSDT"] == 0
    assert g.view(NOW + 10_000)["stops_today"] == 2             # daily counter keeps the stops
    _stops(g, 1)
    assert g.blocked("BTCUSDT", NOW + 10_000) is None           # chain restarted from 0 -> 1 < 3


def test_reset_on_profitable_trade_false_keeps_chain():
    g = _g(limit=10, stops_in_row=3, reset_on_profitable_trade=False)
    _stops(g, 2)
    _close(g, "BTCUSDT", "TAKE_PROFIT", 2.0)
    assert g.chain["sym:BTCUSDT"] == 2
    _stops(g, 1)
    b = g.blocked("BTCUSDT", NOW + 10_000)
    assert b is not None and b[0] == "STOPS_IN_ROW"


def test_stop_win_stop_win_stop_hits_daily_limit_3():
    g = _g(limit=3)
    for i in range(5):
        _close(g, "BTCUSDT", "STOP_LOSS" if i % 2 == 0 else "TAKE_PROFIT", -1.0 if i % 2 == 0 else 2.0)
    b = g.blocked("ETHUSDT", NOW + 10_000)
    assert b is not None and b[0] == "DAILY_STOP_LIMIT"
    v = g.view(NOW + 10_000)
    assert v["daily_block"] is True and v["stops_today"] == 3 and v["stops_remaining"] == 0


def test_positive_trailing_stop_counted_only_when_enabled():
    for flag, day, chain in ((False, 1, 0), (True, 2, 2)):
        g = _g(limit=10, count_positive_trailing_stop=flag)
        _close(g, "BTCUSDT", "STOP_LOSS", -1.0)
        _close(g, "BTCUSDT", "TRAILING_STOP", 1.5)               # winning trailing stop
        assert g.view(NOW + 10_000)["stops_today"] == day, flag
        assert g.chain["sym:BTCUSDT"] == chain, flag


def test_symbol_scope_view():
    g = _g(limit=5, scope="SYMBOL")
    _stops(g, 3, "BTCUSDT")
    _stops(g, 1, "ETHUSDT")
    v = g.view(NOW + 10_000)
    assert v["daily_scope"] == "SYMBOL" and v["stops_today"] == 4
    assert v["stops_today_scope_key"] == "sym:BTCUSDT" and v["stops_today_scope"] == 3
    assert v["stops_remaining"] == 2
    assert v["stops_remaining_by_scope"] == {"sym:BTCUSDT": 2, "sym:ETHUSDT": 4}


def test_strategy_scope_view():
    g = _g(limit=5, scope="STRATEGY")
    _stops(g, 3, "BTCUSDT", "s1")
    _stops(g, 1, "ETHUSDT", "s2")
    v = g.view(NOW + 10_000)
    assert v["daily_scope"] == "STRATEGY" and v["stops_today"] == 4
    assert v["stops_today_scope_key"] == "str:s1" and v["stops_today_scope"] == 3
    assert v["stops_remaining"] == 2
    assert v["stops_remaining_by_scope"] == {"str:s1": 2, "str:s2": 4}


def test_non_global_without_stops_and_zero_limit():
    v = _g(limit=5, scope="SYMBOL").view(NOW)
    assert v["stops_today_scope_key"] is None and v["stops_today_scope"] == 0 and v["stops_remaining"] == 5
    g = _g(limit=0, scope="SYMBOL")
    _stops(g, 2)
    v = g.view(NOW + 10_000)
    assert v["stops_remaining"] is None and v["stops_remaining_by_scope"] is None


def test_global_view_unchanged():
    g = _g(limit=8)
    _stops(g, 8)
    g.apply(dict(g.s, daily_stop_limit=120))
    v = g.view(NOW + 10_000)
    assert v["stops_remaining"] == 112 and v["stops_today"] == 8
    assert v["daily_scope"] == "GLOBAL" and v["stops_today_scope_key"] == "*" and v["stops_today_scope"] == 8
    assert v["stops_remaining_by_scope"] == {"*": 112}


def test_ui_uses_scope_fields():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    html = open(os.path.join(root, "ui", "index.html"), encoding="utf-8").read()
    assert "stops_today_scope" in html and "stops_remaining_by_scope" in html
    assert "stops_today_scope_key" in html and "daily_scope" in html


# ---- consecutive_scope change: chain rebuilt from the recorded closes (replay) ----
def _cs(g, scope):
    s = dict(g.s)
    s["consecutive_scope"] = scope
    g.apply(s)


def _gc(scope, n=3, **kw):
    return _g(limit=0, stops_in_row=n, stops_in_row_cooldown_min=60, consecutive_scope=scope, **kw)


def test_scope_change_rebuilds_chain_from_closes():
    g = _gc("SYMBOL")
    _close(g, "AAAUSDT", "STOP_LOSS", -1.0)
    _close(g, "BBBUSDT", "STOP_LOSS", -1.0)
    assert g.chain == {"sym:AAAUSDT": 1, "sym:BBBUSDT": 1}
    _cs(g, "GLOBAL")
    assert g.chain == {"*": 2}                                  # old keys gone, global chain from history
    assert "sym:AAAUSDT" not in g.chain
    assert "yeniden kuruldu" in g.view(NOW)["counter_note"] and "alt sınır" in g.view(NOW)["counter_note"]
    _close(g, "CCCUSDT", "STOP_LOSS", -1.0)                     # third in a row globally -> block
    b = g.blocked("ZZZUSDT", T0 + 10_000)
    assert b is not None and b[0] == "STOPS_IN_ROW"


def test_scope_change_profit_resets_replayed_chain():
    g = _gc("SYMBOL")
    _close(g, "AAAUSDT", "STOP_LOSS", -1.0)
    _close(g, "BBBUSDT", "TAKE_PROFIT", 2.0)
    _close(g, "AAAUSDT", "STOP_LOSS", -1.0)
    _cs(g, "GLOBAL")
    assert g.chain == {"*": 1}                                  # the winner broke the chain, then one stop


def test_scope_change_reset_on_profitable_false_keeps_chain():
    g = _gc("SYMBOL", reset_on_profitable_trade=False)
    _close(g, "AAAUSDT", "STOP_LOSS", -1.0)
    _close(g, "BBBUSDT", "TAKE_PROFIT", 2.0)
    _close(g, "AAAUSDT", "STOP_LOSS", -1.0)
    _cs(g, "GLOBAL")
    assert g.chain == {"*": 2}


def test_scope_change_legacy_tuple_without_strategy():
    g = _gc("GLOBAL")
    g.closes["OLDUSDT"] = G.deque([(T0 + 1000, True, -1.0), (T0 + 2000, True, -1.0, None)], maxlen=50)   # 3- and 4-tuple
    _cs(g, "STRATEGY")
    assert g.chain == {"str:None": 2}
    _cs(g, "SYMBOL")
    assert g.chain == {"sym:OLDUSDT": 2}


def test_scope_change_strategy_scope_uses_close_strategy():
    g = _gc("SYMBOL")
    _close(g, "AAAUSDT", "STOP_LOSS", -1.0, "sA")
    _close(g, "BBBUSDT", "STOP_LOSS", -1.0, "sA")
    _close(g, "CCCUSDT", "STOP_LOSS", -1.0, "sB")
    _cs(g, "STRATEGY")
    assert g.chain == {"str:sA": 2, "str:sB": 1}


def test_scope_change_keeps_active_block_and_never_loosens():
    g = _gc("GLOBAL")
    _stops(g, 1, "AAAUSDT")
    _stops(g, 1, "BBBUSDT")
    _stops(g, 1, "CCCUSDT")
    t = T0 + 10_000
    assert g.blocked("AAAUSDT", t)[0] == "STOPS_IN_ROW"
    _cs(g, "SYMBOL")                                            # per-symbol chains are all 1: new scope alone would free it
    b = g.blocked("AAAUSDT", t)
    assert b is not None and b[0] == "STOPS_IN_ROW"             # old-scope block kept (inherited)
    assert g.blocked("DDDUSDT", t) is not None                  # GLOBAL block still covers any symbol
    assert g.view(t)["inherited_blocks"]
    assert g.blocked("DDDUSDT", T0 + 3600_000 + 60_000) is None   # ends with its own cooldown


def test_scope_change_rebuilt_chain_over_limit_blocks_new_scope_until_cooldown():
    g = _gc("GLOBAL", n=2)
    _stops(g, 3, "AAAUSDT")
    g.scope_blocks.clear()                                      # (as if it had expired / never been kept)
    g.blocks.clear()
    _cs(g, "SYMBOL")
    assert g.chain == {"sym:AAAUSDT": 3}
    last = max(x[0] for x in g.closes["AAAUSDT"])               # _n is module-global: use the real last close
    assert g.blocked("AAAUSDT", last + 1000)[0] == "STOPS_IN_ROW"
    assert g.blocked("AAAUSDT", last + 3600_000 + 1) is None    # last close + cooldown passed -> not blocked


def test_same_scope_apply_does_not_touch_chain():
    g = _gc("SYMBOL")
    _stops(g, 2, "AAAUSDT")
    chain, note = dict(g.chain), g.counter_note
    s = dict(g.s)
    s["stops_in_row_cooldown_min"] = 30                         # another setting changes, scope does not
    g.apply(s)
    assert g.chain == chain and g.chain is not None and g.counter_note == note and not g.inherited_blocks
