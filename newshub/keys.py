"""News provider API keys (CryptoPanic, Whale Alert): the SAME encrypted backends as the Binance / Telegram secrets
(Windows DPAPI or AES-256-GCM with MEMOBOT_SECRET_KEY), or an environment variable read at runtime.
A key is never returned to the UI / API (masked only), never logged and never written in plain text."""
from __future__ import annotations

import json
import os
import time

from binance_link.secret_store import SecretStoreError, mask_key, pick_backend


class ProviderKeys:
    def __init__(self, directory, backend=None, reason=None, environ=None):
        self.dir = directory
        self.environ = os.environ if environ is None else environ
        if backend is None and reason is None:
            backend, reason = pick_backend()
        self.backend, self.reason = (backend, reason) if directory else (None, "depo dizini yok")
        if self.dir and self.backend:
            os.makedirs(self.dir, exist_ok=True)

    def _paths(self, name):
        n = "".join(c for c in name.lower() if c.isalnum() or c == "_")
        return os.path.join(self.dir, f"{n}.cred"), os.path.join(self.dir, f"{n}.meta.json")

    def info(self, name) -> dict:
        out = {"stored": False, "masked": None, "source": None, "env_var": name, "persistent_available": self.backend is not None,
               "persistent_reason": self.reason}
        if self.dir:
            blob, meta = self._paths(name)
            if os.path.exists(blob) and os.path.exists(meta):
                try:
                    with open(meta, encoding="utf-8") as fh:
                        m = json.load(fh)
                    out.update(stored=True, masked=m.get("masked"), saved_at_ms=m.get("saved_at_ms"), source="ENCRYPTED_STORE")
                except (OSError, ValueError):
                    out.update(stored=True, masked="(okunamadı)", source="ENCRYPTED_STORE")
        if not out["stored"] and self.environ.get(name):
            out.update(stored=True, masked=mask_key(self.environ[name]), source="ENV_VAR")
        return out

    def save(self, name, value: str) -> dict:
        if self.backend is None or not self.dir:
            raise SecretStoreError("güvenli kalıcı saklama kurulu değil: " + (self.reason or "") +
                                   f" — alternatif: anahtarı {name} ortam değişkeniyle verin")
        value = str(value or "").strip()
        if len(value) < 8:
            raise SecretStoreError("anahtar çok kısa")
        blob, meta = self._paths(name)
        data = json.dumps({"key": value, "tag": name}).encode()
        enc = self.backend.encrypt(data, name)
        if self.backend.decrypt(enc, name) != data:
            raise SecretStoreError("şifreleme doğrulaması başarısız")
        for path, content in ((blob, enc), (meta, json.dumps({"masked": mask_key(value), "saved_at_ms": int(time.time() * 1000)}).encode())):
            tmp = path + ".tmp"
            with open(tmp, "wb") as fh:
                fh.write(content)
            os.replace(tmp, path)
        return self.info(name)

    def load(self, name):
        """Internal use only (request signing / query parameter)."""
        if self.backend is not None and self.dir:
            blob, _ = self._paths(name)
            if os.path.exists(blob):
                with open(blob, "rb") as fh:
                    d = json.loads(self.backend.decrypt(fh.read(), name).decode())
                if d.get("tag") == name:
                    return d["key"]
        return self.environ.get(name) or None

    def delete(self, name) -> bool:
        done = False
        if self.dir:
            for p in self._paths(name):
                if os.path.exists(p):
                    os.remove(p)
                    done = True
        return done
