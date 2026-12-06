"""Telegram bot token storage: the SAME encrypted backends as the Binance keys (binance_link/secret_store.py):
Windows DPAPI (OS-held key) or AES-256-GCM with the master key in MEMOBOT_SECRET_KEY (an environment variable,
never stored next to the token).  No plain-text fallback.  When neither is available the token can be supplied
through the environment variable MEMOBOT_TELEGRAM_TOKEN instead (read at runtime, never written anywhere).

The token is never returned by any method except load() (used internally to call the Telegram API)."""
from __future__ import annotations

import json
import os
import time

from binance_link.secret_store import SecretStoreError, pick_backend

ENV_TOKEN = "MEMOBOT_TELEGRAM_TOKEN"
TAG = "TELEGRAM"


def mask_token(t: str) -> str:
    t = str(t or "")
    if ":" in t:
        a, b = t.split(":", 1)
        return f"{a[:3]}…:{'…' + b[-4:] if len(b) > 8 else '…'}"
    return "…" + t[-4:] if len(t) > 8 else "…"


class TokenStore:
    def __init__(self, directory: str | None, backend=None, reason=None, environ=None):
        self.dir = directory
        self.environ = os.environ if environ is None else environ
        if backend is None and reason is None:
            backend, reason = pick_backend()
        self.backend, self.reason = (backend, reason) if directory else (None, "depo dizini yok")
        if self.dir and self.backend:
            os.makedirs(self.dir, exist_ok=True)

    @property
    def persistent(self) -> bool:
        return self.backend is not None

    def _paths(self):
        return os.path.join(self.dir, "telegram.cred"), os.path.join(self.dir, "telegram.meta.json")

    def info(self) -> dict:
        out = {"stored": False, "masked": None, "saved_at_ms": None, "backend": None, "source": None,
               "persistent_available": self.persistent, "persistent_reason": self.reason, "env_var": ENV_TOKEN}
        if self.dir:
            blob, meta = self._paths()
            if os.path.exists(blob) and os.path.exists(meta):
                try:
                    with open(meta, encoding="utf-8") as fh:
                        m = json.load(fh)
                    out.update(stored=True, masked=m.get("masked"), saved_at_ms=m.get("saved_at_ms"),
                               backend=m.get("backend"), source="ENCRYPTED_STORE")
                except (OSError, ValueError):
                    out.update(stored=True, masked="(okunamadı)", source="ENCRYPTED_STORE")
        if not out["stored"] and self.environ.get(ENV_TOKEN):
            out.update(stored=True, masked=mask_token(self.environ[ENV_TOKEN]), source="ENV_VAR", backend="ortam değişkeni")
        return out

    def save(self, token: str) -> dict:
        if not self.persistent:
            raise SecretStoreError("güvenli kalıcı saklama kurulu değil: " + (self.reason or "") +
                                   f" — alternatif: tokenı {ENV_TOKEN} ortam değişkeniyle verin")
        blob, meta = self._paths()
        data = json.dumps({"token": token, "tag": TAG}).encode()
        enc = self.backend.encrypt(data, TAG)
        if self.backend.decrypt(enc, TAG) != data:
            raise SecretStoreError("şifreleme doğrulaması başarısız")
        for path, content in ((blob, enc), (meta, json.dumps({"masked": mask_token(token), "saved_at_ms": int(time.time() * 1000),
                                                              "backend": self.backend.name}).encode())):
            tmp = path + ".tmp"
            with open(tmp, "wb") as fh:
                fh.write(content)
            os.replace(tmp, path)
        return self.info()

    def load(self):
        """The token or None.  Internal use only."""
        if self.persistent and self.dir:
            blob, _ = self._paths()
            if os.path.exists(blob):
                with open(blob, "rb") as fh:
                    d = json.loads(self.backend.decrypt(fh.read(), TAG).decode())
                if d.get("tag") != TAG:
                    raise SecretStoreError("kayıt Telegram'a ait değil")
                return d["token"]
        return self.environ.get(ENV_TOKEN) or None

    def delete(self) -> bool:
        if not self.dir:
            return False
        done = False
        for p in self._paths():
            if os.path.exists(p):
                if p.endswith(".cred"):
                    try:
                        with open(p, "r+b") as fh:
                            fh.write(os.urandom(os.path.getsize(p)))
                    except OSError:
                        pass
                os.remove(p)
                done = True
        return done
