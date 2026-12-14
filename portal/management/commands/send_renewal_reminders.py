"""
Email contract owners before notice deadlines and renewal dates.

Run once a day (PythonAnywhere: Tasks → Scheduled task):

    python manage.py send_renewal_reminders

For every active contract, two deadlines are watched:
  * the notice deadline (notice_date, or end_date − notice period) – the last
    day to cancel or renegotiate;
  * the renewal date (renewal_date, or end_date).

A reminder goes out when a deadline is 90, 60, 30, 14 or 7 days away. Each
reminder is recorded (RenewalReminder) so it is sent only once, and a
contract added late does not trigger a burst of old reminders: only the
nearest threshold is sent. Each recipient gets one digest email per run.

Recipients: the contract owner and the user who uploaded it (if they have an
email address), plus RENEWAL_REMINDER_CC from settings/environment.

Options:
  --dry-run          show what would be sent, send nothing, record nothing
  --today YYYY-MM-DD run as if it were that date (for testing)
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime

from django.conf import settings
from django.core.mail import send_mail
from django.core.management.base import BaseCommand, CommandError
from django.urls import reverse

from portal.models import Contract, RenewalReminder

THRESHOLDS = (90, 60, 30, 14, 7)


def _deadlines(contract: Contract):
    notice = contract.effective_notice_date
    if notice:
        yield RenewalReminder.KIND_NOTICE, notice
    renewal = contract.renewal_date or contract.end_date
    if renewal:
        yield RenewalReminder.KIND_RENEWAL, renewal


def _money(contract: Contract) -> str:
    if not contract.annual_value:
        return ""
    return f"{contract.currency or ''} {contract.annual_value:,.0f}".strip()


class Command(BaseCommand):
    help = "Email contract owners 90/60/30/14/7 days before notice deadlines and renewal dates."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Show what would be sent; send and record nothing.")
        parser.add_argument("--today", help="Run as if today were this date (YYYY-MM-DD).")

    def handle(self, *args, **opts):
        today = date.today()
        if opts.get("today"):
            try:
                today = datetime.strptime(opts["today"], "%Y-%m-%d").date()
            except ValueError as exc:
                raise CommandError("--today must be YYYY-MM-DD") from exc
        dry = opts["dry_run"]

        console_only = "console" in settings.EMAIL_BACKEND
        if console_only and not dry:
            self.stderr.write(
                "EMAIL_HOST is not set, so emails are only printed here and nothing is recorded as sent. "
                "Set EMAIL_HOST / EMAIL_HOST_USER / EMAIL_HOST_PASSWORD in .env to send real emails."
            )

        cc = [e.strip() for e in getattr(settings, "RENEWAL_REMINDER_CC", []) if e.strip()]

        # recipient tuple -> list of items
        digests = defaultdict(list)
        no_recipient = []

        contracts = (
            Contract.objects
            .filter(status=Contract.STATUS_ACTIVE)
            .select_related("vendor", "owner", "uploaded_by", "organization")
        )
        for contract in contracts:
            for kind, deadline in _deadlines(contract):
                days_left = (deadline - today).days
                if days_left < 0:
                    continue
                crossed = [t for t in THRESHOLDS if days_left <= t]
                if not crossed:
                    continue
                threshold = min(crossed)
                if RenewalReminder.objects.filter(
                    contract=contract, kind=kind, deadline=deadline, days_before=threshold
                ).exists():
                    continue

                recipients = []
                for u in (contract.owner, contract.uploaded_by):
                    if u and u.is_active and u.email and u.email not in recipients:
                        recipients.append(u.email)
                for e in cc:
                    if e not in recipients:
                        recipients.append(e)
                if not recipients:
                    no_recipient.append(contract)
                    continue

                site_url = (
                    contract.organization.portal_url() if contract.organization_id
                    else getattr(settings, "SITE_URL", "").rstrip("/")
                )
                # One e-mail per client and recipient list, so links point to that client's portal.
                digests[(site_url, tuple(recipients))].append({
                    "contract": contract,
                    "kind": kind,
                    "deadline": deadline,
                    "days_left": days_left,
                    "threshold": threshold,
                })

        sent_count = 0
        for (site_url, recipients), items in digests.items():
            items.sort(key=lambda i: i["deadline"])
            subject = (
                f"DataNaut: {len(items)} contract deadline{'s' if len(items) != 1 else ''} coming up"
                if len(items) > 1 else
                f"DataNaut: {items[0]['contract'].contract_name} – "
                f"{'notice deadline' if items[0]['kind'] == RenewalReminder.KIND_NOTICE else 'renewal'} "
                f"in {items[0]['days_left']} days"
            )
            body = self._body(items, site_url)

            if dry:
                self.stdout.write(f"[dry-run] To: {', '.join(recipients)}\nSubject: {subject}\n{body}\n")
                continue

            try:
                send_mail(subject, body, settings.DEFAULT_FROM_EMAIL, list(recipients), fail_silently=False)
            except Exception as exc:  # keep going for other recipients; retry tomorrow
                self.stderr.write(f"Could not send to {', '.join(recipients)}: {exc}")
                continue

            if console_only:
                continue
            for i in items:
                RenewalReminder.objects.get_or_create(
                    contract=i["contract"], kind=i["kind"], deadline=i["deadline"], days_before=i["threshold"],
                    defaults={"sent_to": ", ".join(recipients)[:500]},
                )
            sent_count += 1
            self.stdout.write(f"Sent {len(items)} reminder(s) to {', '.join(recipients)}")

        for c in no_recipient:
            self.stderr.write(f"No email address for contract '{c.contract_name}' (owner {c.owner}) – reminder not sent.")

        if not digests:
            self.stdout.write("No reminders due.")
        elif not dry:
            self.stdout.write(f"Done: {sent_count} email(s) sent.")

    @staticmethod
    def _body(items, site_url: str) -> str:
        lines = ["The following contract deadlines are coming up:", ""]
        for i in items:
            c = i["contract"]
            what = (
                "NOTICE DEADLINE – last day to cancel or renegotiate"
                if i["kind"] == RenewalReminder.KIND_NOTICE
                else "Renewal / end date"
            )
            lines.append(f"• {c.contract_name} ({c.vendor.name})")
            lines.append(f"  {what}: {i['deadline']:%d %b %Y} – in {i['days_left']} day{'s' if i['days_left'] != 1 else ''}")
            value = _money(c)
            if value:
                lines.append(f"  Annual value: {value}")
            if c.notice_period_days:
                lines.append(f"  Notice period: {c.notice_period_days} days")
            if site_url:
                lines.append(f"  {site_url}{reverse('portal:contract_detail', kwargs={'pk': c.pk})}")
            lines.append("")
        lines += [
            "Check usage and invoice issues before the deadline so you can decide to renew, renegotiate or cancel.",
            "",
            "— DataNaut",
        ]
        return "\n".join(lines)
