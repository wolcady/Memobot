"""Network failure classification and bounded backoff.

Every failure is reported with the *stage* at which it happened so that a refusal
by a local/corporate proxy is never confused with an HTTP answer from Binance:

    dns              name resolution failed
    tcp_connect      TCP connection to the target (or to the proxy) failed
    proxy_connect    the HTTP proxy answered the CONNECT request with a non-200 status
    tls              TLS handshake / certificate failure
    source_http      Binance (or the archive host) answered with an HTTP status
    websocket_handshake  the server answered the WebSocket upgrade with a non-101 status
    websocket_protocol   framing / close / oversize problems after the upgrade
    timeout          no answer within the timeout
    malformed        the source answered 200 but the body could not be parsed

``proxy_status`` and ``http_status`` are kept separately; exactly one of them is set
for proxy_connect and source_http/websocket_handshake respectively.
"""
from __future__ import annotations

import re
import socket
import ssl

STAGES = ("dns", "tcp_connect", "proxy_connect", "tls", "source_http", "websocket_handshake",
          "websocket_protocol", "timeout", "malformed", "unknown")

_TUNNEL = re.compile(r"Tunnel connection failed:\s*(\d{3})")


def failure(stage: str, detail: str, proxy_status: int | None = None, http_status: int | None = None,
            retry_after_s: float | None = None) -> dict:
    assert stage in STAGES, stage
    return {"stage": stage, "detail": detail, "proxy_status": proxy_status,
            "http_status": http_status, "retry_after_s": retry_after_s}


def classify_exception(e: BaseException) -> dict:
    """Map a low-level exception (urllib / socket / ssl / asyncio) to a failure dict."""
    inner = getattr(e, "reason", None)          # urllib.error.URLError wraps the cause
    cause = inner if isinstance(inner, BaseException) else (e.__cause__ or e)
    text = f"{type(cause).__name__}: {cause}"
    m = _TUNNEL.search(str(cause)) or _TUNNEL.search(str(e))
    if m:
        return failure("proxy_connect", text, proxy_status=int(m.group(1)))
    if isinstance(cause, (ssl.SSLError, ssl.CertificateError)):
        return failure("tls", text)
    if isinstance(cause, socket.gaierror):
        return failure("dns", text)
    if isinstance(cause, (TimeoutError, socket.timeout)) or "timed out" in str(cause).lower():
        return failure("timeout", text)
    if isinstance(cause, (ConnectionRefusedError, ConnectionResetError, ConnectionAbortedError, OSError)):
        return failure("tcp_connect", text)
    return failure("unknown", text)


def backoff_s(attempt: int, base_s: float = 1.0, cap_s: float = 60.0) -> float:
    """Bounded exponential backoff: base * 2**attempt, never above cap (attempt >= 0)."""
    return float(min(cap_s, base_s * (2 ** max(0, attempt))))


def parse_retry_after(value) -> float | None:
    """Retry-After in delta-seconds form.  The HTTP-date form is not interpreted
    (we do not guess); it returns None and the caller falls back to backoff."""
    if value is None:
        return None
    try:
        v = float(str(value).strip())
    except ValueError:
        return None
    return v if v >= 0 else None
