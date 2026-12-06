"""MEMOBOT-OPT-003 B1-B5 - entry guard extensions (all new rules default OFF, existing behaviour unchanged)."""
from risk_agent import guards as G

T = 1_796_000_000_000            # fixture time
H = 3_600_000


def test_defaults_are_off_and_old_settings_files_still_validate():
    assert G.DEFAULTS["enabled"] is False and G.DEFAULTS["symbol_daily_loss_enabled"] is False
    assert G.DEFAULTS["count_positive_trailing_stop"] is False and G.DEFAULTS["scope"] == "GLOBAL"
    old = {"enabled": True, "stops_in_row": 3, "stops_in_row_cooldown_min": 120, "daily_stop_limit": 8,
           "low_profit_lookback": 6, "low_profit_block_h": 12}
    assert G.validate(old) == []
    assert G.validate({"scope": "PLANET"}) and G.validate({"reset_hour": 24}) and G.validate({"reset_timezone": "x/y"})


def test_counting_rules_winning_trailing_breakeven_band_manual_and_protection_failure():
    g = G.EntryGuards({"enabled": True, "daily_stop_limit": 2, "stops_in_row": 0, "low_profit_lookback": 0,
                       "minimum_loss_threshold_usdt": 0.5})
    assert g.counted_stop("STOP_LOSS", -3) and g.counted_stop("TRAILING_STOP", -2)
    assert not g.counted_stop("TRAILING_STOP", 4)                   # winning trailing stop: not by default
    assert not g.counted_stop("TRAILING_STOP", -0.2)                # inside the commission band
    assert not g.counted_stop("MANUAL_CLOSE", -5)                   # manual loss: off by default
    assert not g.counted_stop("PROTECTION_FAILED", -5)              # operational counter instead
    g.on_close("A", T, "PROTECTION_FAILED", -5)
    assert g.view(T)["protection_failures_today"] == 1 and g.view(T)["stops_today"] == 0


def test_same_close_is_never_counted_twice_and_partial_closes_are_not_fed():
    g = G.EntryGuards({"enabled": True, "daily_stop_limit": 2, "stops_in_row": 0, "low_profit_lookback": 0})
    g.on_close("A", T, "STOP_LOSS", -1, key="sig-1")
    g.on_close("A", T, "STOP_LOSS", -1, key="sig-1")                # restart seeding + live close
    assert g.blocked("B", T + 1) is None and g.view(T)["stops_today"] == 1
    g.on_close("B", T + 2, "STOP_LOSS", -1, key="sig-2")
    rule, until = g.blocked("C", T + 3)
    assert rule == "DAILY_STOP_LIMIT" and until == g._day_end_ms(T)
    assert g.view(T + 3)["stops_remaining"] == 0


def test_strategy_scope_and_reset_hour():
    g = G.EntryGuards({"enabled": True, "daily_stop_limit": 1, "scope": "STRATEGY", "stops_in_row": 0,
                       "low_profit_lookback": 0})
    g.on_close("A", T, "STOP_LOSS", -1, strategy="S02")
    assert g.blocked("A", T + 1, "S02")[0] == "DAILY_STOP_LIMIT"
    assert g.blocked("A", T + 1, "S06") is None                     # other strategy keeps trading
    r = G.EntryGuards({"reset_hour": 8, "reset_timezone": "Europe/Istanbul"})
    import datetime as dt
    tz = dt.timezone(dt.timedelta(hours=3))
    at7 = int(dt.datetime(2026, 12, 2, 7, 0, tzinfo=tz).timestamp() * 1000)
    at9 = int(dt.datetime(2026, 12, 2, 9, 0, tzinfo=tz).timestamp() * 1000)
    assert r._day(at7) == "2026-12-01" and r._day(at9) == "2026-12-02"


def test_consecutive_losses_reset_on_profit_and_optional_non_stop_losses():
    g = G.EntryGuards({"enabled": True, "stops_in_row": 2, "daily_stop_limit": 0, "low_profit_lookback": 0})
    g.on_close("A", T, "STOP_LOSS", -1)
    g.on_close("A", T + 1, "TARGET", 2)                             # winner resets the chain
    g.on_close("A", T + 2, "STOP_LOSS", -1)
    assert g.blocked("A", T + 3) is None
    k = G.EntryGuards({"enabled": True, "stops_in_row": 2, "daily_stop_limit": 0, "low_profit_lookback": 0,
                       "count_only_stop_exits": False})
    k.on_close("A", T, "STRATEGY_EXIT:X", -1)
    k.on_close("A", T + 1, "STOP_LOSS", -1)
    assert k.blocked("A", T + 2)[0] == "STOPS_IN_ROW"


def test_low_profit_needs_minimum_sample_and_never_blocks_forever():
    g = G.EntryGuards({"enabled": True, "stops_in_row": 0, "daily_stop_limit": 0, "low_profit_lookback": 3,
                       "low_profit_min_sample": 5, "low_profit_block_h": 1})
    for i in range(3):
        g.on_close("X", T + i, "TARGET", -1)
    assert g.blocked("X", T + 5) is None                            # 3 < minimum sample 5: not judged a failure
    for i in range(3, 5):
        g.on_close("X", T + i, "TARGET", -1)
    assert g.blocked("X", T + 6)[0] == "LOW_PROFIT_SYMBOL"
    assert g.blocked("X", T + 5 + H) is None                        # expires; no new close -> no new block


def test_symbol_daily_loss_has_its_own_switch():
    s = {"enabled": True, "stops_in_row": 0, "daily_stop_limit": 0, "low_profit_lookback": 0,
         "max_daily_symbol_loss_usdt": 50}
    g = G.EntryGuards(s)
    g.on_close("WLFIUSDT", T, "TARGET", -60)
    assert g.blocked("WLFIUSDT", T + 1) is None                     # rule switched off
    g2 = G.EntryGuards({**s, "symbol_daily_loss_enabled": True})
    g2.on_close("WLFIUSDT", T, "STOP_LOSS", -30)
    assert g2.blocked("WLFIUSDT", T + 1) is None
    g2.on_close("WLFIUSDT", T + 2, "STOP_LOSS", -25)
    rule, until = g2.blocked("WLFIUSDT", T + 3)
    assert rule == "SYMBOL_DAILY_LOSS" and until == g2._day_end_ms(T)
    assert g2.blocked("BTCUSDT", T + 3) is None
    g3 = G.EntryGuards({**s, "symbol_daily_loss_enabled": True, "max_daily_symbol_loss_usdt": 0,
                        "max_daily_symbol_loss_r": 3})
    for i in range(3):
        g3.on_close("A", T + i, "STOP_LOSS", -10, risk_usdt=10)
    assert g3.blocked("A", T + 5)[0] == "SYMBOL_DAILY_LOSS"
