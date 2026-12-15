"""
Restore an encrypted backup made by `backup_data`.

    python manage.py restore_backup backups/datanaut-backup-YYYYMMDD-HHMMSS.dnb
    python manage.py restore_backup datanaut-backup-YYYYMMDD-HHMMSS.dnb --from-offsite
    python manage.py restore_backup FILE --extract-to /tmp/check   # only decrypt and unpack

A full restore needs an EMPTY, migrated database:

    python manage.py migrate
    python manage.py restore_backup FILE --yes

Uploaded files are written back to MEDIA_ROOT and encrypted again with the
current DATA_ENCRYPTION_KEYS.
"""
from __future__ import annotations

import gzip
import io
import tarfile
import tempfile
from pathlib import Path, PurePosixPath

from cryptography.fernet import InvalidToken
from django.conf import settings
from django.core.files.storage import default_storage
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from portal import crypto, offsite


def _safe_members(tar: tarfile.TarFile):
    for m in tar.getmembers():
        p = PurePosixPath(m.name)
        if not m.isfile() or p.is_absolute() or ".." in p.parts:
            continue
        yield m


class Command(BaseCommand):
    help = "Decrypt and restore a DataNaut backup (.dnb)."

    def add_arguments(self, parser):
        parser.add_argument("file")
        parser.add_argument("--from-offsite", action="store_true", help="Download the file from off-site storage.")
        parser.add_argument("--extract-to", help="Only decrypt and unpack into this folder.")
        parser.add_argument("--yes", action="store_true", help="Confirm loading into the current database.")

    def handle(self, *args, **opts):
        if opts["from_offsite"]:
            if not offsite.configured():
                raise CommandError("BACKUP_S3_* settings are missing.")
            blob = offsite.download(Path(opts["file"]).name)
        else:
            path = Path(opts["file"])
            if not path.exists():
                raise CommandError(f"No such file: {path}")
            blob = path.read_bytes()

        try:
            archive = crypto.backup_fernet().decrypt(blob)
        except InvalidToken:
            raise CommandError("Cannot decrypt: wrong or missing BACKUP_ENCRYPTION_KEY.")

        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            members = list(_safe_members(tar))
            contents = {m.name: tar.extractfile(m).read() for m in members}

        if opts["extract_to"]:
            target = Path(opts["extract_to"])
            for name, data in contents.items():
                dest = target / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
            self.stdout.write(self.style.SUCCESS(f"Unpacked {len(contents)} file(s) into {target}"))
            return

        if not opts["yes"]:
            raise CommandError("This loads the backup into the current database. Run again with --yes.")

        data = contents.get("data.json.gz")
        if data is None:
            raise CommandError("The backup has no data.json.gz.")
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            tmp.write(gzip.decompress(data))
            fixture = tmp.name
        try:
            call_command("loaddata", fixture, verbosity=0)
        finally:
            Path(fixture).unlink(missing_ok=True)

        restored = 0
        media_root = Path(settings.MEDIA_ROOT)
        for name, payload in contents.items():
            if not name.startswith("media/"):
                continue
            rel = name[len("media/"):]
            dest = media_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if hasattr(default_storage, "write_raw"):
                default_storage.write_raw(rel, crypto.encrypt_bytes(payload))
            else:
                dest.write_bytes(payload)
            restored += 1
        self.stdout.write(self.style.SUCCESS(f"Restored the database and {restored} uploaded file(s)."))
