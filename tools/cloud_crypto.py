"""Bulut backtest sonuçlarının şifrelenmesi (AES-256-GCM).  Anahtar: 32 bayt, base64.

GitHub tarafında anahtar yalnızca "Secrets" içinde durur (MEMOBOT_RESULT_KEY ortam değişkeni olarak işe verilir; açık
repoda da görünmez), bot tarafında Windows DPAPI / AES ile şifreli saklanır (memobot/cloud_sync.py).  Anahtar yoksa
bulut işi sonuç YÜKLEMEZ - düz metin sonuç hiçbir zaman dışarı çıkmaz."""
from __future__ import annotations

import base64
import os

MAGIC = b"MBC1"
ENV = "MEMOBOT_RESULT_KEY"
AAD = b"memobot:cloud-result"


class CloudCryptoError(Exception):
    pass


def new_key() -> str:
    return base64.b64encode(os.urandom(32)).decode()


def _key(key_b64: str) -> bytes:
    try:
        k = base64.b64decode(str(key_b64).strip(), validate=True)
    except Exception as e:                                  # noqa: BLE001
        raise CloudCryptoError("anahtar base64 değil") from e
    if len(k) != 32:
        raise CloudCryptoError("anahtar 32 bayt (base64) olmalı")
    return k


def encrypt(key_b64: str, data: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    n = os.urandom(12)
    return MAGIC + n + AESGCM(_key(key_b64)).encrypt(n, data, AAD)


def decrypt(key_b64: str, blob: bytes) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if blob[:4] != MAGIC:
        raise CloudCryptoError("bilinmeyen dosya biçimi (MBC1 değil)")
    try:
        return AESGCM(_key(key_b64)).decrypt(blob[4:16], blob[16:], AAD)
    except Exception as e:                                  # noqa: BLE001 - InvalidTag
        raise CloudCryptoError("çözülemedi: anahtar farklı ya da dosya değiştirilmiş") from e


def env_key(required: bool) -> str | None:
    k = (os.environ.get(ENV) or "").strip()
    if not k:
        if required:
            raise CloudCryptoError(f"{ENV} yok: GitHub -> Settings -> Secrets and variables -> Actions içine botun "
                                   "ürettiği anahtarı ekleyin (anahtarsız sonuç yüklenmez)")
        return None
    _key(k)
    return k
