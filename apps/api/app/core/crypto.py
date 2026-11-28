"""AES-256-GCM envelope encryption: a random data key per value, wrapped by the master key."""

from __future__ import annotations

import base64
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VERSION_PREFIX = "v1."
_NONCE = 12


class EnvelopeCrypto:
    def __init__(self, master_key: bytes) -> None:
        if len(master_key) != 32:
            raise ValueError("master key must be 32 bytes")
        self._master = AESGCM(master_key)

    def encrypt(self, plaintext: str, aad: bytes = b"") -> str:
        dek = AESGCM.generate_key(bit_length=256)
        dek_nonce, nonce = os.urandom(_NONCE), os.urandom(_NONCE)
        wrapped = self._master.encrypt(dek_nonce, dek, aad)
        ciphertext = AESGCM(dek).encrypt(nonce, plaintext.encode("utf-8"), aad)
        blob = dek_nonce + wrapped + nonce + ciphertext
        return VERSION_PREFIX + base64.urlsafe_b64encode(blob).decode("ascii")

    def decrypt(self, token: str, aad: bytes = b"") -> str:
        if not token.startswith(VERSION_PREFIX):
            raise ValueError("unsupported ciphertext version")
        blob = base64.urlsafe_b64decode(token[len(VERSION_PREFIX) :])
        dek_nonce, rest = blob[:_NONCE], blob[_NONCE:]
        wrapped, rest = rest[:48], rest[48:]
        nonce, ciphertext = rest[:_NONCE], rest[_NONCE:]
        dek = self._master.decrypt(dek_nonce, wrapped, aad)
        return AESGCM(dek).decrypt(nonce, ciphertext, aad).decode("utf-8")


def get_crypto() -> EnvelopeCrypto:
    from app.core.config import get_settings

    return EnvelopeCrypto(get_settings().master_key())
