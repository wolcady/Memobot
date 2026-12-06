"""MEMOBOT-OPT-003 A2 - CUTOFF_IN_FUTURE: a packet frozen at the ENGINE time reaches the agents with that time (not
with the older receive time of the record that triggered it); the check itself is unchanged and carries a
diagnostic with the clocks it was judged on."""
from types import SimpleNamespace

from data_agent.normalize import Rec
from data_agent.pipeline import Pipeline


class FakeEngine:
    storage_failed = False
    syms = {}

    def __init__(self, now_ms, pkts):
        self.now_ms, self.pkts = now_ms, pkts

    def process(self, rec):
        out, self.pkts = self.pkts, []
        return out


class FakeOrch:
    def __init__(self):
        self.seen = []

    def data_process(self, fn, rec):
        return fn(rec)

    def before(self, t):
        return []

    def after(self, t, light=False):
        self.seen.append(("after", t))
        return []

    def on_data(self, pkts, ctxs, now):
        self.seen.append(("on_data", now))
        return []


def _pipe(engine_now, pkts):
    p = Pipeline(SimpleNamespace(), FakeEngine(engine_now, pkts))
    p.orchestrator = FakeOrch()
    return p


def test_packet_frozen_at_engine_time_is_passed_with_engine_time():
    pkt = {"event_type": "bar_closed", "symbol": "BTCUSDT", "decision_cutoff_at_ms": 10_500}
    p = _pipe(11_000, [pkt])                                 # a tick already moved the engine to 11 000
    rec = Rec(1, "public", "ws.kline", "BTCUSDT", 9_000)    # this record was received earlier (other queue)
    p.handle(rec)
    assert ("on_data", 11_000) in p.orchestrator.seen       # was 9 000 -> cutoff 10 500 looked 'in the future'


def test_without_packets_the_receive_time_is_unchanged():
    p = _pipe(11_000, [])
    p.handle(Rec(1, "public", "sys.x", None, 9_000))
    assert ("after", 9_000) in p.orchestrator.seen


def test_validate_packet_still_rejects_a_real_future_cutoff_and_records_the_clocks():
    from orchestrator.orchestrator import Orchestrator
    o = Orchestrator.__new__(Orchestrator)
    IV = 900_000
    pkt = {"candle": {"closed": True, "open_time_ms": 0}, "quality": {"state": "READY"}, "bar_open_time_ms": 0,
           "decision_cutoff_at_ms": IV + 2_000, "available_at_ms": IV + 2_000}
    assert "CUTOFF_IN_FUTURE" in o.validate_packet(pkt, IV + 1_000)
    o.clock_offset_fn = lambda: 27
    d = o._cutoff_diag("BTCUSDT", "15m", IV + 2_000, 0, IV + 1_000, "binance")
    assert d["ahead_ms"] == 1_000 and d["clock_offset_ms"] == 27
    assert d["exchange_server_time"] == d["local_system_time"] + 27 and d["error_reason"] == "CUTOFF_IN_FUTURE"
    o.clock_offset_fn = None
    assert Orchestrator._cutoff_diag(o, "X", "15m", 5, 0, 1, "s")["exchange_server_time"] is None   # never guessed
