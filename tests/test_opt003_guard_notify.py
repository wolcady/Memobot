"""MEMOBOT-OPT-003 - one Telegram notice per entry-guard block start (deduplicated)."""
from notify.service import NotifyService


def test_guard_block_start_notified_once(tmp_path):
    t = [1_000_000]
    ns = NotifyService(str(tmp_path), clock=lambda: t[0])
    ns.settings["categories"]["risk"] = True
    ns.settings["modes"]["BINANCE_DEMO"] = True
    ev = [{"rule": "DAILY_STOP_LIMIT", "scope": ["GLOBAL"], "at_ms": 999_000, "until_ms": 5_000_000},
          {"rule": "STOPS_IN_ROW", "symbol": "BTCUSDT", "at_ms": 10, "until_ms": 20}]          # already over
    ns.guard_source = lambda: ev
    ns._guard_blocks(t[0])
    ns._guard_blocks(t[0])
    q = [i for i in ns.queue if i["event_id"].startswith("guard:")]
    assert len(q) == 1 and "DAILY_STOP_LIMIT" in q[0]["text"] and "GLOBAL" in q[0]["text"]
