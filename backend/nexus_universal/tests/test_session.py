from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from nexus_universal import session as session_mod

from nexus_auth import service
from nexus_auth.client import NexusError
from nexus_auth.models import NexusLink
from nexus_universal import client

ON = dict(NEXUS_UNIVERSAL_ENABLED=True, NEXUS_INTEGRATION_MODE="UNIVERSAL", NEXUS_UNIVERSAL_CLIENT_ID="id",
          NEXUS_UNIVERSAL_CLIENT_SECRET="sec", NEXUS_UNIVERSAL_PROJECT_CODE="P")
DEV = {"client_device_id": "DEV1", "device_name": "PC"}
LIC = {"license_type": "TRIAL", "state": "ACTIVE", "expires_at": "2099-01-01T00:00:00Z"}
VERIFY = {"authorized": True, "must_change_password": False, "user_id": "900000001",
          "external_customer_id": "GSTR-123456789", "email": "a@b.co", "license": LIC}
AUTH = {"session_token": "nxt_abc", "authorization": "ACTIVE", "offline_lease_seconds": 3600, "license": LIC, "revoked_sessions": []}


def fake(resp, seen=None):
    def call(name, payload=None, idempotency_key=None):
        if seen is not None:
            seen[name] = payload
        r = resp[name]
        if isinstance(r, Exception):
            raise r
        return r
    return call


def ok(**kw):
    return {"login": VERIFY, "device_authorize": AUTH, "session_introspect": {"active": True, "license_state": "ACTIVE"}, **kw}


@override_settings(**ON)
class UniversalLoginTests(TestCase):
    def setUp(self):
        cache.clear()
        self.c = APIClient()

    def login(self, resp, **extra):
        with mock.patch("nexus_universal.client.call", fake(resp)):
            return self.c.post("/api/nexus/login/", {"user_id": "900000001", "password": "Tmp#1", "device": DEV, **extra}, format="json")

    def test_success_creates_bound_link_with_serial(self):
        r = self.login(ok())
        self.assertEqual(r.status_code, 200)
        self.assertIn("access", r.json())
        link = NexusLink.objects.get()
        self.assertEqual((link.nexus_user_id, link.license["universal"]), ("123456789", True))
        self.assertIsNotNone(link.lease_until)

    def test_legacy_nexus_never_called_in_universal_mode(self):
        with mock.patch("nexus_auth.views.call") as legacy:
            self.login(ok())
        legacy.assert_not_called()

    def test_invalid_credentials_vs_expired_distinct(self):
        a = self.login(ok(login=client.UniversalError(401, "INVALID_CREDENTIALS", "x")))
        b = self.login(ok(login=client.UniversalError(403, "LICENSE_EXPIRED", "Licence expired")))
        self.assertEqual((a.status_code, a.json()["code"]), (401, "invalid_credentials"))
        self.assertEqual((b.status_code, b.json()["code"]), (403, "license_expired"))

    def test_issued_password_logs_straight_in_no_mandatory_change(self):
        r = self.login(ok(login={**VERIFY, "must_change_password": True}))
        self.assertEqual(r.status_code, 200)
        self.assertIn("access", r.json())

    def test_trial_expiry_message_and_paid_activation_same_credentials(self):
        exp = client.UniversalError(403, "LICENSE_EXPIRED", "x", {"license": {"license_type": "TRIAL"}})
        r = self.login(ok(login=exp))
        self.assertEqual((r.status_code, r.json()["code"], r.json()["detail"]), (403, "license_expired", "Your trial has expired. Please contact Sai Infosys to activate your license."))
        self.assertEqual(self.login(ok()).status_code, 200)   # admin activates paid licence in Nexus -> same User ID/password, no re-registration

    def test_no_password_change_unless_nexus_requires(self):
        self.assertNotEqual(self.login(ok()).json().get("code"), "password_change_required")

    def test_password_change_required_from_authorize_is_never_a_redirect(self):
        r = self.login(ok(device_authorize=client.UniversalError(403, "PASSWORD_CHANGE_REQUIRED", "x")))
        self.assertNotEqual(r.json().get("code"), "password_change_required")
        self.assertNotIn("ticket", r.json())

    def test_transfer_conflict_then_confirm(self):
        r = self.login(ok(device_authorize=client.UniversalError(409, "TRANSFER_CONFIRMATION_REQUIRED", "x")))
        self.assertEqual((r.status_code, r.json()["code"]), (409, "device_conflict"))
        seen = {}
        with mock.patch("nexus_universal.client.call", fake(ok(), seen)):
            r2 = self.c.post("/api/nexus/login/", {"user_id": "900000001", "password": "Tmp#1", "device": DEV, "confirm_transfer": True}, format="json")
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(seen["device_authorize"]["confirm_transfer"])

    def test_omitted_or_null_confirmation_is_never_cancel(self):
        for extra in ({}, {"confirm_transfer": None}):
            seen = {}
            resp = ok(device_authorize=client.UniversalError(409, "TRANSFER_CONFIRMATION_REQUIRED", "x"))
            with mock.patch("nexus_universal.client.call", fake(resp, seen)):
                r = self.c.post("/api/nexus/login/", {"user_id": "900000001", "password": "p", "device": DEV, **extra}, format="json")
            self.assertEqual((r.status_code, r.json()["code"]), (409, "device_conflict"), extra)   # popup, not transfer_cancelled
            self.assertNotIn("confirm_transfer", seen["device_authorize"], extra)                    # nothing sent to Nexus as false

    def test_ok_revokes_previous_device_and_denies_it_afterwards(self):
        from django.contrib.auth import get_user_model
        from nexus_auth import service
        u = get_user_model().objects.create(username="nexus_123456789")
        old = NexusLink.objects.create(user=u, nexus_user_id="123456789", client_device_id="OLD", license={"authorized": True, "universal": True},
                                       token_enc=service.encrypt("nxt_old"), last_checked_at=None)
        resp = {**ok(), "device_authorize": {**AUTH, "revoked_sessions": [7], "transferred": True}}
        with mock.patch("nexus_universal.client.call", fake(resp)):
            r = self.c.post("/api/nexus/login/", {"user_id": "900000001", "password": "p", "device": DEV, "confirm_transfer": True}, format="json")
        self.assertEqual(r.status_code, 200)   # OK is a transfer, never handled as Cancel
        old.refresh_from_db()
        self.assertEqual(old.revoked_reason, "device_replaced")
        self.assertEqual(old.token_enc, "")    # the previous device holds no usable session any more
        self.assertFalse(session_mod.revalidate(old, max_age=0))

    def _old_device_session(self):
        """A signed-in old device (its own JWT), then the same account presses "Continue here" on DEV1 without Nexus listing revoked_sessions."""
        with mock.patch("nexus_universal.client.call", fake(ok())):
            old_login = self.c.post("/api/nexus/login/", {"user_id": "900000001", "password": "p",
                                                         "device": {"client_device_id": "OLD", "device_name": "Old PC"}}, format="json")
        old = APIClient()
        old.credentials(HTTP_AUTHORIZATION=f"Bearer {old_login.json()['access']}")
        return old

    def test_continue_here_ends_old_session_at_once_even_without_revoked_sessions(self):
        old = self._old_device_session()
        self.assertEqual(old.get("/api/nexus/session/?live=1").status_code, 200)
        with mock.patch("nexus_universal.client.call", fake(ok())):   # AUTH has revoked_sessions: []
            r = self.c.post("/api/nexus/login/", {"user_id": "900000001", "password": "p", "device": DEV, "confirm_transfer": True}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(NexusLink.objects.get(client_device_id="OLD").revoked_reason, "device_replaced")
        with mock.patch("nexus_universal.client.call") as nexus:       # answered from the database: no Nexus round trip
            ended = old.get("/api/nexus/session/?live=1")
        nexus.assert_not_called()
        self.assertEqual((ended.status_code, ended.json()["code"]), (401, "device_replaced"))

    def test_plain_login_without_transfer_keeps_other_device(self):
        old = self._old_device_session()
        with mock.patch("nexus_universal.client.call", fake(ok())):
            self.c.post("/api/nexus/login/", {"user_id": "900000001", "password": "p", "device": DEV}, format="json")
        self.assertEqual(NexusLink.objects.get(client_device_id="OLD").revoked_reason, "")
        self.assertEqual(old.get("/api/nexus/session/?live=1").status_code, 200)

    def test_live_check_asks_nexus_at_most_every_ten_seconds(self):
        old = self._old_device_session()
        with mock.patch("nexus_universal.client.call", return_value={"active": True, "license_state": "ACTIVE"}) as nexus:
            for _ in range(5):
                self.assertEqual(old.get("/api/nexus/session/?live=1").status_code, 200)
        nexus.assert_not_called()                                      # checked at login moments ago
        NexusLink.objects.filter(client_device_id="OLD").update(last_checked_at=None)
        with mock.patch("nexus_universal.client.call", return_value={"active": False, "reason": "device_transfer"}):
            self.assertEqual(old.get("/api/nexus/session/?live=1").status_code, 401)   # ended on another server: seen via Nexus

    def test_cancel_keeps_previous_session_and_stays_on_login(self):
        seen = {}
        with mock.patch("nexus_universal.client.call", fake(ok(device_authorize={"status": "CANCELLED", "transferred": False}), seen)):
            r = self.c.post("/api/nexus/login/", {"user_id": "900000001", "password": "p", "device": DEV, "confirm_transfer": False}, format="json")
        self.assertEqual((r.status_code, r.json()["code"]), (409, "transfer_cancelled"))
        self.assertFalse(NexusLink.objects.filter(client_device_id="DEV1").exists())

    def test_inactive_returned_session_rejected(self):
        r = self.login(ok(session_introspect={"active": False, "reason": "revoked"}))
        self.assertEqual((r.status_code, r.json()["code"]), (403, "session_invalid"))
        self.assertEqual(NexusLink.objects.count(), 0)

    def test_unauthorized_license_denied_no_session(self):
        r = self.login(ok(login={**VERIFY, "authorized": False}))
        self.assertEqual(r.status_code, 403)
        self.assertEqual(NexusLink.objects.count(), 0)

    def test_unreachable_is_502_not_bad_credentials(self):
        r = self.login(ok(login=client.UniversalError(502, "unreachable", "x")))
        self.assertEqual((r.status_code, r.json()["code"]), (502, "nexus_unreachable"))

    def test_revalidate_revokes_when_nexus_session_inactive(self):
        self.login(ok())
        pk = NexusLink.objects.get().pk
        NexusLink.objects.update(last_checked_at=None)
        with mock.patch("nexus_universal.client.call", return_value={"active": False, "reason": "license_expired"}):
            self.assertFalse(service.revalidate(NexusLink.objects.get()))
        self.assertTrue(NexusLink.objects.get(pk=pk).revoked_reason)

    def test_legacy_link_never_enters_universal_branch(self):
        from django.contrib.auth import get_user_model
        u = get_user_model().objects.create(username="legacy")
        link = NexusLink.objects.create(user=u, nexus_user_id="111", client_device_id="D", license={"authorized": True}, token_enc="x")
        with mock.patch("nexus_universal.session.revalidate") as m:
            service.revalidate(link, max_age=0)
        m.assert_not_called()

    def test_logout_calls_universal_and_revokes(self):
        r = self.login(ok())
        with mock.patch("nexus_universal.client.call", return_value={"revoked": True}) as m:
            out = self.c.post("/api/nexus/logout/", {}, format="json", HTTP_AUTHORIZATION="Bearer " + r.json()["access"])
        self.assertEqual(out.status_code, 204)
        self.assertEqual(m.call_args[0][0], "logout")
        self.assertTrue(NexusLink.objects.get().revoked_reason)

    def test_legacy_mode_login_unaffected(self):
        with override_settings(NEXUS_INTEGRATION_MODE="LEGACY"), mock.patch("nexus_universal.client.call") as uni, \
                mock.patch("nexus_auth.views.call", side_effect=NexusError(401, "invalid", "bad")):
            r = self.c.post("/api/nexus/login/", {"user_id": "1", "password": "p", "device": DEV}, format="json")
        uni.assert_not_called()
        self.assertEqual(r.status_code, 401)


@override_settings(**ON)
class ModeRoutingTests(TestCase):
    def setUp(self):
        cache.clear()
        self.c = APIClient()

    def test_stale_legacy_link_never_redirects_universal_login_to_legacy(self):
        from django.contrib.auth import get_user_model
        u = get_user_model().objects.create(username="legacy")
        NexusLink.objects.create(user=u, nexus_user_id="123456789", client_device_id="DEV1", license={"authorized": True}, token_enc="x")
        seen = {}
        with mock.patch("nexus_universal.client.call", side_effect=fake(ok(), seen)), mock.patch("nexus_auth.views.call") as legacy:
            r = self.c.post("/api/nexus/login/", {"user_id": "123456789", "password": "p", "device": DEV}, format="json")
        legacy.assert_not_called()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(seen["login"]["user_id"], "123456789")
        self.assertTrue(NexusLink.objects.get(nexus_user_id="123456789", client_device_id="DEV1").license.get("universal"))

    def test_denied_universal_login_never_falls_back_to_legacy(self):
        with mock.patch("nexus_universal.client.call", side_effect=client.UniversalError(401, "INVALID_CREDENTIALS", "x")), \
                mock.patch("nexus_auth.views.call") as legacy:
            r = self.c.post("/api/nexus/login/", {"user_id": "900000001", "password": "p", "device": DEV}, format="json")
        legacy.assert_not_called()
        self.assertEqual(r.status_code, 401)

    def test_legacy_password_ticket_still_uses_legacy_in_universal_mode(self):
        cache.set("nexus-chg:T", "legacy-token", 60)
        with mock.patch("nexus_auth.views.call", return_value={}) as legacy, mock.patch("nexus_universal.client.call") as uni:
            r = self.c.post("/api/nexus/password/change/", {"ticket": "T", "current_password": "a", "new_password": "bbbbbbbb"}, format="json")
        legacy.assert_called_once()
        uni.assert_not_called()
        self.assertEqual(r.status_code, 200)

    def test_cancel_sends_confirm_false_and_creates_no_session(self):
        seen = {}
        with mock.patch("nexus_universal.client.call", fake(ok(device_authorize={"status": "CANCELLED", "transferred": False}), seen)):
            r = self.c.post("/api/nexus/login/", {"user_id": "900000001", "password": "p", "device": DEV, "confirm_transfer": False}, format="json")
        self.assertIs(seen["device_authorize"]["confirm_transfer"], False)
        self.assertEqual(r.json()["code"], "transfer_cancelled")
        self.assertEqual(NexusLink.objects.count(), 0)

    def test_conflict_response_marks_universal_mode(self):
        with mock.patch("nexus_universal.client.call", fake(ok(device_authorize=client.UniversalError(409, "TRANSFER_CONFIRMATION_REQUIRED", "x")))):
            r = self.c.post("/api/nexus/login/", {"user_id": "900000001", "password": "p", "device": DEV}, format="json")
        self.assertEqual(r.json()["mode"], "universal")

    def test_old_device_session_denied_after_nexus_revocation(self):
        with mock.patch("nexus_universal.client.call", fake(ok())):
            self.c.post("/api/nexus/login/", {"user_id": "900000001", "password": "p", "device": DEV}, format="json")
        NexusLink.objects.update(last_checked_at=None)
        with mock.patch("nexus_universal.client.call", return_value={"active": False, "reason": "device_transfer"}):
            self.assertFalse(service.revalidate(NexusLink.objects.get()))
        self.assertEqual(NexusLink.objects.get().revoked_reason, "device_transfer")

    def test_expired_license_ends_session(self):
        with mock.patch("nexus_universal.client.call", fake(ok())):
            self.c.post("/api/nexus/login/", {"user_id": "900000001", "password": "p", "device": DEV}, format="json")
        NexusLink.objects.update(last_checked_at=None)
        with mock.patch("nexus_universal.client.call", return_value={"active": False, "reason": "license_expired", "license_state": "EXPIRED"}):
            self.assertFalse(service.revalidate(NexusLink.objects.get()))


@override_settings(**ON)
class ProfileChangePasswordTests(TestCase):
    def test_universal_profile_change_goes_to_nexus_with_user_id(self):
        from django.contrib.auth import get_user_model
        from nexus_universal import session as sess
        u = get_user_model().objects.create(username="u1")
        link = NexusLink.objects.create(user=u, nexus_user_id="776776311", client_device_id="d", license={"universal": True, "universal_user_id": "900000001"})
        sent = []
        with mock.patch("nexus_universal.client.call", side_effect=lambda op, body, **k: sent.append((op, body)) or {"changed": True}):
            r = sess.profile_change_password(link, {"current_password": "Old#1234", "new_password": "New#12345"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(sent, [("change_password", {"user_id": "900000001", "current_password": "Old#1234", "new_password": "New#12345"})])
        with mock.patch("nexus_universal.client.call", side_effect=client.UniversalError(401, "INVALID_CREDENTIALS", "x")):
            r2 = sess.profile_change_password(link, {"current_password": "bad", "new_password": "New#12345"})
        self.assertEqual((r2.status_code, r2.data["code"]), (400, "invalid_credentials"))


class ConfigModeTests(TestCase):
    @override_settings(NEXUS_INTEGRATION_MODE="UNIVERSAL", NEXUS_ENABLED=False)
    def test_universal_mode_always_reports_enabled(self):
        r = APIClient().get("/api/nexus/config/")
        self.assertEqual((r.status_code, r.json()["enabled"], r.json()["mode"]), (200, True, "UNIVERSAL"))
