"""
Copy all data from the old SQLite file (db.sqlite3) into the database set in
DATABASE_URL (PostgreSQL). Run it once, when moving to PostgreSQL:

    python manage.py copy_from_sqlite

Steps it takes:
  1. creates the tables in PostgreSQL (migrate);
  2. exports everything from db.sqlite3 (users, passwords, vendors, contracts,
     invoices, audit log, ...);
  3. loads it into PostgreSQL and checks that the row counts match.

db.sqlite3 itself is not changed. The command refuses to run when PostgreSQL
already holds users, so it cannot overwrite live data by accident.
"""
from __future__ import annotations

import os
import tempfile

from django.apps import apps
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connections

LEGACY = "sqlite_legacy"
EXCLUDE = ["contenttypes", "auth.permission", "sessions", "admin.logentry"]


class Command(BaseCommand):
    help = "Copy all data from db.sqlite3 into the PostgreSQL database in DATABASE_URL."

    def handle(self, *args, **opts):
        if LEGACY not in settings.DATABASES:
            raise CommandError(
                "Nothing to copy: set DATABASE_URL (PostgreSQL) and keep db.sqlite3 next to manage.py."
            )
        if connections["default"].vendor != "postgresql":
            raise CommandError("DATABASE_URL must point to PostgreSQL.")

        self.stdout.write("1/3 Creating tables in PostgreSQL …")
        call_command("migrate", database="default", interactive=False, verbosity=0)

        User = apps.get_model(settings.AUTH_USER_MODEL)
        if User.objects.using("default").exists():
            raise CommandError("PostgreSQL already contains users – stopping so nothing is overwritten.")

        # The SQLite file must be on the latest schema before it is exported.
        call_command("migrate", database=LEGACY, interactive=False, verbosity=0)

        self.stdout.write("2/3 Exporting data from db.sqlite3 …")
        fd, path = tempfile.mkstemp(suffix=".json")
        os.close(fd)
        try:
            call_command(
                "dumpdata",
                database=LEGACY,
                natural_foreign=True,
                natural_primary=True,
                exclude=EXCLUDE,
                output=path,
                verbosity=0,
            )

            self.stdout.write("3/3 Loading data into PostgreSQL …")
            call_command("loaddata", path, database="default", verbosity=0)
        finally:
            os.remove(path)

        # Verify
        mismatches = []
        checked = 0
        for model in apps.get_models():
            label = model._meta.label_lower
            if model._meta.proxy or not model._meta.managed:
                continue
            if any(label == e or label.startswith(e + ".") for e in EXCLUDE):
                continue
            try:
                old = model.objects.using(LEGACY).count()
            except Exception:
                continue  # table never existed in SQLite
            new = model.objects.using("default").count()
            checked += 1
            if old != new:
                mismatches.append(f"{label}: SQLite {old} → PostgreSQL {new}")

        if mismatches:
            raise CommandError("Row counts differ:\n  " + "\n  ".join(mismatches))

        self.stdout.write(self.style.SUCCESS(
            f"Done. {checked} tables copied, {User.objects.using('default').count()} users. "
            "Keep db.sqlite3 as a backup for a few weeks."
        ))
