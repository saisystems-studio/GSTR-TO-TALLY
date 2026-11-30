"""Real Connector code + real TallyPrime (read-only) + live Django server: pair -> claim -> credentials -> heartbeat -> status.
The serial/GSTIN are whatever Tally reports; nothing is hardcoded. The licence is created only from those detected values
(standing in for Nexus authorisation). Skipped when Tally is not reachable. PREREQUISITE for the full path: a GST-registered
company with a GSTIN must be open in TallyPrime; otherwise the exact COMPANY_GSTIN_NOT_DETECTED reason is asserted."""
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import LiveServerTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from gst_tally.models import ConnectorEnrollment, ProductLicense
from nexus_auth.tests.test_register_detection import load_agent, tally_up


@override_settings(ALLOWED_HOSTS=['*'])
class LivePairingE2E(LiveServerTestCase):
    def test_pair_claim_credentials_heartbeat_status(self):
        if not tally_up():
            self.skipTest('TallyPrime is not running on 127.0.0.1:9000')
        cache.clear()
        agent = load_agent()
        user = get_user_model().objects.create_user('e2e', 'e2e@example.com', 'pw-12345-x')
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(agent, 'CONFIG_PATH', Path(tmp) / 'config.dat'), \
                mock.patch.object(agent.save_private, '__defaults__', (lambda b: b,)), mock.patch.object(agent, 'unprotect', lambda b: b):
            config = {'installation_id': '11111111-2222-4333-8444-555555555556'}
            agent.enroll(self.live_server_url, config)                     # enrol; claim is pending (nobody signed in)
            self.assertEqual(agent.HEALTH['claim']['reason_code'], 'SIGN_IN_REQUIRED')
            ConnectorEnrollment.objects.filter(enrollment_id=config['enrollment']['enrollment_id']).update(owner=user, browser_device='fp-e2e')
            identity = agent.read_tally_identity()
            serial, gstin = identity['tally_serial'], identity['company_gstin']
            if not (serial and gstin):
                agent.enroll(self.live_server_url, config)
                expected = 'TALLY_SERIAL_UNAVAILABLE' if not serial else ('MULTIPLE_COMPANIES_OPEN' if identity.get('companies_open', 0) > 1 else 'COMPANY_GSTIN_NOT_DETECTED')
                print('E2E PREREQUISITE MISSING ->', expected)
                self.assertEqual(agent.HEALTH['claim']['reason_code'], expected)
                self.assertFalse(config.get('token'))
                return
            ProductLicense.objects.create(customer=user, activation_key_hash='9' * 64, licensed_gstin=gstin, licensed_tally_serial=serial,
                                          status='ACTIVE', allowed_devices=1, expiry_date=timezone.localdate() + timedelta(days=30))
            agent.enroll(self.live_server_url, config)
            self.assertTrue(config.get('token'))
            self.assertEqual((config['scope']['tally_serial'], config['scope']['company_gstin']), (serial, gstin))
            _, hb = agent.api(self.live_server_url, agent.API_PREFIX + 'heartbeat/', agent.read_tally_identity(gstin), config['token'])
            self.assertTrue(hb.get('verified'), hb)
            client = APIClient(); client.force_authenticate(user)
            status = client.get('/api/gst-tally/local-agent/status/', HTTP_X_DEVICE_ID='fp-e2e').json()
            self.assertTrue(status['pairing_persisted'])
            print('E2E OK ->', {k: status.get(k) for k in ('status', 'pairing_persisted', 'connected')})
