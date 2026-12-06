"""Gizli bilgi maskeleme: anahtar / secret / imza / parola / token / çerez alanları ve metin içindeki benzerleri."""
from __future__ import annotations

import re

R = "<REDACTED>"
SECRET_KEY = re.compile(r"(api[_-]?key|secret|signature|passw|password|token|cookie|authorization|app[_-]?pass|"
                        r"private|listenkey|listen_key|session)", re.I)
TEXT_PATTERNS = [
    (re.compile(r"(signature=)[0-9a-fA-F]+"), r"\1" + R),
    (re.compile(r"(X-MBX-APIKEY[\"':= ]+)[A-Za-z0-9]{16,}", re.I), r"\1" + R),
    (re.compile(r"((?:api[_-]?key|secret|token|password|listenKey)[\"']?\s*[:=]\s*[\"']?)[^\s\"',;&]{6,}", re.I), r"\1" + R),
    (re.compile(r"[A-Za-z0-9]{48,}"), R),                     # long opaque strings (keys / listen keys / tokens)
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"), "<EMAIL>"),     # e-mail addresses (personal data)
]


def redact_text(s: str) -> str:
    if not isinstance(s, str):
        return s
    for p, rep in TEXT_PATTERNS:
        s = p.sub(rep, s)
    return s


def redact(obj):
    if isinstance(obj, dict):
        return {k: (R if isinstance(k, str) and SECRET_KEY.search(k) and obj[k] not in (None, "", False, True)
                    and not isinstance(obj[k], (dict, list)) else redact(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(x) for x in obj]
    if isinstance(obj, str):
        return redact_text(obj)
    return obj
