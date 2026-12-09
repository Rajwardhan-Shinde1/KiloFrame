"""Pairing a worker PC with the Manager, and storing the worker's secret safely.

The Manager shows an 8-character code (single use, 10 minutes). A worker that sends it
gets a worker id and a random secret. The Manager keeps only a SHA-256 of the secret;
the worker keeps the secret encrypted with Windows DPAPI (only its Windows account can
read it).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import threading
import time

ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I/L
CODE_LEN = 8
CODE_TTL_S = 600


class PairingCodes:
    def __init__(self):
        self._codes: dict[str, float] = {}
        self._lock = threading.Lock()

    def new_code(self, now: float | None = None) -> str:
        now = time.time() if now is None else now
        code = "".join(secrets.choice(ALPHABET) for _ in range(CODE_LEN))
        with self._lock:
            self._codes = {c: t for c, t in self._codes.items() if now - t < CODE_TTL_S}
            self._codes[code] = now
        return code

    def use(self, code: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        code = (code or "").strip().upper().replace("-", "").replace(" ", "")
        with self._lock:
            for c, t in list(self._codes.items()):
                if hmac.compare_digest(c, code):
                    del self._codes[c]
                    return now - t < CODE_TTL_S
        return False


def new_secret() -> str:
    return secrets.token_urlsafe(24)


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def secret_ok(secret: str, stored_hash: str | None) -> bool:
    if not secret or not stored_hash:
        return False
    return hmac.compare_digest(hash_secret(secret), stored_hash)


def protect(secret: str) -> str:
    """Encrypt for this Windows account (DPAPI) -> base64 text for settings.json."""
    import win32crypt
    blob = win32crypt.CryptProtectData(secret.encode(), "Kiloframe", None, None, None, 0)
    return base64.b64encode(blob).decode()


def unprotect(blob_b64: str) -> str:
    import win32crypt
    if not blob_b64:
        return ""
    return win32crypt.CryptUnprotectData(base64.b64decode(blob_b64), None, None, None, 0)[1].decode()
