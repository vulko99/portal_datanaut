"""
Encryption at rest for uploaded files and backups.

Keys are Fernet keys (AES-128-CBC + HMAC-SHA256, authenticated). Generate
them with:

    python manage.py generate_keys

DATA_ENCRYPTION_KEYS   – comma-separated; the first key encrypts, every key
                          can decrypt (so an old key can be kept while files
                          are re-encrypted with a new one).
BACKUP_ENCRYPTION_KEY  – separate key for backups. Keep a copy OFF the server
                          (password manager): without it a backup cannot be
                          restored.

If DATA_ENCRYPTION_KEYS is not set, a key is derived from SECRET_KEY so that
encryption is always on; set an explicit key in production.
"""
from __future__ import annotations

import base64
import hashlib
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings

TOKEN_PREFIX = b"gAAAAA"  # every Fernet token starts with version byte 0x80


def _derived_key(label: str) -> bytes:
    digest = hashlib.sha256(f"datanaut:{label}:{settings.SECRET_KEY}".encode()).digest()
    return base64.urlsafe_b64encode(digest)


def _parse(keys: str) -> list[bytes]:
    return [k.strip().encode() for k in (keys or "").split(",") if k.strip()]


@lru_cache(maxsize=4)
def _fernet(kind: str, configured: str) -> MultiFernet:
    # The key derived from SECRET_KEY stays last as a decrypt-only fallback, so
    # files saved before explicit keys were set still open.
    keys = _parse(configured) + [_derived_key(kind)]
    return MultiFernet([Fernet(k) for k in keys])


def data_fernet() -> MultiFernet:
    return _fernet("data", getattr(settings, "DATA_ENCRYPTION_KEYS", ""))


def backup_fernet() -> MultiFernet:
    configured = getattr(settings, "BACKUP_ENCRYPTION_KEY", "") or getattr(settings, "DATA_ENCRYPTION_KEYS", "")
    return _fernet("backup", configured)


def is_encrypted(blob: bytes) -> bool:
    return blob[:6] == TOKEN_PREFIX


def encrypt_bytes(blob: bytes) -> bytes:
    return data_fernet().encrypt(blob)


def decrypt_bytes(blob: bytes) -> bytes:
    """Decrypt a stored file; files saved before encryption are returned as they are."""
    if not is_encrypted(blob):
        return blob
    try:
        return data_fernet().decrypt(blob)
    except InvalidToken:
        # Not ours after all (e.g. a plain file that happens to start like a token).
        return blob


def keys_configured() -> bool:
    return bool(_parse(getattr(settings, "DATA_ENCRYPTION_KEYS", "")))


def new_key() -> str:
    return Fernet.generate_key().decode()
