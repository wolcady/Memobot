"""Düşüş kilidini arayüzden açma: yalnız BINANCE DEMO, yerel, onaylı; günlük kilit açılmaz."""
from types import SimpleNamespace as NS

from memobot import api as A


class FakeRisk:
    def __init__(self, mode="BINANCE_DEMO", lock=True):
        self.exec_mode, self.dd_lock = mode, ({"at": 1} if lock else None)
        self.daily_lock_day, self.day_key, self.peak, self.risk_mode = None, "2026-12-20", 100.0, "LOCKED"
        self.calls = []

    def manual_reset(self, who, note, t):
        self.calls.append((who, note))
        self.dd_lock, self.peak, self.risk_mode = None, 95.0, "NORMAL"
        return [{"event_type": "risk_account_event"}]


def _ctx(risk, local=True, monkeypatch=None):
    monkeypatch.setattr(A, "_local_request", lambda ctx: local)
    monkeypatch.setattr(A, "_notify_records", lambda ctx, recs: None)
    return NS(risk=risk)


def test_reset_ok(monkeypatch):
    r = FakeRisk()
    code, out = A.risk_reset_lock_post(_ctx(r, monkeypatch=monkeypatch), {"confirm": True, "note": "incelendi"}, 1)
    assert code == 200 and out["reset"] and r.calls and r.dd_lock is None


def test_refusals(monkeypatch):
    assert A.risk_reset_lock_post(_ctx(FakeRisk(), local=False, monkeypatch=monkeypatch),
                                  {"confirm": True, "note": "x"}, 1)[0] == 403
    assert A.risk_reset_lock_post(_ctx(FakeRisk(mode="LIVE"), monkeypatch=monkeypatch),
                                  {"confirm": True, "note": "x"}, 1)[0] == 409
    assert A.risk_reset_lock_post(_ctx(FakeRisk(), monkeypatch=monkeypatch), {"note": "x"}, 1)[0] == 400
    code, out = A.risk_reset_lock_post(_ctx(FakeRisk(lock=False), monkeypatch=monkeypatch),
                                       {"confirm": True, "note": "x"}, 1)
    assert code == 409 and out["code"] == "NO_LOCK"
