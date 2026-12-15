"""
Daily encrypted backup of the portal data and uploaded files.

    python manage.py backup_data

Writes one file to BACKUP_DIR (default: backups/ next to manage.py):

    datanaut-backup-YYYYMMDD-HHMMSS.dnb

It is a tar archive (data.json.gz + media/) encrypted with
BACKUP_ENCRYPTION_KEY. Uploaded files are stored decrypted inside the
archive, so the backup key alone is enough to restore everything.

If BACKUP_S3_* settings are filled in, the same file is also uploaded to
off-site object storage (see portal/offsite.py). Set a lifecycle rule on the
bucket (e.g. delete after 35 days) to rotate the off-site copies.

Only the newest BACKUP_KEEP local backups (default 14) are kept.

Restore:  python manage.py restore_backup backups/datanaut-backup-....dnb
"""
from __future__ import annotations

import gzip
import io
import os
import tarfile
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.core.mail import mail_admins
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError

from portal import crypto, offsite

EXCLUDE = ["contenttypes", "auth.permission", "sessions", "admin.logentry"]
PREFIX = "datanaut-backup-"


def _add_bytes(tar: tarfile.TarFile, name: str, blob: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(blob)
    info.mtime = int(datetime.now().timestamp())
    info.mode = 0o600
    tar.addfile(info, io.BytesIO(blob))


class Command(BaseCommand):
    help = "Encrypted backup of all data and uploaded files; optional off-site copy."

    def add_arguments(self, parser):
        parser.add_argument("--no-media", action="store_true", help="Skip uploaded files.")
        parser.add_argument("--no-offsite", action="store_true", help="Do not upload to off-site storage.")

    def handle(self, *args, **opts):
        try:
            self._run(opts)
        except Exception as exc:  # tell a human; a silent failed backup is the worst kind
            try:
                mail_admins("Backup FAILED", f"python manage.py backup_data failed:\n\n{exc!r}", fail_silently=True)
            finally:
                raise CommandError(f"Backup failed: {exc}") from exc

    def _run(self, opts):
        backup_dir = Path(settings.BACKUP_DIR)
        backup_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(backup_dir, 0o700)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

        # 1. data
        buf = io.StringIO()
        call_command(
            "dumpdata",
            natural_foreign=True,
            natural_primary=True,
            exclude=EXCLUDE,
            stdout=buf,
            verbosity=0,
        )
        data_gz = gzip.compress(buf.getvalue().encode("utf-8"))

        # 2. archive: data + decrypted uploaded files
        archive = io.BytesIO()
        files = 0
        with tarfile.open(fileobj=archive, mode="w:gz") as tar:
            _add_bytes(tar, "data.json.gz", data_gz)
            media_root = Path(settings.MEDIA_ROOT)
            if not opts["no_media"] and media_root.exists():
                for path in sorted(p for p in media_root.rglob("*") if p.is_file()):
                    rel = path.relative_to(media_root).as_posix()
                    _add_bytes(tar, f"media/{rel}", crypto.decrypt_bytes(path.read_bytes()))
                    files += 1

        # 3. encrypt and write
        blob = crypto.backup_fernet().encrypt(archive.getvalue())
        out = backup_dir / f"{PREFIX}{stamp}.dnb"
        out.write_bytes(blob)
        os.chmod(out, 0o600)
        self.stdout.write(f"Backup: {out} ({len(blob) / 1024:.0f} KB, {files} uploaded file(s), encrypted)")
        if not (settings.BACKUP_ENCRYPTION_KEY or settings.DATA_ENCRYPTION_KEYS):
            self.stdout.write(self.style.WARNING(
                "BACKUP_ENCRYPTION_KEY is not set: the backup is encrypted with a key derived from SECRET_KEY. "
                "Run `python manage.py generate_keys` and put the keys in .env."
            ))

        # 4. off-site copy
        if opts["no_offsite"]:
            pass
        elif offsite.configured():
            offsite.upload(out.name, blob)
            self.stdout.write(f"Off-site copy: {settings.BACKUP_S3_BUCKET}/{out.name}")
        else:
            self.stdout.write(self.style.WARNING(
                "No off-site copy: fill in BACKUP_S3_* in .env (see DEPLOY_BG.md, section 20)."
            ))

        # 5. local rotation (also removes the old unencrypted format)
        keep = max(1, int(getattr(settings, "BACKUP_KEEP", 14)))
        removed = 0
        for p in sorted(backup_dir.glob(f"{PREFIX}*.dnb"), reverse=True)[keep:]:
            p.unlink()
            removed += 1
        for p in list(backup_dir.glob("data-*.json.gz")) + list(backup_dir.glob("media-*.tar.gz")):
            p.unlink()
            removed += 1
        if removed:
            self.stdout.write(f"Removed {removed} old backup file(s); keeping the newest {keep}.")
        self.stdout.write(self.style.SUCCESS("Backup complete."))
