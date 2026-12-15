from datetime import date, timedelta
import io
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
from .models import Organization, UserProfile
from .reconcile import reconcile_invoices, summarise
from .tenancy import reset_current_organization, set_current_organization, use_organization


def make_user(username, email="", password=None, role=None, org=None, **extra):
    """Create a user with a portal profile in `org` (default: the test organization)."""
    user = User.objects.create_user(username, email, password, **extra)
    if role is None:
        role = "admin" if extra.get("is_staff") else "editor"
    UserProfile.all_objects.create(user=user, organization=org or OrgTestCase.current_org, role=role)
    return user


class OrgTestCase(TestCase):
    """Every test runs inside organization "Acme Bank"; records created in the test belong to it."""
    current_org = None

    def setUp(self):
        self.org = Organization.objects.create(name="Acme Bank", slug="acme")
        self.other_org = Organization.objects.create(name="Rival Bank", slug="rival")
        OrgTestCase.current_org = self.org
        self._org_token = set_current_organization(self.org)
        super().setUp()

    def tearDown(self):
        reset_current_organization(self._org_token)
        OrgTestCase.current_org = None
        super().tearDown()


class Fixture(OrgTestCase):
    def setUp(self):
        super().setUp()
        self.owner = make_user("owner", "owner@example.com", "pw-123456789")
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
        return {(f.invoice.invoice_number, f.code) for f in reconcile_invoices(organization=self.org, **kw)}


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
        findings = reconcile_invoices(organization=self.org)
        f = next(f for f in findings if f.code == "after_end")
        self.assertEqual(f.amount, Decimal("20000.00"))

    def test_over_annual_value_flags_excess_only(self):
        for i, m in enumerate((1, 4, 7, 10)):
            self.invoice(f"Q{i}", date(2026, m, 5), "30000", (date(2026, m, 1), date(2026, m + 2, 28)))
        findings = [f for f in reconcile_invoices(organization=self.org) if f.code == "over_value"]
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].invoice.invoice_number, "Q3")
        self.assertEqual(findings[0].amount, Decimal("20000.00"))

    def test_price_increase_and_leaver(self):
        leaver = make_user("leaver", is_active=False)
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
        self.assertEqual(summarise(reconcile_invoices(organization=self.org))["count"], 1)
        InvoiceCheckDismissal.objects.create(invoice=dup, code="duplicate")
        s = summarise(reconcile_invoices(organization=self.org))
        self.assertEqual((s["count"], s["dismissed"], s["at_risk_total"]), (0, 1, Decimal("0")))

    def test_other_owner_invoices_are_not_visible(self):
        other = make_user("other", org=self.other_org)
        with use_organization(self.other_org):
            v = Vendor.objects.create(name="Other vendor")
            Invoice.objects.create(vendor=v, invoice_number="X", invoice_date=date(2026, 3, 1),
                                   total_amount=Decimal("1"), currency="USD", owner=other)
        self.assertNotIn(("X", "no_contract"), self.codes())


class KpiTests(Fixture):
    def test_leaver_named_licence_is_priced_from_list_price(self):
        leaver = make_user("leaver", is_active=False)
        ServiceAssignment.objects.create(user=leaver, service=self.terminal)
        with override_settings(FX_RATES_TO_EUR={"USD": "0.5"}):
            k = compute_dashboard_kpis(organization=self.org, total_spend_12m=Decimal("100000"))
        self.assertEqual(k["kpi_leavers"]["cost"], Decimal("12000"))  # 24 000 USD × 0.5
        self.assertEqual(k["kpi_identified_pct"], Decimal("12"))

    def test_no_data_means_no_invented_numbers(self):
        k = compute_dashboard_kpis(organization=self.org, total_spend_12m=Decimal("100000"))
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
        other = make_user("other", password="pw-123456789", org=self.other_org)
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


class LoginThrottleTests(OrgTestCase):
    def setUp(self):
        super().setUp()
        from django.core.cache import cache
        cache.clear()
        make_user("alice", password="correct-horse-battery")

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


class QaRegressionTests(OrgTestCase):
    """alice (editor) and boss (admin) work for Acme; bob works for another client."""
    def setUp(self):
        super().setUp()
        self.admin = make_user("boss", "boss@example.com", "pw-123456789", is_staff=True)
        self.alice = make_user("alice", "alice@example.com", "pw-123456789")
        self.bob = make_user("bob", "bob@example.com", "pw-123456789", org=self.other_org)
        self.vendor = Vendor.objects.create(name="Bloomberg")
        with use_organization(self.other_org):
            self.bob_vendor = Vendor.objects.create(name="Refinitiv")
            self.bob_contract = Contract.objects.create(vendor=self.bob_vendor, contract_name="Bob only", owner=self.bob, annual_value=Decimal("5"))

    def test_cannot_link_invoice_to_someone_elses_contract(self):
        self.client.force_login(self.alice)
        self.client.post(reverse("portal:invoices"), {
            "action": "create", "vendor": self.bob_vendor.pk, "contract": self.bob_contract.pk,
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

    def test_contract_files_only_for_same_client(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        import shutil, tempfile
        tmp = tempfile.mkdtemp()
        try:
            with self.settings(MEDIA_ROOT=tmp):
                with use_organization(self.other_org):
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

    def test_renewals_report_only_shows_own_client_contracts(self):
        self.client.force_login(self.alice)
        r = self.client.get(reverse("portal:reports") + "?view=contracts_renewals")
        self.assertNotContains(r, "Bob only")


class TenancyAndRoleTests(OrgTestCase):
    """Colleagues in one client see each other's work; other clients see nothing."""
    def setUp(self):
        super().setUp()
        self.ann = make_user("ann", password="pw-123456789", role="editor")
        self.ben = make_user("ben", password="pw-123456789", role="editor")
        self.viewer = make_user("vic", password="pw-123456789", role="viewer")
        self.requester = make_user("rita", password="pw-123456789", role="requester")
        self.rival = make_user("rival", password="pw-123456789", role="admin", org=self.other_org)
        self.vendor = Vendor.objects.create(name="Quotexa Data")
        self.contract = Contract.objects.create(vendor=self.vendor, contract_name="Ann deal", owner=self.ann, annual_value=Decimal("100"))

    def test_colleague_sees_contract_created_by_another_colleague(self):
        self.client.force_login(self.ben)
        self.assertContains(self.client.get(reverse("portal:contracts")), "Ann deal")

    def test_other_client_sees_nothing(self):
        self.client.force_login(self.rival)
        for name in ("contracts", "vendors", "users", "invoices"):
            r = self.client.get(reverse(f"portal:{name}"))
            self.assertEqual(r.status_code, 200, name)
            self.assertNotContains(r, "Ann deal")
            self.assertNotContains(r, "Quotexa")
            self.assertNotContains(r, ">ann<")
        r = self.client.get(reverse("portal:contracts") + f"?selected={self.contract.pk}")
        self.assertNotContains(r, "Ann deal")

    def test_managers_are_scoped(self):
        with use_organization(self.other_org):
            self.assertEqual(Contract.objects.count(), 0)
            self.assertEqual(Vendor.objects.count(), 0)
        self.assertEqual(Contract.objects.count(), 1)
        self.assertEqual(Contract.all_objects.count(), 1)

    def test_new_records_are_stamped_with_organization(self):
        self.client.force_login(self.ann)
        self.client.post(reverse("portal:vendors"), {"name": "FactSet", "vendor_type": "market_data"})
        self.assertEqual(Vendor.all_objects.get(name="FactSet").organization, self.org)

    def test_viewer_cannot_change_anything(self):
        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(reverse("portal:contracts")).status_code, 200)
        self.client.post(reverse("portal:vendors"), {"name": "FactSet", "vendor_type": "market_data"})
        self.assertFalse(Vendor.all_objects.filter(name="FactSet").exists())

    def test_requester_only_uses_self_service(self):
        self.client.force_login(self.requester)
        r = self.client.get(reverse("portal:contracts"))
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], reverse("portal:provisioning_hub"))
        self.assertEqual(self.client.get(reverse("portal:provisioning_hub")).status_code, 200)

    def test_editor_cannot_change_roles_but_admin_can(self):
        boss = make_user("boss", password="pw-123456789", role="admin")
        self.client.force_login(self.ann)
        self.client.post(reverse("portal:users"), {"selected": self.ben.pk, "username": "ben", "role": "admin"})
        self.assertEqual(UserProfile.all_objects.get(user=self.ben).role, "editor")
        self.client.force_login(boss)
        self.client.post(reverse("portal:users"), {"selected": self.ben.pk, "username": "ben", "role": "viewer"})
        self.assertEqual(UserProfile.all_objects.get(user=self.ben).role, "viewer")

    def test_admin_cannot_edit_user_of_other_client(self):
        boss = make_user("boss", password="pw-123456789", role="admin")
        self.client.force_login(boss)
        self.client.post(reverse("portal:users"), {"selected": self.rival.pk, "username": "rival", "email": "x@evil.test"})
        self.rival.refresh_from_db()
        self.assertNotEqual(self.rival.email, "x@evil.test")

    def test_user_without_organization_is_blocked(self):
        lost = User.objects.create_user("lost", password="pw-123456789")
        self.client.force_login(lost)
        self.assertEqual(self.client.get(reverse("portal:contracts")).status_code, 403)

    def test_cost_center_code_unique_per_client_only(self):
        from .models import CostCenter
        CostCenter.objects.create(code="IT", name="IT")
        with use_organization(self.other_org):
            CostCenter.objects.create(code="IT", name="IT")
        self.assertEqual(CostCenter.all_objects.filter(code="IT").count(), 2)

    def test_django_admin_is_superuser_only(self):
        staff = make_user("staffer", password="pw-123456789", is_staff=True)
        self.client.force_login(staff)
        self.assertNotEqual(self.client.get(reverse("admin:index")).status_code, 200)
        su = User.objects.create_superuser("root", "root@example.com", "pw-123456789")
        from .models import TwoFactorDevice
        TwoFactorDevice.objects.create(user=su, secret="JBSWY3DPEHPK3PXP")
        self.client.force_login(su)
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 200)


class ClientDomainTests(OrgTestCase):
    """A client with its own address (axpo.datanauthq.com) only lets its own users in."""
    def setUp(self):
        super().setUp()
        self.org.domain = "https://Acme.DataNautHQ.com/"
        self.org.save()
        self.ann = make_user("ann", "ann@example.com", "pw-123456789", role="admin")
        self.rival = make_user("rival", password="pw-123456789", org=self.other_org)
        from django.core.cache import cache
        cache.clear()

    def test_domain_is_normalized(self):
        self.assertEqual(self.org.domain, "acme.datanauthq.com")
        self.assertEqual(self.org.portal_url(), "https://acme.datanauthq.com")

    def test_own_user_signs_in_and_sees_client_name(self):
        url = reverse("portal_login")
        self.assertContains(self.client.get(url, HTTP_HOST="acme.datanauthq.com"), "Acme Bank")
        r = self.client.post(url, {"username": "ann", "password": "pw-123456789"}, HTTP_HOST="acme.datanauthq.com")
        self.assertEqual(r.status_code, 302)

    def test_other_client_cannot_sign_in_on_this_address(self):
        r = self.client.post(reverse("portal_login"), {"username": "rival", "password": "pw-123456789"},
                             HTTP_HOST="acme.datanauthq.com")
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_session_from_other_client_shows_nothing_here(self):
        self.client.force_login(self.rival)
        r = self.client.get(reverse("portal:contracts"), HTTP_HOST="acme.datanauthq.com")
        self.assertEqual(r.status_code, 403)
        self.assertContains(r, "Acme Bank portal", status_code=403)

    def test_main_address_still_works(self):
        self.client.force_login(self.rival)
        self.assertEqual(self.client.get(reverse("portal:contracts")).status_code, 200)

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_invite_links_to_client_address(self):
        self.client.force_login(self.ann)
        self.client.post(reverse("portal:users"), {"action": "create", "new_username": "carol", "new_email": "carol@example.com"},
                         HTTP_HOST="acme.datanauthq.com")
        self.assertIn("https://acme.datanauthq.com/", mail.outbox[0].body)


TOTP_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # base32 of "12345678901234567890" (RFC 6238 test key)


class TwoFactorTests(OrgTestCase):
    def setUp(self):
        super().setUp()
        from django.core.cache import cache
        cache.clear()
        self.ann = make_user("ann", "ann@example.com", "pw-123456789", role="admin")
        self.ben = make_user("ben", "ben@example.com", "pw-123456789", role="editor")

    def code(self, offset=0):
        from . import twofactor
        return twofactor.code_at(TOTP_SECRET, twofactor.current_step() + offset)

    def add_device(self, user):
        from .models import TwoFactorDevice
        return TwoFactorDevice.objects.create(user=user, secret=TOTP_SECRET)

    def password_login(self, username="ann"):
        return self.client.post(reverse("portal_login"), {"username": username, "password": "pw-123456789"})

    def test_rfc6238_vectors(self):
        from . import twofactor
        self.assertEqual(twofactor.code_at(TOTP_SECRET, 59 // 30, digits=8), "94287082")
        self.assertEqual(twofactor.code_at(TOTP_SECRET, 1111111109 // 30, digits=8), "07081804")
        self.assertEqual(twofactor.code_at(TOTP_SECRET, 1234567890 // 30, digits=8), "89005924")

    def test_without_device_password_is_enough(self):
        r = self.password_login()
        self.assertEqual(r.status_code, 302)
        self.assertIn("_auth_user_id", self.client.session)

    def test_device_requires_code_and_code_cannot_be_replayed(self):
        self.add_device(self.ann)
        r = self.password_login()
        self.assertRedirects(r, reverse("portal_login_2fa"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)
        r = self.client.post(reverse("portal_login_2fa"), {"code": "000000" if self.code() != "000000" else "111111"})
        self.assertContains(r, "not valid")
        self.assertNotIn("_auth_user_id", self.client.session)
        code = self.code()
        r = self.client.post(reverse("portal_login_2fa"), {"code": code})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.ann.pk)
        # the same code a second time is refused
        self.client.logout()
        self.password_login()
        r = self.client.post(reverse("portal_login_2fa"), {"code": code})
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_verify_page_without_password_step_goes_back_to_login(self):
        r = self.client.post(reverse("portal_login_2fa"), {"code": "123456"})
        self.assertRedirects(r, reverse("portal_login"), fetch_redirect_response=False)

    def test_five_wrong_codes_end_the_attempt(self):
        self.add_device(self.ann)
        self.password_login()
        for _ in range(5):
            r = self.client.post(reverse("portal_login_2fa"), {"code": "abcdef"})
        self.assertRedirects(r, reverse("portal_login"), fetch_redirect_response=False)
        r = self.client.post(reverse("portal_login_2fa"), {"code": self.code()})
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_recovery_code_works_once(self):
        from . import twofactor
        from .models import RecoveryCode
        self.add_device(self.ann)
        RecoveryCode.objects.create(user=self.ann, code_hash=twofactor.hash_recovery_code("abcde-fghjk"))
        self.password_login()
        self.client.post(reverse("portal_login_2fa"), {"code": "ABCDE FGHJK"})
        self.assertIn("_auth_user_id", self.client.session)
        self.client.logout()
        self.password_login()
        self.client.post(reverse("portal_login_2fa"), {"code": "abcde-fghjk"})
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_set_up_from_security_page(self):
        from . import twofactor
        from .models import RecoveryCode, TwoFactorDevice
        self.client.force_login(self.ben)
        r = self.client.get(reverse("portal:security"))
        self.assertContains(r, "<svg")
        secret = self.client.session["dn_2fa_setup"]
        code = twofactor.code_at(secret, twofactor.current_step())
        r = self.client.post(reverse("portal:security"), {"action": "enable", "code": code})
        self.assertContains(r, "Your recovery codes")
        self.assertTrue(TwoFactorDevice.objects.filter(user=self.ben).exists())
        self.assertEqual(RecoveryCode.objects.filter(user=self.ben).count(), 10)

    def test_organization_can_require_2fa(self):
        self.org.require_2fa = True
        self.org.save()
        self.client.force_login(self.ben)
        r = self.client.get(reverse("portal:contracts"))
        self.assertRedirects(r, reverse("portal:security"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("portal:security")).status_code, 200)
        self.add_device(self.ben)
        self.assertEqual(self.client.get(reverse("portal:contracts")).status_code, 200)

    def test_cannot_turn_off_when_required(self):
        from .models import TwoFactorDevice
        self.org.require_2fa = True
        self.org.save()
        self.add_device(self.ben)
        self.client.force_login(self.ben)
        self.client.post(reverse("portal:security"), {"action": "disable", "code": self.code()})
        self.assertTrue(TwoFactorDevice.objects.filter(user=self.ben).exists())

    def test_admin_sets_policy_and_resets_colleague_editor_cannot(self):
        from .models import Organization, TwoFactorDevice
        self.add_device(self.ann)
        self.add_device(self.ben)
        self.client.force_login(self.ben)
        self.client.post(reverse("portal:security"), {"action": "org_policy", "require_2fa": "on"})
        self.client.post(reverse("portal:security"), {"action": "reset_user", "user_id": self.ann.pk})
        self.assertFalse(Organization.objects.get(pk=self.org.pk).require_2fa)
        self.assertTrue(TwoFactorDevice.objects.filter(user=self.ann).exists())
        self.client.force_login(self.ann)
        self.client.post(reverse("portal:security"), {"action": "org_policy", "require_2fa": "on"})
        self.client.post(reverse("portal:security"), {"action": "reset_user", "user_id": self.ben.pk})
        self.assertTrue(Organization.objects.get(pk=self.org.pk).require_2fa)
        self.assertFalse(TwoFactorDevice.objects.filter(user=self.ben).exists())

    def test_admin_cannot_reset_user_of_other_client(self):
        from .models import TwoFactorDevice
        rival = make_user("rival", org=self.other_org)
        self.add_device(rival)
        self.client.force_login(self.ann)
        self.client.post(reverse("portal:security"), {"action": "reset_user", "user_id": rival.pk})
        self.assertTrue(TwoFactorDevice.objects.filter(user=rival).exists())

    def test_django_admin_needs_2fa_and_signs_in_through_portal(self):
        su = User.objects.create_superuser("root", "root@example.com", "pw-123456789")
        r = self.client.get(self.client.get(reverse("admin:index"))["Location"])
        self.assertIn(reverse("portal_login"), r["Location"])
        self.client.force_login(su)
        r = self.client.get(reverse("admin:index"))
        self.assertRedirects(r, reverse("portal:security"), fetch_redirect_response=False)
        self.add_device(su)
        self.assertEqual(self.client.get(reverse("admin:index")).status_code, 200)

    def test_sso_only_refuses_password(self):
        self.org.sso_only = True
        self.org.save()
        r = self.password_login()
        self.assertContains(r, "signs in with Microsoft only")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_allauth_login_page_is_not_a_back_door(self):
        r = self.client.get("/accounts/login/")
        self.assertIn(reverse("portal_login"), r["Location"])


@override_settings(MICROSOFT_SSO_ENABLED=True, SOCIALACCOUNT_PROVIDERS={"microsoft": {"APPS": [{"client_id": "client-1", "secret": "s", "settings": {"tenant": "organizations"}}]}})
class MicrosoftSignInTests(OrgTestCase):
    TID = "72f988bf-86f1-41af-91ab-2d7cd011db47"

    def setUp(self):
        super().setUp()
        self.org.microsoft_tenant_id = self.TID.upper()
        self.org.save()
        self.ann = make_user("ann", "Ann@Acme.example", "pw-123456789")

    def id_token(self, tid=None, aud="client-1", iss=None):
        import jwt
        tid = tid or self.TID
        return jwt.encode({"tid": tid, "aud": aud, "iss": iss or f"https://login.microsoftonline.com/{tid}/v2.0"}, "k", algorithm="HS256")

    def test_tenant_is_read_from_id_token_with_checks(self):
        from .sso_microsoft.views import tenant_from_id_token
        self.assertEqual(tenant_from_id_token(self.id_token(), "client-1"), self.TID)
        self.assertIsNone(tenant_from_id_token(self.id_token(aud="other-app"), "client-1"))
        self.assertIsNone(tenant_from_id_token(self.id_token(iss="https://evil.example/x/"), "client-1"))
        self.assertIsNone(tenant_from_id_token(None, "client-1"))

    def sociallogin(self, email, tid):
        from allauth.socialaccount.models import SocialAccount, SocialLogin
        account = SocialAccount(provider="microsoft", uid=f"oid-{email}", extra_data={"tid": tid})
        return SocialLogin(user=User(email=email), account=account)

    def run_adapter(self, sl):
        from django.contrib.sessions.backends.db import SessionStore
        from django.test import RequestFactory
        from .adapters import PortalSocialAccountAdapter
        request = RequestFactory().get("/")
        request.session = SessionStore()
        request.user = __import__("django.contrib.auth.models", fromlist=["AnonymousUser"]).AnonymousUser()
        request.host_organization = None
        PortalSocialAccountAdapter(request).pre_social_login(request, sl)

    def test_first_login_links_to_portal_user_by_email_in_tenant(self):
        sl = self.sociallogin("ann@acme.example", self.TID)
        self.run_adapter(sl)
        self.assertEqual(sl.user.pk, self.ann.pk)
        self.assertTrue(sl.is_existing)

    def test_other_tenant_is_refused_even_with_same_email(self):
        from allauth.core.exceptions import ImmediateHttpResponse
        sl = self.sociallogin("ann@acme.example", "00000000-0000-0000-0000-000000000000")
        with self.assertRaises(ImmediateHttpResponse):
            self.run_adapter(sl)
        sl = self.sociallogin("ann@acme.example", None)
        with self.assertRaises(ImmediateHttpResponse):
            self.run_adapter(sl)

    def test_unknown_email_is_refused(self):
        from allauth.core.exceptions import ImmediateHttpResponse
        with self.assertRaises(ImmediateHttpResponse):
            self.run_adapter(self.sociallogin("stranger@acme.example", self.TID))

    def test_user_of_other_client_cannot_be_reached_through_this_tenant(self):
        from allauth.core.exceptions import ImmediateHttpResponse
        make_user("bob", "bob@rival.example", org=self.other_org)
        with self.assertRaises(ImmediateHttpResponse):
            self.run_adapter(self.sociallogin("bob@rival.example", self.TID))

    def test_login_page_shows_microsoft_button(self):
        r = self.client.get(reverse("portal_login"))
        self.assertContains(r, "Sign in with Microsoft")
        self.assertContains(r, "/accounts/microsoft/login/")

    def test_full_microsoft_sign_in_flow(self):
        """Button → Microsoft → callback: signed in, and the session counts as two-factor."""
        from unittest import mock
        from urllib.parse import parse_qs, urlparse

        id_token = self.id_token()

        class Resp:
            def __init__(self, data):
                self._data, self.status_code, self.text = data, 200, ""
                self.headers = {"content-type": "application/json"}
            def json(self):
                return self._data

        class FakeSession:
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False
            def post(self, url, **kw):
                return self.request("POST", url, **kw)
            def request(self, method, url, **kw):
                return Resp({"access_token": "at", "token_type": "Bearer", "expires_in": 3600, "id_token": id_token})
            def get(self, url, **kw):
                return Resp({"id": "oid-1", "mail": "ann@acme.example", "userPrincipalName": "ann@acme.example", "givenName": "Ann"})

        r = self.client.post("/accounts/microsoft/login/")
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r["Location"].startswith("https://login.microsoftonline.com/organizations/"))
        q = parse_qs(urlparse(r["Location"]).query)
        self.assertIn("openid", q["scope"][0])
        with mock.patch("allauth.socialaccount.adapter.DefaultSocialAccountAdapter.get_requests_session", return_value=FakeSession()):
            r = self.client.get("/accounts/microsoft/login/callback/", {"code": "c", "state": q["state"][0]})
        self.assertEqual(r.status_code, 302, r.content[:500])
        self.assertEqual(int(self.client.session["_auth_user_id"]), self.ann.pk)
        self.assertTrue(self.client.session.get("dn_sso"))
        self.org.require_2fa = True
        self.org.save()
        self.assertEqual(self.client.get(reverse("portal:contracts")).status_code, 200)


class UsageReportTests(OrgTestCase):
    """Vendor usage reports: parsing, matching, unused licences, savings."""
    def setUp(self):
        super().setUp()
        self.ann = make_user("ann", "anna.petrova@bank.example", "pw-123456789", first_name="Anna", last_name="Petrova")
        self.ben = make_user("ben", "ben.ivanov@bank.example", "pw-123456789", first_name="Ben", last_name="Ivanov")
        self.cat = make_user("cat", "cat@bank.example", "pw-123456789")
        self.viewer = make_user("vic", password="pw-123456789", role="viewer")
        self.bbg = Vendor.objects.create(name="Bloomberg")
        self.terminal = Service.objects.create(vendor=self.bbg, name="Terminal", category=Service.TERMINAL,
                                               list_price=Decimal("24000"), default_currency="EUR")
        self.lseg = Vendor.objects.create(name="LSEG")
        self.workspace = Service.objects.create(vendor=self.lseg, name="Workspace", category=Service.TERMINAL,
                                                list_price=Decimal("12000"), default_currency="EUR")
        for u in (self.ann, self.ben, self.cat):
            ServiceAssignment.objects.create(user=u, service=self.terminal)

    def upload(self, content, name="report.csv", vendor=None, service=None, user=None, **extra):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.client.force_login(user or self.ann)
        data = {"vendor": (vendor or self.bbg).pk, "file": SimpleUploadedFile(name, content if isinstance(content, bytes) else content.encode())}
        if service:
            data["service"] = service.pk
        data.update(extra)
        return self.client.post(reverse("portal:licence_usage_upload"), data)

    def review(self):
        from .usage import licence_review
        return licence_review(organization=self.org)

    def test_bloomberg_style_report_with_title_rows(self):
        report = (
            "Bloomberg Terminal Usage Report\n"
            "Account: ACME BANK,,,,\n"
            "\n"
            "UUID,Name,Product,Last Login Date,Login Count\n"
            "1234567,\"Petrova, Anna\",Bloomberg Terminal,28/11/2026,41\n"
            "2345678,Ben Ivanov,Bloomberg Terminal,02/05/2026,3\n"
            "9999999,Ghost User,Bloomberg Terminal,27/11/2026,12\n"
            "Total,,,,56\n"
        )
        r = self.upload(report, period_end="2026-11-30")
        self.assertRedirects(r, reverse("portal:licence_usage"), fetch_redirect_response=False)
        rv = self.review()
        unused = {i["assignment"].user.username: i for i in rv["unused"]}
        self.assertEqual(set(unused), {"ben", "cat"})           # ben: 212 days ago; cat: not in report
        self.assertEqual(unused["cat"]["reason"], "Not in the vendor report")
        self.assertEqual(rv["unused_cost"], Decimal("48000"))
        self.assertEqual([i["record"].account_name for i in rv["unknown"]], ["Ghost User"])

    def test_lseg_style_semicolon_csv_with_emails_and_hours(self):
        report = (
            "User Email;First Name;Last Name;Application;Last Access Date;Hours\n"
            "anna.petrova@bank.example;Anna;Petrova;Workspace;2026-11-20;120,5\n"
            "ben.ivanov@bank.example;Ben;Ivanov;Workspace;2026-11-25;0,5\n"
        )
        ServiceAssignment.objects.create(user=self.ann, service=self.workspace)
        ServiceAssignment.objects.create(user=self.ben, service=self.workspace)
        self.upload(report, vendor=self.lseg, period_end="2026-11-30")
        rv = self.review()
        ws_unused = [i for i in rv["unused"] if i["assignment"].service_id == self.workspace.pk]
        self.assertEqual(ws_unused, [])
        self.assertEqual([i["assignment"].user.username for i in rv["low"]], ["ben"])  # 30 minutes
        from .models import UsageRecord
        self.assertEqual(UsageRecord.objects.get(user=self.ann, service=self.workspace).minutes, 7230)

    def test_excel_report_with_default_service_and_daily_rows(self):
        import openpyxl
        from io import BytesIO
        from datetime import date
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append(["Daily usage"])
        ws.append(["Date", "Login", "Sessions"])
        ws.append([date(2026, 11, 1), "ann", 2])
        ws.append([date(2026, 11, 2), "ann", 0])
        ws.append([date(2026, 11, 29), "ben", 1])
        ws.append([date(2026, 11, 29), "cat", 0])
        buf = BytesIO()
        wb.save(buf)
        self.upload(buf.getvalue(), name="daily.xlsx", service=self.terminal)
        rv = self.review()
        self.assertEqual([i["assignment"].user.username for i in rv["unused"]], ["cat"])
        from .models import UsageRecord
        self.assertEqual(UsageRecord.objects.get(user=self.ann).logins, 2)
        self.assertEqual(UsageRecord.objects.get(user=self.ann).last_active, date(2026, 11, 1))

    def test_latest_report_wins(self):
        self.upload("Email,Last login\nanna.petrova@bank.example,2026-01-10\n", service=self.terminal, period_end="2026-03-31")
        self.upload("Email,Last login\nanna.petrova@bank.example,2026-11-10\n", service=self.terminal, period_end="2026-11-30")
        self.assertNotIn("ann", [i["assignment"].user.username for i in self.review()["unused"]])

    def test_unrecognised_file_is_explained(self):
        r = self.upload("foo,bar\n1,2\n", service=self.terminal)
        self.assertRedirects(r, reverse("portal:licence_usage_upload"), fetch_redirect_response=False)
        from .models import UsageUpload
        self.assertFalse(UsageUpload.objects.exists())

    def test_dashboard_counts_unused_licences_in_savings(self):
        self.upload("Email,Last login\nanna.petrova@bank.example,2026-11-10\nben.ivanov@bank.example,2026-11-11\n",
                    service=self.terminal, period_end="2026-11-30")
        k = compute_dashboard_kpis(organization=self.org, total_spend_12m=Decimal("1000000"))
        self.assertEqual(k["kpi_unused"]["count"], 1)            # cat
        self.assertEqual(k["kpi_unused"]["cost"], Decimal("24000"))
        self.assertEqual(k["kpi_identified_savings"], Decimal("24000"))

    def test_remove_access_and_viewer_cannot(self):
        self.upload("Email,Last login\nanna.petrova@bank.example,2026-11-10\n", service=self.terminal, period_end="2026-11-30")
        a = ServiceAssignment.objects.get(user=self.cat, service=self.terminal)
        self.client.force_login(self.viewer)
        self.client.post(reverse("portal:licence_usage"), {"action": "remove_access", "assignment_id": a.pk})
        self.assertTrue(ServiceAssignment.objects.filter(pk=a.pk).exists())
        self.client.force_login(self.ann)
        r = self.client.get(reverse("portal:licence_usage"))
        self.assertContains(r, "Not in the vendor report")
        self.client.post(reverse("portal:licence_usage"), {"action": "remove_access", "assignment_id": a.pk})
        self.assertFalse(ServiceAssignment.objects.filter(pk=a.pk).exists())

    def test_other_client_cannot_see_or_touch_reports(self):
        from .models import UsageUpload
        self.upload("Email,Last login\nanna.petrova@bank.example,2026-11-10\n", service=self.terminal)
        up = UsageUpload.objects.get()
        rival = make_user("rival", password="pw-123456789", org=self.other_org)
        self.client.force_login(rival)
        r = self.client.get(reverse("portal:licence_usage_upload"))
        self.assertNotContains(r, "report.csv")
        self.assertEqual(self.client.post(reverse("portal:licence_usage_delete", args=[up.pk])).status_code, 404)
        r = self.client.post(reverse("portal:licence_usage_upload"), {"vendor": self.bbg.pk})
        self.assertEqual(UsageUpload.all_objects.count(), 1)
        r = self.client.get(reverse("portal:licence_usage"))
        self.assertNotContains(r, "anna")

    def test_number_and_date_formats(self):
        from datetime import date
        from .usage import _date, _num
        self.assertEqual(_num("1,234.5"), Decimal("1234.5"))
        self.assertEqual(_num("12,5"), Decimal("12.5"))
        self.assertEqual(_num("1:30"), Decimal("1.5"))
        self.assertEqual(_date("2026-11-28T09:15:00Z"), date(2026, 11, 28))
        self.assertEqual(_date("28.11.2026"), date(2026, 11, 28))
        self.assertEqual(_date("Nov 28, 2026"), date(2026, 11, 28))
        self.assertIsNone(_date("Never"))


class ExchangeDeclarationTests(OrgTestCase):
    def setUp(self):
        super().setUp()
        from datetime import date
        from .models import Exchange, ExchangeEntitlement
        self.ann = make_user("ann", "ann@bank.example", "pw-123456789")
        self.ben = make_user("ben", "ben@bank.example", "pw-123456789")
        self.cat = make_user("cat", "cat@bank.example", "pw-123456789")
        self.viewer = make_user("vic", password="pw-123456789", role="viewer")
        self.bbg = Vendor.objects.create(name="Bloomberg")
        self.lseg = Vendor.objects.create(name="LSEG")
        self.lse = Exchange.objects.create(name="London Stock Exchange", code="LSE")
        E = ExchangeEntitlement
        E.objects.create(user=self.ann, exchange=self.lse, vendor=self.bbg, start_date=date(2026, 1, 1))
        E.objects.create(user=self.ann, exchange=self.lse, vendor=self.lseg, start_date=date(2026, 6, 1))   # 2 platforms, 1 user
        E.objects.create(user=self.ben, exchange=self.lse, vendor=self.bbg, start_date=date(2026, 1, 1), end_date=date(2026, 11, 3))
        E.objects.create(user=self.cat, exchange=self.lse, vendor=self.bbg, start_date=date(2026, 11, 20),
                         subscriber_type=E.NON_PROFESSIONAL)

    def test_counts_users_once_with_any_day_in_month(self):
        from datetime import date
        from .declarations import compute
        r = compute(self.lse, date(2026, 11, 1))
        self.assertEqual(r["total_users"], 3)                       # ben ended on 3 Nov: still billable in November
        self.assertEqual(dict(r["by_vendor"]), {"Bloomberg": 3, "LSEG": 1})
        self.assertEqual(dict(r["categories"]), {"Professional · display": 2, "Non-professional · display": 1})
        self.assertEqual(r["multi_platform"], 1)
        self.assertEqual(r["added"], ["cat"])
        d = compute(self.lse, date(2026, 12, 1))
        self.assertEqual(d["total_users"], 2)
        self.assertEqual(d["removed_ids"], {self.ben.pk})

    def test_submit_keeps_evidence_and_flags_later_changes(self):
        from datetime import date
        from .models import ExchangeDeclaration, ExchangeEntitlement
        self.client.force_login(self.ann)
        self.client.post(reverse("portal:exchange_declarations"), {"action": "submit", "exchange_id": self.lse.pk, "month": "2026-11", "reference": "LSE-123"})
        d = ExchangeDeclaration.objects.get()
        self.assertEqual((d.total_users, d.reference, d.month), (3, "LSE-123", date(2026, 11, 1)))
        self.assertEqual(sorted(u["username"] for u in d.data["users"]), ["ann", "ben", "cat"])
        r = self.client.get(reverse("portal:exchange_declarations") + "?month=2026-11")
        self.assertContains(r, "Submitted")
        self.assertNotContains(r, "Access changed since submission")
        ExchangeEntitlement.objects.create(user=self.viewer, exchange=self.lse, vendor=self.bbg, start_date=date(2026, 11, 2))
        r = self.client.get(reverse("portal:exchange_declarations") + "?month=2026-11")
        self.assertContains(r, "Access changed since submission")
        # second submit for the same month is refused
        self.client.post(reverse("portal:exchange_declarations"), {"action": "submit", "exchange_id": self.lse.pk, "month": "2026-11"})
        self.assertEqual(ExchangeDeclaration.objects.count(), 1)

    def test_viewer_cannot_submit_and_other_client_sees_nothing(self):
        from .models import ExchangeDeclaration
        self.client.force_login(self.viewer)
        self.client.post(reverse("portal:exchange_declarations"), {"action": "submit", "exchange_id": self.lse.pk, "month": "2026-11"})
        self.assertFalse(ExchangeDeclaration.objects.exists())
        rival = make_user("rival", password="pw-123456789", org=self.other_org)
        self.client.force_login(rival)
        r = self.client.get(reverse("portal:exchange_declarations") + "?month=2026-11")
        self.assertNotContains(r, "London Stock Exchange")
        r = self.client.post(reverse("portal:exchange_declarations"), {"action": "submit", "exchange_id": self.lse.pk, "month": "2026-11"})
        self.assertEqual(r.status_code, 404)

    def test_deactivated_user_with_open_access_is_warned(self):
        self.cat.is_active = False
        self.cat.save()
        self.client.force_login(self.ann)
        r = self.client.get(reverse("portal:exchange_declarations") + "?month=2026-11")
        self.assertContains(r, "deactivated user still has LSE access")

    def test_excel_export(self):
        import openpyxl
        from io import BytesIO
        self.client.force_login(self.viewer)
        r = self.client.get(reverse("portal:exchange_declaration_export") + "?month=2026-11")
        wb = openpyxl.load_workbook(BytesIO(r.content))
        self.assertEqual(wb.sheetnames, ["Summary", "LSE"])
        self.assertEqual(wb["Summary"]["C4"].value, 3)
        self.assertEqual(wb["LSE"].max_row, 4)

    def test_import_add_and_end(self):
        from datetime import date
        from django.core.files.uploadedfile import SimpleUploadedFile
        from .models import Exchange, ExchangeEntitlement
        csv_data = (
            "Email,Exchange,Vendor,Subscriber type,Use,Start date,End date\n"
            "ben@bank.example,EUREX,LSEG,Non-professional,Non-display,01.10.2026,\n"
            "nobody@bank.example,EUREX,LSEG,,,2026-10-01,\n"
            "ann@bank.example,EUREX,Unknown Vendor,,,2026-10-01,\n"
        )
        self.client.force_login(self.ann)
        self.client.post(reverse("portal:exchange_entitlements"), {"action": "import", "file": SimpleUploadedFile("e.csv", csv_data.encode())})
        e = ExchangeEntitlement.objects.get(exchange__code="EUREX")
        self.assertEqual((e.user, e.subscriber_type, e.use_type, e.start_date), (self.ben, "non_professional", "non_display", date(2026, 10, 1)))
        self.assertTrue(Exchange.objects.filter(code="EUREX").exists())
        self.client.post(reverse("portal:exchange_entitlements"), {"action": "end", "entitlement_id": e.pk, "end_date": "2026-12-31"})
        e.refresh_from_db()
        self.assertEqual(e.end_date, date(2026, 12, 31))


@override_settings(FX_RATES_TO_EUR={"EUR": "1", "USD": "0.5"})
class ChargebackTests(OrgTestCase):
    def setUp(self):
        super().setUp()
        from datetime import date
        from .models import CostCenter
        self.trading = CostCenter.objects.create(code="CC-100", name="Rates Trading", business_unit="Markets")
        self.research = CostCenter.objects.create(code="CC-400", name="Research")
        self.risk = CostCenter.objects.create(code="CC-500", name="Risk")
        self.ann = make_user("ann", password="pw-123456789")
        self.ben = make_user("ben")
        self.cat = make_user("cat")
        for u, cc in ((self.ann, self.trading), (self.ben, self.research)):
            p = UserProfile.all_objects.get(user=u)
            p.cost_center = cc
            p.save()
        self.vendor = Vendor.objects.create(name="Bloomberg")
        self.terminal = Service.objects.create(vendor=self.vendor, name="Terminal", category=Service.TERMINAL)
        self.feed = Service.objects.create(vendor=self.vendor, name="B-PIPE", category=Service.DATA_FEED,
                                           allocation_split="60% Rates Trading / 40% CC-400")
        self.contract = Contract.objects.create(vendor=self.vendor, contract_name="BBG", owning_cost_center=self.risk, owner=self.ann)
        self.d = date(2026, 11, 10)

    def invoice(self, number, amount, currency="EUR", tax="0", contract=None, d=None):
        return Invoice.objects.create(vendor=self.vendor, invoice_number=number, invoice_date=d or self.d,
                                      total_amount=Decimal(amount), tax_amount=Decimal(tax), currency=currency,
                                      contract=contract, owner=self.ann)

    def run_alloc(self):
        from datetime import date
        from .chargeback import allocate
        return allocate(organization=self.org, start=date(2026, 11, 1), end=date(2026, 11, 30))

    def totals(self, r):
        return {(row["cost_center"].code if row["cost_center"] else None): row["total"] for row in r["rows"]}

    def test_rules_in_order(self):
        inv = self.invoice("A", "1000")
        InvoiceLine.objects.create(invoice=inv, service=self.terminal, description="ann", line_amount=Decimal("300"), user=self.ann)
        InvoiceLine.objects.create(invoice=inv, service=self.feed, description="feed", line_amount=Decimal("500"))
        InvoiceLine.objects.create(invoice=inv, service=self.terminal, description="x", line_amount=Decimal("200"), cost_center=self.risk)
        r = self.run_alloc()
        self.assertEqual(self.totals(r), {"CC-100": Decimal("600.00"), "CC-400": Decimal("200.00"), "CC-500": Decimal("200.00")})
        self.assertEqual(r["total"], Decimal("1000.00"))
        self.assertEqual(r["allocated_pct"], Decimal("100"))

    def test_invoice_without_lines_uses_licence_holders_then_contract_owner(self):
        self.contract.related_services.add(self.terminal)
        ServiceAssignment.objects.create(user=self.ann, service=self.terminal)
        ServiceAssignment.objects.create(user=self.ben, service=self.terminal)
        self.invoice("B", "1200", currency="USD", tax="200", contract=self.contract)   # net 1000 USD = 500 EUR
        r = self.run_alloc()
        self.assertEqual(self.totals(r), {"CC-100": Decimal("250.00"), "CC-400": Decimal("250.00")})
        ServiceAssignment.objects.all().delete()
        r = self.run_alloc()
        self.assertEqual(self.totals(r), {"CC-500": Decimal("500.00")})

    def test_unallocated_is_explained(self):
        inv = self.invoice("C", "100")
        InvoiceLine.objects.create(invoice=inv, service=self.terminal, description="cat", line_amount=Decimal("100"), user=self.cat)
        self.invoice("D", "50")
        r = self.run_alloc()
        self.assertEqual(self.totals(r), {None: Decimal("150.00")})
        self.assertIn("user cat has no cost center", [a.note for a in r["unallocated"]])

    def test_outside_period_and_other_client_excluded(self):
        from datetime import date
        self.invoice("OLD", "999", d=date(2026, 10, 31))
        with use_organization(self.other_org):
            v = Vendor.objects.create(name="Other")
            Invoice.objects.create(vendor=v, invoice_number="R", invoice_date=self.d, total_amount=Decimal("777"), currency="EUR", owner=make_user("rv", org=self.other_org))
        self.assertEqual(self.run_alloc()["total"], Decimal("0"))

    def test_page_and_excel(self):
        import openpyxl
        from io import BytesIO
        inv = self.invoice("A", "300")
        InvoiceLine.objects.create(invoice=inv, service=self.terminal, description="ann", line_amount=Decimal("300"), user=self.ann)
        self.client.force_login(self.ann)
        r = self.client.get(reverse("portal:chargeback") + "?from=2026-11&to=2026-11")
        self.assertContains(r, "Rates Trading")
        r = self.client.get(reverse("portal:chargeback_export") + "?from=2026-11&to=2026-11")
        wb = openpyxl.load_workbook(BytesIO(r.content))
        self.assertEqual(wb.sheetnames, ["By cost center", "Cost center x vendor", "Detail"])
        self.assertEqual(wb["By cost center"]["A4"].value, "CC-100")
        self.assertEqual(wb["Detail"]["G2"].value, "User")


class ProvisioningApprovalTests(OrgTestCase):
    """Access requests: line manager first, then the market data team; e-mails at each step."""
    def setUp(self):
        super().setUp()
        from .models import ProvisioningRequest
        self.PR = ProvisioningRequest
        self.team = make_user("tina", "tina@example.com", "pw-123456789", role="editor")
        self.boss = make_user("boss", "boss@example.com", "pw-123456789", role="viewer")
        self.emp = make_user("emp", "emp@example.com", "pw-123456789", role="requester")
        self.loner = make_user("loner", "loner@example.com", "pw-123456789", role="requester")
        p = UserProfile.all_objects.get(user=self.emp)
        p.manager = self.boss
        p.save()
        self.rival_team = make_user("rt", "rt@example.com", "pw-123456789", role="admin", org=self.other_org)
        self.vendor = Vendor.objects.create(name="Bloomberg")
        self.svc = Service.objects.create(vendor=self.vendor, name="Terminal", list_price=Decimal("24000"), default_currency="EUR")

    def ask(self, user, svc=None):
        self.client.force_login(user)
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("portal:provisioning_request_create", args=[(svc or self.svc).pk]), {"reason": "Trading"})
        return self.PR.objects.filter(requester=user).latest("id")

    def decide(self, user, pr, decision="approve", note=""):
        self.client.force_login(user)
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(reverse("portal:provisioning_approvals_decide_bulk"),
                                    {"ids": [pr.pk], "decision": decision, "decision_note": note})

    def test_request_goes_to_line_manager_first_and_mails_him(self):
        pr = self.ask(self.emp)
        self.assertEqual(pr.stage, self.PR.STAGE_MANAGER)
        self.assertEqual(pr.manager_approver, self.boss)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["boss@example.com"])
        self.assertIn("Terminal", mail.outbox[0].subject)

    def test_manager_approval_forwards_to_team(self):
        pr = self.ask(self.emp)
        mail.outbox.clear()
        self.decide(self.boss, pr)  # boss is only a Viewer: approving as line manager must still work
        pr.refresh_from_db()
        self.assertEqual(pr.status, self.PR.STATUS_PENDING)
        self.assertEqual(pr.stage, self.PR.STAGE_TEAM)
        self.assertEqual(pr.manager_decided_by, self.boss)
        self.assertFalse(ServiceAssignment.objects.filter(user=self.emp).exists())
        self.assertEqual(mail.outbox[0].to, ["tina@example.com"])  # team only, not the other client
        self.assertIn("Approved by line manager", mail.outbox[0].body)

    def test_team_grants_access_and_mails_requester(self):
        pr = self.ask(self.emp)
        self.decide(self.boss, pr)
        mail.outbox.clear()
        self.decide(self.team, pr, note="Enjoy")
        pr.refresh_from_db()
        self.assertEqual(pr.status, self.PR.STATUS_APPROVED)
        self.assertTrue(ServiceAssignment.objects.filter(user=self.emp, service=self.svc).exists())
        self.assertEqual(mail.outbox[0].to, ["emp@example.com"])
        self.assertIn("approved", mail.outbox[0].subject.lower())

    def test_manager_rejection_is_final(self):
        pr = self.ask(self.emp)
        mail.outbox.clear()
        self.decide(self.boss, pr, "reject", "Not needed")
        pr.refresh_from_db()
        self.assertEqual(pr.status, self.PR.STATUS_REJECTED)
        self.assertEqual(mail.outbox[0].to, ["emp@example.com"])
        self.assertIn("Not needed", mail.outbox[0].body)

    def test_manager_cannot_decide_at_team_step_or_for_others(self):
        pr = self.ask(self.emp)
        self.decide(self.boss, pr)
        self.decide(self.boss, pr)  # second click: now with the team
        pr.refresh_from_db()
        self.assertEqual(pr.status, self.PR.STATUS_PENDING)
        other = self.ask(self.loner)
        self.decide(self.boss, other)
        other.refresh_from_db()
        self.assertEqual(other.status, self.PR.STATUS_PENDING)

    def test_requester_cannot_approve_own_request(self):
        pr = self.ask(self.emp)
        self.decide(self.emp, pr)
        pr.refresh_from_db()
        self.assertEqual(pr.status, self.PR.STATUS_PENDING)
        self.assertEqual(pr.stage, self.PR.STAGE_MANAGER)

    def test_no_manager_goes_straight_to_team(self):
        pr = self.ask(self.loner)
        self.assertEqual(pr.stage, self.PR.STAGE_TEAM)
        self.assertEqual(mail.outbox[-1].to, ["tina@example.com"])

    def test_team_mailbox_and_switch_off(self):
        self.org.manager_approval = False
        self.org.approvals_email = "marketdata@example.com"
        self.org.save()
        pr = self.ask(self.emp)
        self.assertEqual(pr.stage, self.PR.STAGE_TEAM)
        self.assertEqual(mail.outbox[-1].to, ["marketdata@example.com"])

    def test_manager_requesting_for_team_member_counts_as_approval(self):
        self.client.force_login(self.boss)
        self.client.post(reverse("portal:provisioning_acting_set"), {"user_id": self.emp.pk})
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(reverse("portal:provisioning_request_create", args=[self.svc.pk]), {"reason": "Desk move"})
        pr = self.PR.objects.get(requester=self.emp)
        self.assertEqual(pr.stage, self.PR.STAGE_TEAM)
        self.assertEqual(pr.manager_decided_by, self.boss)

    def test_team_can_decide_request_still_with_manager(self):
        pr = self.ask(self.emp)
        self.decide(self.team, pr)
        pr.refresh_from_db()
        self.assertEqual(pr.status, self.PR.STATUS_APPROVED)

    def test_approvals_page_and_menu(self):
        pr = self.ask(self.emp)
        self.client.force_login(self.boss)
        r = self.client.get(reverse("portal:provisioning_approvals"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Your approval")
        self.assertContains(r, "24,000")
        self.client.force_login(self.loner)
        r = self.client.get(reverse("portal:provisioning_hub"))
        self.assertNotContains(r, reverse("portal:provisioning_approvals"))
        r = self.client.get(reverse("portal:provisioning_approvals"))
        self.assertEqual(r.status_code, 302)
        self.client.force_login(self.rival_team)
        r = self.client.get(reverse("portal:provisioning_approvals"))
        self.assertNotContains(r, "Terminal")
        self.decide(self.rival_team, pr)
        pr.refresh_from_db()
        self.assertEqual(pr.status, self.PR.STATUS_PENDING)

    def test_requests_page_shows_step(self):
        self.ask(self.emp)
        r = self.client.get(reverse("portal:provisioning_my_requests"))
        self.assertContains(r, "With line manager")

    def test_catalog_follows_services_automatically(self):
        """New services, price changes and closures show up in the catalog with no extra step."""
        new = Service.objects.create(vendor=self.vendor, name="B-PIPE", list_price=Decimal("1234"), default_currency="EUR")
        self.client.force_login(self.loner)
        r = self.client.get(reverse("portal:provisioning_catalog"))
        self.assertContains(r, "B-PIPE")
        self.assertContains(r, "1,234")
        new.list_price = Decimal("2500")
        new.save()
        self.assertContains(self.client.get(reverse("portal:provisioning_catalog")), "2,500")
        new.is_active = False
        new.save()
        self.assertNotContains(self.client.get(reverse("portal:provisioning_catalog")), "B-PIPE")
        self.vendor.is_active = False
        self.vendor.save()
        self.assertNotContains(self.client.get(reverse("portal:provisioning_catalog")), "Terminal")
        with use_organization(self.other_org):
            Service.objects.create(vendor=Vendor.objects.create(name="Rival Vendor"), name="Rival Feed")
        self.assertNotContains(self.client.get(reverse("portal:provisioning_catalog")), "Rival Feed")


@override_settings(FX_RATES_TO_EUR={"EUR": "1", "USD": "0.5"})
class ReportsTests(OrgTestCase):
    """Reports in EUR, Excel/CSV exports, and department heads limited to their departments."""
    def setUp(self):
        super().setUp()
        from .models import CostCenter
        self.gas = CostCenter.objects.create(code="CC-GAS", name="Gas Trading")
        self.metal = CostCenter.objects.create(code="CC-MET", name="Metal Trading")
        self.team = make_user("tina", password="pw-123456789", role="editor")
        self.gus = make_user("gus", password="pw-123456789", role="requester", first_name="Gus", last_name="Gasman")
        self.mel = make_user("mel", password="pw-123456789", role="requester", first_name="Mel", last_name="Metals")
        self.head = make_user("hgas", password="pw-123456789", role="head")
        for u, cc in ((self.gus, self.gas), (self.mel, self.metal)):
            p = UserProfile.all_objects.get(user=u)
            p.cost_center = cc
            p.save()
        UserProfile.all_objects.get(user=self.head).report_departments.set([self.gas])
        self.vendor = Vendor.objects.create(name="Bloomberg")
        self.term = Service.objects.create(vendor=self.vendor, name="Terminal", category=Service.TERMINAL,
                                           list_price=Decimal("20000"), default_currency="USD")
        self.feed = Service.objects.create(vendor=Vendor.objects.create(name="ICE"), name="Metals Feed",
                                           category=Service.TERMINAL, list_price=Decimal("8000"), default_currency="EUR")
        ServiceAssignment.objects.create(user=self.gus, service=self.term)
        ServiceAssignment.objects.create(user=self.mel, service=self.term)
        ServiceAssignment.objects.create(user=self.mel, service=self.feed)
        self.gas_contract = Contract.objects.create(vendor=self.vendor, contract_name="Gas BBG", owner=self.team,
                                                    owning_cost_center=self.gas, annual_value=Decimal("40000"), currency="USD",
                                                    end_date=date.today() + timedelta(days=200), notice_period_days=90)
        self.metal_contract = Contract.objects.create(vendor=self.feed.vendor, contract_name="Metal ICE", owner=self.team,
                                                      owning_cost_center=self.metal, annual_value=Decimal("8000"), currency="EUR",
                                                      end_date=date.today() + timedelta(days=100))
        self.metal_contract.related_services.add(self.feed)

    def get(self, user, view, **params):
        self.client.force_login(user)
        return self.client.get(reverse("portal:reports"), {"view": view, **params})

    def test_every_report_renders_and_exports(self):
        for view in ("users_cost", "services_catalog", "contracts_renewals", "vendor_spend_year", "licence_usage", "builder"):
            self.assertEqual(self.get(self.team, view).status_code, 200, view)
            r = self.get(self.team, view, export="xlsx")
            self.assertEqual(r.status_code, 200, view)
            self.assertIn("spreadsheetml", r["Content-Type"], view)
            r = self.get(self.team, view, export="csv")
            self.assertIn("text/csv", r["Content-Type"], view)
        self.assertEqual(self.get(self.team, "user_activity_timeline").context["active_view"], "licence_usage")

    def test_costs_are_in_eur(self):
        r = self.get(self.team, "users_cost")
        rows = {row["username"]: row for row in r.context["report"].rows}
        self.assertEqual(rows["gus"]["cost"], Decimal("10000"))          # 20,000 USD × 0.5
        self.assertEqual(rows["mel"]["cost"], Decimal("18000"))          # 10,000 + 8,000 EUR
        self.assertEqual(r.context["report"].totals["cost"], Decimal("28000"))

    def test_renewals_show_notice_deadline(self):
        r = self.get(self.team, "contracts_renewals")
        row = next(x for x in r.context["report"].rows if x["contract"] == "Gas BBG")
        self.assertEqual(row["notice"], self.gas_contract.end_date - timedelta(days=90))
        self.assertEqual(row["value"], Decimal("20000"))

    def test_head_sees_only_own_department(self):
        r = self.get(self.head, "users_cost")
        self.assertEqual([x["username"] for x in r.context["report"].rows], ["gus"])
        self.assertContains(r, "CC-GAS Gas Trading")
        r = self.get(self.head, "services_catalog")
        self.assertEqual([x["service"] for x in r.context["report"].rows], ["Terminal"])
        self.assertEqual(r.context["report"].rows[0]["users"], 1)
        r = self.get(self.head, "contracts_renewals")
        self.assertEqual([x["contract"] for x in r.context["report"].rows], ["Gas BBG"])
        r = self.get(self.head, "builder", dataset="user_access", export="csv")
        body = r.content.decode()
        self.assertIn("gus", body)
        self.assertNotIn("mel", body)
        r = self.get(self.head, "users_cost", export="xlsx")
        self.assertEqual(r.status_code, 200)

    def test_head_cannot_open_rest_of_portal(self):
        self.client.force_login(self.head)
        for name in ("contracts", "invoices", "users", "chargeback"):
            r = self.client.get(reverse(f"portal:{name}"))
            self.assertEqual(r.status_code, 302, name)
            self.assertEqual(r["Location"], reverse("portal:reports"))
        self.assertEqual(self.client.get(reverse("portal:provisioning_hub")).status_code, 200)
        self.client.post(reverse("portal:vendors"), {"name": "Sneaky", "vendor_type": "market_data"})
        self.assertFalse(Vendor.all_objects.filter(name="Sneaky").exists())

    def test_head_without_departments_sees_nothing(self):
        UserProfile.all_objects.get(user=self.head).report_departments.clear()
        r = self.get(self.head, "users_cost")
        self.assertEqual(r.context["report"].rows, [])
        self.assertContains(r, "No departments are assigned")

    def test_admin_sets_departments_on_users_page(self):
        boss = make_user("boss", password="pw-123456789", role="admin")
        self.client.force_login(boss)
        self.client.post(reverse("portal:users"), {
            "selected": self.head.pk, "username": "hgas", "role": "head", "is_active": "1",
            "departments_submitted": "1", "report_departments": [self.gas.pk, self.metal.pk],
        })
        self.assertEqual(UserProfile.all_objects.get(user=self.head).report_departments.count(), 2)


class BroaderMarketTests(TestCase):
    def test_microsoft_365_usage_export_is_recognised(self):
        from . import usage
        data = ("User Principal Name,Display Name,Last Activity Date,Assigned Products\n"
                "ana@example.com,Ana Petrova,2026-11-02,Microsoft 365 E3\n"
                "ivan@example.com,Ivan Ivanov,,Microsoft 365 E3\n").encode()
        rows, mapping = usage.parse_report(data, "m365.csv")
        self.assertEqual(set(mapping.values()), {"email", "name", "last_active", "product"})
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0].email, "ana@example.com")
        self.assertEqual(str(rows[0].last_active), "2026-11-02")
        self.assertEqual(rows[0].product, "Microsoft 365 E3")
        self.assertIsNone(rows[1].last_active)

    def test_software_and_mobile_count_as_per_user_licences(self):
        from .models import Service
        from .reconcile import PER_USER_CATEGORIES
        cats = dict(Service.CATEGORY_CHOICES)
        for c in ("software_license", "mobile", "subscription", "cloud"):
            self.assertIn(c, cats)
        self.assertTrue({"software_license", "mobile"} <= PER_USER_CATEGORIES)
        self.assertNotIn("subscription", PER_USER_CATEGORIES)


class SalesReadinessTests(OrgTestCase):
    """Settings that let one platform serve trading firms and every other kind of client."""

    def setUp(self):
        super().setUp()
        self.admin = make_user("ada", "ada@example.com", "pw-123456789", role="admin")
        self.client.force_login(self.admin)

    def test_exchange_declarations_can_be_switched_off(self):
        url = reverse("portal:exchange_declarations")
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertContains(self.client.get(reverse("portal:dashboard")), url)
        self.org.trading_features = False
        self.org.save()
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.get(reverse("portal:exchange_entitlements")).status_code, 404)
        self.assertNotContains(self.client.get(reverse("portal:dashboard")), url)

    def test_approving_team_name_is_shown(self):
        from .models import ProvisioningRequest
        self.org.approvals_team_name = "IT team"
        self.org.save()
        vendor = Vendor.objects.create(name="Microsoft")
        svc = Service.objects.create(vendor=vendor, name="Microsoft 365 E3", category="software_license")
        req = ProvisioningRequest.objects.create(requester=self.admin, service=svc, stage="team")
        self.assertEqual(req.waiting_for, "IT team")

    def test_add_demo_licences_runs_once(self):
        from django.core.management import call_command
        demo = Organization.objects.create(name="DataNaut Demo", slug="demo")
        make_user("demo", "demo@example.com", "pw-123456789", role="admin", org=demo)
        make_user("ivan", "ivan@example.com", "pw-123456789", role="requester", org=demo)
        make_user("mira", "mira@example.com", "pw-123456789", role="requester", org=demo)
        call_command("add_demo_licences", stdout=io.StringIO())
        call_command("add_demo_licences", stdout=io.StringIO())
        self.assertEqual(Vendor.all_objects.filter(organization=demo, name="Microsoft").count(), 1)
        self.assertEqual(Vendor.all_objects.filter(organization=demo).count(), 5)
        self.assertFalse(Vendor.all_objects.filter(organization=self.org, name="Microsoft").exists())
        from . import usage as usage_mod
        from .tenancy import use_organization
        with use_organization(demo):
            review = usage_mod.licence_review(organization=demo)
        self.assertGreater(review["unused_cost"], 0)


class SecurityHardeningTests(Fixture):
    """Encryption at rest, backups, sign-in history, idle time-out, uploads, headers, offboarding."""

    def setUp(self):
        super().setUp()
        import tempfile
        from django.core.cache import cache
        cache.clear()
        self.tmp = tempfile.mkdtemp()
        self._media = override_settings(MEDIA_ROOT=self.tmp, BACKUP_DIR=self.tmp + "/backups")
        self._media.enable()

    def tearDown(self):
        import shutil
        self._media.disable()
        shutil.rmtree(self.tmp, ignore_errors=True)
        super().tearDown()

    def _attach(self, content=b"%PDF-1.4 secret terms"):
        from django.core.files.base import ContentFile
        self.contract.file.save("msa.pdf", ContentFile(content), save=True)

    def test_uploaded_files_are_encrypted_on_disk_and_open_in_clear(self):
        import pathlib
        self._attach()
        on_disk = (pathlib.Path(self.tmp) / self.contract.file.name).read_bytes()
        self.assertNotIn(b"secret terms", on_disk)
        self.assertTrue(on_disk.startswith(b"gAAAAA"))
        with self.contract.file.open("rb") as fh:
            self.assertEqual(fh.read(), b"%PDF-1.4 secret terms")

    def test_existing_plain_files_still_open_and_get_encrypted(self):
        import pathlib
        self._attach()
        path = pathlib.Path(self.tmp) / self.contract.file.name
        path.write_bytes(b"%PDF-1.4 old plain file")
        with self.contract.file.open("rb") as fh:
            self.assertEqual(fh.read(), b"%PDF-1.4 old plain file")
        call_command("encrypt_files", stdout=StringIO())
        self.assertTrue(path.read_bytes().startswith(b"gAAAAA"))
        with self.contract.file.open("rb") as fh:
            self.assertEqual(fh.read(), b"%PDF-1.4 old plain file")

    def test_backup_is_encrypted_and_restores_files(self):
        import pathlib
        self._attach()
        call_command("backup_data", "--no-offsite", stdout=StringIO())
        backups = list((pathlib.Path(self.tmp) / "backups").glob("datanaut-backup-*.dnb"))
        self.assertEqual(len(backups), 1)
        blob = backups[0].read_bytes()
        self.assertNotIn(b"Bloomberg", blob)
        out = pathlib.Path(self.tmp) / "check"
        call_command("restore_backup", str(backups[0]), "--extract-to", str(out), stdout=StringIO())
        self.assertEqual((out / "media" / self.contract.file.name).read_bytes(), b"%PDF-1.4 secret terms")
        import gzip
        self.assertIn(b"Bloomberg MSA", gzip.decompress((out / "data.json.gz").read_bytes()))

    def test_sign_in_history_records_success_and_failure(self):
        from .models import LoginEvent
        url = reverse("portal_login")
        self.client.post(url, {"username": "owner", "password": "wrong"})
        self.client.post(url, {"username": "owner", "password": "pw-123456789"})
        kinds = list(LoginEvent.objects.order_by("occurred_at").values_list("kind", "username", "organization"))
        self.assertEqual(kinds, [("failed", "owner", self.org.pk), ("success", "owner", self.org.pk)])
        r = self.client.get(reverse("portal:security"))
        self.assertContains(r, "Your recent sign-ins")
        self.assertContains(r, "Failed sign-in")

    def test_idle_timeout_signs_out(self):
        import time
        from .models import LoginEvent
        self.org.idle_timeout_minutes = 15
        self.org.save()
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("portal:contracts")).status_code, 200)
        session = self.client.session
        session["dn_last_seen"] = int(time.time()) - 16 * 60
        session.save()
        r = self.client.get(reverse("portal:contracts"))
        self.assertEqual(r.status_code, 302)
        self.assertIn(reverse("portal_login"), r["Location"])
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertTrue(LoginEvent.objects.filter(kind="timeout", user=self.owner).exists())

    def test_upload_content_must_match_extension(self):
        from django import forms as djforms
        from django.core.files.uploadedfile import SimpleUploadedFile
        from .forms import validate_upload
        validate_upload(SimpleUploadedFile("a.pdf", b"%PDF-1.7 ok"))
        validate_upload(SimpleUploadedFile("a.csv", "Име;Сума\nИван;10\n".encode()))
        for name, content in (("fake.pdf", b"MZ\x90\x00 exe"), ("page.csv", b"<html><script>x</script>"),
                              ("x.xlsx", b"%PDF-1.4"), ("bin.txt", b"ab\x00\x01cd")):
            with self.assertRaises(djforms.ValidationError, msg=name):
                validate_upload(SimpleUploadedFile(name, content))

    def test_security_headers(self):
        r = self.client.get(reverse("portal_login"))
        csp = r["Content-Security-Policy"]
        self.assertIn("default-src 'self'", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertNotIn("googleapis", csp)
        self.assertIn("camera=()", r["Permissions-Policy"])
        self.assertNotIn("fonts.googleapis.com", r.content.decode())
        self.assertNotIn("cdn.jsdelivr.net", r.content.decode())

    def test_offboard_exports_then_deletes_only_that_client(self):
        import pathlib
        import zipfile
        self._attach()
        with use_organization(self.other_org):
            Vendor.objects.create(name="Rival vendor")
        out = pathlib.Path(self.tmp) / "export"
        call_command("offboard_organization", "acme", "--export", str(out), "--delete", "--confirm", "acme",
                     stdout=StringIO())
        zf = zipfile.ZipFile(next(out.glob("acme-export-*.zip")))
        self.assertIn(f"files/{self.contract.file.name}", zf.namelist())
        self.assertEqual(zf.read(f"files/{self.contract.file.name}"), b"%PDF-1.4 secret terms")
        self.assertNotIn("password", zf.read("users.json").decode())
        self.assertFalse(Organization.objects.filter(slug="acme").exists())
        self.assertFalse(Contract.all_objects.filter(contract_name="Bloomberg MSA").exists())
        self.assertFalse(User.objects.filter(username="owner").exists())
        self.assertTrue(Vendor.all_objects.filter(name="Rival vendor").exists())
