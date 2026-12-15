"""
Encrypt uploaded files that were stored before encryption was switched on,
and re-encrypt everything with the newest key after a key change:

    python manage.py encrypt_files            # only files not yet encrypted
    python manage.py encrypt_files --rotate   # also re-encrypt with the first key

Safe to run more than once.
"""
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand

from portal import crypto
from portal.models import Contract, Invoice


class Command(BaseCommand):
    help = "Encrypt contract and invoice files on disk."

    def add_arguments(self, parser):
        parser.add_argument("--rotate", action="store_true", help="Re-encrypt every file with the newest key.")

    def handle(self, *args, **opts):
        if not hasattr(default_storage, "read_raw"):
            self.stderr.write("Default storage is not the encrypted storage; nothing done.")
            return
        done = skipped = missing = 0
        for model in (Contract, Invoice):
            manager = getattr(model, "all_objects", model.objects)
            for obj in manager.exclude(file="").exclude(file__isnull=True).iterator():
                name = obj.file.name
                if not default_storage.exists(name):
                    missing += 1
                    continue
                blob = default_storage.read_raw(name)
                if crypto.is_encrypted(blob):
                    if not opts["rotate"]:
                        skipped += 1
                        continue
                    new = crypto.data_fernet().rotate(blob)
                else:
                    new = crypto.encrypt_bytes(blob)
                default_storage.write_raw(name, new)
                done += 1
        self.stdout.write(self.style.SUCCESS(
            f"Encrypted {done} file(s); {skipped} already encrypted; {missing} missing on disk."
        ))
