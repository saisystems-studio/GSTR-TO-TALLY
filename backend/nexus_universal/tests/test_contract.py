import time
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from nexus_universal import client, guard

ON = dict(NEXUS_UNIVERSAL_ENABLED=True, NEXUS_UNIVERSAL_CLIENT_ID="id",
          NEXUS_UNIVERSAL_CLIENT_SECRET="sec", NEXUS_UNIVERSAL_PROJECT_CODE="P")
GUARD = "/api/nexus-universal/session/guard/"


@override_settings(**ON)
class ContractTests(TestCase):
    def setUp(self):
        cache.clear()
        self.c = APIClient()

    BODIES = {
        "register/": {"external_customer_id": "G1", "customer_name": "Kumar", "email": "a@b.co", "contact_number": "9876543210"},
        "login/": {"user_id": "9", "password": "p"},
        "device/authorize/": {"user_id": "9", "password": "p", "device_id": "D"},
        "device/transfer/": {"user_id": "9", "transfer_token": "t", "confirm": False},
    }

    def post(self, path, resp, name):
        with mock.patch("nexus_universal.client.call", side_effect=[resp] if isinstance(resp, Exception) else None,
                        return_value=None if isinstance(resp, Exception) else resp):
            return self.c.post("/api/nexus-universal/" + path, self.BODIES[path], format="json")

    def test_register_trial_no_password_returned(self):
        r = self.post("register/", {"status": "REGISTERED", "license_type": "TRIAL", "license_state": "ACTIVE", "license_issued": True}, "register")
        self.assertEqual(r.json()["license_state"], "ACTIVE")
        self.assertNotIn("password", r.json())

    def test_duplicate_registration(self):
        r = self.post("register/", client.UniversalError(409, "CUSTOMER_ALREADY_REGISTERED", "d"), "register")
        self.assertEqual((r.status_code, r.json()["code"]), (409, "CUSTOMER_ALREADY_REGISTERED"))

    def test_login_unauthorized_is_403(self):
        self.assertEqual(self.post("login/", {"authorized": False, "denial_reason": "X"}, "login").status_code, 403)

    def test_login_authorized(self):
        r = self.post("login/", {"authorized": True, "device_authorized": False, "session_id": None}, "login")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(cache.get("nexus_universal:verification")["authentication"])

    def test_expired_vs_invalid_distinct(self):
        a = self.post("login/", client.UniversalError(403, "LICENSE_EXPIRED", "e"), "login").json()["code"]
        b = self.post("login/", client.UniversalError(401, "INVALID_CREDENTIALS", "b"), "login").json()["code"]
        self.assertNotEqual(a, b)

    def test_transfer_required_and_cancel_not_counted(self):
        r = self.post("device/authorize/", client.UniversalError(409, "TRANSFER_CONFIRMATION_REQUIRED", "x"), "d")
        self.assertEqual(r.status_code, 409)
        self.post("device/transfer/", {"status": "CANCELLED", "transferred": False}, "t")
        self.assertFalse(cache.get("nexus_universal:verification", {}).get("device_activation"))

    def test_device_authorize_stores_lease_and_counts(self):
        self.post("device/authorize/", {"session_token": "nxt_a", "offline_lease_seconds": 100}, "d")
        self.assertEqual(cache.get(guard._k("lease", "nxt_a")), 100)
        self.assertTrue(cache.get("nexus_universal:verification")["device_activation"])

    def test_guard_active_vs_expired(self):
        with mock.patch("nexus_universal.client.call", return_value={"active": True, "license_state": "ACTIVE"}):
            self.assertEqual(self.c.get(GUARD, HTTP_X_NEXUS_SESSION="nxt_a").status_code, 200)
        with mock.patch("nexus_universal.client.call", return_value={"active": False, "reason": "license_expired"}):
            self.assertIn(self.c.get(GUARD, HTTP_X_NEXUS_SESSION="nxt_a").status_code, (401, 403))

    def test_guard_no_token(self):
        self.assertIn(self.c.get(GUARD).status_code, (401, 403))

    def test_offline_lease_bounded(self):
        down = client.UniversalError(502, "unreachable", "x")
        guard.remember_lease("nxt_b", 100)
        cache.set(guard._k("ok", "nxt_b"), time.time() - 50)
        with mock.patch("nexus_universal.client.call", side_effect=down):
            self.assertEqual(guard.check_session("nxt_b"), (True, "offline_lease"))
            cache.set(guard._k("ok", "nxt_b"), time.time() - 500)
            self.assertFalse(guard.check_session("nxt_b")[0])
            self.assertFalse(guard.check_session("nxt_never")[0])

    def test_lifetime_null_expiry_ok(self):
        with mock.patch("nexus_universal.client.call", return_value={"active": True, "license_state": "ACTIVE", "expires_at": None}):
            self.assertTrue(guard.check_session("nxt_l")[0])

    def test_logout_mapping(self):
        self.assertEqual(client.ENDPOINTS["logout"], "sessions/logout")

    def test_envelope_and_project_code(self):
        seen = {}

        class R:
            def read(self): return b'{"ok":true,"data":{"valid":true},"request_id":"x"}'
            def __enter__(self): return self
            def __exit__(self, *a): pass

        def fake_open(self, req, timeout=None):
            seen["b"] = req.data
            return R()
        with mock.patch("urllib.request.OpenerDirector.open", fake_open):
            d = client.call("validate_license", {"user_id": "9"})
        self.assertEqual(d, {"valid": True})
        self.assertIn(b'"project_code": "P"', seen["b"])

    def test_unexpected_field_rejected(self):
        b = dict(self.BODIES["login/"], project_code="OTHER")
        with mock.patch("nexus_universal.client.call") as m:
            r = self.c.post("/api/nexus-universal/login/", b, format="json")
        self.assertEqual(r.status_code, 422)
        m.assert_not_called()

    def test_missing_field_rejected(self):
        with mock.patch("nexus_universal.client.call") as m:
            r = self.c.post("/api/nexus-universal/register/", {"email": "a@b.co"}, format="json")
        self.assertEqual(r.status_code, 422)
        m.assert_not_called()

    def test_throttle_login(self):
        with mock.patch("nexus_universal.client.call", return_value={"authorized": True}):
            codes = [self.c.post("/api/nexus-universal/login/", self.BODIES["login/"], format="json").status_code for _ in range(12)]
        self.assertEqual(codes[:10], [200] * 10)
        self.assertEqual(codes[10], 429)

    def test_license_validate_uses_session_identity(self):
        calls = []

        def fake(name, payload=None, idempotency_key=None):
            calls.append((name, payload))
            return {"active": True, "user_id": "900000001"} if name == "session_introspect" else {"valid": True}
        with mock.patch("nexus_universal.client.call", fake):
            r = self.c.post("/api/nexus-universal/license/validate/", {}, format="json", HTTP_X_NEXUS_SESSION="nxt_a")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(calls[-1][1]["user_id"], "900000001")

    def test_license_validate_without_session_denied(self):
        with mock.patch("nexus_universal.client.call") as m:
            r = self.c.post("/api/nexus-universal/license/validate/", {}, format="json")
        self.assertEqual(r.status_code, 401)
        m.assert_not_called()

    def test_usage_rejects_client_user_id(self):
        r = self.c.post("/api/nexus-universal/usage/", {"event_type": "HEARTBEAT", "user_id": "999"}, format="json", HTTP_X_NEXUS_SESSION="x")
        self.assertEqual(r.status_code, 422)

    def test_register_pending_review_202_not_verified(self):
        r = self.post("register/", {"status": "PENDING_REVIEW", "license_issued": False}, "register")
        self.assertEqual(r.status_code, 202)
        self.assertFalse(cache.get("nexus_universal:verification", {}).get("registration"))

    def test_register_http_202_envelope(self):
        class R:
            status = 202
            def read(self): return b'{"ok":true,"data":{"status":"PENDING_REVIEW","license_issued":false},"request_id":"x"}'
            def __enter__(self): return self
            def __exit__(self, *a): pass
        with mock.patch("urllib.request.OpenerDirector.open", lambda self, req, timeout=None: R()):
            r = self.c.post("/api/nexus-universal/register/", self.BODIES["register/"], format="json")
        self.assertEqual(r.status_code, 202)

    def test_retry_only_safe_ops(self):
        down = client.UniversalError(502, "unreachable", "x")
        with mock.patch("nexus_universal.client._call", side_effect=down) as m, mock.patch("time.sleep"):
            with self.assertRaises(client.UniversalError):
                client.call("login", {})
            self.assertEqual(m.call_count, 1)
            m.reset_mock()
            with self.assertRaises(client.UniversalError):
                client.call("session_introspect", {})
            self.assertEqual(m.call_count, 3)
