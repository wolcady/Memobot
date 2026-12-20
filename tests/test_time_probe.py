"""DATA-012: saat ölçümü açık bağlantıda ikinci istekle yapılır (el sıkışma ölçüme girmez)."""
import asyncio
import http.server
import json
import threading
import time

from data_agent.rest import RestClient


class _H(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    seen = []

    def do_GET(self):
        _H.seen.append((self.path, id(self.connection)))
        b = json.dumps({"serverTime": int(time.time() * 1000)}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass


def test_probe_reuses_one_connection_and_returns_server_time():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        class Gate:
            async def acquire(self, w, g):
                self.w = w
        g = Gate()
        rc = RestClient(f"http://127.0.0.1:{srv.server_port}", 5, g)
        data, text, send_ms, recv_ms = asyncio.run(rc.time_probe())
        assert "serverTime" in data and recv_ms >= send_ms and g.w == 2
        assert [p for p, _ in _H.seen] == ["/fapi/v1/time", "/fapi/v1/time"]
        assert len({c for _, c in _H.seen}) == 1                  # same TCP connection: second one is measured
    finally:
        srv.shutdown()
