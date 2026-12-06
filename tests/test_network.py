"""Error stages: proxy refusal vs Binance HTTP answer, TLS, DNS, Retry-After vs backoff."""
import asyncio
import socket
import ssl
import urllib.error

import pytest

from data_agent.netdiag import backoff_s, classify_exception, parse_retry_after
from data_agent.rest import RateGate, RestClient, RestError
from data_agent.ws import WSClient, WSError, WSHandshakeError


def test_proxy_tunnel_refusal_is_not_a_binance_status():
    e = urllib.error.URLError(OSError("Tunnel connection failed: 403 Forbidden"))
    f = classify_exception(e)
    assert f["stage"] == "proxy_connect" and f["proxy_status"] == 403 and f["http_status"] is None


def test_tls_dns_timeout_stages():
    assert classify_exception(urllib.error.URLError(ssl.SSLError(1, "CERTIFICATE_VERIFY_FAILED")))["stage"] == "tls"
    assert classify_exception(urllib.error.URLError(socket.gaierror(-2, "Name or service not known")))["stage"] == "dns"
    assert classify_exception(urllib.error.URLError(TimeoutError("timed out")))["stage"] == "timeout"
    assert classify_exception(ConnectionRefusedError(111, "refused"))["stage"] == "tcp_connect"


class FakeRest(RestClient):
    def __init__(self, responses):
        super().__init__("http://x", 1, RateGate(100000, 1.0))
        self.responses = list(responses)

    def _fetch(self, url):
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def run_get(c):
    with pytest.raises(RestError) as e:
        asyncio.run(c.get("/fapi/v1/time"))
    return e.value


def test_rest_proxy_refusal_vs_source_http():
    c = FakeRest([])
    c._fetch = RestClient._fetch.__get__(c)            # real _fetch, mocked transport below
    import urllib.request
    orig = urllib.request.urlopen
    urllib.request.urlopen = lambda *a, **k: (_ for _ in ()).throw(
        urllib.error.URLError(OSError("Tunnel connection failed: 403 Forbidden")))
    try:
        e = run_get(c)
    finally:
        urllib.request.urlopen = orig
    assert e.stage == "proxy_connect" and e.proxy_status == 403 and e.status is None
    e2 = run_get(FakeRest([(403, {}, "forbidden", 0, 1)]))
    assert e2.stage == "source_http" and e2.status == 403 and e2.proxy_status is None


def test_451_keeps_observed_status_and_message_without_speculation():
    e = run_get(FakeRest([(451, {}, '{"code":0,"msg":"Service unavailable from a restricted location"}', 0, 1)]))
    assert e.status == 451 and e.stage == "source_http"
    assert "restricted location" in e.detail            # body kept verbatim
    assert "likely" not in e.detail.lower()             # no invented explanation


def test_retry_after_header_wins_else_bounded_exponential_backoff():
    c = FakeRest([(429, {"Retry-After": "7"}, "", 0, 1)])
    e = run_get(c)
    assert e.retry_after_s == 7.0 and e.retry_after_source == "retry-after-header"
    c = FakeRest([(429, {}, "", 0, 1), (429, {}, "", 0, 1), (429, {}, "", 0, 1)])
    waits = []
    for _ in range(3):
        c.gate.blocked_until = 0                         # do not actually sleep in the test
        waits.append(run_get(c).retry_after_s)
    # exponential 2 / 4 / 8 s plus up to +25 % jitter (never shorter than the base wait)
    assert all(b <= w <= b * 1.25 for w, b in zip(waits, [2.0, 4.0, 8.0])), waits
    assert backoff_s(20, 2.0, 300.0) == 300.0            # bounded
    assert parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT") is None   # HTTP-date not guessed


def test_ws_proxy_refusal_stage(monkeypatch):
    async def fake_conn(host, port, **kw):
        r = asyncio.StreamReader()
        r.feed_data(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")

        class W:
            def write(self, b): pass
            def close(self): pass
            async def wait_closed(self): pass
        return r, W()
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.local:3128")
    monkeypatch.setattr(asyncio, "open_connection", fake_conn)
    with pytest.raises(WSHandshakeError) as e:
        asyncio.run(WSClient("wss://fstream.binance.com/market/stream?streams=btcusdt@aggTrade").connect(2))
    p = e.value.to_payload()
    assert p["stage"] == "proxy_connect" and p["proxy_status"] == 403 and p["http_status"] is None
    assert "not a Binance response" in p["detail"]


def test_ws_tcp_failure_stage(monkeypatch):
    async def boom(*a, **k):
        raise ConnectionRefusedError(111, "Connection refused")
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.delenv("https_proxy", raising=False)
    monkeypatch.delenv("ALL_PROXY", raising=False)
    monkeypatch.delenv("all_proxy", raising=False)
    monkeypatch.setattr(asyncio, "open_connection", boom)
    with pytest.raises(WSError) as e:
        asyncio.run(WSClient("wss://fstream.binance.com/market").connect(2))
    assert e.value.stage == "tcp_connect"


def test_aggtrade_m_semantics_both_directions():
    from data_agent.engine import aggressor_side
    from .helpers import BASE, SYM, Feed, agg, prepared_engine
    assert aggressor_side(True) == "sell" and aggressor_side(False) == "buy"
    f = Feed()
    eng = prepared_engine(f, BASE - 900_000)
    eng.process(f.rec("ws.aggTrade", agg(1, t=BASE, m=True), BASE))
    assert eng.syms[SYM].last_trade["aggressor_side"] == "sell"
    eng.process(f.rec("ws.aggTrade", agg(2, t=BASE + 1, m=False), BASE + 1))
    assert eng.syms[SYM].last_trade["aggressor_side"] == "buy"
    bad = agg(3, t=BASE + 2)
    bad["m"] = "false"                                   # a string must not be coerced to True
    eng.process(f.rec("ws.aggTrade", bad, BASE + 2))
    assert eng.syms[SYM].last_trade["agg_id"] == 2 and eng.syms[SYM].malformed_last_ms == BASE + 2


def test_open_interest_keeps_raw_fields_and_no_unit_claim():
    from .helpers import BASE, IV, SYM, Feed, drive_bar, prepared_engine, ws_kline, candle
    f = Feed()
    eng = prepared_engine(f, BASE - IV)
    drive_bar(f, eng, BASE, until=BASE + IV)
    eng.process(f.rec("ws.kline", ws_kline(candle(BASE)), BASE + IV + 100))
    pk = [p for p in eng.tick(BASE + IV + 5000) if p["event_type"] == "bar_closed"][0]
    oi = pk["features"]["open_interest"]
    assert oi["valid"] and oi["value"]["raw"]["openInterest"] == "1000"
    assert oi["value"]["source"] == "GET /fapi/v1/openInterest"
    assert "USDT" not in oi["unit"] and "UNVERIFIED" in oi["unit"]
