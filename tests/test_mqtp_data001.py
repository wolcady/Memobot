"""MQTP DATA-001: uçtan uca mum kapanışı -> karar ölçüsü, onarım kuyruğu vadesi, eksik fiyat yaşı tanısı,
salt okunur rapor aracı.  Hepsi gözlem; karar / risk kuralı değişmez."""
import json
import sqlite3
from types import SimpleNamespace

from data_agent.metrics import METRICS
from risk_agent.manager import RiskManager
from tools import data001_report as R

from .test_orchestrator import bar, runs, stack


def test_e2e_bar_close_to_decision_measured_only_in_live_modes():
    S = stack()
    bar(S)
    assert "e2e_close_to_decision_ms" not in runs(S)[0]              # test/replay: duvar saati anlamsız
    before = METRICS.view("e2e.")["timings"].get("e2e.bar_close_to_decision", {}).get("count", 0)
    S2 = stack()
    S2.o.mode = "PAPER_REALTIME"
    bar(S2)
    r = runs(S2)[0]
    assert isinstance(r["e2e_close_to_decision_ms"], int)
    assert METRICS.view("e2e.")["timings"]["e2e.bar_close_to_decision"]["count"] == before + 1
    assert r["outcome"] == runs(S)[0]["outcome"]                     # karar aynı


def test_missing_price_age_diagnostic():
    data = SimpleNamespace(syms={"AUSDT": SimpleNamespace(mark={"recv_ms": 1_000, "mark": 1.0}, last_trade=None),
                                 "BUSDT": SimpleNamespace(mark=None, last_trade=None)})
    fake = SimpleNamespace(data=data, r=SimpleNamespace(valuation_price="MARK_PRICE"))
    ages = RiskManager._price_ages(fake, ["AUSDT", "BUSDT", "CUSDT"], 9_000)
    assert ages == {"AUSDT": 8_000, "BUSDT": None, "CUSDT": None}


def test_data001_report_readonly(tmp_path):
    now = 10 * R.DAY_MS
    db = sqlite3.connect(tmp_path / "reports.db")
    db.execute("CREATE TABLE incidents(symbol TEXT, start_ms INTEGER, end_ms INTEGER, status TEXT, updated_ms INTEGER,"
               " process_started_ms INTEGER, body TEXT)")
    db.execute("CREATE TABLE rate_events(at_ms INTEGER, client TEXT, path TEXT, status INTEGER, body TEXT)")
    for sym, st, dur in (("BTCUSDT", now - 1000, 5000), ("BTCUSDT", now - 900, 1000), ("XUSDT", now - 500, 10)):
        body = {"symbol": sym, "start_ms": st, "duration_ms": dur, "status": "RECOVERED", "worst_state": "STALE",
                "reasons": ["WS_STALE"], "first_reasons": ["WS_STALE"], "source": "ws", "rest_retries": 1,
                "ws_reconnects": 2}
        db.execute("INSERT INTO incidents VALUES(?,?,?,?,?,?,?)", (sym, st, st + dur, "RECOVERED", st, 0, json.dumps(body)))
    db.execute("INSERT INTO rate_events VALUES(?,?,?,?,?)", (now - 10, "c", "/fapi/v1/klines", 429, "{}"))
    db.commit()
    db.close()
    rk = sqlite3.connect(tmp_path / "risk.db")
    rk.execute("CREATE TABLE records(kind TEXT, at_ms INTEGER, body TEXT)")
    rk.execute("INSERT INTO records VALUES('decision', ?, ?)", (now - 5, json.dumps(
        {"reason_codes": ["ACCOUNT_STATE_UNKNOWN"],
         "equity_components": {"missing_price_age_ms": {"WLFIUSDT": 7000, "HYPEUSDT": None}}})))
    rk.commit()
    rk.close()
    inc = R.incidents_report(tmp_path / "reports.db", 7, now)
    assert inc["core"]["BTCUSDT"]["count"] == 2 and inc["core"]["BTCUSDT"]["max_s"] == 5.0
    assert inc["core"]["ETHUSDT"] == {"count": 0} and inc["others_total"] == 1
    assert inc["core"]["BTCUSDT"]["duration_s"]["under_5s"] == 1 and sum(inc["core_hot_hours_utc"].values()) == 2
    assert inc["rate_events"] == {"/fapi/v1/klines 429": 1}
    rs = R.risk_ages(tmp_path / "risk.db", 7, now)
    assert rs == {"account_state_unknown": 1, "never_priced": {"HYPEUSDT": 1},
                  "age_ms": {"WLFIUSDT": {"n": 1, "max": 7000, "min": 7000}}}
    out = tmp_path / "o.json"
    assert R.main(["--data", str(tmp_path), "--no-api", "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["metrics"] == {"skipped": True}


def test_ws_disconnect_history():
    from .test_data_incidents import _ready
    f, eng, t = _ready()
    eng.process(f.rec("sys.ws_state", {"conn": "public", "state": "up"}, t, symbol=None))
    eng.process(f.rec("sys.ws_state", {"conn": "public", "state": "down", "detail": "no data for 30.0s (stalled)",
                                       "diag": {"stage": "timeout"}, "was_connected": True,
                                       "last_msg_ms": t + 70_000}, t + 100_000, symbol=None))
    eng.process(f.rec("sys.ws_state", {"conn": "public", "state": "down"}, t + 100_500, symbol=None))  # tekrar: sayılmaz
    d = eng.ws_downs
    assert len(d) == 1 and d[0]["conn"] == "public" and d[0]["stage"] == "timeout"
    assert d[0]["up_for_ms"] == 100_000 and d[0]["silent_ms"] == 30_000


def test_disconnect_kinds():
    k = R.disconnect_kinds([
        {"conn": "public", "detail": "connection lost: IncompleteReadError", "stage": "websocket_protocol"},
        {"conn": "scan1-public", "detail": "cancelled (planned restart: stream set changed or shutdown)",
         "stage": "cancelled"},
        {"conn": "scan1-market", "detail": None, "stage": None},
        {"conn": "market", "detail": "proactive reconnect before the 24h connection limit", "stage": None},
        {"conn": "public", "detail": "no data for 30.0s (stalled)", "stage": "timeout"}])
    assert k == {"public|IncompleteReadError": 1, "scan1-public|planned": 1, "scan1-market|unlabelled(old)": 1,
                 "market|planned": 1, "public|stalled": 1}


def test_cancelled_session_reports_planned_detail(monkeypatch):
    import asyncio
    from data_agent import runner as RN

    class WS:
        def __init__(self, *a):
            self.reader = None
        async def connect(self):
            pass
        async def recv(self):
            await asyncio.sleep(3600)
        async def close(self):
            pass

    class Sink:
        def __init__(self):
            self.recs = []
        async def sys(self, kind, p):
            self.recs.append(p)
        def sys_now(self, kind, p):
            self.recs.append(p)
        def source_env(self):
            return "x"
        def inc(self, *a):
            pass
        def gauge(self, *a):
            pass
        def last_msg_ms(self):
            return None
    monkeypatch.setattr(RN, "WSClient", WS)
    w = SimpleNamespace(max_message_bytes=1, proactive_reconnect_s=86000, proactive_reconnect_jitter_s=0,
                        backoff_initial_s=1, stall_timeout_s=3600)
    sink = Sink()

    async def go():
        t = asyncio.ensure_future(RN.run_ws_session("scan1-public", "wss://x", ["a"], w, sink, asyncio.Event()))
        await asyncio.sleep(0.01)
        t.cancel()
        try:
            await t
        except asyncio.CancelledError:
            pass
    asyncio.run(go())
    down = [r for r in sink.recs if r.get("state") == "down"]
    assert down and down[0]["detail"].startswith("cancelled") and down[0]["diag"]["stage"] == "cancelled"


def test_unexpected_exception_in_message_handling_reconnects_instead_of_killing_the_task(monkeypatch):
    """Üretimde (22-23.12.2026) scan1/scan3/scan4 bir kez koptu ve bir daha HİÇ geri gelmedi (scan2 ise normal
    şekilde kopup yeniden bağlandı) - run_ws_session'ın try/except'i yalnızca CancelledError / TimeoutError /
    WSError yakalıyordu; sink.msg() (mesaj işleme - işçi sürecinde engine'e uygulama) beklenmedik bir hata
    fırlatırsa hiçbir şey yakalamıyor, asyncio task'ı sessizce ölüyor ve bu bağlantıyı bir daha HİÇ kimse yeniden
    başlatmıyordu. Artık böyle bir hata da ağ hatası gibi ele alınıyor: loglanıp normal backoff+retry'a devam
    ediliyor - task hayatta kalıyor ve yeniden bağlanıyor."""
    import asyncio
    from data_agent import runner as RN

    class WS:
        connects = 0

        def __init__(self, *a):
            self.reader = None

        async def connect(self):
            WS.connects += 1

        async def recv(self):
            if WS.connects == 1:
                return "boom"                   # ilk bağlantıda: sink.msg() bunu işlerken patlayacak
            await asyncio.sleep(3600)            # ikinci (yeniden) bağlantı: task'ın hayatta kaldığını kanıtlamaya yeter

        async def close(self):
            pass

    class Sink:
        def __init__(self):
            self.recs = []

        async def sys(self, kind, p):
            self.recs.append(p)

        def sys_now(self, kind, p):
            self.recs.append(p)

        async def msg(self, text, t):
            if text == "boom":
                raise ValueError("beklenmedik ayrıştırma hatası")
            return 1

        def source_env(self):
            return "x"

        def inc(self, *a):
            pass

        def gauge(self, *a):
            pass

        def last_msg_ms(self):
            return None
    monkeypatch.setattr(RN, "WSClient", WS)
    w = SimpleNamespace(max_message_bytes=1, proactive_reconnect_s=86000, proactive_reconnect_jitter_s=0,
                        backoff_initial_s=0.01, backoff_max_s=0.01, stall_timeout_s=3600)
    sink = Sink()

    async def go():
        t = asyncio.ensure_future(RN.run_ws_session("scan1-public", "wss://x", ["a"], w, sink, asyncio.Event()))
        await asyncio.sleep(0.2)                # ilk bağlantı patlasın, backoff sonrası ikinci bağlantı kurulsun
        t.cancel()                              # ikinci bağlantı recv()'de bekliyor olacak (sonsuz uyku) - iptal et
        try:
            await t
        except asyncio.CancelledError:
            pass
    asyncio.run(go())
    assert WS.connects >= 2                                          # task ölmedi: yeniden bağlandı
    errs = [r for r in sink.recs if r.get("kind") == "internal_error"]
    assert errs and "ValueError" in errs[0]["detail"]
