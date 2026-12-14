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
