"""Minimal RFC 6455 WebSocket client on asyncio streams (stdlib only).

Supports TLS, an HTTP CONNECT proxy taken from the environment, text frames,
fragmentation, ping/pong and close.  Only what the Binance market streams need.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import ssl
import struct
from urllib.parse import urlsplit

from .netdiag import classify_exception, failure

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class WSError(Exception):
    """``stage`` follows netdiag.STAGES; ``proxy_status``/``http_status`` are separate."""

    def __init__(self, msg: str, stage: str = "websocket_protocol", proxy_status=None, http_status=None):
        super().__init__(msg)
        self.stage, self.proxy_status, self.http_status = stage, proxy_status, http_status

    def to_payload(self) -> dict:
        return {"stage": self.stage, "proxy_status": self.proxy_status, "http_status": self.http_status,
                "detail": str(self)}


class WSHandshakeError(WSError):
    def __init__(self, status: int, detail: str, stage: str = "websocket_handshake"):
        if stage == "proxy_connect":
            super().__init__(f"proxy CONNECT refused by proxy: HTTP {status} (not a Binance response)",
                             stage, proxy_status=status)
        else:
            super().__init__(f"websocket upgrade refused by server: {detail}", stage, http_status=status)
        self.status, self.detail = status, detail


class WSClosed(WSError):
    """close_code: the WebSocket close code sent by the server (None when the TCP connection was lost)."""

    def __init__(self, *a, close_code=None, **k):
        super().__init__(*a, **k)
        self.close_code = close_code


def _proxy_from_env():
    for k in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        v = os.environ.get(k)
        if v:
            u = urlsplit(v if "://" in v else "http://" + v)
            return u.hostname, u.port or 8080, u.username, u.password
    return None


class WSClient:
    def __init__(self, url: str, max_bytes: int = 4 * 1024 * 1024, use_env_proxy: bool = True,
                 headers: dict | None = None):
        self.url, self.max_bytes = url, max_bytes
        self.headers = dict(headers or {})          # extra upgrade headers (never logged)
        self.use_env_proxy = use_env_proxy
        self.reader = self.writer = None
        self.closed = True
        self._send_lock = asyncio.Lock()

    async def connect(self, timeout: float = 15.0) -> None:
        u = urlsplit(self.url)
        host, port = u.hostname, u.port or 443
        path = (u.path or "/") + (("?" + u.query) if u.query else "")
        ctx = ssl.create_default_context()
        proxy = _proxy_from_env() if self.use_env_proxy else None
        try:
            if proxy:
                self.reader, self.writer = await asyncio.wait_for(asyncio.open_connection(proxy[0], proxy[1]), timeout)
                hdr = f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n"
                if proxy[2]:
                    cred = base64.b64encode(f"{proxy[2]}:{proxy[3] or ''}".encode()).decode()
                    hdr += f"Proxy-Authorization: Basic {cred}\r\n"
                self.writer.write((hdr + "\r\n").encode())
                head = await asyncio.wait_for(self.reader.readuntil(b"\r\n\r\n"), timeout)
                status = int(head.split(b" ", 2)[1])
                if status != 200:
                    await self._abort()
                    raise WSHandshakeError(status, "proxy CONNECT refused", stage="proxy_connect")
                try:
                    await asyncio.wait_for(self.writer.start_tls(ctx, server_hostname=host), timeout)
                except (ssl.SSLError, ssl.CertificateError) as e:
                    await self._abort()
                    raise WSError(f"TLS failed: {type(e).__name__}: {e}", "tls") from e
            else:
                self.reader, self.writer = await asyncio.wait_for(
                    asyncio.open_connection(host, port, ssl=ctx, server_hostname=host), timeout)
            key = base64.b64encode(os.urandom(16)).decode()
            req = (f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                   f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                   + "".join(f"{k}: {v}\r\n" for k, v in self.headers.items()) + "\r\n")
            self.writer.write(req.encode())
            head = await asyncio.wait_for(self.reader.readuntil(b"\r\n\r\n"), timeout)
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, ssl.SSLError) as e:
            await self._abort()
            if isinstance(e, asyncio.TimeoutError):
                f = failure("timeout", f"TimeoutError during connect ({timeout}s)")
            elif isinstance(e, asyncio.IncompleteReadError):
                f = failure("websocket_protocol", "connection closed during handshake")
            else:
                f = classify_exception(e)
            raise WSError(f"connect failed: {f['detail']}", f["stage"], f["proxy_status"]) from e
        lines = head.decode("latin-1").split("\r\n")
        status = int(lines[0].split(" ")[1])
        headers = {l.split(":", 1)[0].strip().lower(): l.split(":", 1)[1].strip() for l in lines[1:] if ":" in l}
        if status != 101:
            await self._abort()
            raise WSHandshakeError(status, lines[0])
        want = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
        if headers.get("sec-websocket-accept") != want:
            await self._abort()
            raise WSError("handshake failed: bad Sec-WebSocket-Accept", "websocket_handshake")
        self.closed = False

    async def _abort(self):
        self.closed = True
        if self.writer is not None:
            try:
                self.writer.close()
                await asyncio.wait_for(self.writer.wait_closed(), 2)
            except Exception:
                pass

    async def _send_frame(self, opcode: int, payload: bytes) -> None:
        n = len(payload)
        head = bytes([0x80 | opcode])
        if n < 126:
            head += bytes([0x80 | n])
        elif n < 65536:
            head += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            head += bytes([0x80 | 127]) + struct.pack(">Q", n)
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        async with self._send_lock:
            self.writer.write(head + mask + masked)
            await self.writer.drain()

    async def send_text(self, s: str) -> None:
        await self._send_frame(0x1, s.encode())

    async def send_ping(self, data: bytes = b"") -> None:
        await self._send_frame(0x9, data)

    async def recv(self) -> str:
        """Next complete text message; answers ping, raises WSClosed on close."""
        buf, first_op = bytearray(), None
        while True:
            try:
                b0, b1 = await self.reader.readexactly(2)
                fin, op = b0 & 0x80, b0 & 0x0F
                n = b1 & 0x7F
                if n == 126:
                    (n,) = struct.unpack(">H", await self.reader.readexactly(2))
                elif n == 127:
                    (n,) = struct.unpack(">Q", await self.reader.readexactly(8))
                if n > self.max_bytes:
                    raise WSError(f"frame too large: {n}")
                mask = await self.reader.readexactly(4) if b1 & 0x80 else None
                data = await self.reader.readexactly(n) if n else b""
            except (asyncio.IncompleteReadError, OSError, ssl.SSLError) as e:
                await self._abort()
                raise WSClosed(f"connection lost: {type(e).__name__}") from e
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            if op == 0x9:
                await self._send_frame(0xA, data)
                continue
            if op == 0xA:
                continue
            if op == 0x8:
                try:
                    await self._send_frame(0x8, data[:2])
                except Exception:
                    pass
                await self._abort()
                code = struct.unpack(">H", data[:2])[0] if len(data) >= 2 else None
                raise WSClosed(f"closed by server (code {code})", close_code=code)
            if op in (0x1, 0x2):
                first_op = op
                buf = bytearray(data)
            elif op == 0x0:
                buf += data
            if len(buf) > self.max_bytes:
                raise WSError("message too large")
            if fin:
                return bytes(buf).decode("utf-8", errors="replace")

    async def close(self) -> None:
        if not self.closed:
            try:
                await self._send_frame(0x8, struct.pack(">H", 1000))
            except Exception:
                pass
        await self._abort()
