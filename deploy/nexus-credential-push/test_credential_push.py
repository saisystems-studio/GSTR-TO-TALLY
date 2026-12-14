"""Nexus-side tests for credential_push.py. Copy to D:\\SaiInfosysNexus\\backend\\apps\\integrations\\test_credential_push.py.
All secrets are random test values; nothing leaves the process (urllib is mocked)."""
import io
import json
import secrets
import urllib.error
from unittest import mock

from django.test import TestCase, override_settings

from . import credential_push as cp
from .models import IntegrationProject

KEY = "nexus-test-sync-key-" + "z" * 40
CFG = json.dumps({"GSTR001": {"url": "https://gstr.example.test/api/nexus-universal/credentials/sync/", "key_env": "GSTR001_CREDENTIAL_SYNC_KEY"}})


class _Ok:
    status = 200
    def read(self): return b'{"ok":true,"data":{"accepted":true}}'
    def __enter__(self): return self
    def __exit__(self, *a): pass


@override_settings(INTEGRATION_CREDENTIAL_PUSH=CFG)
@mock.patch.dict("os.environ", {"GSTR001_CREDENTIAL_SYNC_KEY": KEY})
class CredentialPushTests(TestCase):
    def setUp(self):
        self.project = IntegrationProject.objects.filter(code="GSTR001").first() or mock.Mock(code="GSTR001")
        self.secret = "nxs_" + secrets.token_urlsafe(32)

    def _audit(self):
        return mock.patch("apps.integrations.services.audit")

    def test_push_signed_encrypted_and_secret_not_in_body(self):
        seen = {}

        def fake_open(opener, req, timeout=None):
            seen["body"], seen["h"] = req.data, dict(req.header_items())
            return _Ok()
        with mock.patch("urllib.request.OpenerDirector.open", fake_open), self._audit():
            out = cp.push_rotated(self.project, "nxc_0000000000000002", self.secret)
        self.assertTrue(out["pushed"])
        self.assertNotIn(self.secret.encode(), seen["body"])
        self.assertTrue(seen["h"]["X-nexus-signature"].startswith("v1="))
        self.assertNotIn(self.secret, json.dumps(out))

    def test_rejection_is_reported_without_secret_and_not_retried(self):
        calls = []

        def fake_open(opener, req, timeout=None):
            calls.append(1)
            raise urllib.error.HTTPError(req.full_url, 401, "x", {}, io.BytesIO(b'{"ok":false,"error":{"code":"SIGNATURE_INVALID"}}'))
        with mock.patch("urllib.request.OpenerDirector.open", fake_open), self._audit():
            out = cp.push_rotated(self.project, "nxc_0000000000000002", self.secret)
        self.assertEqual((out["pushed"], out["code"], len(calls)), (False, "SIGNATURE_INVALID", 1))
        self.assertNotIn(self.secret, json.dumps(out))

    def test_unreachable_is_retried(self):
        calls = []

        def fake_open(opener, req, timeout=None):
            calls.append(1)
            raise urllib.error.URLError("down")
        with mock.patch("urllib.request.OpenerDirector.open", fake_open), mock.patch("time.sleep"), self._audit():
            out = cp.push_rotated(self.project, "nxc_0000000000000002", self.secret)
        self.assertEqual((out["code"], len(calls)), ("PUSH_UNREACHABLE", 3))

    @override_settings(INTEGRATION_CREDENTIAL_PUSH="")
    def test_not_configured_is_a_no_op(self):
        with mock.patch("urllib.request.OpenerDirector.open") as m, self._audit():
            out = cp.push_rotated(self.project, "nxc_0000000000000002", self.secret)
        self.assertEqual((out["configured"], out["pushed"]), (False, False))
        m.assert_not_called()

    @override_settings(INTEGRATION_CREDENTIAL_PUSH=CFG.replace("https://", "http://"))
    def test_plain_http_receiver_refused(self):
        with mock.patch("urllib.request.OpenerDirector.open") as m, self._audit():
            out = cp.push_rotated(self.project, "nxc_0000000000000002", self.secret)
        self.assertFalse(out["pushed"])
        m.assert_not_called()
