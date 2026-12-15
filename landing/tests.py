from django.test import TestCase
from django.urls import reverse
from django.utils import translation


class LandingPagesTests(TestCase):
    def test_home_and_industries_render_in_english_and_bulgarian(self):
        for lang, phrase in (("en", "Every company pays for licences"),
                             ("bg", "Всяка компания плаща за лицензи")):
            with translation.override(lang):
                home = self.client.get(reverse("home"))
                page = self.client.get(reverse("industries"))
            self.assertEqual(home.status_code, 200)
            self.assertEqual(page.status_code, 200)
            self.assertContains(page, phrase)
            for anchor in ("energy", "finance", "it", "industry", "services", "education"):
                self.assertContains(page, f'id="{anchor}"')
                self.assertContains(home, f'#{anchor}"')


class SavingsCalculatorTests(TestCase):
    INPUT = {"company": "Test AD", "employees": 250, "method": "spreadsheet",
             "spend_software": 180000, "spend_data": 60000, "spend_mobile": 45000, "spend_subscriptions": 40000}

    def test_model(self):
        from . import roi
        est = roi.estimate(self.INPUT)
        # unused 27000+7200+3600+4000, duplicates 4% of 280000, overbilling 2% of 325000
        self.assertAlmostEqual(est.exposure, 41800 + 11200 + 6500)
        self.assertAlmostEqual(est.target, est.exposure * 0.7)
        self.assertEqual(roi.estimate({**self.INPUT, "method": "bogus"}).method, "spreadsheet")
        self.assertEqual(roi.estimate({"spend_software": "-5"}).total_spend, 0)

    def test_page_and_exports_in_bulgarian(self):
        import io
        import json
        import openpyxl
        with translation.override("bg"):
            page = self.client.get(reverse("roi_calculator"))
            xlsx = self.client.post(reverse("export_report_xlsx"), json.dumps(self.INPUT), content_type="application/json")
            pdf = self.client.post(reverse("export_report_pdf"), json.dumps(self.INPUT), content_type="application/json")
            bad = self.client.post(reverse("export_report_pdf"), "not json", content_type="application/json")
        self.assertContains(page, "Колко от разходите ви за лицензи могат да се върнат?")
        self.assertEqual(xlsx.status_code, 200)
        ws = openpyxl.load_workbook(io.BytesIO(xlsx.content)).active
        values = [c for row in ws.iter_rows(values_only=True) for c in row if c is not None]
        self.assertIn("Очаквана годишна загуба", values)
        self.assertIn(59500, values)
        self.assertTrue(pdf.content.startswith(b"%PDF"))
        self.assertEqual(bad.status_code, 200)


class LegalAndConsentTests(TestCase):
    def test_legal_pages_render_and_are_linked_from_footer(self):
        for lang, phrase in (("en", "Privacy policy"), ("bg", "Политика за поверителност")):
            with translation.override(lang):
                for name in ("privacy", "terms", "dpa"):
                    self.assertEqual(self.client.get(reverse(name)).status_code, 200)
                home = self.client.get(reverse("home"))
            self.assertContains(home, phrase)
            self.assertNotContains(home, 'href="%s"' % reverse("for_investors"))

    def test_contact_requires_consent(self):
        from .models import ContactRequest
        url = reverse("contact")
        post = {"name": "Ivan", "company": "Test AD", "email": "ivan@test.bg", "persona": "cfo"}
        self.client.post(url, post)
        self.assertEqual(ContactRequest.objects.count(), 0)
        self.client.post(url, {**post, "consent": "on"})
        lead = ContactRequest.objects.get()
        self.assertIsNotNone(lead.consent_at)
        self.assertTrue(lead.consent_version.startswith("privacy-"))
        self.assertFalse(lead.marketing_opt_in)
        self.client.post(url, {**post, "consent": "on", "marketing": "on", "email": "maria@test.bg"})
        self.assertTrue(ContactRequest.objects.get(email="maria@test.bg").marketing_opt_in)


class SecurityPageTests(TestCase):
    def test_security_page_and_security_txt(self):
        for lang, phrase in (("en", "Sign-in and access"), ("bg", "Вход и достъп")):
            with translation.override(lang):
                url = reverse("security_overview")
                r = self.client.get(url)
                home = self.client.get(reverse("home"))
            self.assertContains(r, phrase)
            self.assertContains(home, url)
        r = self.client.get("/.well-known/security.txt")
        self.assertEqual(r.status_code, 200)
        self.assertIn("Contact: mailto:", r.content.decode())
        self.assertIn("Expires: ", r.content.decode())
