from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from nexus_universal import client

ON = dict(NEXUS_UNIVERSAL_ENABLED=True, NEXUS_UNIVERSAL_CLIENT_ID="id",
          NEXUS_UNIVERSAL_CLIENT_SECRET="sec", NEXUS_UNIVERSAL_PROJECT_CODE="P")


class UniversalTests(TestCase):
    def setUp(self):
        cache.clear()
        self.c = APIClient()

    @override_settings(NEXUS_UNIVERSAL_ENABLED=False)  # hermetic: a developer .env may enable it
    def test_disabled_by_default_404(self):
        self.assertEqual(self.c.post("/api/nexus-universal/login/", {"user_id": "9", "password": "p"}, format="json").status_code, 404)

    @override_settings(**ON)
    def test_headers_and_passthrough(self):
        seen = {}

        class R:
            def read(self): return b'{"ok":true,"data":{"authorized":true}}'
            def __enter__(self): return self
            def __exit__(self, *a): pass

        def fake_open(self, req, timeout=None):
            seen["h"] = dict(req.header_items()); seen["u"] = req.full_url; seen["b"] = req.data
            return R()
        with mock.patch("urllib.request.OpenerDirector.open", fake_open):
            r = self.c.post("/api/nexus-universal/login/", {"user_id": "9", "password": "Pa$$wOrd"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(seen["u"].endswith("/v1/auth/verify"))
        self.assertEqual(seen["h"]["X-client-secret"], "sec")
        self.assertIn(b"Pa$$wOrd", seen["b"])

    @override_settings(**ON)
    def test_denied_login_no_fallback(self):
        with mock.patch("nexus_universal.client.call", side_effect=client.UniversalError(401, "denied", "no")):
            self.assertEqual(self.c.post("/api/nexus-universal/login/", {"user_id": "9", "password": "p"}, format="json").status_code, 401)

    @override_settings(**ON)
    def test_network_failure(self):
        with mock.patch("nexus_universal.client.call", side_effect=client.UniversalError(502, "unreachable", "x")):
            self.assertEqual(self.c.post("/api/nexus-universal/register/", {"external_customer_id": "G1", "customer_name": "Kumar", "email": "a@b.co", "contact_number": "9876543210"}, format="json").status_code, 502)

    def test_test_connection_requires_staff(self):
        self.assertIn(self.c.get("/api/nexus-universal/test-connection/").status_code, (401, 403))

    @override_settings(NEXUS_UNIVERSAL_ENABLED=True)
    def test_not_configured_not_verified(self):
        from django.contrib.auth import get_user_model
        u = get_user_model().objects.create_user("a", password="p", is_staff=True)
        self.c.force_authenticate(u)
        self.assertFalse(self.c.get("/api/nexus-universal/test-connection/").json()["integration_verified"])
