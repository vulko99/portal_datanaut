"""
Add everyday licences to the demonstration organization.

The original demo holds only market data vendors. Most prospects are not
trading firms, so the demo also needs the licences every company pays for:
office software, PDF and CRM seats, company mobile plans and cloud hosting.
The command adds them with contracts, invoices, assignments and a usage
report, so Licence usage, Invoice checks, Renewals and Cost allocation show
them next to the market data.

Safe to run more than once: it does nothing if the vendors are already there.

Usage:
    python manage.py add_demo_licences
    python manage.py add_demo_licences --org demo
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from portal import usage as usage_mod
from portal.models import (
    Contract, Invoice, InvoiceLine, Organization, Service, ServiceAssignment, UserProfile, Vendor,
)
from portal.tenancy import use_organization

User = get_user_model()

# vendor, vendor type, service, category, EUR per user (or per year), per user?, contract months left, notice days
CATALOG = [
    ("Microsoft", Vendor.SOFTWARE, "Microsoft 365 E3", Service.SOFTWARE_LICENSE, Decimal("432"), True, 7, 30),
    ("Adobe", Vendor.SOFTWARE, "Adobe Acrobat Pro", Service.SOFTWARE_LICENSE, Decimal("240"), True, 4, 30),
    ("Salesforce", Vendor.SOFTWARE, "Sales Cloud Enterprise", Service.SOFTWARE_LICENSE, Decimal("1980"), True, 11, 60),
    ("A1 Bulgaria", Vendor.TELECOM, "Business mobile plan", Service.MOBILE, Decimal("300"), True, 14, 30),
    ("Amazon Web Services", Vendor.CLOUD, "Cloud hosting", Service.CLOUD, Decimal("36000"), False, 2, 60),
]


class Command(BaseCommand):
    help = "Add software, mobile and cloud licences to the demo organization."

    def add_arguments(self, parser):
        parser.add_argument("--org", default="demo", help="Slug of the demo organization (default: demo).")

    def handle(self, *args, **opts):
        org = Organization.objects.filter(slug=opts["org"]).first()
        if org is None:
            raise CommandError(f"No organization with slug '{opts['org']}'.")
        with use_organization(org), transaction.atomic():
            if Vendor.objects.filter(name="Microsoft").exists():
                self.stdout.write("Demo licences are already there. Nothing to do.")
                return
            self._add(org)
        self.stdout.write(self.style.SUCCESS("Added Microsoft 365, Adobe, Salesforce, mobile plans and cloud hosting to the demo."))

    def _add(self, org):
        today = date.today()
        profiles = list(
            UserProfile.objects.select_related("user").filter(user__is_active=True).order_by("user__username")
        )
        people = [p.user for p in profiles if p.role != UserProfile.ROLE_HEAD] or list(User.objects.filter(is_active=True))
        if not people:
            raise CommandError("The demo organization has no users.")
        owner = next((p.user for p in profiles if p.role == UserProfile.ROLE_ADMIN), people[0])

        holders = {
            "Microsoft 365 E3": people,
            "Adobe Acrobat Pro": people[: max(3, len(people) // 2)],
            "Sales Cloud Enterprise": people[: max(2, len(people) // 3)],
            "Business mobile plan": people,
        }

        for i, (vname, vtype, sname, cat, price, per_user, months_left, notice) in enumerate(CATALOG):
            vendor = Vendor.objects.create(organization=org, name=vname, vendor_type=vtype)
            seats = len(holders.get(sname, [])) if per_user else 1
            billed_seats = seats + (2 if sname == "Business mobile plan" else 0)  # two plans for people who left
            annual = price * (billed_seats if per_user else 1)
            end = today + timedelta(days=30 * months_left)
            start = end - timedelta(days=365 * 2)
            contract = Contract.objects.create(
                organization=org, vendor=vendor, owner=owner, uploaded_by=owner,
                contract_name=f"{vname} agreement", contract_id=f"CT-{today.year}-{201 + i}",
                contract_type="Master", entity="DataNaut Demo", annual_value=annual, currency="EUR",
                start_date=start, end_date=end, renewal_date=end, notice_period_days=notice,
            )
            service = Service.objects.create(
                organization=org, vendor=vendor, name=sname, category=cat, default_currency="EUR",
                default_billing_frequency="yearly", list_price=price, owner_display="IT",
                primary_contract=contract,
            )
            for u in holders.get(sname, []):
                ServiceAssignment.objects.create(organization=org, user=u, service=service, assigned_by=owner)

            # last two quarterly invoices
            for q in (2, 1):
                p_end = today.replace(day=1) - timedelta(days=1) - timedelta(days=91 * (q - 1))
                p_start = p_end - timedelta(days=90)
                unit = (price / 4).quantize(Decimal("0.01"))
                if sname == "Adobe Acrobat Pro" and q == 1:
                    unit = (unit * Decimal("1.12")).quantize(Decimal("0.01"))  # price rise above the contract
                qty = Decimal(billed_seats if per_user else 1)
                amount = (unit * qty).quantize(Decimal("0.01"))
                inv = Invoice.objects.create(
                    organization=org, vendor=vendor, contract=contract, owner=owner,
                    invoice_number=f"{vname[:3].upper()}-{p_end:%Y%m}", invoice_date=p_end + timedelta(days=5),
                    currency="EUR", total_amount=amount, period_start=p_start, period_end=p_end,
                )
                InvoiceLine.objects.create(
                    organization=org, invoice=inv, service=service, description=sname,
                    quantity=qty, unit_price=unit, line_amount=amount, currency="EUR",
                )

            if sname in ("Microsoft 365 E3", "Adobe Acrobat Pro"):
                self._usage_report(org, vendor, service, holders[sname], owner, today)

    def _usage_report(self, org, vendor, service, users, owner, today):
        """A Microsoft 365 style export: most people active, a few idle for months."""
        lines = ["User Principal Name,Display Name,Last Activity Date,Assigned Products"]
        idle = set(u.pk for u in users[-3:]) if service.name.startswith("Microsoft") else set(u.pk for u in users[-2:])
        for n, u in enumerate(users):
            last = today - timedelta(days=(140 + n) if u.pk in idle else (n % 9) + 1)
            email = u.email or f"{u.username}@example.com"
            name = u.get_full_name() or u.username
            lines.append(f"{email},{name},{last:%Y-%m-%d},{service.name}")
        usage_mod.import_usage(
            organization=org, vendor=vendor, default_service=service,
            data="\n".join(lines).encode(), file_name=f"{vendor.name.lower()}-active-users.csv",
            uploaded_by=owner,
        )
