from unittest import mock

from django.test import SimpleTestCase, override_settings

from nexus_auth import client as legacy
from nexus_universal import client

ENDPOINT_PATHS = {
    "register": "customers/register", "login": "auth/verify", "validate_license": "licenses/validate",
    "device_authorize": "devices/authorize", "session_introspect": "sessions/introspect", "logout": "sessions/logout",
}


def captured_url(name, base):
    seen = {}

    class R:
        def read(self): return b'{"ok":true,"data":{}}'
        def __enter__(self): return self
        def __exit__(self, *a): pass

    def fake_open(self, req, timeout=None):
        seen["u"] = req.full_url
        return R()
    with override_settings(NEXUS_UNIVERSAL_ENABLED=True, NEXUS_UNIVERSAL_CLIENT_ID="i", NEXUS_UNIVERSAL_CLIENT_SECRET="s",
                           NEXUS_UNIVERSAL_PROJECT_CODE="GSTR001", NEXUS_UNIVERSAL_BASE_URL=base), \
            mock.patch("urllib.request.OpenerDirector.open", fake_open):
        client.call(name, {})
    return seen["u"]


class UniversalUrlTests(SimpleTestCase):
    def test_public_api_url_has_no_project_prefixes_or_duplicate_segments(self):
        for base in ("https://saiinfosysmdu.in/api/integrations/v1/", "https://saiinfosysmdu.in/api/integrations/v1"):
            for name, path in ENDPOINT_PATHS.items():
                url = captured_url(name, base)
                self.assertEqual(url, "https://saiinfosysmdu.in/api/integrations/v1/" + path)
                self.assertNotIn("/nexus/", url)
                self.assertNotIn("/gstr2tally/", url)
                self.assertNotIn("//", url.split("://", 1)[1])

    def test_register_url_is_exact(self):
        self.assertEqual(captured_url("register", "https://saiinfosysmdu.in/api/integrations/v1/"),
                         "https://saiinfosysmdu.in/api/integrations/v1/customers/register")

    @override_settings(NEXUS_BASE_URL="https://saiinfosysmdu.in/nexus/", NEXUS_PRODUCT_ID="gstr2tally")
    def test_legacy_url_composition_unchanged_and_separate(self):
        self.assertEqual(legacy.endpoint_url("register"), "https://saiinfosysmdu.in/nexus/api/v1/tally-sl/gstr2tally/register/")
        self.assertEqual(legacy.endpoint_url("/auth/login/"), "https://saiinfosysmdu.in/nexus/api/v1/tally-sl/gstr2tally/auth/login/")
