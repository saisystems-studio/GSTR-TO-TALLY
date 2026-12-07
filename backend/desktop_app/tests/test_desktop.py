"""Desktop mode. Run:  python manage.py test desktop_app --settings=config.desktop_test_settings
Skipped in Web mode, where the desktop_app is not installed."""
import json
import unittest
from datetime import timedelta
from unittest import mock

from django.conf import settings

if not getattr(settings, "DESKTOP_MODE", False):
    raise unittest.SkipTest("Desktop mode only (config.desktop_test_settings).")

from django.core.cache import cache
from django.core.mail import send_mail
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from desktop_app import authentication, entitlement, gateway, sync
from desktop_app.models import DesktopEntitlement, DesktopState, SyncItem
from gst_tally.connector import nexus_authorized
from gst_tally.models import ConnectorEnrollment
from nexus_auth import service
from nexus_auth.models import ConnectorDiscovery, NexusLink

DEVICE = settings.DESKTOP_INSTALL_ID
SERIAL = "790001234"
LIC = {"authorized": True, "universal": True, "state": "active", "offline_lease_seconds": 86400, "expires_at": None}
USER = {"id": 5, "username": f"nexus_{SERIAL}", "email": "c@example.com", "phone_number": "", "tally_serial": SERIAL}
LOGIN_BODY = {"user_id": SERIAL, "password": "pw", "device": {"client_device_id": DEVICE, "fingerprint": "f", "device_name": "Win32"}}


class Hosted:
    """Stands in for the hosted API: {path: (status, body) | callable | Exception}."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def __call__(self, method, path, body=None, token="", device_id="", timeout=25, idempotency_key=""):
        self.calls.append((method, path, body, token, device_id, idempotency_key))
        answer = self.routes.get(path, (404, {"detail": "not stubbed"}))
        if callable(answer):
            answer = answer()
        if isinstance(answer, Exception):
            gateway.mark(False)
            raise answer
        gateway.mark(True)
        return gateway.Reply(answer[0], answer[1], {})

    def paths(self):
        return [c[1] for c in self.calls]


ONLINE = {"nexus/login/": (200, {"license": LIC, "access": "hosted-access", "refresh": "hosted-refresh", "user": USER}),
          "nexus/session/": (200, {"valid": True, "license": LIC}), "nexus/config/": (200, {"enabled": True, "mode": "UNIVERSAL", "enforce": False, "product": "gstr2tally"})}


class Base(TestCase):
    def setUp(self):
        cache.clear()
        authentication._tried.clear()
        gateway.STATE.update(online=None, checked_at=0.0)
        entitlement._marks.update(local=float("-inf"), server=float("-inf"))
        self.client = APIClient()

    def hosted(self, routes):
        stub = Hosted(routes)
        patcher = mock.patch.object(gateway, "request", stub)
        patcher.start()
        self.addCleanup(patcher.stop)
        return stub

    def login(self):
        stub = self.hosted(dict(ONLINE))
        response = self.client.post("/api/nexus/login/", LOGIN_BODY, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {response.json()['access']}", HTTP_X_DEVICE_ID=DEVICE)
        return stub, NexusLink.objects.get()

    def go_offline(self, stub):
        stub.routes = {p: gateway.Offline() for p in list(ONLINE) + ["auth/refresh/", "nexus/usage/open/", "subscriptions/me/", "nexus/license/"]}
        NexusLink.objects.update(last_checked_at=timezone.now() - timedelta(minutes=5))

    def me(self):
        return self.client.get("/api/auth/me/")


class SignIn(Base):
    def test_login_creates_bound_session_without_exposing_hosted_tokens(self):
        stub, link = self.login()
        self.assertEqual((link.nexus_user_id, link.client_device_id), (SERIAL, DEVICE))
        self.assertNotIn("hosted-access", link.token_enc)
        self.assertEqual(self.me().json()["user"]["tally_serial"], SERIAL)
        self.assertTrue(entitlement.check(link)[0])
        self.assertNotIn("hosted", json.dumps(self.me().json()))
        self.assertEqual(stub.calls[0][4], DEVICE)

    def test_refused_login_is_forwarded_and_creates_nothing(self):
        for status, body in ((401, {"detail": "Invalid User ID or password.", "code": "invalid_credentials"}),
                             (409, {"detail": "other device", "code": "device_conflict", "mode": "universal"}),
                             (403, {"detail": "expired", "code": "license_expired"})):
            self.hosted({"nexus/login/": (status, body)})
            response = self.client.post("/api/nexus/login/", LOGIN_BODY, format="json")
            self.assertEqual((response.status_code, response.json()["code"]), (status, body["code"]))
        self.assertFalse(NexusLink.objects.exists())

    def test_offline_login_never_succeeds(self):
        self.hosted({"nexus/login/": gateway.Offline()})
        self.assertEqual(self.client.post("/api/nexus/login/", LOGIN_BODY, format="json").status_code, 503)
        self.assertFalse(NexusLink.objects.exists())

    def test_unauthorised_license_in_a_200_answer_is_refused(self):
        self.hosted({"nexus/login/": (200, {**ONLINE["nexus/login/"][1], "license": {"authorized": False, "state": "expired"}})})
        self.assertEqual(self.client.post("/api/nexus/login/", LOGIN_BODY, format="json").status_code, 403)

    def test_config_offline_shows_the_sign_in_form(self):
        self.hosted({"nexus/config/": gateway.Offline()})
        body = self.client.get("/api/nexus/config/").json()
        self.assertTrue(body["enabled"] and body["offline"])

    def test_no_local_password_admin_or_superadmin_routes(self):
        for path in ("/api/auth/login/", "/api/auth/register/", "/api/superadmin/auth/login/", "/admin/", "/api/nexus-universal/status/"):
            self.assertEqual(self.client.post(path, {}, format="json").status_code, 404, path)


class OfflineLease(Base):
    def test_works_offline_inside_the_lease_and_not_after(self):
        stub, link = self.login()
        self.go_offline(stub)
        self.assertEqual(self.me().status_code, 200)
        self.assertTrue(nexus_authorized(link.user, DEVICE))          # Connector jobs and pre-import check
        session = self.client.get("/api/nexus/session/").json()
        self.assertTrue(session["valid"] and session["offline"])
        with mock.patch.object(timezone, "now", return_value=timezone.now() + timedelta(hours=25)):
            authentication._tried.clear()
            response = self.me()
            self.assertIn(response.status_code, (401,))
            self.assertFalse(nexus_authorized(link.user, DEVICE))

    def test_lease_is_never_longer_than_seven_days_or_the_licence(self):
        now = timezone.now()
        self.assertEqual(entitlement.lease_end({"offline_lease_seconds": 90 * 86400}, now), now + timedelta(days=7))
        self.assertEqual(entitlement.lease_end({"lease_until": (now + timedelta(days=400)).isoformat()}, now), now + timedelta(days=7))
        self.assertEqual(entitlement.lease_end({}, now), now + timedelta(days=1))
        end = now + timedelta(hours=2)
        self.assertEqual(entitlement.lease_end({"offline_lease_seconds": 86400, "expires_at": end.isoformat()}, now), end)

    def test_clock_turned_back_is_refused_offline(self):
        stub, link = self.login()
        self.go_offline(stub)
        later = timezone.now() + timedelta(hours=10)
        with mock.patch.object(timezone, "now", return_value=later):
            entitlement._marks["local"] = float("-inf")
            entitlement.mark_time()
        self.assertEqual(entitlement.check(link), (False, "clock_turned_back"))

    def test_tampering_is_refused(self):
        stub, link = self.login()
        self.go_offline(stub)
        row = DesktopEntitlement.objects.get()
        original = row.payload
        payload = json.loads(original)
        payload["valid_until"] = (timezone.now() + timedelta(days=3000)).isoformat()
        DesktopEntitlement.objects.update(payload=json.dumps(payload, sort_keys=True))
        self.assertEqual(entitlement.check(link), (False, "entitlement_invalid"))
        DesktopEntitlement.objects.update(payload=original)
        self.assertTrue(entitlement.check(link)[0])
        DesktopState.objects.filter(pk="clock").delete()              # removing the clock mark does not help either
        self.assertEqual(entitlement.check(link), (False, "clock_turned_back"))

    def test_copy_to_another_pc_is_refused(self):
        _stub, link = self.login()
        with mock.patch.object(entitlement, "machine_id", return_value="other"):
            self.assertEqual(entitlement.check(link), (False, "entitlement_invalid"))

    def test_expired_lease_is_renewed_online_without_a_new_sign_in(self):
        stub, _link = self.login()
        with mock.patch.object(timezone, "now", return_value=timezone.now() + timedelta(minutes=30)):
            NexusLink.objects.update(lease_until=timezone.now() - timedelta(minutes=5))
            row = DesktopEntitlement.objects.get()
            p = json.loads(row.payload)
            p["valid_until"] = (timezone.now() - timedelta(minutes=5)).isoformat()
            text = json.dumps(p, sort_keys=True)
            DesktopEntitlement.objects.update(payload=text, signature=entitlement._sign("entitlement", text))
            self.assertEqual(self.me().status_code, 200)
        self.assertIn("nexus/session/", stub.paths())

    def test_revocation_ends_the_session_at_once(self):
        stub, link = self.login()
        stub.routes.update({"nexus/session/": (401, {"valid": False, "code": "session_revoked"}), "auth/refresh/": (401, {"detail": "ended"})})
        NexusLink.objects.update(last_checked_at=timezone.now() - timedelta(minutes=5))
        self.assertFalse(nexus_authorized(link.user, DEVICE))
        link.refresh_from_db()
        self.assertEqual(link.revoked_reason, "session_revoked")
        self.assertEqual(self.me().status_code, 401)

    def test_server_that_cannot_reach_nexus_does_not_end_the_session(self):
        stub, link = self.login()
        stub.routes.update({"nexus/session/": (401, {"valid": False, "code": "session_revoked"}),
                            "auth/refresh/": (200, {"access": "a2", "refresh": "r2"})})
        self.assertIsNone(entitlement.online_check(link))
        link.refresh_from_db()
        self.assertEqual(link.revoked_reason, "")

    def test_expired_hosted_access_token_is_renewed(self):
        stub, link = self.login()
        answers = iter([(401, {"code": "token_not_valid"}), (200, {"valid": True, "license": LIC})])
        stub.routes.update({"nexus/session/": lambda: next(answers), "auth/refresh/": (200, {"access": "a2", "refresh": "r2"})})
        self.assertTrue(entitlement.online_check(link))
        link.refresh_from_db()
        self.assertEqual(gateway._tokens(link), {"access": "a2", "refresh": "r2"})

    def test_another_device_id_is_not_authorised(self):
        _stub, link = self.login()
        self.assertFalse(nexus_authorized(link.user, "another-device"))


class Registration(Base):
    FORM = {"name": "Test Customer", "email": "t@example.com", "contact_number": "9876543210"}

    def tally(self, serial=SERIAL):
        row = ConnectorEnrollment.objects.create(installation_id=DEVICE, poll_hash="a" * 64, proof_hash="b" * 64, browser_device=DEVICE,
                                                 expires_at=timezone.now() + timedelta(hours=1))
        ConnectorDiscovery.objects.create(enrollment=row, serial=serial, tally_reachable=bool(serial), last_seen_at=timezone.now(),
                                          metadata={"company_name": "ACME", "company_gstin": "33ABCDE1234F1Z5", "edition": "TallyPrime Gold"})

    ROUTES = {"gst-tally/local-agent/enroll/": (201, {"enrollment_id": "11111111-1111-4111-8111-111111111111"}),
              "nexus/connector/pair/": (200, {"paired": True}), "nexus/connector/discovery/": (200, {"ok": True, "paired": True}),
              "nexus/register/": (201, {"message": "Registration successful."})}

    def post(self):
        return self.client.post("/api/nexus/register/", {**self.FORM, "tally_serial": "FAKE999"}, format="json", HTTP_X_DEVICE_FINGERPRINT=DEVICE)

    def test_needs_a_serial_read_from_tally(self):
        stub = self.hosted(dict(self.ROUTES))
        self.assertEqual(self.post().status_code, 409)
        self.assertEqual(stub.calls, [])

    def test_online_uses_the_existing_contract_and_the_detected_serial(self):
        self.tally()
        stub = self.hosted(dict(self.ROUTES))
        self.assertEqual(self.post().status_code, 201)
        self.assertEqual(stub.paths(), list(self.ROUTES))
        self.assertEqual(stub.calls[2][2]["tally_serial"], SERIAL)
        self.assertNotIn("tally_serial", stub.calls[3][2])
        self.assertFalse(SyncItem.objects.exists())

    def test_offline_is_saved_not_claimed_and_sent_once_when_online(self):
        self.tally()
        stub = self.hosted({p: gateway.Offline() for p in self.ROUTES})
        for _ in range(2):   # the user tries twice
            response = self.post()
            self.assertEqual((response.status_code, response.json()["code"]), (202, "registration_queued"))
            self.assertIn("not registered yet", response.json()["message"])
        item = SyncItem.objects.get()
        self.assertNotIn("t@example.com", item.payload_enc)
        sync.process_due()
        item.refresh_from_db()
        self.assertEqual((item.status, item.attempts), ("PENDING", 1))
        stub.routes = dict(self.ROUTES)
        SyncItem.objects.update(next_attempt_at=timezone.now())
        self.assertEqual(sync.process_due(), 1)
        self.assertEqual(sync.process_due(), 0)
        item.refresh_from_db()
        self.assertEqual(item.status, "SENT")
        self.assertEqual(sum(c[1] == "nexus/register/" for c in stub.calls if c[5]), 1)
        self.assertEqual(stub.calls[-1][5], str(item.idempotency_key))

    def test_answer_lost_then_already_registered_counts_as_done(self):
        self.tally()
        stub = self.hosted({**self.ROUTES, "nexus/register/": gateway.Offline(sent=True)})
        self.post()
        stub.routes["nexus/register/"] = (409, {"detail": "Customer Already Registered.", "code": "account_exists"})
        sync.process_due()
        self.assertEqual(SyncItem.objects.get().status, "SENT")

    def test_refused_registration_is_kept_visible(self):
        self.tally()
        stub = self.hosted({p: gateway.Offline() for p in self.ROUTES})
        self.post()
        stub.routes = {**self.ROUTES, "nexus/register/": (422, {"detail": "Enter your full name.", "code": "validation_error"})}
        sync.process_due()
        item = SyncItem.objects.get()
        self.assertEqual((item.status, item.last_error), ("FAILED", "Enter your full name."))
        status = self.client.get("/api/desktop/status/").json()
        self.assertEqual(status["pending"][0]["status"], "FAILED")
        self.assertNotIn("t@example.com", json.dumps(status))
        self.assertEqual(self.client.post(f"/api/desktop/sync/{item.pk}/discard/").status_code, 200)
        self.assertEqual(SyncItem.objects.get().status, "DISCARDED")


class Other(Base):
    def test_credentials_email_is_queued_not_reported_as_sent(self):
        stub = self.hosted({"nexus/credentials/resend/": gateway.Offline()})
        response = self.client.post("/api/nexus/credentials/resend/", {"user_id": SERIAL}, format="json")
        self.assertEqual((response.status_code, response.json()["code"]), (202, "email_queued"))
        stub.routes["nexus/credentials/resend/"] = (200, {"message": "ok"})
        self.assertEqual(sync.process_due(), 1)

    def test_password_reset_offline_is_an_error(self):
        self.hosted({"nexus/password/forgot/": gateway.Offline()})
        self.assertEqual(self.client.post("/api/nexus/password/forgot/", {"user_id": SERIAL}, format="json").status_code, 503)

    def test_local_mail_never_pretends_to_be_sent(self):
        from desktop_app.mail import HostedOnlyEmailBackend
        with self.assertRaises(RuntimeError):
            send_mail("s", "m", "a@example.com", ["b@example.com"], connection=HostedOnlyEmailBackend())
        self.assertEqual(settings.SANDBOX_API_KEY + settings.NEXUS_PRODUCT_KEY + settings.EMAIL_HOST_PASSWORD + settings.NEXUS_UNIVERSAL_CLIENT_SECRET, "")
        self.assertFalse(settings.DEBUG)

    def test_gstin_lookup_uses_the_hosted_backend_and_reports_offline(self):
        from gst_tally.models import GSTParty
        from gst_tally.services.party_lookup import process_gstin
        stub, _link = self.login()
        gstin = "33ABCDE1234F1Z5"
        self.go_offline(stub)
        stub.routes[f"gst/lookup/{gstin}/"] = stub.routes[f"gst/lookup/{gstin}/?force_refresh=1"] = gateway.Offline()
        status, party = process_gstin(gstin)
        self.assertEqual(status, "Sandbox Lookup Failed")
        self.assertIn("Internet connection required", party.lookup_error)
        reply = (200, {"success": True, "data": {"gstin": gstin, "legal_name": "ACME LTD", "trade_name": "ACME", "gst_status": "Active",
                                                 "principal_address": "1 Road", "state": "Tamil Nadu", "state_code": "33", "pincode": "600001"}})
        stub.routes[f"gst/lookup/{gstin}/"] = stub.routes[f"gst/lookup/{gstin}/?force_refresh=1"] = reply
        status, _ = process_gstin(gstin, force=True)
        self.assertEqual(status, "Fetched")
        row = GSTParty.objects.get(gstin=gstin)
        self.assertEqual((row.trade_name, row.lookup_source), ("ACME", "sandbox"))

    def test_subscription_is_mirrored_and_enforced_offline(self):
        stub, _link = self.login()
        stub.routes["subscriptions/me/"] = (200, {"is_activated": True, "plan": "Annual", "purchase_date": "2025-01-01", "activation_date": "2025-01-01",
                                                  "expiry_date": "2026-01-01", "subscription_status": "EXPIRED", "is_suspended": False})
        self.assertEqual(self.client.get("/api/subscriptions/me/").json()["subscription_status"], "EXPIRED")
        self.go_offline(stub)
        self.assertEqual(self.client.get("/api/gst-tally/batches/").status_code, 402)

    def test_change_password_goes_to_the_hosted_backend(self):
        stub, _link = self.login()
        stub.routes["gst-tally/me/change-password/"] = (200, {"detail": "Password changed successfully."})
        self.assertEqual(self.client.post("/api/gst-tally/me/change-password/", {"current_password": "a", "new_password": "b"}, format="json").status_code, 200)
        self.assertIn("gst-tally/me/change-password/", stub.paths())

    def test_import_routes_need_sign_in(self):
        for path in ("/api/gst-tally/batches/", "/api/gst-tally/tally/connection/", "/api/subscriptions/me/", "/api/gst/lookup/status/"):
            self.assertEqual(APIClient().get(path).status_code, 401, path)

    def test_gateway_refuses_other_targets(self):
        for path in ("../admin/", "http://evil/", "a\\b"):
            with self.assertRaises(ValueError):
                gateway.request("GET", path)
        self.assertTrue(settings.DESKTOP_HOSTED_BASE.startswith("https://"))

    def test_worker_detects_that_internet_is_back(self):
        stub, link = self.login()
        self.go_offline(stub)
        self.client.post("/api/nexus/usage/open/", {}, format="json")
        self.assertEqual(SyncItem.objects.get().status, "PENDING")
        gateway.STATE.update(online=False, checked_at=0.0)
        stub.routes = {**ONLINE, "nexus/usage/open/": (200, {"recorded": True})}
        import threading
        sync.Worker(threading.Event()).tick()
        self.assertEqual(SyncItem.objects.get().status, "SENT")
        link.refresh_from_db()
        self.assertGreater(link.last_checked_at, timezone.now() - timedelta(seconds=30))
