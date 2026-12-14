"""
Daily backup of the portal data and uploaded files.

    python manage.py backup_data

Writes two files to BACKUP_DIR (default: backups/ next to manage.py):
  * data-YYYYMMDD-HHMMSS.json.gz   – every record (works for SQLite and PostgreSQL)
  * media-YYYYMMDD-HHMMSS.tar.gz   – uploaded contracts and invoices

Only the newest BACKUP_KEEP backups (default 14) are kept.

Restore into an empty database:
    python manage.py migrate
    python manage.py loaddata backups/data-YYYYMMDD-HHMMSS.json.gz
    tar -xzf backups/media-YYYYMMDD-HHMMSS.tar.gz      (from the project folder)

Keep a copy outside the server too (download it, or copy it to cloud storage):
a backup on the same machine does not protect against losing that machine.
"""
from __future__ import annotations

import gzip
import io
import os
import tarfile
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand

EXCLUDE = ["contenttypes", "auth.permission", "sessions", "admin.logentry"]


class Command(BaseCommand):
    help = "Back up all data (JSON) and uploaded files; keep the newest BACKUP_KEEP copies."

    def add_arguments(self, parser):
        parser.add_argument("--no-media", action="store_true", help="Skip uploaded files.")

    def handle(self, *args, **opts):
        backup_dir = Path(settings.BACKUP_DIR)
        backup_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(backup_dir, 0o700)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

        # 1. data
        data_path = backup_dir / f"data-{stamp}.json.gz"
        buf = io.StringIO()
        call_command(
            "dumpdata",
            natural_foreign=True,
            natural_primary=True,
            exclude=EXCLUDE,
            stdout=buf,
            verbosity=0,
        )
        with gzip.open(data_path, "wt", encoding="utf-8") as fh:
            fh.write(buf.getvalue())
        os.chmod(data_path, 0o600)
        self.stdout.write(f"Data:  {data_path} ({data_path.stat().st_size / 1024:.0f} KB)")

        # 2. uploaded files
        media_root = Path(settings.MEDIA_ROOT)
        if not opts["no_media"] and media_root.exists() and any(media_root.rglob("*")):
            media_path = backup_dir / f"media-{stamp}.tar.gz"
            with tarfile.open(media_path, "w:gz") as tar:
                tar.add(media_root, arcname=media_root.name)
            os.chmod(media_path, 0o600)
            self.stdout.write(f"Files: {media_path} ({media_path.stat().st_size / 1024:.0f} KB)")

        # 3. rotation
        keep = max(1, int(getattr(settings, "BACKUP_KEEP", 14)))
        removed = 0
        for prefix in ("data-", "media-"):
            old = sorted(backup_dir.glob(f"{prefix}*.gz"), reverse=True)[keep:]
            for p in old:
                p.unlink()
                removed += 1
        if removed:
            self.stdout.write(f"Removed {removed} old backup file(s); keeping the newest {keep}.")
        self.stdout.write(self.style.SUCCESS("Backup complete."))
