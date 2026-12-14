from datetime import date, timedelta
from decimal import Decimal
from io import StringIO

from django.contrib.auth.models import User
from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from .kpi import compute_dashboard_kpis
from .models import (
    Contract,
    Invoice,
    InvoiceCheckDismissal,
    InvoiceLine,
    RenewalReminder,
    Service,
    ServiceAssignment,
    Vendor,
)
from .reconcile import reconcile_invoices, summarise


class Fixture(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("owner", "owner@example.com", "pw-123456789")
        self.vendor = Vendor.objects.create(name="Bloomberg")
        self.terminal = Service.objects.create(
            vendor=self.vendor, name="Terminal", category=Service.TERMINAL,
            default_billing_frequency=Service.BILLING_QUARTERLY, list_price=Decimal("24000"),
            default_currency="USD",
        )
        self.contract = Contract.objects.create(
            vendor=self.vendor, contract_name="Bloomberg MSA", annual_value=Decimal("100000"),
            currency="USD", start_date=date(2026, 1, 1), end_date=date(2026, 12, 31), owner=self.owner,
        )

    def invoice(self, number, inv_date, amount, period=None, contract="default", currency="USD"):
        start, end = period if period else (None, None)
        return Invoice.objects.create(
            vendor=self.vendor, contract=self.contract if contract == "default" else contract,
            invoice_number=number, invoice_date=inv_date, total_amount=Decimal(amount),
            currency=currency, period_start=start, period_end=end, owner=self.owner,
        )

    def codes(self, **kw):
        return {(f.invoice.invoice_number, f.code) for f in reconcile_invoices(owner=self.owner, **kw)}


class ReconcileTests(Fixture):
    def test_clean_invoice_has_no_findings(self):
        self.invoice("A1", date(2026, 3, 1), "20000", (date(2026, 1, 1), date(2026, 3, 31)))
        self.assertEqual(self.codes(), set())

    def test_duplicate_same_period(self):
        p = (date(2026, 1, 1), date(2026, 3, 31))
        self.invoice("A1", date(2026, 3, 1), "20000", p)
        self.invoice("A1-B", date(2026, 3, 20), "20000", p)
        self.assertIn(("A1-B", "duplicate"), self.codes())
        self.assertNotIn(("A1", "duplicate"), self.codes())

    def test_billed_after_contract_end(self):
        self.invoice("A9", date(2027, 2, 1), "20000", (date(2027, 1, 1), date(2027, 3, 31)))
        findings = reconcile_invoices(owner=self.owner)
        f = next(f for f in findings if f.code == "after_end")
        self.assertEqual(f.amount, Decimal("20000.00"))

    def test_over_annual_value_flags_excess_only(self):
        for i, m in enumerate((1, 4, 7, 10)):
            self.invoice(f"Q{i}", date(2026, m, 5), "30000", (date(2026, m, 1), date(2026, m + 2, 28)))
        findings = [f for f in reconcile_invoices(owner=self.owner) if f.code == "over_value"]
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].invoice.invoice_number, "Q3")
        self.assertEqual(findings[0].amount, Decimal("20000.00"))

    def test_price_increase_and_leaver(self):
        leaver = User.objects.create_user("leaver", is_active=False)
        a = self.invoice("P1", date(2026, 3, 1), "6000", (date(2026, 1, 1), date(2026, 3, 31)))
        b = self.invoice("P2", date(2026, 6, 1), "6600", (date(2026, 4, 1), date(2026, 6, 30)))
        InvoiceLine.objects.create(invoice=a, service=self.terminal, description="t", unit_price=Decimal("6000"), line_amount=Decimal("6000"))
        InvoiceLine.objects.create(invoice=b, service=self.terminal, description="t", unit_price=Decimal("6600"), line_amount=Decimal("6600"), user=leaver)
        codes = self.codes()
        self.assertIn(("P2", "price_increase"), codes)
        # leaver check only looks at the last 12 months
        if (date.today() - b.invoice_date).days <= 365:
            self.assertIn(("P2", "leaver"), codes)

    def test_dismissal_removes_from_totals(self):
        p = (date(2026, 1, 1), date(2026, 3, 31))
        self.invoice("A1", date(2026, 3, 1), "20000", p)
        dup = self.invoice("A1-B", date(2026, 3, 20), "20000", p)
        self.assertEqual(summarise(reconcile_invoices(owner=self.owner))["count"], 1)
        InvoiceCheckDismissal.objects.create(invoice=dup, code="duplicate")
        s = summarise(reconcile_invoices(owner=self.owner))
        self.assertEqual((s["count"], s["dismissed"], s["at_risk_total"]), (0, 1, Decimal("0")))

    def test_other_owner_invoices_are_not_visible(self):
        other = User.objects.create_user("other")
        Invoice.objects.create(vendor=self.vendor, invoice_number="X", invoice_date=date(2026, 3, 1),
                               total_amount=Decimal("1"), currency="USD", owner=other)
        self.assertNotIn(("X", "no_contract"), self.codes())


class KpiTests(Fixture):
    def test_leaver_named_licence_is_priced_from_list_price(self):
        leaver = User.objects.create_user("leaver", is_active=False)
        ServiceAssignment.objects.create(user=leaver, service=self.terminal)
        with override_settings(FX_RATES_TO_EUR={"USD": "0.5"}):
            k = compute_dashboard_kpis(owner=self.owner, total_spend_12m=Decimal("100000"))
        self.assertEqual(k["kpi_leavers"]["cost"], Decimal("12000"))  # 24 000 USD × 0.5
        self.assertEqual(k["kpi_identified_pct"], Decimal("12"))

    def test_no_data_means_no_invented_numbers(self):
        k = compute_dashboard_kpis(owner=self.owner, total_spend_12m=Decimal("100000"))
        self.assertEqual(k["kpi_identified_savings"], Decimal("0"))
        self.assertIsNone(k["kpi_identified_pct"])


class InvoiceChecksViewTests(Fixture):
    def test_page_and_dismiss(self):
        p = (date(2026, 1, 1), date(2026, 3, 31))
        self.invoice("A1", date(2026, 3, 1), "20000", p)
        dup = self.invoice("A1-B", date(2026, 3, 20), "20000", p)
        self.client.force_login(self.owner)
        r = self.client.get(reverse("portal:invoice_checks"))
        self.assertContains(r, "Possible duplicate invoice")
        r = self.client.post(reverse("portal:invoice_checks"), {"invoice_id": dup.pk, "code": "duplicate", "action": "dismiss", "note": "credit note received"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(InvoiceCheckDismissal.objects.filter(invoice=dup, code="duplicate").exists())

    def test_cannot_dismiss_someone_elses_invoice(self):
        other = User.objects.create_user("other", password="pw-123456789")
        inv = self.invoice("A1", date(2026, 3, 1), "1")
        self.client.force_login(other)
        r = self.client.post(reverse("portal:invoice_checks"), {"invoice_id": inv.pk, "code": "duplicate", "action": "dismiss"})
        self.assertEqual(r.status_code, 404)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend", SITE_URL="https://example.com")
class RenewalReminderTests(Fixture):
    def run_cmd(self, today):
        call_command("send_renewal_reminders", today=today.isoformat(), stdout=StringIO(), stderr=StringIO())

    def test_sends_once_per_threshold(self):
        self.contract.end_date = date(2027, 3, 31)
        self.contract.notice_period_days = 90
        self.contract.save()
        notice = self.contract.effective_notice_date  # 31 Dec 2026

        self.run_cmd(notice - timedelta(days=100))
        self.assertEqual(len(mail.outbox), 0)

        self.run_cmd(notice - timedelta(days=60))       # notice in 60 days
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("NOTICE DEADLINE", mail.outbox[0].body)
        self.assertEqual(mail.outbox[0].to, ["owner@example.com"])

        self.run_cmd(notice - timedelta(days=59))       # same threshold – nothing new
        self.assertEqual(len(mail.outbox), 1)

        self.run_cmd(notice - timedelta(days=30))       # next threshold
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(RenewalReminder.objects.filter(kind="notice").count(), 2)

    def test_late_contract_gets_only_nearest_reminder(self):
        self.contract.end_date = date(2026, 12, 31)
        self.contract.save()
        self.run_cmd(date(2026, 12, 25))                # 6 days left: only the 7-day reminder
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(list(RenewalReminder.objects.values_list("days_before", flat=True)), [7])


class LoginThrottleTests(TestCase):
    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        User.objects.create_user("alice", password="correct-horse-battery")

    def test_locks_after_five_failures_even_with_right_password(self):
        url = reverse("portal_login")
        for _ in range(5):
            self.client.post(url, {"username": "alice", "password": "wrong"})
        r = self.client.post(url, {"username": "alice", "password": "correct-horse-battery"})
        self.assertContains(r, "Too many failed sign-in attempts")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_success_resets_counter(self):
        url = reverse("portal_login")
        for _ in range(4):
            self.client.post(url, {"username": "alice", "password": "wrong"})
        r = self.client.post(url, {"username": "alice", "password": "correct-horse-battery"})
        self.assertEqual(r.status_code, 302)


class QaRegressionTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user("boss", "boss@example.com", "pw-123456789", is_staff=True)
        self.alice = User.objects.create_user("alice", "alice@example.com", "pw-123456789")
        self.bob = User.objects.create_user("bob", "bob@example.com", "pw-123456789")
        self.vendor = Vendor.objects.create(name="Bloomberg")
        self.bob_contract = Contract.objects.create(vendor=self.vendor, contract_name="Bob only", owner=self.bob, annual_value=Decimal("5"))

    def test_cannot_link_invoice_to_someone_elses_contract(self):
        self.client.force_login(self.alice)
        self.client.post(reverse("portal:invoices"), {
            "action": "create", "vendor": self.vendor.pk, "contract": self.bob_contract.pk,
            "invoice_number": "X1", "invoice_date": "2026-03-01", "currency": "EUR", "total_amount": "1",
        })
        self.assertFalse(Invoice.objects.filter(invoice_number="X1").exists())

    def test_html_upload_is_refused(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.force_login(self.alice)
        self.client.post(reverse("portal:contracts"), {
            "action": "create", "vendor": self.vendor.pk, "contract_name": "C", "currency": "EUR",
            "file": SimpleUploadedFile("x.html", b"<script>alert(1)</script>", content_type="text/html"),
        })
        self.assertFalse(Contract.objects.filter(contract_name="C").exists())

    def test_contract_files_only_for_owner(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        import shutil, tempfile
        tmp = tempfile.mkdtemp()
        try:
            with self.settings(MEDIA_ROOT=tmp):
                self.bob_contract.file = SimpleUploadedFile("b.pdf", b"%PDF-1.4")
                self.bob_contract.save()
                url = reverse("portal:contract_file", args=[self.bob_contract.pk])
                self.client.force_login(self.alice)
                self.assertEqual(self.client.get(url).status_code, 404)
                self.client.force_login(self.bob)
                r = self.client.get(url)
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r["Content-Type"], "application/pdf")
        finally:
            shutil.rmtree(tmp)

    def test_contract_dates_and_value_validated(self):
        self.client.force_login(self.alice)
        self.client.post(reverse("portal:contracts"), {
            "action": "create", "vendor": self.vendor.pk, "contract_name": "Bad", "currency": "EUR",
            "annual_value": "-1", "start_date": "2026-12-31", "end_date": "2026-01-01",
        })
        self.assertFalse(Contract.objects.filter(contract_name="Bad").exists())

    def test_only_admins_edit_users(self):
        self.client.force_login(self.alice)
        self.client.post(reverse("portal:users"), {"selected": self.bob.pk, "username": "bob", "email": "attacker@evil.test"})
        self.bob.refresh_from_db()
        self.assertEqual(self.bob.email, "bob@example.com")

    def test_admin_creates_user_and_invite_is_sent(self):
        self.client.force_login(self.admin)
        with self.settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"):
            self.client.post(reverse("portal:users"), {"action": "create", "new_username": "carol", "new_email": "carol@example.com", "new_full_name": "Carol Doe"})
        carol = User.objects.get(username="carol")
        self.assertFalse(carol.has_usable_password())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("password", mail.outbox[0].body.lower())

    def test_duplicate_vendor_name_refused(self):
        self.client.force_login(self.alice)
        self.client.post(reverse("portal:vendors"), {"name": "bloomberg", "vendor_type": "market_data"})
        self.assertEqual(Vendor.objects.filter(name__iexact="bloomberg").count(), 1)

    def test_bad_selected_param_is_not_a_server_error(self):
        self.client.force_login(self.alice)
        self.assertEqual(self.client.get(reverse("portal:contracts") + "?selected=abc").status_code, 200)

    def test_renewals_report_only_shows_own_contracts(self):
        self.client.force_login(self.alice)
        r = self.client.get(reverse("portal:reports") + "?view=contracts_renewals")
        self.assertNotContains(r, "Bob only")
