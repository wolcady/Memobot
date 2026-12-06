"""OPT-004 T04: entry guards - recount on apply, external-edit 409, report uses the saved limit, UI field parity.
Everything runs on tmp_path fixtures; the real data/ directory is never written."""
import json
import os
import re
import time
from types import SimpleNamespace

from risk_agent import guards as G

T0 = 1_800_000_000_000          # fixed instant; Istanbul day is whatever _day() says
H = 3_600_000


def _g(limit, scope="GLOBAL"):
    g = G.EntryGuards({"enabled": True, "daily_stop_limit": limit, "scope": scope, "stops_in_row": 0,
                       "low_profit_lookback": 0})
    return g


def _stops(g, n, strategy="s1", sym="BTCUSDT"):
    for i in range(n):
        g.on_close(sym, T0 + i * 1000, "STOP_LOSS", -1.0, strategy=strategy, key=f"k{sym}{i}")


def test_limit_8_to_120_lifts_block_and_120_to_2_blocks_at_once():
    g = _g(8)
    _stops(g, 8)
    assert g.blocked("ETHUSDT", T0 + 60_000) is not None
    s = dict(g.s, daily_stop_limit=120)
    g.apply(s)
    assert g.blocked("ETHUSDT", T0 + 60_000) is None            # counter 8 < 120
    assert g.view(T0 + 60_000)["stops_remaining"] == 112
    g.apply(dict(s, daily_stop_limit=2))
    b = g.blocked("ETHUSDT", T0 + 60_000)
    assert b is not None and b[0] == "DAILY_STOP_LIMIT"          # counter 8 >= 2
    assert g.view(T0 + 60_000)["daily_block"] is True


def test_scope_change_rebuilds_counters_from_closes_and_notes_it():
    g = _g(3)
    _stops(g, 2, sym="BTCUSDT")
    _stops(g, 2, sym="ETHUSDT")
    assert g.blocked("BTCUSDT", T0 + 10_000) is not None         # GLOBAL: 4 >= 3
    g.apply(dict(g.s, scope="SYMBOL"))
    assert g.blocked("BTCUSDT", T0 + 10_000) is None             # 2 per coin < 3
    assert g.view(T0 + 10_000)["counter_note"]


def test_toggle_after_external_file_change_is_409_and_file_untouched(tmp_path):
    from risk_agent.manager import RiskManager

    from .test_execution import C
    p = tmp_path / "entry_guards.json"
    p.write_text(json.dumps({"settings": {"enabled": False}, "updated_at_ms": 111, "by": "test"}), encoding="utf-8")
    rm = RiskManager(C(), "REPLAY", run_id="r", limits_path=str(tmp_path / "risk_limits.json"))
    time.sleep(0.01)
    p.write_text(json.dumps({"settings": {"enabled": False, "daily_stop_limit": 5}, "updated_at_ms": 222, "by": "elle"}),
                 encoding="utf-8")
    os.utime(p, ns=(time.time_ns(), time.time_ns() + 10_000_000))
    before = p.read_bytes()
    code, out, recs = rm.guards_post({"confirm": True, "enabled": True, "base_revision": 111}, 5_000, by="ui")
    assert code == 409 and recs == [] and "Kayıttan yükle" in out["error"]
    assert p.read_bytes() == before and rm.guards.enabled is False
    p.write_text("{bozuk", encoding="utf-8")
    code, _, _ = rm.guards_post({"confirm": True, "enabled": True}, 6_000, by="ui")
    assert code == 409
    assert p.read_text(encoding="utf-8") == "{bozuk"


def _ctx(cfg_limit, risk=None, **kw):
    ent = SimpleNamespace(enabled=False, stops_in_row=0, stops_in_row_cooldown_min=0, daily_stop_limit=cfg_limit,
                          low_profit_lookback=0, low_profit_block_h=12)
    return SimpleNamespace(cfg=SimpleNamespace(entry_guards=ent, risk=SimpleNamespace(day_timezone="Europe/Istanbul")),
                           risk=risk, **kw)


def _cycles():
    return [{"cycle_id": f"c{i}", "origin": "BOT", "status": "CLOSED", "symbol": "BTCUSDT", "opened_ms": T0 + i * H,
             "closed_ms": T0 + i * H + 60_000, "close_source": "STOP_LOSS", "net_pnl_usdt": -1.0,
             "signed_commission_usdt": -0.1} for i in range(4)]


def test_report_whatif_uses_saved_limit_not_config(tmp_path):
    from reports import daily as D
    to = T0 + 10 * H
    # config says limit 1 (would skip 3 trades); running settings say 120 -> nothing skipped
    run = SimpleNamespace(guards=SimpleNamespace(s=G.settings_from({"daily_stop_limit": 120, "stops_in_row": 0})))
    w = D.guards_whatif(_ctx(1, risk=run), _cycles(), {}, to)
    assert w["settings_source"] == "RUNNING" and w["combined"]["skipped"] == 0
    # no running risk: saved file (fixture) over config
    f = tmp_path / "entry_guards.json"
    f.write_text(json.dumps({"settings": {"enabled": False, "daily_stop_limit": 120, "stops_in_row": 0},
                             "updated_at_ms": 1, "by": "t"}), encoding="utf-8")
    w = D.guards_whatif(_ctx(1, guards_path=str(f)), _cycles(), {}, to)
    assert w["settings_source"] == "FILE+CONFIG" and w["combined"]["skipped"] == 0
    # neither: config only
    w = D.guards_whatif(_ctx(1), _cycles(), {}, to)
    assert w["settings_source"] == "CONFIG" and w["combined"]["skipped"] == 3
    assert "ayar kaynağı: CONFIG" in "\n".join(D._guards_lines(w))


def test_ui_eg_fields_match_guards_defaults():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    html = open(os.path.join(root, "ui", "index.html"), encoding="utf-8").read()
    block = html[html.index("const EG_F=["):html.index("var EG={open")]
    keys = set(re.findall(r"\['([a-z_]+)','", block))
    assert keys == set(G.DEFAULTS) - {"enabled"}
    assert {"reset_timezone", "reset_hour"} <= keys
