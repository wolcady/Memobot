"""MQTP DATA-012 2. dilim: kesinti ve geçiş senaryoları (gerçek ağ/disk yok: sahte git, sahte saat, tmp klasör).
Mevcut kapsam (tekrarlanmadı): USB yedek diski yok (test_mqtp_data006), güncelleme/geri alma/kirli ağaç
(test_supervisor_updater), açılışta borsa uzlaştırması (test_binance_demo), işçi çökmesi (test_mqtp_data011_proc),
çekirdek bağlantı kopması -> sağlık FAIL (test_mqtp_data012)."""
from data_agent import common as C
from memobot import health as H
from memobot.updater import UpdateService

from .helpers import BASE, IV, SYM, Feed, candle, drive_bar, prepared_engine, ws_kline


# ------------------------------------------------------------------ güncelleyici o anki dalı izler (mqtp)
class BranchGit:
    def __init__(self, branch):
        self.branch, self.calls = branch, []

    def __call__(self, *args, timeout=90):
        self.calls.append(args)
        if args[:3] == ("rev-parse", "--abbrev-ref", "HEAD"):
            return 0, self.branch, ""
        if args[0] == "fetch":
            return 0, "", ""
        if args[:2] == ("rev-parse", "HEAD"):
            return 0, "a" * 40, ""
        if args[0] == "rev-parse":
            return 0, "b" * 40, ""
        if args[0] == "rev-list":
            return 0, "1", ""
        if args[0] == "log":
            return 0, "c0\t1796600000\tcommit 0", ""
        return 0, "", ""


def test_updater_follows_the_checked_out_branch_not_main(tmp_path):
    g = BranchGit("mqtp")
    u = UpdateService(str(tmp_path), git=g, clock=lambda: 1, environ={"MEMOBOT_SUPERVISED": "1"},
                      request_exit=lambda c: None, busy_fn=lambda: [])
    i = u.check()
    assert ("fetch", "--quiet", "origin", "mqtp") in g.calls
    assert any(c[0] == "rev-list" and any("origin/mqtp" in x for x in c) for c in g.calls)
    assert not any("origin/main" in " ".join(c) for c in g.calls)
    assert i.get("branch") == "mqtp"


def test_detached_head_falls_back_to_main(tmp_path):
    g = BranchGit("HEAD")
    UpdateService(str(tmp_path), git=g, clock=lambda: 1, environ={}, request_exit=lambda c: None,
                  busy_fn=lambda: []).check()
    assert ("fetch", "--quiet", "origin", "main") in g.calls


def test_supervisor_branch_helper(monkeypatch):
    from tools import supervisor as S
    monkeypatch.setattr(S, "git", lambda *a, **k: (0, "mqtp\n") if a[:2] == ("rev-parse", "--abbrev-ref") else (1, ""))
    assert S.branch() == "mqtp"
    monkeypatch.setattr(S, "git", lambda *a, **k: (0, "HEAD\n"))
    assert S.branch() == "main"


# ------------------------------------------------------------------ saat kayması
def _bar(f, eng):
    out = drive_bar(f, eng, BASE, step=2000, until=BASE + IV + 1500)
    out += eng.process(f.rec("ws.kline", ws_kline(candle(BASE, "100")), BASE + IV + 50))
    out += eng.tick(BASE + IV + 5000)
    return [p for p in out if p.get("event_type") == "bar_closed"]


def _eng_with_offset(offset_ms):
    f = Feed()
    eng = prepared_engine(f, BASE - IV)
    eng.clock_offset_ms, eng.clock_synced = offset_ms, True
    return f, eng


def test_clock_skew_beyond_limit_marks_packets_and_health_fails():
    f, eng = _eng_with_offset(eng_limit := 5000)
    bars = _bar(f, eng)
    assert bars and all(C.CLOCK_SKEW in (p["quality"].get("reason_codes") or []) for p in bars)
    hc = H.clock(eng, eng.cfg.clock.max_skew_ms)
    assert hc["state"] == "FAIL" and hc["value"]["offset_ms"] == eng_limit


def test_small_clock_offset_is_clean():
    f, eng = _eng_with_offset(30)
    bars = _bar(f, eng)
    assert bars and not any(C.CLOCK_SKEW in (p["quality"].get("reason_codes") or []) for p in bars)
    assert H.clock(eng, eng.cfg.clock.max_skew_ms)["state"] == "OK"


# ------------------------------------------------------------------ ağ kesintisi: packet + sağlık birlikte
def test_market_connection_down_mid_bar_packet_not_ready_and_health_fail():
    f = Feed()
    eng = prepared_engine(f, BASE - IV)
    eng.process(f.rec("sys.ws_state", {"conn": "market", "state": "up"}, BASE - 1000, symbol=None))
    eng.process(f.rec("sys.ws_state", {"conn": "public", "state": "up"}, BASE - 1000, symbol=None))
    eng.process(f.rec("sys.ws_state", {"conn": "market", "state": "down"}, BASE + IV // 2, symbol=None))
    bars = _bar(f, eng)
    assert bars and bars[0]["quality"]["state"] != "READY"
    assert bars[0]["features"]["liquidations"]["valid"] is False
    ws = [{"conn": k, **v} for k, v in eng.conn_state.items()]
    assert H.connections(ws)["state"] == "FAIL"
