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


class RoiModelParityTests(TestCase):
    """The browser model (landing/static/landing/roi-model.js) must give the same numbers as roi.py."""

    INPUTS = [
        {"company": "Example AD", "employees": 250, "method": "spreadsheet",
         "spend_software": 180000, "spend_data": 60000, "spend_mobile": 45000, "spend_subscriptions": 40000},
        {"company": "", "employees": "1 200", "method": "none",
         "spend_software": "2,500,000", "spend_data": "750 000", "spend_mobile": 0, "spend_subscriptions": "310000"},
        {"company": "Tool user", "employees": 0, "method": "tool",
         "spend_software": 12345.5, "spend_data": 2.5, "spend_mobile": 999999, "spend_subscriptions": 1},
        {"employees": "abc", "method": "unknown",
         "spend_software": -500, "spend_data": "", "spend_mobile": None, "spend_subscriptions": "1e5"},
        {"company": "Huge", "employees": 999999999, "method": "none",
         "spend_software": 500000000, "spend_data": "100000001", "spend_mobile": 3.5, "spend_subscriptions": 7},
    ]

    def test_javascript_matches_python(self):
        import json
        import shutil
        import subprocess
        from pathlib import Path

        from django.conf import settings

        from . import roi

        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is not installed")
        model = Path(settings.BASE_DIR) / "landing" / "static" / "landing" / "roi-model.js"
        script = (
            "const m = require(process.argv[1]);"
            "const inputs = JSON.parse(process.argv[2]);"
            "process.stdout.write(JSON.stringify({"
            " results: inputs.map((d) => m.estimate(d, 'Your company')),"
            " constants: {categories: m.CATEGORIES, dup: m.DUPLICATE_RATE, over: m.OVERBILLING_RATE,"
            "  factors: m.METHOD_FACTOR, scenarios: m.SCENARIOS, max_spend: m.MAX_SPEND, max_emp: m.MAX_EMPLOYEES}}));"
        )
        out = subprocess.run([node, "-e", script, str(model), json.dumps(self.INPUTS)],
                             capture_output=True, text=True, check=True, timeout=30)
        data = json.loads(out.stdout)

        c = data["constants"]
        self.assertEqual([list(x) for x in roi.CATEGORIES], c["categories"])
        self.assertEqual(roi.DUPLICATE_RATE, c["dup"])
        self.assertEqual(roi.OVERBILLING_RATE, c["over"])
        self.assertEqual(roi.METHOD_FACTOR, c["factors"])
        self.assertEqual([list(x) for x in roi.SCENARIOS], c["scenarios"])
        self.assertEqual((roi.MAX_SPEND, roi.MAX_EMPLOYEES), (c["max_spend"], c["max_emp"]))

        with translation.override("en"):
            for given, js in zip(self.INPUTS, data["results"]):
                py = roi.estimate(given)
                with self.subTest(given=given):
                    self.assertEqual(js["company"], py.company)
                    self.assertEqual(js["employees"], py.employees)
                    self.assertEqual(js["method"], py.method)
                    self.assertEqual(js["spend"], py.spend)
                    self.assertEqual(js["total_spend"], py.total_spend)
                    for k, v in py.unused.items():
                        self.assertAlmostEqual(js["unused"][k], v, places=6)
                    for name in ("duplicates", "overbilling", "exposure", "target", "share", "per_employee"):
                        self.assertAlmostEqual(js[name], getattr(py, name), places=6, msg=name)
                    for k, v in py.scenarios.items():
                        self.assertAlmostEqual(js["scenarios"][k], v, places=6)


class StaticExportTests(TestCase):
    def test_export_static_writes_the_public_site(self):
        import tempfile
        from pathlib import Path

        from django.core.management import call_command

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "site"
            call_command("export_static", output=str(out), stdout=open("/dev/null", "w"))
            for lang in ("en", "bg", "de"):
                for page in ("", "pricing/", "contact/", "contact/thanks/", "roi-calculator/", "privacy/"):
                    self.assertTrue((out / lang / page / "index.html").is_file(), f"{lang}/{page}")
            self.assertFalse((out / "en" / "portal").exists())
            self.assertFalse((out / "en" / "admin").exists())
            for extra in ("_redirects", "_headers", "404.html", "functions/api/contact.js", ".well-known/security.txt",
                          "static/landing/roi-model.js", "static/vendor/css/fonts.css"):
                self.assertTrue((out / extra).is_file(), extra)

            contact = (out / "bg" / "contact" / "index.html").read_text(encoding="utf-8")
            self.assertIn('action="/api/contact"', contact)
            self.assertIn('name="lang" value="bg"', contact)
            self.assertNotIn("csrfmiddlewaretoken", contact)
            home = (out / "de" / "index.html").read_text(encoding="utf-8")
            self.assertIn(f'href="{settings_portal()}/de/portal/login/"', home)
            self.assertIn('href="/bg/"', home)

            self.assertIn("/          /en/            302", (out / "_redirects").read_text())
            headers = (out / "_headers").read_text()
            for h in ("Strict-Transport-Security", "X-Frame-Options: DENY", "X-Content-Type-Options: nosniff",
                      "Referrer-Policy: strict-origin-when-cross-origin"):
                self.assertIn(h, headers)
            fn = (out / "functions" / "api" / "contact.js").read_text()
            self.assertNotIn("__CONSENT_VERSION__", fn)
            self.assertIn("env.RESEND_API_KEY", fn)
            self.assertNotIn("__CONTACT_", fn)
            self.assertIn("'clients@datanauthq.com'", fn)
            self.assertIn("<support@datanauthq.com>", fn)

    def test_django_site_keeps_server_forms(self):
        with translation.override("en"):
            r = self.client.get(reverse("contact"))
        self.assertContains(r, "csrfmiddlewaretoken")
        self.assertNotContains(r, "/api/contact")


def settings_portal():
    from django.conf import settings
    return settings.PORTAL_BASE_URL
