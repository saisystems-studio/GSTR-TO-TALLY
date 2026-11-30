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
