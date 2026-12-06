"""OPT-003.1 L: the entry guards are now SAVED as enabled, so after a restart the Risk Manager really refuses new
entries.  Nothing here loosens a limit: a guard can only block NEW entries (stops, exits, open positions and the
kill-switch are untouched).

The enforcement itself (REJECT with ENTRY_GUARD_<rule> only while enabled) and the persistence across a restart are
covered by tests/test_proof_desk.py; this file checks the settings file that was actually written and the view flag.
"""
import json
import os

from risk_agent import guards as G

PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "entry_guards.json")


def test_saved_settings_file_is_valid_and_enabled():
    if not os.path.exists(PATH):
        return                                              # a fresh checkout has no user settings yet
    s, err = G.read_file(PATH)
    assert err is None and s is not None
    assert G.validate(s) == []
    assert s["enabled"] is True                             # OPT-003.1: guards are enforced, not only counted
    assert s["symbol_daily_loss_enabled"] is False          # own switch stays OFF (no limit was set by the user)
    with open(PATH, encoding="utf-8") as fh:
        raw = json.load(fh)
    assert raw["by"] and raw["updated_at_ms"]
    # the rules that become active are the OPT-003 defaults, nothing invented
    assert (s["stops_in_row"], s["stops_in_row_cooldown_min"]) == (3, 120)
    assert s["daily_stop_limit"] == 8
    assert (s["low_profit_lookback"], s["low_profit_block_h"]) == (6, 12)


def test_enabled_guard_reports_enforced_and_blocks_per_rule():
    g = G.EntryGuards({**G.DEFAULTS, "enabled": True, "stops_in_row": 2, "stops_in_row_cooldown_min": 60,
                       "consecutive_scope": "SYMBOL"})
    t = 1_700_000_000_000
    assert g.view(t)["enforced"] is True and g.view(t)["enforcement_note"] is None
    g.on_close("BTCUSDT", t, "INITIAL_STOP", -5.0, key="a")
    assert g.blocked("BTCUSDT", t + 1000) is None
    g.on_close("BTCUSDT", t + 2000, "INITIAL_STOP", -5.0, key="b")
    b = g.blocked("BTCUSDT", t + 3000)
    assert b is not None and b[0] == "STOPS_IN_ROW"
    assert g.blocked("ETHUSDT", t + 3000) is None           # another symbol is free (SYMBOL scope)
    assert g.blocked("BTCUSDT", t + 61 * 60_000) is None    # cooldown over


def test_disabled_guard_view_still_warns_that_blocks_are_not_enforced():
    g = G.EntryGuards({**G.DEFAULTS, "enabled": False, "stops_in_row": 1})
    t = 1_700_000_000_000
    g.on_close("BTCUSDT", t, "INITIAL_STOP", -5.0, key="a")
    v = g.view(t)
    # blocked() always REPORTS the rule; the Risk Manager consults it only while enabled (test_proof_desk)
    assert v["enforced"] is False and "yalnızca sayılır" in v["enforcement_note"]
    assert g.blocked("BTCUSDT", t + 1000) is not None
