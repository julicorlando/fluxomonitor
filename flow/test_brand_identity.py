import hashlib
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

from django.contrib.auth.models import User
from django.contrib.staticfiles import finders
from django.test import TestCase
from django.utils import timezone
from PIL import Image

from .models import PublicLink


class ShoppingCarpinaBrandTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser("brand-admin", password="test-pass-123")

    def assert_brand(self, response):
        self.assertContains(response, "gesti/brand/shopping_carpina.png")
        self.assertContains(response, 'alt="Shopping Carpina"')

    def test_login_and_internal_modules_use_brand(self):
        response = self.client.get("/login/")
        self.assert_brand(response)
        self.assertContains(response, "gesti/brand.css")
        self.assertContains(response, "csrfmiddlewaretoken")
        self.client.force_login(self.admin)
        for path in ("/", "/reports/", "/support/", "/netcontrol/"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assert_brand(response)
                self.assertContains(response, "gesti/brand.css")
                self.assertContains(response, "data-theme-toggle")
        response = self.client.get("/admin/")
        self.assert_brand(response)
        self.assertContains(response, "gesti/admin-brand.css")

    def test_public_report_keeps_own_header_and_no_admin_navigation(self):
        today = timezone.localdate()
        PublicLink.objects.create(
            label="Consulta de teste", digest=hashlib.sha256(b"brand-test").hexdigest(),
            start=today, end=today, expires_at=timezone.now() + timedelta(minutes=5),
            actor="brand-admin",
        )
        response = self.client.get("/public/brand-test/")
        self.assert_brand(response)
        self.assertContains(response, "gesti/brand.css")
        self.assertNotContains(response, 'id="main-menu"')

    def test_pwa_assets_and_theme_are_available(self):
        response = self.client.get("/manifest.webmanifest")
        self.assertEqual(response.status_code, 200)
        manifest = response.json()
        self.assertEqual(manifest["theme_color"], "#141f39")
        for icon in manifest["icons"]:
            path = urlsplit(icon["src"]).path.removeprefix("/static/")
            source = finders.find(path)
            self.assertTrue(source, path)
            if icon["type"] == "image/png":
                with Image.open(source) as image:
                    self.assertEqual(image.size, tuple(map(int, icon["sizes"].split("x"))))
            else:
                self.assertIn("#007879", Path(source).read_text())
        self.assertTrue(finders.find("gesti/brand.css"))
        self.assertTrue(finders.find("gesti/brand/shopping_carpina.png"))
        self.assertContains(self.client.get("/sw.js"), "Shopping Carpina")
