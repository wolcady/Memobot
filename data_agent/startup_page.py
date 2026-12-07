"""Açılış sayfası: bot ısınırken (LiveRunner kurulumu laptopta dakikalar sürebilir) arayüz portu boş kalıyor ve
Tailscale üzerinden beyaz ekran görünüyordu.  Kurulum boyunca AYRI BİR İŞ PARÇACIĞINDA küçük bir HTTP sunucusu aynı
portta "Memobot açılıyor…" sayfası verir (5 sn'de bir kendini yeniler), /api/* -> 503 {"starting": true}.  Gerçek
arayüz başlamadan hemen önce kapatılır.  Bekçinin sağlık kontrolü 503'ü sağlıklı SAYMAZ."""
from __future__ import annotations

import html
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STEP = {"text": "başlatılıyor", "t0": time.time()}


def step(text: str):
    STEP["text"] = str(text)


def _last_event(data_dir):
    try:
        with open(os.path.join(data_dir, "updater_state.json"), encoding="utf-8") as fh:
            e = (json.load(fh) or {}).get("last_event") or {}
    except (OSError, ValueError):
        return ""
    if not e or time.time() * 1000 - e.get("at_ms", 0) > 3600_000:
        return ""
    names = {"UPDATED": "güncellendi", "ROLLED_BACK": "güncelleme GERİ ALINDI", "UPDATE_BLOCKED":
             "güncelleme yapılamadı", "UPDATE_FAILED": "güncelleme başarısız", "CRASHED": "çöktü, yeniden başlatıldı",
             "UPDATE_SKIPPED": "güncelleme atlandı"}
    t = time.strftime("%H:%M", time.localtime(e.get("at_ms", 0) / 1000))
    return f"Son bekçi olayı ({t}): {names.get(e.get('kind'), e.get('kind'))}" + (
        f" — {e['reason']}" if e.get("reason") else "")


def _handler(data_dir):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, ctype, body):
            b = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            el = int(time.time() - STEP["t0"])
            if self.path.startswith("/api/"):
                return self._send(503, "application/json", json.dumps(
                    {"error": "bot açılıyor", "starting": True, "step": STEP["text"], "elapsed_s": el}))
            ev = _last_event(data_dir)
            page = ("<!doctype html><html lang='tr'><head><meta charset='utf-8'><meta http-equiv='refresh' "
                    "content='5'><meta name='viewport' content='width=device-width,initial-scale=1'>"
                    "<title>Memobot açılıyor…</title><style>body{background:#0b0e14;color:#e6e6e6;font:15px "
                    "system-ui,sans-serif;display:flex;align-items:center;justify-content:center;height:100vh;"
                    "margin:0}.c{max-width:520px;padding:24px;border:1px solid #2a2f3a;border-radius:14px}"
                    "b{color:#ff9a3c}.f{color:#8a93a6;font-size:13px;margin-top:10px}</style></head><body><div "
                    f"class='c'><b>Memobot açılıyor…</b><div style='margin-top:8px'>{html.escape(STEP['text'])} "
                    f"· {el // 60} dk {el % 60} sn</div>"
                    + (f"<div class='f'>{html.escape(ev)}</div>" if ev else "")
                    + "<div class='f'>Veriler yüklenip stratejiler ısınırken birkaç dakika sürebilir; sayfa "
                      "kendiliğinden yenilenir.</div></div></body></html>")
            return self._send(200, "text/html; charset=utf-8", page)
    return H


class StartupPage:
    def __init__(self, host, port, data_dir):
        self.httpd = None
        try:
            self.httpd = ThreadingHTTPServer((host, port), _handler(data_dir))
        except OSError:
            return                              # port dolu: sessizce yok (gerçek arayüz zaten hata verecek)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.3}, daemon=True).start()

    def close(self):
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
            self.httpd = None
