"""Signed (HMAC-SHA256) Binance REST client for the connection page.

* The secret only ever enters `hmac.new`; it is not stored on the object as text that is
  returned, logged or put in an exception.
* Error messages never contain the request URL (it carries the signature) or headers.
* Only hosts allowed for the selected environment can be called (no mixing TESTNET / LIVE).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from urllib.parse import urlsplit

ERROR_TR = {
    -1021: "zaman damgası recvWindow dışında (bilgisayar saati?)",
    -1022: "imza geçersiz (API Secret yanlış olabilir)",
    -2014: "API anahtarı biçimi geçersiz",
    -2015: "API anahtarı, IP kısıtı veya bu işlem için izin geçersiz",
    -1102: "zorunlu parametre eksik",
    -2019: "marjin yetersiz",
    -4061: "pozisyon modu emirle uyumsuz (hedge/tek yön)",
    -1013: "emir filtre kontrolünü geçemedi",
    -4164: "emir nominal değeri minimumun altında",
    -2013: "emir bulunamadı",
    -2021: "emir hemen tetiklenirdi (stop fiyatı piyasanın yanlış tarafında)",
    -2022: "reduce-only emir reddedildi (azaltılacak pozisyon yok)",
    -4120: "koşullu emir algo uç noktasıyla gönderilmeli",
    -4046: "marjin tipi zaten bu değerde",
    -1007: "sunucu zaman aşımı: emrin durumu bilinmiyor (sorgu ile uzlaştırılmalı)",
    -1006: "beklenmeyen yanıt: emrin durumu bilinmiyor (sorgu ile uzlaştırılmalı)",
}


class LinkError(Exception):
    """stage: network | http | binance | malformed | config.  Contains no URL, header or secret."""

    def __init__(self, stage, message, http_status=None, code=None):
        super().__init__(message)
        self.stage, self.http_status, self.code = stage, http_status, code

    def to_dict(self):
        return {"stage": self.stage, "http_status": self.http_status, "binance_code": self.code,
                "message": str(self)}


def sign(secret: str, query: str) -> str:
    return hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()


def urllib_transport(method, url, headers, timeout):
    req = urllib.request.Request(url, method=method, headers=headers,
                                 data=b"" if method in ("POST", "PUT", "DELETE") else None)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, (e.read().decode("utf-8", "replace") if hasattr(e, "read") else "")
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        reason = getattr(e, "reason", e)
        txt = str(reason)
        if "Tunnel connection failed" in txt or "403" in txt and "Forbidden" in txt:
            raise LinkError("network", f"vekil sunucu (proxy) bağlantıyı reddetti: {txt[:120]}") from None
        raise LinkError("network", f"sunucuya ulaşılamadı: {type(reason).__name__}: {txt[:120]}") from None


class SignedClient:
    def __init__(self, base_url, allowed_hosts, api_key=None, api_secret=None, recv_window=5000, timeout=10.0,
                 transport=urllib_transport, clock=time.time):
        host = urlsplit(base_url).hostname
        if urlsplit(base_url).scheme != "https" or host not in allowed_hosts:
            raise LinkError("config", f"izin verilmeyen adres: {host} (bu ortam için yalnızca {sorted(allowed_hosts)})")
        self.base, self.allowed = base_url.rstrip("/"), set(allowed_hosts)
        self.key = api_key
        self._sig = (lambda q: sign(api_secret, q)) if api_secret else None
        self.recv_window, self.timeout, self.transport, self.clock = recv_window, timeout, transport, clock
        self.offset_ms = 0

    def _call(self, method, base, path, params, signed):
        params = dict(params or {})
        headers = {"User-Agent": "memobot/1.0", "Accept": "application/json"}
        if signed:
            if not (self.key and self._sig):
                raise LinkError("config", "API anahtarı / secret yok")
            params["recvWindow"] = self.recv_window
            params["timestamp"] = int(self.clock() * 1000) + self.offset_ms
        q = urllib.parse.urlencode(params)
        if signed:
            q = q + ("&" if q else "") + "signature=" + self._sig(q)
        if self.key and (signed or path.endswith("listenKey")):
            headers["X-MBX-APIKEY"] = self.key
        url = base + path + ("?" + q if q else "")
        status, body = self.transport(method, url, headers, self.timeout)
        try:
            data = json.loads(body) if body else None
        except ValueError:
            raise LinkError("malformed", f"HTTP {status}: JSON olmayan yanıt", status) from None
        if status != 200:
            code = data.get("code") if isinstance(data, dict) else None
            msg = data.get("msg") if isinstance(data, dict) else None
            tr = ERROR_TR.get(code)
            raise LinkError("binance" if code is not None else "http",
                            f"HTTP {status}" + (f", Binance {code}" if code is not None else "") +
                            (f": {tr}" if tr else "") + (f" ({str(msg)[:160]})" if msg else ""), status, code)
        return data

    def get(self, path, params=None, signed=False):
        return self._call("GET", self.base, path, params, signed)

    def post(self, path, params=None, signed=True):
        return self._call("POST", self.base, path, params, signed)

    def put(self, path, params=None, signed=False):
        return self._call("PUT", self.base, path, params, signed)

    def delete(self, path, params=None, signed=True):
        return self._call("DELETE", self.base, path, params, signed)

    @property
    def host(self):
        return urlsplit(self.base).hostname

    def get_other(self, base_url, path, params=None, signed=True):
        """Another host of the SAME environment (LIVE: api.binance.com for key permissions)."""
        host = urlsplit(base_url).hostname
        if host not in self.allowed:
            raise LinkError("config", f"izin verilmeyen adres: {host}")
        return self._call("GET", base_url.rstrip("/"), path, params, signed)

    def sync_time(self):
        t0 = self.clock()
        d = self.get("/fapi/v1/time")
        t1 = self.clock()
        st = d.get("serverTime") if isinstance(d, dict) else None
        if not isinstance(st, int):
            raise LinkError("malformed", "sunucu zamanı okunamadı")
        self.offset_ms = int(st - (t0 + t1) / 2 * 1000)
        return st, int((t1 - t0) * 1000)
