"""
Make a fresh or existing database ready to sign in on a local computer.

  * creates the organization "DataNaut Demo" if there is none;
  * gives every user without a portal profile one in that organization
    (superusers/staff as Administrator, others as Editor);
  * if there is no superuser yet, asks for a username and password
    (or takes --username / --password) and creates one.

Safe to run again: it never changes users that already have a profile.

    python manage.py setup_local
"""
import getpass

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from portal.models import Organization, UserProfile


class Command(BaseCommand):
    help = "Prepare the database for local use: organization, admin user, profiles."

    def add_arguments(self, parser):
        parser.add_argument("--username")
        parser.add_argument("--password")

    def handle(self, *args, **opts):
        User = get_user_model()
        with transaction.atomic():
            org = Organization.objects.order_by("pk").first()
            if org is None:
                org = Organization.objects.create(name="DataNaut Demo", slug="demo")
                self.stdout.write(f"Created organization: {org.name}")

            if not User.objects.filter(is_superuser=True, is_active=True).exists():
                username = opts.get("username") or input("New administrator – username: ").strip()
                if not username:
                    raise CommandError("A username is required.")
                password = opts.get("password")
                while not password:
                    p1 = getpass.getpass("Password: ")
                    p2 = getpass.getpass("Password again: ")
                    if p1 and p1 == p2:
                        password = p1
                    else:
                        self.stdout.write("The passwords differ or are empty, try again.")
                User.objects.create_superuser(username=username, email="", password=password)
                self.stdout.write(f"Created administrator: {username}")

            added = 0
            for u in User.objects.filter(profile__isnull=True):
                role = UserProfile.ROLE_ADMIN if (u.is_superuser or u.is_staff) else UserProfile.ROLE_EDITOR
                UserProfile.all_objects.create(user=u, organization=org, role=role)
                added += 1
            if added:
                self.stdout.write(f"Linked {added} user(s) to {org.name}.")

        if org.slug == "demo":
            # demo only: everyday licences (Microsoft 365, Adobe, mobile plans, cloud) next to market data
            try:
                call_command("add_demo_licences", org=org.slug, stdout=self.stdout)
            except Exception as exc:  # the portal must start even if the demo data cannot be added
                self.stdout.write(f"Demo licences not added: {exc}")

        admins = ", ".join(User.objects.filter(is_superuser=True, is_active=True).values_list("username", flat=True))
        self.stdout.write(self.style.SUCCESS(
            f"Ready. Sign in at http://127.0.0.1:8000/en/portal/login/ as: {admins}"
        ))
