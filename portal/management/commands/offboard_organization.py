"""
End of contract: hand a client its data back, then delete it.

    # 1. Export: one ZIP with every record (JSON) and every uploaded file (decrypted)
    python manage.py offboard_organization meridian --export /home/vulko99/exports

    # 2. Delete everything of that client (after the client confirmed receipt)
    python manage.py offboard_organization meridian --delete --confirm meridian

The export contains no passwords, 2FA secrets or recovery codes. Deleting
removes all of the client's records, its uploaded files, its users (unless
they also belong to another client) and its sign-in history. Backups made
before the deletion still hold the data until they rotate out (14 days on
the server, the bucket lifecycle off-site) – say so in the confirmation
letter to the client.
"""
from __future__ import annotations

import io
import json
import zipfile
from datetime import datetime
from pathlib import Path

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core import serializers
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import FileField, ProtectedError

from portal.models import AuditEvent, LoginEvent, Organization, UserProfile
from portal.tenancy import TenantModel

SECRET_MODELS = {"twofactordevice", "recoverycode"}


def tenant_models():
    return [
        m for m in apps.get_models()
        if issubclass(m, TenantModel) and not m._meta.abstract
    ]


def _file_fields(model):
    return [f for f in model._meta.get_fields() if isinstance(f, FileField)]


class Command(BaseCommand):
    help = "Export a client's data and/or delete it at the end of the contract."

    def add_arguments(self, parser):
        parser.add_argument("slug", help="Organization slug (Admin → Organizations).")
        parser.add_argument("--export", metavar="DIR", help="Write the export ZIP into this folder.")
        parser.add_argument("--delete", action="store_true", help="Delete all of the client's data.")
        parser.add_argument("--confirm", help="Type the slug again to confirm --delete.")

    def handle(self, *args, **opts):
        org = Organization.objects.filter(slug=opts["slug"]).first()
        if org is None:
            raise CommandError(f"No organization with slug '{opts['slug']}'.")
        if not opts["export"] and not opts["delete"]:
            raise CommandError("Use --export DIR, --delete --confirm SLUG, or both.")
        if opts["delete"] and opts["confirm"] != org.slug:
            raise CommandError(f"To delete, add: --confirm {org.slug}")

        if opts["export"]:
            path = self._export(org, Path(opts["export"]))
            self.stdout.write(self.style.SUCCESS(f"Export written: {path}"))
        if opts["delete"]:
            summary = self._delete(org)
            self.stdout.write(self.style.SUCCESS(f"Deleted {org.slug}: {summary}"))

    # ------------------------------------------------------------------ export
    def _export(self, org, folder: Path) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        out = folder / f"{org.slug}-export-{datetime.now():%Y%m%d-%H%M}.zip"
        records, files = [], {}
        for model in tenant_models():
            if model._meta.model_name in SECRET_MODELS:
                continue
            rows = list(model.all_objects.filter(organization=org))
            if not rows:
                continue
            records.extend(json.loads(serializers.serialize("json", rows)))
            for field in _file_fields(model):
                for row in rows:
                    f = getattr(row, field.name)
                    if f and default_storage.exists(f.name):
                        with default_storage.open(f.name, "rb") as fh:
                            files[f.name] = fh.read()
        users = [
            {"username": p.user.username, "email": p.user.email, "first_name": p.user.first_name,
             "last_name": p.user.last_name, "role": p.role, "is_active": p.user.is_active}
            for p in UserProfile.all_objects.filter(organization=org).select_related("user")
        ]
        logins = list(LoginEvent.objects.filter(organization=org).values(
            "occurred_at", "username", "kind", "method", "reason", "ip_address"))
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("README.txt", (
                f"DataNaut export for {org.name}, made {datetime.now():%Y-%m-%d %H:%M}.\n"
                "data.json   – every record (Django JSON format)\n"
                "users.json  – portal users (no passwords or 2FA secrets)\n"
                "sign_ins.json – sign-in history (last 90 days)\n"
                "files/      – uploaded contracts and invoices\n"
            ))
            zf.writestr("data.json", json.dumps(records, indent=1, ensure_ascii=False, default=str))
            zf.writestr("users.json", json.dumps(users, indent=1, ensure_ascii=False))
            zf.writestr("sign_ins.json", json.dumps(logins, indent=1, ensure_ascii=False, default=str))
            for name, blob in files.items():
                zf.writestr(f"files/{name}", blob)
        out.chmod(0o600)
        self.stdout.write(f"{len(records)} records, {len(users)} users, {len(files)} files.")
        return out

    # ------------------------------------------------------------------ delete
    def _delete(self, org) -> str:
        User = get_user_model()
        counts: dict[str, int] = {}
        file_names: list[str] = []

        with transaction.atomic():
            member_ids = list(UserProfile.all_objects.filter(organization=org).values_list("user_id", flat=True))
            other_ids = set(
                UserProfile.all_objects.filter(user_id__in=member_ids).exclude(organization=org)
                .values_list("user_id", flat=True)
            )
            for model in tenant_models():
                for field in _file_fields(model):
                    file_names += [
                        n for n in model.all_objects.filter(organization=org).values_list(field.name, flat=True) if n
                    ]

            pending = [m for m in tenant_models() if m is not AuditEvent]
            for _ in range(len(pending) + 2):  # PROTECT links: retry until everything is gone
                left = []
                for model in pending:
                    qs = model.all_objects.filter(organization=org)
                    try:
                        n, _detail = qs.delete()
                        counts[model._meta.verbose_name_plural] = counts.get(model._meta.verbose_name_plural, 0) + n
                    except ProtectedError:
                        left.append(model)
                if not left:
                    break
                pending = left
            else:
                raise CommandError(f"Could not delete: {', '.join(m.__name__ for m in pending)} still referenced.")

            AuditEvent.all_objects.filter(organization=org).delete()
            LoginEvent.objects.filter(organization=org).delete()
            doomed = User.objects.filter(pk__in=set(member_ids) - other_ids, is_superuser=False)
            users_deleted = doomed.count()
            doomed.delete()
            org.delete()

        for name in file_names:
            try:
                default_storage.delete(name)
            except OSError:
                pass

        total = sum(counts.values())
        return f"{total} records, {len(file_names)} files, {users_deleted} users."
