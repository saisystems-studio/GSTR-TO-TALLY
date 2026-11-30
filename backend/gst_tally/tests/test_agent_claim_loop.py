"""Connector side of the claim loop: every attempt re-reads Tally and sends the latest serial/GSTIN."""
import importlib.util
import sys
import urllib.error
from pathlib import Path
from unittest import TestCase, mock

AGENT = Path(__file__).resolve().parents[3] / 'local-tally-agent' / 'tally_local_agent.py'
sys.path.insert(0, str(AGENT.parent))
spec = importlib.util.spec_from_file_location('tally_local_agent_claim_test', AGENT)
agent = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = agent
spec.loader.exec_module(agent)


class AgentClaimLoopTests(TestCase):
    def setUp(self):
        self.config = {'installation_id': 'i', 'enrollment': {'enrollment_id': 'e', 'poll': 'p', 'proof': 'x', 'token': 'T' * 64,
                                                               'created': __import__('time').time()}}
        patcher = mock.patch.object(agent, 'save_private'); patcher.start(); self.addCleanup(patcher.stop)
        patcher = mock.patch.object(agent, 'read_license_meta', return_value={}); patcher.start(); self.addCleanup(patcher.stop)

    def run_enroll(self, identity, claim):
        sent = []
        def fake_api(origin, path, payload=None, token=''):
            sent.append((path, payload))
            if path.endswith('enroll/claim/'):
                if isinstance(claim, Exception):
                    raise claim
                return claim
            return 200, {}
        with mock.patch.object(agent, 'read_tally_identity', return_value=identity), mock.patch.object(agent, 'api', fake_api):
            agent.enroll('http://127.0.0.1:8000', self.config)
        return [p for path, p in sent if path.endswith('enroll/claim/')][0]

    def test_serial_unavailable_then_ready_then_paired(self):
        none = {'tally_reachable': False, 'tally_serial': '', 'company_gstin': ''}
        payload = self.run_enroll(none, (202, {'reason_code': 'TALLY_SERIAL_UNAVAILABLE'}))
        self.assertEqual(payload['tally_serial'], '')
        self.assertEqual(agent.HEALTH['claim']['reason_code'], 'TALLY_SERIAL_UNAVAILABLE')
        self.assertFalse(self.config.get('token'))
        ready = {'tally_reachable': True, 'tally_serial': '412345678', 'company_gstin': '29ABCDE1234F1Z5'}
        payload = self.run_enroll(ready, (200, {'tally_serial': '412345678', 'company_gstin': '29ABCDE1234F1Z5'}))
        self.assertEqual((payload['tally_serial'], payload['company_gstin']), ('412345678', '29ABCDE1234F1Z5'))
        self.assertEqual(self.config['token'], 'T' * 64)          # persisted only after credentials were issued
        self.assertNotIn('enrollment', self.config)

    def test_expired_enrollment_is_discarded(self):
        err = urllib.error.HTTPError('u', 410, 'Gone', {}, None)
        self.run_enroll({'tally_reachable': True, 'tally_serial': '1', 'company_gstin': ''}, err)
        self.assertNotIn('enrollment', self.config)
        self.assertEqual(agent.HEALTH['claim']['reason_code'], 'ENROLLMENT_EXPIRED')
        self.assertFalse(self.config.get('token'))


class LicenseDetailsTests(TestCase):
    def test_silver_gold_email_and_tss_unavailable(self):
        for meta, edition in (({'edition': 'TallyPrime Silver', 'license_administrator': 'a@x.com'}, 'Silver'),
                              ({'edition': 'TallyPrime Gold'}, 'Gold'), ({}, '')):
            d = agent.read_license_details(lambda m=meta: m)
            self.assertEqual(d['edition'], edition)
            self.assertIsNone(d['tss_valid_until'])
            self.assertEqual(d['tss_read_status'], 'UNAVAILABLE')   # never fabricated
        self.assertEqual(agent.read_license_details(lambda: {'license_administrator': 'a@x.com'})['administrator_email'], 'a@x.com')

    def test_public_health_license_never_has_admin_email(self):
        d = agent.read_license_details(lambda: {'edition': 'TallyPrime Gold', 'license_administrator': 'a@x.com'})
        self.assertNotIn('administrator_email', agent.public_license(d))

    def test_stale_when_tally_goes_away(self):
        agent.LICENSE_CACHE.clear()
        agent.HEALTH['tally'] = {'reachable': True, 'serial': '555111222'}
        with mock.patch.object(agent, 'read_license_meta', return_value={'edition': 'TallyPrime Silver'}):
            agent.refresh_license()
        self.assertFalse(agent.LICENSE_CACHE['public']['stale'])
        agent.HEALTH['tally'] = {'reachable': False, 'serial': ''}
        agent.refresh_license()
        self.assertTrue(agent.LICENSE_CACHE['public']['stale'])
        self.assertEqual(agent.LICENSE_CACHE['public']['edition'], 'Silver')
        agent.LICENSE_CACHE.clear(); agent.HEALTH['tally'] = None


class GstinParsingTests(TestCase):
    def company(self, xml):
        import xml.etree.ElementTree as ET
        return ET.fromstring(xml)

    def test_company_level_and_multi_registration(self):
        one = self.company('<COMPANY><GSTREGISTRATIONNUMBER>29ABCDE1234F1Z5</GSTREGISTRATIONNUMBER></COMPANY>')
        self.assertEqual(agent.company_gstins(one), ['29ABCDE1234F1Z5'])
        many = self.company('<COMPANY><GSTREGISTRATIONS.LIST><GSTREGNUMBER>29ABCDE1234F1Z5</GSTREGNUMBER></GSTREGISTRATIONS.LIST>'
                            '<GSTREGISTRATIONS.LIST><GSTREGNUMBER>33ABCDE1234F1Z7</GSTREGNUMBER></GSTREGISTRATIONS.LIST></COMPANY>')
        self.assertEqual(len(agent.company_gstins(many)), 2)
        self.assertEqual(agent.company_gstins(self.company('<COMPANY><GSTREGNUMBER>junk</GSTREGNUMBER></COMPANY>')), [])

    def test_reads_identity_from_tally_xml(self):
        xml = ('<ENVELOPE><BODY><DATA><COLLECTION><COMPANY NAME="Co"><STATENAME>Kerala</STATENAME>'
               '<GSTREGISTRATIONS.LIST><GSTREGNUMBER>32ABCDE1234F1Z9</GSTREGNUMBER></GSTREGISTRATIONS.LIST></COMPANY></COLLECTION></DATA></BODY></ENVELOPE>')
        with mock.patch.object(agent, 'tally_post', side_effect=[xml.encode(), b'<ENVELOPE><HEADER><STATUS>1</STATUS></HEADER><BODY><DATA><RESULT>412345678</RESULT></DATA></BODY></ENVELOPE>']):
            ident = agent.read_tally_identity()
        self.assertEqual((ident['company_name'], ident['company_gstin'], ident['tally_serial']), ('Co', '32ABCDE1234F1Z9', '412345678'))
