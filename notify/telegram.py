"""Minimal Telegram Bot API client (send-only use): getMe, getWebhookInfo, getUpdates (chat discovery only),
sendMessage, sendPhoto (decision charts).  The token appears only inside the request URL; every error text is scrubbed of it, and the URL is
never logged or returned.  Blocking (urllib) - always called from a worker thread, never from the event loop."""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

API = "https://api.telegram.org"
TOKEN_RE = re.compile(r"^\d{5,15}:[A-Za-z0-9_-]{30,80}$")


class TelegramError(Exception):
    def __init__(self, kind, message, http=None, retry_after=None):
        super().__init__(message)
        self.kind, self.http, self.retry_after = kind, http, retry_after

    def to_dict(self):
        return {"kind": self.kind, "message": str(self), "http": self.http, "retry_after": self.retry_after}


def scrub(text, token=None) -> str:
    s = str(text or "")
    if token:
        s = s.replace(token, "***")
    return re.sub(r"bot\d{5,15}:[A-Za-z0-9_-]{20,}", "bot***", s)


def default_transport(url, body: bytes, timeout: float):
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def default_photo_transport(url, body: bytes, content_type: str, timeout: float):
    req = urllib.request.Request(url, data=body, headers={"Content-Type": content_type}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def multipart(fields: dict, file_field: str, filename: str, data: bytes, mime="image/png") -> tuple[bytes, str]:
    import uuid
    bd = "memobot" + uuid.uuid4().hex
    out = []
    for k, v in fields.items():
        out.append(f"--{bd}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8"))
    out.append(f"--{bd}\r\nContent-Disposition: form-data; name=\"{file_field}\"; filename=\"{filename}\"\r\n"
               f"Content-Type: {mime}\r\n\r\n".encode("utf-8") + data + b"\r\n")
    out.append(f"--{bd}--\r\n".encode())
    return b"".join(out), f"multipart/form-data; boundary={bd}"


KIND_TR = {"UNAUTHORIZED": "token geçersiz veya iptal edilmiş (BotFather'dan yeni token alın)",
           "NOT_FOUND": "token geçersiz (Telegram bu botu bulamadı)",
           "BAD_REQUEST": "Telegram isteği reddetti",
           "FORBIDDEN": "bot bu sohbete mesaj gönderemiyor (bot engellenmiş olabilir veya /start gönderilmemiş)",
           "RATE_LIMIT": "Telegram hız sınırı",
           "SERVER": "Telegram sunucu hatası",
           "NETWORK": "Telegram'a ulaşılamadı (ağ / proxy / güvenlik duvarı)",
           "BAD_RESPONSE": "Telegram yanıtı anlaşılamadı"}


class TelegramClient:
    def __init__(self, token, transport=None, timeout=10.0, photo_transport=None):
        self.token, self.transport, self.timeout = token, transport or default_transport, timeout
        self.photo_transport = photo_transport or default_photo_transport

    def call(self, method, params=None):
        url = f"{API}/bot{self.token}/{method}"
        try:
            status, text = self.transport(url, json.dumps(params or {}).encode(), self.timeout)
        except Exception as e:                           # noqa: BLE001 - network: message scrubbed
            raise TelegramError("NETWORK", f"{KIND_TR['NETWORK']}: {scrub(type(e).__name__ + ' ' + str(e), self.token)[:160]}")
        return self._parse(status, text)

    def send_photo(self, chat_id, png: bytes, caption: str):
        """sendPhoto (multipart).  Caption <= 1024 characters (Telegram limit)."""
        url = f"{API}/bot{self.token}/sendPhoto"
        cap = caption if len(caption) <= 1024 else caption[:1020] + " …"
        body, ctype = multipart({"chat_id": chat_id, "caption": cap}, "photo", "memobot_chart.png", png)
        try:
            status, text = self.photo_transport(url, body, ctype, max(self.timeout, 20.0))
        except Exception as e:                           # noqa: BLE001
            raise TelegramError("NETWORK", f"{KIND_TR['NETWORK']}: {scrub(type(e).__name__ + ' ' + str(e), self.token)[:160]}")
        return self._parse(status, text)

    def _parse(self, status, text):
        try:
            d = json.loads(text)
        except ValueError:
            raise TelegramError("SERVER" if status >= 500 else "BAD_RESPONSE", f"{KIND_TR['BAD_RESPONSE']} (HTTP {status})", status)
        if d.get("ok") is True:
            return d.get("result")
        code = d.get("error_code") or status
        desc = scrub(d.get("description"), self.token)[:200]
        ra = (d.get("parameters") or {}).get("retry_after")
        kind = {401: "UNAUTHORIZED", 404: "NOT_FOUND", 400: "BAD_REQUEST", 403: "FORBIDDEN", 429: "RATE_LIMIT"}.get(
            code, "SERVER" if (code or 0) >= 500 else "BAD_REQUEST")
        raise TelegramError(kind, f"{KIND_TR[kind]}: {desc}" if desc else KIND_TR[kind], code,
                            int(ra) if isinstance(ra, (int, float)) else None)

    def get_me(self):
        return self.call("getMe")

    def webhook_info(self):
        return self.call("getWebhookInfo")

    def get_updates(self, limit=100):
        # no offset: updates are only READ for chat discovery, never confirmed or interpreted as commands
        return self.call("getUpdates", {"limit": limit, "timeout": 0, "allowed_updates": ["message"]})

    def send(self, chat_id, text):
        return self.call("sendMessage", {"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True})
