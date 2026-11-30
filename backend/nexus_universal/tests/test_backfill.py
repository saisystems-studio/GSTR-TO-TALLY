from io import StringIO
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from nexus_auth.models import NexusLink
from nexus_universal import client
from nexus_universal.models import UniversalRegistration


@override_settings(NEXUS_UNIVERSAL_ENABLED=True)
class BackfillTests(TestCase):
    def setUp(self):
        u = get_user_model().objects.create_user("legacy1", email="a@b.co", password="x")
        NexusLink.objects.create(user=u, nexus_user_id="776776311", client_device_id="d", license={})

    def test_dry_run_sends_nothing(self):
        out = StringIO()
        with patch.object(client, "call") as call:
            call_command("universal_backfill", stdout=out)
        call.assert_not_called(); self.assertIn("GSTR-776776311", out.getvalue())

    def test_execute_is_disabled_so_no_second_trial_is_ever_created(self):
        from django.core.management import CommandError
        with patch.object(client, "call") as call:
            with self.assertRaises(CommandError):
                call_command("universal_backfill", "--execute", stdout=StringIO())
        call.assert_not_called(); self.assertEqual(UniversalRegistration.objects.count(), 0)


class ExternalIdReconcileTests(TestCase):
    def test_not_found_by_external_id_is_retried_by_serial_only(self):
        from nexus_universal import mirror
        calls = []
        def fake(op, body, **kw):
            calls.append(body)
            if "external_customer_id" in body:
                raise client.UniversalError(404, "CUSTOMER_NOT_FOUND", "x")
            return {"state": "ACTIVE", "license_type": "ONE_YEAR", "customer_id": 5}
        with patch.object(client, "call", side_effect=fake):
            self.assertEqual(mirror._validate("GSTR-776776311")["state"], "ACTIVE")
        self.assertEqual(calls[1], {"serial_number": "776776311"})


class UniversalResetGuardTests(TestCase):
    @override_settings(NEXUS_INTEGRATION_MODE="UNIVERSAL")
    def test_universal_only_serial_gets_explicit_503_not_a_silent_legacy_call(self):
        from rest_framework.test import APIClient
        with patch("nexus_auth.views.call") as legacy:
            r = APIClient().post("/api/nexus/password/forgot/", {"identifier": "776776311"}, format="json")
        self.assertEqual((r.status_code, r.data["code"]), (503, "universal_reset_unavailable")); legacy.assert_not_called()

    @override_settings(NEXUS_INTEGRATION_MODE="LEGACY")
    def test_legacy_mode_unchanged(self):
        from rest_framework.test import APIClient
        with patch("nexus_auth.views.call", return_value={"ok": True}) as legacy:
            APIClient().post("/api/nexus/password/forgot/", {"identifier": "776776311"}, format="json")
        legacy.assert_called()
