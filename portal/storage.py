"""
File storage that encrypts every uploaded file on disk.

Contracts and invoices are written as Fernet tokens and decrypted only when
an authorised user opens them through the portal. Files stored before
encryption was switched on still open; `python manage.py encrypt_files`
converts them.
"""
from __future__ import annotations

import io

from django.core.files import File
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.utils.deconstruct import deconstructible

from . import crypto


class DecryptedFile(File):
    """In-memory clear copy of a stored file; can be closed and opened again."""

    def __init__(self, storage, name):
        self._storage = storage
        super().__init__(io.BytesIO(storage._decrypted(name)), name=name)

    def open(self, mode=None, *args, **kwargs):
        if self.closed:
            self.file = io.BytesIO(self._storage._decrypted(self.name))
        else:
            self.seek(0)
        return self


@deconstructible
class EncryptedFileSystemStorage(FileSystemStorage):
    def _save(self, name, content):
        content.seek(0)
        raw = content.read()
        if isinstance(raw, str):
            raw = raw.encode("utf-8")
        return super()._save(name, ContentFile(crypto.encrypt_bytes(raw)))

    def _decrypted(self, name) -> bytes:
        return crypto.decrypt_bytes(self.read_raw(name))

    def _open(self, name, mode="rb"):
        return DecryptedFile(self, name)

    def size(self, name):
        return len(self._decrypted(name))

    def read_raw(self, name) -> bytes:
        with super()._open(name, "rb") as fh:
            return fh.read()

    def write_raw(self, name, blob: bytes) -> None:
        with open(self.path(name), "wb") as fh:
            fh.write(blob)
