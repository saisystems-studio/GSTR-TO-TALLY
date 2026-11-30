from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from nexus_universal import client, mirror, routing

_NOT_FOUND = mock.patch("nexus_universal.routing.nexus_customer", return_value=None)
from nexus_universal.models import UniversalRegistration

ON = dict(NEXUS_UNIVERSAL_ENABLED=True, NEXUS_UNIVERSAL_CLIENT_ID="id",
          NEXUS_UNIVERSAL_CLIENT_SECRET="sec", NEXUS_UNIVERSAL_PROJECT_CODE="P")
BODY = {"external_customer_id": "GSTR-1", "customer_name": "Kumar", "email": "a@b.co", "contact_number": "9876543210"}
FORM = {"name": "Kumar", "email": "a@b.co", "contact_number": "9876543210"}


@override_settings(**ON)
class RegistrationTests(TestCase):
    def setUp(self):
        _NOT_FOUND.start(); self.addCleanup(_NOT_FOUND.stop)
        cache.clear()
        self.c = APIClient()

    def test_pending_review_stored_and_deduped(self):
        with mock.patch("nexus_universal.client.call", return_value={"status": "PENDING_REVIEW", "_http_status": 202}) as m:
            r = self.c.post("/api/nexus-universal/register/", BODY, format="json")
            self.assertEqual(r.status_code, 202)
            r2 = self.c.post("/api/nexus-universal/register/", BODY, format="json")
        self.assertEqual(r2.status_code, 409)
        self.assertEqual(m.call_count, 1)
        self.assertEqual(UniversalRegistration.objects.get().status, "PENDING_REVIEW")

    def test_registered_stores_reference(self):
        with mock.patch("nexus_universal.client.call", return_value={"status": "REGISTERED", "customer_id": 12, "license_type": "TRIAL", "license_state": "ACTIVE"}):
            self.assertEqual(self.c.post("/api/nexus-universal/register/", BODY, format="json").status_code, 201)
        r = UniversalRegistration.objects.get()
        self.assertEqual((r.nexus_customer_id, r.license_state), ("12", "ACTIVE"))

    def test_already_registered_409_recorded(self):
        e = client.UniversalError(409, "CUSTOMER_ALREADY_REGISTERED", "d", {"customer_id": 7})
        with mock.patch("nexus_universal.client.call", side_effect=e):
            self.assertEqual(self.c.post("/api/nexus-universal/register/", BODY, format="json").status_code, 409)
        self.assertEqual(UniversalRegistration.objects.get().status, "ALREADY_REGISTERED")

    def test_failure_recorded_and_retryable(self):
        with mock.patch("nexus_universal.client.call", side_effect=client.UniversalError(502, "unreachable", "x")):
            self.c.post("/api/nexus-universal/register/", BODY, format="json")
        reg = UniversalRegistration.objects.get()
        self.assertEqual(reg.status, "FAILED")
        self.assertIsNotNone(reg.next_retry_at)
        with mock.patch("nexus_universal.client.call") as blocked:  # inside the backoff window: not re-sent
            self.c.post("/api/nexus-universal/register/", BODY, format="json")
        blocked.assert_not_called()
        UniversalRegistration.objects.update(next_retry_at=timezone.now() - timedelta(seconds=1))
        with mock.patch("nexus_universal.client.call", return_value={"status": "REGISTERED"}) as m:
            self.c.post("/api/nexus-universal/register/", BODY, format="json")
        self.assertEqual(m.call_count, 1)

    def test_status_refresh_promotes_pending_to_registered(self):
        reg = UniversalRegistration.objects.create(external_customer_id="GSTR-1", status="PENDING_REVIEW")
        with mock.patch("nexus_universal.client.call", return_value={"state": "ACTIVE", "license_type": "TRIAL", "customer_id": 12}):
            mirror.refresh_status(reg)
        reg.refresh_from_db()
        self.assertEqual((reg.status, reg.license_state), ("REGISTERED", "ACTIVE"))


@override_settings(**ON)
class RoutingTests(TestCase):
    def setUp(self):
        _NOT_FOUND.start(); self.addCleanup(_NOT_FOUND.stop)
    def test_default_mode_is_legacy(self):
        from django.conf import settings
        self.assertEqual(settings.NEXUS_INTEGRATION_MODE, "LEGACY")
        self.assertFalse(routing.is_universal())

    @override_settings(NEXUS_INTEGRATION_MODE="UNIVERSAL")
    def test_universal_pending_message_and_store(self):
        with mock.patch("nexus_universal.client.call", return_value={"status": "PENDING_REVIEW", "_http_status": 202}):
            r = routing.register_universal(FORM, "123456789")
        self.assertEqual((r.status_code, r.data["code"]), (202, "pending_admin_approval"))
        self.assertEqual(UniversalRegistration.objects.get().external_customer_id, "GSTR-123456789")

    @override_settings(NEXUS_INTEGRATION_MODE="UNIVERSAL")
    def test_network_failure_queued_then_retried(self):
        with mock.patch("nexus_universal.client.call", side_effect=client.UniversalError(502, "unreachable", "x")):
            r = routing.register_universal(FORM, "123456789")
        self.assertEqual((r.status_code, r.data["code"]), (202, "registration_queued"))
        self.assertEqual(UniversalRegistration.objects.get().status, "FAILED")
        from datetime import timedelta
        from django.utils import timezone
        UniversalRegistration.objects.update(next_retry_at=timezone.now() - timedelta(seconds=1))
        with mock.patch("nexus_universal.client.call", return_value={"status": "REGISTERED", "customer_id": 5}) as m:
            mirror.retry_failed()  # another customer's request triggers the outbox retry
        self.assertEqual(UniversalRegistration.objects.get(external_customer_id="GSTR-123456789").status, "REGISTERED")
        self.assertEqual(m.call_count, 1)

    @override_settings(NEXUS_INTEGRATION_MODE="UNIVERSAL", NEXUS_UNIVERSAL_ENABLED=False)
    def test_universal_unconfigured_no_fallback(self):
        r = routing.register_universal(FORM, "1")
        self.assertEqual(r.status_code, 503)
        self.assertEqual(UniversalRegistration.objects.count(), 0)

    @override_settings(NEXUS_INTEGRATION_MODE="UNIVERSAL")
    def test_legacy_view_skips_legacy_call_in_universal_mode(self):
        from nexus_auth import views as nv
        with mock.patch.object(nv, "call") as legacy, mock.patch.object(nv, "detected_tally", return_value={"detected": True, "tally_serial": "123456789"}),                 mock.patch("nexus_universal.client.call", return_value={"status": "REGISTERED"}):
            r = APIClient().post("/api/nexus/register/", FORM, format="json")
        legacy.assert_not_called()
        self.assertEqual(r.status_code, 201)

    def test_legacy_mode_never_calls_universal(self):
        from nexus_auth import views as nv
        with mock.patch.object(nv, "call", return_value={"ok": 1}) as legacy, mock.patch.object(nv, "detected_tally", return_value={"detected": True, "tally_serial": "123456789"}),                 mock.patch("nexus_universal.client.call") as uni:
            r = APIClient().post("/api/nexus/register/", FORM, format="json")
        legacy.assert_called_once()
        uni.assert_not_called()
        self.assertEqual(r.status_code, 201)


@override_settings(**ON)
class OutboxPolicyTests(TestCase):
    def test_backoff_blocks_immediate_retry(self):
        UniversalRegistration.objects.create(external_customer_id="GSTR-9", status="FAILED", attempts=1, next_retry_at=timezone.now() + timedelta(hours=1))
        with mock.patch("nexus_universal.client.call") as m:
            mirror.retry_failed()
        m.assert_not_called()

    def test_max_attempts_becomes_permanent_and_stops(self):
        UniversalRegistration.objects.create(external_customer_id="GSTR-9", status="FAILED", attempts=mirror.MAX_ATTEMPTS - 1)
        mirror.apply_result({"external_customer_id": "GSTR-9"}, err=client.UniversalError(502, "unreachable", "x"))
        self.assertEqual(UniversalRegistration.objects.get().status, "PERMANENT_FAILURE")
        with mock.patch("nexus_universal.client.call") as m:
            _, perm = mirror.retry_failed()
        m.assert_not_called()
        self.assertEqual(len(perm), 1)

    def test_validation_error_is_permanent(self):
        mirror.apply_result({"external_customer_id": "GSTR-8"}, err=client.UniversalError(422, "VALIDATION_ERROR", "bad"))
        self.assertEqual(UniversalRegistration.objects.get().status, "PERMANENT_FAILURE")


@override_settings(**ON)
class ConcurrencyAndPolicyTests(TestCase):
    def setUp(self):
        _NOT_FOUND.start(); self.addCleanup(_NOT_FOUND.stop)
    def test_second_worker_cannot_send_while_first_holds_claim(self):
        UniversalRegistration.objects.create(external_customer_id="GSTR-5", status="SENDING", claimed_at=timezone.now())
        with mock.patch("nexus_universal.client.call") as m:
            reg, data, err = mirror.register({"external_customer_id": "GSTR-5"})
        m.assert_not_called()
        self.assertEqual((data, err), (None, None))

    def test_stale_claim_released_and_retried(self):
        UniversalRegistration.objects.create(external_customer_id="GSTR-5", customer_name="K", status="SENDING", claimed_at=timezone.now() - timedelta(minutes=30))
        with mock.patch("nexus_universal.client.call", return_value={"status": "REGISTERED"}) as m:
            mirror.retry_failed()
        self.assertEqual(m.call_count, 1)
        self.assertEqual(UniversalRegistration.objects.get().status, "REGISTERED")

    def test_exactly_one_nexus_call_for_repeated_submits(self):
        with mock.patch("nexus_universal.client.call", return_value={"status": "PENDING_REVIEW", "_http_status": 202}) as m:
            for _ in range(3):
                routing.register_universal(FORM, "123456789")
        self.assertEqual(m.call_count, 1)

    def test_retry_job_checks_pending_review_and_promotes(self):
        UniversalRegistration.objects.create(external_customer_id="GSTR-7", status="PENDING_REVIEW")
        with mock.patch("nexus_universal.client.call", return_value={"state": "ACTIVE", "license_type": "TRIAL", "customer_id": 3}):
            mirror.retry_failed()
        self.assertEqual(UniversalRegistration.objects.get().status, "REGISTERED")

    @override_settings(NEXUS_INTEGRATION_MODE="UNIVERSAL")
    def test_stale_local_legacy_link_never_blocks_but_live_nexus_account_does(self):
        from django.contrib.auth import get_user_model
        from nexus_auth.models import NexusLink
        u = get_user_model().objects.create(username="legacy")
        NexusLink.objects.create(user=u, nexus_user_id="123456789", client_device_id="D", license={"authorized": True}, token_enc="x")
        with mock.patch("nexus_universal.client.call", return_value={"status": "REGISTERED", "customer_id": 1, "license_type": "TRIAL", "license_state": "ACTIVE"}) as m:
            self.assertEqual(routing.register_universal(FORM, "123456789").status_code, 201)   # Nexus says: not found -> eligible
        m.assert_called_once()
        with mock.patch("nexus_universal.routing.nexus_customer", return_value={"state": "INACTIVE"}), mock.patch("nexus_universal.client.call") as m2:
            r = routing.register_universal(FORM, "123456789")
        m2.assert_not_called(); self.assertEqual((r.status_code, r.data["code"]), (409, "account_exists"))   # ACTIVE/INACTIVE: never re-registered

    @override_settings(NEXUS_INTEGRATION_MODE="UNIVERSAL")
    def test_deleted_in_nexus_with_stale_local_row_is_not_silently_reused(self):
        UniversalRegistration.objects.create(external_customer_id="GSTR-123456789", status="REGISTERED")
        with mock.patch("nexus_universal.client.call", side_effect=client.UniversalError(409, "CUSTOMER_ALREADY_REGISTERED", "x", {"customer_id": 9})):
            r = routing.register_universal(FORM, "123456789")
        self.assertEqual((r.status_code, r.data["code"]), (409, "account_deleted"))   # soft-deleted: admin must Restore; protection kept

    @override_settings(NEXUS_INTEGRATION_MODE="UNIVERSAL")
    def test_nexus_unreachable_is_503_not_a_local_decision(self):
        with mock.patch("nexus_universal.routing.nexus_customer", side_effect=client.UniversalError(502, "unreachable", "x")):
            self.assertEqual(routing.register_universal(FORM, "123456789").status_code, 503)

    @override_settings(NEXUS_INTEGRATION_MODE="UNIVERSAL")
    def test_register_requires_verified_tally_serial(self):
        from nexus_auth import views as nv
        with mock.patch.object(nv, "detected_tally", return_value={"detected": False, "code": "tally_not_running", "message": "x"}), \
                mock.patch("nexus_universal.client.call") as m:
            r = APIClient().post("/api/nexus/register/", FORM, format="json")
        self.assertEqual(r.status_code, 409)
        m.assert_not_called()
        self.assertEqual(UniversalRegistration.objects.count(), 0)

    @override_settings(NEXUS_INTEGRATION_MODE="UNIVERSAL")
    def test_validation_error_surfaces_fields(self):
        e = client.UniversalError(422, "VALIDATION_ERROR", "bad", {"fields": {"email": ["Enter a valid email."]}})
        with mock.patch("nexus_universal.client.call", side_effect=e):
            r = routing.register_universal(FORM, "123456789")
        self.assertEqual(r.status_code, 422)
        self.assertIn("email", r.data["errors"])


@override_settings(**ON)
class SyncTimestampTests(TestCase):
    def test_last_synced_set_on_success_not_on_failure(self):
        mirror.apply_result({"external_customer_id": "GSTR-1"}, err=client.UniversalError(502, "unreachable", "x"))
        self.assertIsNone(UniversalRegistration.objects.get().last_synced_at)
        mirror.apply_result({"external_customer_id": "GSTR-1"}, data={"status": "REGISTERED", "customer_id": 1})
        self.assertIsNotNone(UniversalRegistration.objects.get().last_synced_at)


@override_settings(**ON, NEXUS_INTEGRATION_MODE="UNIVERSAL")
class ValidationRetryTests(TestCase):
    def setUp(self):
        _NOT_FOUND.start(); self.addCleanup(_NOT_FOUND.stop); cache.clear()

    def test_bad_name_is_rejected_before_any_record_or_nexus_call(self):
        with mock.patch("nexus_universal.client.call") as m:
            r = routing.register_universal({**FORM, "name": "1234"}, "123456789")
        self.assertEqual((r.status_code, r.data["code"]), (422, "validation_error"))
        self.assertIn("name", r.data["errors"]); self.assertIn("full name", r.data["detail"])
        m.assert_not_called(); self.assertEqual(UniversalRegistration.objects.count(), 0)

    def test_422_from_nexus_shows_field_error_and_corrected_form_is_sent(self):
        err = client.UniversalError(422, "VALIDATION_ERROR", "Validation failed", {"fields": {"contact_number": ["Enter a 10 digit mobile number."]}})
        with mock.patch("nexus_universal.client.call", side_effect=err):
            r = routing.register_universal({**FORM, "contact_number": "123"}, "123456789")
        self.assertEqual((r.status_code, r.data["detail"]), (422, "Enter a 10 digit mobile number."))
        self.assertEqual(UniversalRegistration.objects.get().status, "PERMANENT_FAILURE")
        with mock.patch("nexus_universal.client.call", return_value={"status": "REGISTERED", "customer_id": 4, "license_type": "TRIAL", "license_state": "ACTIVE"}) as ok:
            r2 = routing.register_universal(FORM, "123456789")   # corrected submission, same serial
        self.assertEqual(r2.status_code, 201); ok.assert_called_once()
        reg = UniversalRegistration.objects.get()
        self.assertEqual((reg.status, reg.contact_number), ("REGISTERED", FORM["contact_number"]))

    def test_successful_registration_is_never_reset_by_a_resubmission(self):
        UniversalRegistration.objects.create(external_customer_id="GSTR-123456789", status="REGISTERED", last_synced_at=timezone.now())
        with mock.patch("nexus_universal.client.call") as m:
            routing.register_universal(FORM, "123456789")
        m.assert_not_called(); self.assertEqual(UniversalRegistration.objects.get().status, "REGISTERED")


@override_settings(**ON)
class TallyDetailsTests(TestCase):
    TALLY = {"serial": "123456789", "edition": "Gold", "license_admin": "a@b.co", "gstin": "33ABCDE1234F1Z5", "company_name": "ACME"}

    def setUp(self):
        _NOT_FOUND.start(); self.addCleanup(_NOT_FOUND.stop)
        cache.clear()

    def test_tally_object_sent_and_201_message_asks_for_email(self):
        with mock.patch("nexus_universal.client.call", return_value={"status": "REGISTERED", "customer_id": 1}) as m:
            r = routing.register_universal(FORM, "123456789", self.TALLY)
        self.assertEqual(r.status_code, 201)
        self.assertEqual(m.call_args[0][1]["tally"], self.TALLY)
        self.assertIn("check your email", r.data["detail"].lower())
        self.assertNotIn("Admin Approval", r.data["detail"])

    def test_202_pending_tally_submits_details_then_registers(self):
        calls = []

        def fake(name, body=None, idempotency_key=None):
            calls.append(name)
            if name == "register":
                return {"status": "PENDING_TALLY_VERIFICATION", "_http_status": 202, "problems": ["TSS"]}
            return {"status": "REGISTERED", "customer_id": 5}
        with mock.patch("nexus_universal.client.call", side_effect=fake):
            r = routing.register_universal(FORM, "123456789", self.TALLY)
        self.assertEqual((r.status_code, calls), (201, ["register", "tally_submit"]))
        self.assertEqual(UniversalRegistration.objects.get().status, "REGISTERED")

    def test_still_pending_shows_tally_problems_not_admin_approval(self):
        def fake(name, body=None, idempotency_key=None):
            return {"status": "PENDING_TALLY_VERIFICATION", "_http_status": 202, "problems": ["TSS is not active."]}
        with mock.patch("nexus_universal.client.call", side_effect=fake):
            r = routing.register_universal(FORM, "123456789", {"serial": "123456789"})
        self.assertEqual((r.status_code, r.data["code"]), (202, "tally_verification_pending"))
        self.assertNotIn("Admin Approval", r.data["detail"])

    def test_obsolete_mapping_reconciled_then_reregistered(self):
        UniversalRegistration.objects.create(external_customer_id="GSTR-123456789", status="REGISTERED")
        def fake(name, body=None, idempotency_key=None):
            return {"results": {"GSTR-123456789": "PURGED"}} if name == "reconcile" else {"status": "REGISTERED"}
        with mock.patch("nexus_universal.client.call", side_effect=fake):
            r = routing.register_universal(FORM, "123456789", self.TALLY)
        self.assertEqual(r.status_code, 201)


class TallyDetailsBuildTests(TestCase):
    def test_built_only_from_connector_values(self):
        from nexus_auth.views import tally_details
        t = tally_details({"tally_serial": "776776311", "identity": {"edition": "TallyPrime Silver", "license_administrator": "a@b.co",
                           "tss_status": "Active", "company_name": "ACME", "company_gstin": "33ABCDE1234F1Z5"}})
        self.assertEqual(t, {"serial": "776776311", "edition": "Silver", "license_admin": "a@b.co", "gstin": "33ABCDE1234F1Z5", "company_name": "ACME"})  # IsLicensedMode-style status is never turned into TSS
        self.assertEqual(tally_details({"tally_serial": "776776311", "identity": {}}), {"serial": "776776311"})


class PairedAgentPayloadTests(TestCase):
    def test_heartbeat_edition_and_admin_reach_tally_payload(self):
        from django.utils import timezone
        from gst_tally.models import LocalTallyAgent
        from nexus_auth import views
        ag = LocalTallyAgent(tally_reachable=True, detected_serial="776776311", detected_company_name="ACME", detected_company_gstin="33ABCDE1234F1Z5",
                             identity={"edition": "TallyPrime Silver", "license_administrator": "a@b.co"}, last_seen_at=timezone.now())
        with mock.patch.object(views, "fingerprint", return_value="fp"), mock.patch.object(views, "fresh_discovery", return_value=None), \
                mock.patch.object(views, "online", return_value=True), mock.patch.object(views.LocalTallyAgent.objects, "filter") as f:
            f.return_value.order_by.return_value.first.return_value = ag
            t = views.tally_details(views.detected_tally(mock.Mock(META={})))
        self.assertEqual((t["serial"], t["edition"], t["license_admin"], t["company_name"], t["gstin"]), ("776776311", "Silver", "a@b.co", "ACME", "33ABCDE1234F1Z5"))
