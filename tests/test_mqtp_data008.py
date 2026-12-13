"""MQTP DATA-008: art arda kopmada geri çekilme büyür, kararlı bağlantıdan sonra başa döner; bağlantı denemesi
bütçesi (Binance IP sınırı); kopma anı tanısı kaydı; WS düşükken REST mark yedeği."""
import asyncio
from types import SimpleNamespace

from data_agent import runner as RN
from data_agent.ws import WSClosed

W = SimpleNamespace(max_message_bytes=1, proactive_reconnect_s=86000, proactive_reconnect_jitter_s=0,
                    backoff_initial_s=1.0, backoff_max_s=60.0, stall_timeout_s=3600, stable_after_s=60.0,
                    max_connects_per_5m=100)


def test_next_backoff_rules():
    assert RN.next_backoff(1.0, 2.0, W) == 2.0              # flapping: grows
    assert RN.next_backoff(16.0, 5.0, W) == 32.0
    assert RN.next_backoff(48.0, 5.0, W) == 60.0            # capped
    assert RN.next_backoff(32.0, 61.0, W) == 1.0            # stable connection: back to initial
    assert RN.next_backoff(4.0, None, W) == 8.0             # never connected: grows


def test_connect_budget_window():
    t = [0.0]
    b = RN.ConnectBudget(limit=3, window_s=300, clock=lambda: t[0])
    for _ in range(3):
        assert b.wait_s() == 0
        b.take()
    assert 299 < b.wait_s() <= 300.01
    t[0] = 301.0
    assert b.wait_s() == 0


def test_flapping_session_escalates_backoff_and_records_host_diag(monkeypatch):
    sleeps, downs = [], []

    class WS:
        def __init__(self, *a):
            self.reader = None

        async def connect(self):
            pass

        async def recv(self):
            raise WSClosed("connection lost: IncompleteReadError")

        async def close(self):
            pass

    class Sink:
        async def sys(self, kind, p):
            if p.get("state") == "down":
                downs.append(p)

        def sys_now(self, *a):
            pass

        def source_env(self):
            return "x"

        def inc(self, *a):
            pass

        def gauge(self, *a):
            pass

        def last_msg_ms(self):
            return None

        def diag(self):
            return {"loop_lag_last_ms": 1234}
    stop = asyncio.Event()
    real_sleep = asyncio.sleep

    async def fake_sleep(s):
        sleeps.append(s)
        if len(sleeps) >= 4:
            stop.set()
        await real_sleep(0)
    monkeypatch.setattr(RN, "WSClient", WS)
    monkeypatch.setattr(RN.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(RN, "CONNECT_BUDGET", RN.ConnectBudget(limit=100))
    asyncio.run(RN.run_ws_session("public", "wss://h", ["a"], W, Sink(), stop))
    assert [d["next_backoff_s"] for d in downs[:4]] == [2.0, 4.0, 8.0, 16.0]
    assert downs[0]["host"] == {"loop_lag_last_ms": 1234}
    assert all(s >= nb * 0.5 for s, nb in zip(sleeps, [2.0, 4.0, 8.0, 16.0]))


def test_budget_wait_is_recorded_not_skipped(monkeypatch):
    recs = []

    class Sink:
        async def sys(self, kind, p):
            recs.append((kind, p))

        def inc(self, *a):
            pass
    stop = asyncio.Event()
    b = RN.ConnectBudget(limit=1, window_s=300, clock=lambda: 0.0)
    b.take()
    monkeypatch.setattr(RN, "CONNECT_BUDGET", b)
    real_sleep = asyncio.sleep

    async def fake_sleep(s):
        stop.set()
        await real_sleep(0)
    monkeypatch.setattr(RN.asyncio, "sleep", fake_sleep)
    asyncio.run(RN.run_ws_session("public", "wss://h", ["a"], SimpleNamespace(**{**vars(W), "max_connects_per_5m": 1}),
                                  Sink(), stop))
    assert recs and recs[0][1]["kind"] == "ws_connect_budget_wait" and b.waits == 1


def test_mark_fallback_only_for_down_connections_with_old_mark():
    now = 1_000_000
    syms = {
        "BTCUSDT": SimpleNamespace(mark={"recv_ms": now - 10_000}, conn_market="market"),   # conn down, old mark
        "ETHUSDT": SimpleNamespace(mark={"recv_ms": now - 1_000}, conn_market="market"),    # conn down, fresh mark
        "SOLUSDT": SimpleNamespace(mark={"recv_ms": now - 60_000}, conn_market="scan1-market"),  # conn up (lag)
        "XRPUSDT": SimpleNamespace(mark=None, conn_market="scan1-market"),
    }
    r = SimpleNamespace(cfg=SimpleNamespace(rest=SimpleNamespace(mark_fallback_after_ms=3000)),
                        engine=SimpleNamespace(syms=syms, conn_state={"market": {"state": "down"},
                                                                       "scan1-market": {"state": "up"}}),
                        live_symbols=lambda: list(syms))
    assert RN.LiveRunner.mark_fallback_symbols(r, now) == ["BTCUSDT"]
