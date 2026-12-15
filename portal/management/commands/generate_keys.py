"""
Print new encryption keys for .env:

    python manage.py generate_keys

Store a copy of BACKUP_ENCRYPTION_KEY outside the server (password manager):
without it the off-site backups cannot be restored.
"""
from django.core.management.base import BaseCommand

from portal.crypto import new_key


class Command(BaseCommand):
    help = "Print new DATA_ENCRYPTION_KEYS and BACKUP_ENCRYPTION_KEY values."

    def handle(self, *args, **opts):
        self.stdout.write(f"DATA_ENCRYPTION_KEYS={new_key()}")
        self.stdout.write(f"BACKUP_ENCRYPTION_KEY={new_key()}")
        self.stdout.write(self.style.WARNING(
            "Keep a copy of both keys in a password manager. Lost keys = unreadable files and backups."
        ))
