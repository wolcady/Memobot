"""Encrypted storage of Binance API credentials, one record per environment (TESTNET / LIVE).

Backends, in order of preference (no silent fallback to plain text):
  1. DPAPI   - Windows Data Protection API (CryptProtectData, current-user scope).  The OS keeps the
               key; nothing else to configure.  Each environment uses its own entropy.
  2. AESGCM  - AES-256-GCM (package `cryptography`) with a master key from the environment
               variable MEMOBOT_SECRET_KEY (base64, 32 bytes), kept apart from the application
               and its files.  The environment name is authenticated data, so a TESTNET record
               can never be decrypted as LIVE.
  3. none    - persistent storage is NOT possible: nothing is written to disk; the connection
               test still works with credentials held only for that request.

The API secret is never returned by any method except `load()` (used internally to sign).
Metadata (masked key, time, backend) is stored next to the encrypted blob, without the secret.
"""
from __future__ import annotations

import base64
import json
import os
import sys
import time

ENVS = ("TESTNET", "LIVE")
MASTER_ENV = "MEMOBOT_SECRET_KEY"


class SecretStoreError(Exception):
    pass


def mask_key(k: str) -> str:
    k = str(k or "")
    return (k[:4] + "…" + k[-4:]) if len(k) > 10 else "…"


# ------------------------------------------------------------------ backends
class _Dpapi:
    name = "DPAPI"
    label = "Windows DPAPI (işletim sistemi gizli anahtar deposu, bu Windows kullanıcısına bağlı)"

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        class BLOB(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]
        self.ct, self.BLOB = ctypes, BLOB
        self.crypt32, self.kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32

    def _blob(self, b: bytes):
        buf = self.ct.create_string_buffer(b, len(b))
        return self.BLOB(len(b), self.ct.cast(buf, self.ct.POINTER(self.ct.c_char))), buf

    def _out(self, blob) -> bytes:
        try:
            return self.ct.string_at(blob.pbData, blob.cbData)
        finally:
            self.kernel32.LocalFree(blob.pbData)

    def encrypt(self, data: bytes, env: str) -> bytes:
        inp, _a = self._blob(data)
        ent, _b = self._blob(b"memobot:" + env.encode())
        out = self.BLOB()
        if not self.crypt32.CryptProtectData(self.ct.byref(inp), None, self.ct.byref(ent), None, None, 0x1,
                                             self.ct.byref(out)):          # 0x1 = CRYPTPROTECT_UI_FORBIDDEN
            raise SecretStoreError("DPAPI şifreleme başarısız")
        return self._out(out)

    def decrypt(self, data: bytes, env: str) -> bytes:
        inp, _a = self._blob(data)
        ent, _b = self._blob(b"memobot:" + env.encode())
        out = self.BLOB()
        if not self.crypt32.CryptUnprotectData(self.ct.byref(inp), None, self.ct.byref(ent), None, None, 0x1,
                                               self.ct.byref(out)):
            raise SecretStoreError("DPAPI çözme başarısız (başka bir Windows kullanıcısı / makine?)")
        return self._out(out)


class _AesGcm:
    name = "AESGCM"
    label = f"AES-256-GCM, ana anahtar {MASTER_ENV} ortam değişkeninde (dosyalarda değil)"

    def __init__(self, key: bytes):
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        self.a = AESGCM(key)

    def encrypt(self, data: bytes, env: str) -> bytes:
        n = os.urandom(12)
        return b"MB1" + n + self.a.encrypt(n, data, b"memobot:" + env.encode())

    def decrypt(self, data: bytes, env: str) -> bytes:
        if data[:3] != b"MB1":
            raise SecretStoreError("bilinmeyen şifreli kayıt biçimi")
        try:
            return self.a.decrypt(data[3:15], data[15:], b"memobot:" + env.encode())
        except Exception as e:                        # InvalidTag: wrong master key or tampered file
            raise SecretStoreError("çözülemedi: ana anahtar farklı veya dosya değiştirilmiş") from e


def pick_backend(environ=None, platform=None):
    """Returns (backend | None, reason).  Never returns a plain-text backend."""
    environ = os.environ if environ is None else environ
    platform = platform or sys.platform
    if platform == "win32":
        try:
            return _Dpapi(), None
        except Exception as e:                        # pragma: no cover - Windows only
            dp_err = f"DPAPI kullanılamadı: {type(e).__name__}"
    else:
        dp_err = "DPAPI yalnızca Windows'ta var"
    raw = environ.get(MASTER_ENV)
    if raw:
        try:
            key = base64.b64decode(raw, validate=True)
        except ValueError:
            return None, f"{MASTER_ENV} geçerli base64 değil"
        if len(key) != 32:
            return None, f"{MASTER_ENV} 32 bayt (base64) olmalı"
        try:
            return _AesGcm(key), None
        except ImportError:
            return None, "'cryptography' paketi kurulu değil (pip install cryptography)"
    return None, (f"{dp_err}; {MASTER_ENV} tanımlı değil. Kalıcı saklama kapalı: anahtar diske yazılmaz, "
                  "yalnızca geçici bağlantı testi yapılabilir.")


class SecretStore:
    def __init__(self, directory: str | None, backend=None, reason=None):
        self.dir = directory
        if backend is None and reason is None:
            backend, reason = pick_backend()
        self.backend, self.reason = (backend, reason) if directory else (None, "depo dizini yok")
        if self.dir and self.backend:
            os.makedirs(self.dir, exist_ok=True)

    @property
    def persistent(self) -> bool:
        return self.backend is not None

    def _paths(self, env):
        if env not in ENVS:
            raise SecretStoreError("ortam TESTNET veya LIVE olmalı")
        return os.path.join(self.dir, f"{env.lower()}.cred"), os.path.join(self.dir, f"{env.lower()}.meta.json")

    def info(self, env) -> dict:
        """Safe to show: never contains the secret."""
        out = {"stored": False, "masked_key": None, "saved_at_ms": None, "backend": None}
        if not self.dir:
            return out
        blob, meta = self._paths(env)
        if os.path.exists(blob) and os.path.exists(meta):
            try:
                with open(meta, encoding="utf-8") as fh:
                    m = json.load(fh)
                out.update(stored=True, masked_key=m.get("masked_key"), saved_at_ms=m.get("saved_at_ms"),
                           backend=m.get("backend"))
            except (OSError, ValueError):
                out.update(stored=True, masked_key="(okunamadı)")
        return out

    def save(self, env, api_key: str, api_secret: str) -> dict:
        if not self.persistent:
            raise SecretStoreError("güvenli kalıcı saklama kurulu değil: " + (self.reason or ""))
        blob, meta = self._paths(env)
        data = json.dumps({"api_key": api_key, "api_secret": api_secret, "env": env}).encode()
        enc = self.backend.encrypt(data, env)
        if self.backend.decrypt(enc, env) != data:               # round-trip before anything is replaced
            raise SecretStoreError("şifreleme doğrulaması başarısız")
        for path, content, mode in ((blob, enc, "wb"),
                                    (meta, json.dumps({"env": env, "masked_key": mask_key(api_key),
                                                       "saved_at_ms": int(time.time() * 1000),
                                                       "backend": self.backend.name}).encode(), "wb")):
            tmp = path + ".tmp"
            with open(tmp, mode) as fh:
                fh.write(content)
            os.replace(tmp, path)
        return self.info(env)

    def load(self, env):
        """(api_key, api_secret) or None.  Internal use only (signing)."""
        if not self.persistent:
            return None
        blob, _ = self._paths(env)
        if not os.path.exists(blob):
            return None
        with open(blob, "rb") as fh:
            d = json.loads(self.backend.decrypt(fh.read(), env).decode())
        if d.get("env") != env:
            raise SecretStoreError("kayıt başka bir ortama ait")
        return d["api_key"], d["api_secret"]

    def delete(self, env) -> bool:
        if not self.dir:
            return False
        done = False
        for p in self._paths(env):
            if os.path.exists(p):
                if p.endswith(".cred"):                          # overwrite before unlinking (best effort)
                    try:
                        n = os.path.getsize(p)
                        with open(p, "r+b") as fh:
                            fh.write(os.urandom(n))
                    except OSError:
                        pass
                os.remove(p)
                done = True
        return done
