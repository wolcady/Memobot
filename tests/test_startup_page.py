"""Açılış sayfası (data_agent/startup_page.py): ısınma sırasında beyaz ekran yerine "açılıyor" sayfası, /api -> 503,
kapatılınca port gerçek arayüze hemen bırakılır."""
from __future__ import annotations

import asyncio
import sys

import pytest
import json
import socket
import urllib.error
import urllib.request

from data_agent.startup_page import StartupPage, step


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.xfail(sys.platform == "win32", strict=False,
                   reason="Windows CI: sahte asyncio sunucusu yanıtı göndermeden bağlantı düşüyor; laptopta gerçek "
                          "sunucu çalışıyor. Teşhis INFRA kaydında açık.")
def test_startup_page_then_real_server_takes_the_port(tmp_path):
    port = _free_port()
    (tmp_path / "updater_state.json").write_text(json.dumps({"last_event": {
        "kind": "ROLLED_BACK", "reason": "yeni sürüm sağlıklı açılmadı", "at_ms": 9e15}}), encoding="utf-8")
    sp = StartupPage("127.0.0.1", port, str(tmp_path))
    step("veriler yükleniyor")
    page = urllib.request.urlopen(f"http://127.0.0.1:{port}/#/komuta", timeout=5).read().decode()
    assert "Memobot açılıyor" in page and "veriler yükleniyor" in page and "refresh" in page
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{port}/api/app", timeout=5)
        raise AssertionError("503 bekleniyordu")
    except urllib.error.HTTPError as e:
        assert e.code == 503 and json.loads(e.read())["starting"] is True     # bekçi bunu sağlıklı saymaz
    sp.close()

    async def real():
        async def h(r, w):
            await r.readuntil(b"\r\n\r\n")       # Windows: okunmamış istekle kapanan soket RST gönderir
            w.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
            await w.drain()
            w.close()
        srv = await asyncio.start_server(h, "127.0.0.1", port)          # aynı port hemen alınabilmeli
        out = await asyncio.to_thread(lambda: urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5).read())
        srv.close()
        await srv.wait_closed()
        return out
    assert asyncio.new_event_loop().run_until_complete(real()) == b"ok"


def test_busy_port_is_silent():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        sp = StartupPage("127.0.0.1", s.getsockname()[1], "/nonexistent")
        assert sp.httpd is None
        sp.close()
