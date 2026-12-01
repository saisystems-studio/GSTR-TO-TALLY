"""Login device conflict (Nexus tallysl contract: 409 device_conflict, then confirm_transfer=true) and Nexus-only
Connector enrollment. Nexus is mocked at the HTTP-call boundary."""
import hashlib
import secrets
import uuid
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from gst_tally.connector import license_allowed
from gst_tally.models import ConnectorEnrollment, ProductLicense
from nexus_auth.client import NexusError
from nexus_auth.models import NexusLink

SERIAL, GSTIN = "700456789", "33AFHPM6103Q1Z8"
LIC = {"authorized": True, "state": "active", "license_plan": "ANNUAL", "lease_until": "2099-01-01T00:00:00Z"}
ACC = {"name": "R", "email": "r@example.com", "contact_number": "9", "user_id": SERIAL, "tally_serial": SERIAL}
DEV = {"client_device_id": "new-laptop", "fingerprint": "fp", "device_name": "New", "app_version": "1"}
BODY = {"user_id": SERIAL, "password": "pw", "device": DEV}


@override_settings(NEXUS_PRODUCT_KEY="k", NEXUS_ENABLED=True, NEXUS_EVENT_SIGNING_SECRET="")
class LoginTransferTests(APITestCase):
    def setUp(self):
        cache.clear()

    def test_conflict_then_cancel_sends_nothing_more_and_creates_no_session(self):
        err = NexusError(409, "device_conflict", "x")
        with mock.patch("nexus_auth.views.call", side_effect=err) as call:
            r = self.client.post("/api/nexus/login/", BODY, format="json")
        self.assertEqual((r.status_code, r.data["code"]), (409, "device_conflict"))
        self.assertIn("already active on another device", r.data["detail"])
        self.assertNotIn("confirm_transfer", call.call_args[0][2])
        self.assertFalse(NexusLink.objects.exists())

    def test_ok_sends_confirm_transfer_revokes_old_local_session(self):
        user = get_user_model().objects.create_user(f"nexus_{SERIAL}")
        old = NexusLink.objects.create(user=user, nexus_user_id=SERIAL, client_device_id="old-laptop", token_enc="t", license=LIC)
        reply = {"token": "NEW", "account": ACC, "license": LIC, "device_replaced": True}
        with mock.patch("nexus_auth.views.call", return_value=reply) as call, \
             mock.patch("gst_tally.services.device_transfer.queue_nexus_transfer_event"):
            r = self.client.post("/api/nexus/login/", {**BODY, "confirm_transfer": True}, format="json")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertTrue(call.call_args[0][2]["confirm_transfer"])
        old.refresh_from_db()
        self.assertEqual(old.revoked_reason, "device_replaced")
        self.assertTrue(NexusLink.objects.filter(client_device_id="new-laptop", revoked_reason="").exists())


@override_settings(NEXUS_PRODUCT_KEY="k", NEXUS_ENABLED=True)
class NexusClaimTests(APITestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(f"nexus_{SERIAL}")
        self.link = NexusLink.objects.create(user=self.user, nexus_user_id=SERIAL, client_device_id="d", token_enc="t", license=LIC,
                                             last_checked_at=timezone.now())  # fresh Nexus answer: no live call in these tests
        self.poll, self.token = secrets.token_urlsafe(48), secrets.token_urlsafe(48)
        self.row = ConnectorEnrollment.objects.create(installation_id=uuid.uuid4(), poll_hash=hashlib.sha256(self.poll.encode()).hexdigest(),
            proof_hash="p", owner=self.user, browser_device="d", expires_at=timezone.now() + timedelta(hours=1))

    def claim(self, serial=SERIAL, gstin=GSTIN):
        return APIClient().post("/api/gst-tally/local-agent/enroll/claim/", {"enrollment_id": str(self.row.enrollment_id),
            "poll_secret": self.poll, "token": self.token, "tally_serial": serial, "company_gstin": gstin}, format="json")

    def test_authorised_nexus_link_pairs_and_license_follows_nexus(self):
        self.assertEqual(self.claim().status_code, 200)
        lic = ProductLicense.objects.get(customer=self.user)
        self.assertTrue(license_allowed(lic))
        NexusLink.objects.filter(pk=self.link.pk).update(revoked_reason="device_replaced")  # old laptop loses access at once
        self.assertFalse(license_allowed(lic))

    def test_missing_serial_unauthorised_or_bad_gstin_never_pairs(self):
        self.assertEqual(self.claim(serial="").status_code, 202)
        self.assertEqual(self.claim(gstin="BAD").status_code, 202)
        NexusLink.objects.filter(pk=self.link.pk).update(license={**LIC, "authorized": False, "state": "expired"})
        self.assertEqual(self.claim().status_code, 202)
        self.assertFalse(ProductLicense.objects.exists())


@override_settings(NEXUS_PRODUCT_KEY="k", NEXUS_ENABLED=True, NEXUS_EVENT_SIGNING_SECRET="")
class EnrollmentAndRevalidationTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.reply = {"token": "NEW", "account": ACC, "license": LIC}

    def login(self, tally):
        with mock.patch("nexus_auth.views.detected_tally", return_value=tally),              mock.patch("nexus_auth.views.call", return_value=self.reply) as call:
            r = self.client.post("/api/nexus/login/", BODY, format="json")
        return r, call.call_args[0][2]

    def test_first_enrollment_only_when_connector_serial_matches_account(self):
        r, sent = self.login({"detected": True, "tally_serial": SERIAL})
        self.assertEqual(r.status_code, 200, r.data)
        self.assertTrue(sent["enroll_device"])

    def test_serial_mismatch_or_undetected_tally_never_enrolls(self):
        for tally in ({"detected": True, "tally_serial": "999999999"}, {"detected": False, "code": "tally_not_running", "message": "x"}):
            _, sent = self.login(tally)
            self.assertNotIn("enroll_device", sent)

    def link(self, **kw):
        user, _ = get_user_model().objects.get_or_create(username=f"nexus_{SERIAL}")
        return NexusLink.objects.create(user=user, nexus_user_id=SERIAL, client_device_id="d", token_enc="t", license=LIC, **kw)

    def test_revoked_session_is_rejected_at_once_despite_long_lease(self):
        from nexus_auth import service
        link = self.link(last_checked_at=timezone.now() - timedelta(minutes=5), lease_until=timezone.now() + timedelta(days=7))
        err = NexusError(401, "session_revoked", "x", {"reason": ["device_replaced"]})
        with mock.patch("nexus_auth.client.call", side_effect=err):
            self.assertFalse(service.revalidate(link))
        link.refresh_from_db()
        self.assertEqual(link.revoked_reason, "device_replaced")

    def test_expired_license_from_nexus_revokes(self):
        from nexus_auth import service
        link = self.link(last_checked_at=timezone.now() - timedelta(minutes=5))
        with mock.patch("nexus_auth.client.call", return_value={"license": {"authorized": False, "state": "expired"}}):
            self.assertFalse(service.revalidate(link))
        link.refresh_from_db()
        self.assertEqual(link.revoked_reason, "license_expired")

    def test_still_authorised_is_confirmed_and_recent_answer_is_not_rechecked(self):
        from nexus_auth import service
        link = self.link(last_checked_at=timezone.now() - timedelta(minutes=5))
        with mock.patch("nexus_auth.client.call", return_value={"license": LIC}) as call:
            self.assertTrue(service.revalidate(link))
            self.assertTrue(service.revalidate(link))
        self.assertEqual(call.call_count, 1)

    def test_unreachable_nexus_trusts_only_a_recent_answer_not_the_lease(self):
        from nexus_auth import service
        down = NexusError(503, "nexus_unreachable", "x")
        stale = self.link(last_checked_at=timezone.now() - timedelta(hours=2), lease_until=timezone.now() + timedelta(days=7))
        with mock.patch("nexus_auth.client.call", side_effect=down):
            self.assertFalse(service.revalidate(stale))
        stale.last_checked_at = timezone.now() - timedelta(minutes=5)
        stale.save()
        with mock.patch("nexus_auth.client.call", side_effect=down):
            self.assertTrue(service.revalidate(stale))

    def test_pairing_refused_when_nexus_no_longer_authorises(self):
        link = self.link(last_checked_at=timezone.now() - timedelta(minutes=5))
        user = link.user
        proof = secrets.token_urlsafe(48)
        row = ConnectorEnrollment.objects.create(installation_id=uuid.uuid4(), poll_hash="p", proof_hash=hashlib.sha256(proof.encode()).hexdigest(),
                                                 expires_at=timezone.now() + timedelta(hours=1))
        c = APIClient(); c.force_authenticate(user)
        err = NexusError(401, "session_revoked", "x")
        with mock.patch("nexus_auth.client.call", side_effect=err):
            r = c.post("/api/gst-tally/local-agent/pair/", {"enrollment_id": str(row.enrollment_id), "proof": proof}, format="json",
                       HTTP_X_DEVICE_FINGERPRINT="fp")
        self.assertEqual((r.status_code, r.json()["code"]), (403, "DEVICE_NOT_AUTHORIZED"))
        row.refresh_from_db()
        self.assertIsNone(row.owner_id)


class DetectAndPairRegressionTests(APITestCase):
    """Registration-time endpoints: serial detection is public (no login/pairing), a bad pairing is a 400 with a precise code,
    and the security throttle answers 429 with Retry-After (the frontend honours it and stops sending)."""
    def setUp(self):
        cache.clear()

    def test_detect_is_public_and_reports_connector_offline_without_inventing_a_serial(self):
        r = self.client.get("/api/nexus/tally/detect/", HTTP_X_DEVICE_FINGERPRINT="fp1")
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.data["detected"])
        self.assertNotIn("tally_serial", r.data)

    def test_pair_with_unknown_enrollment_is_400_pairing_invalid(self):
        r = self.client.post("/api/nexus/connector/pair/", {"enrollment_id": str(uuid.uuid4()), "proof": "x"}, format="json", HTTP_X_DEVICE_FINGERPRINT="fp1")
        self.assertEqual((r.status_code, r.data["code"]), (400, "pairing_invalid"))

    def test_security_throttle_returns_429_with_retry_after(self):
        last = None
        for _ in range(125):
            last = self.client.get("/api/nexus/tally/detect/", HTTP_X_DEVICE_FINGERPRINT="fp1")
        self.assertEqual(last.status_code, 429)
        self.assertTrue(int(last["Retry-After"]) > 0)
