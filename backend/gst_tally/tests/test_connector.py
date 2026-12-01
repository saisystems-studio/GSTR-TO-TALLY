import hashlib
import secrets
import uuid
from datetime import timedelta
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from gst_tally.models import ProductLicense, LicensedDevice, LocalTallyAgent, LocalTallyJob, GSTImportBatch


@override_settings(TALLY_LOCAL_AGENT_REQUIRED=True)
class ConnectorTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user('connector-owner')
        self.other = get_user_model().objects.create_user('other-owner')
        self.license = ProductLicense.objects.create(customer=self.user, activation_key_hash='a'*64,
            licensed_gstin='33AFHPM6103Q1Z8', licensed_tally_serial='123456', status='ACTIVE',
            expiry_date=timezone.localdate()+timedelta(days=30))
        self.device = LicensedDevice.objects.create(license=self.license, device_fingerprint='browser-one')
        self.token = secrets.token_urlsafe(48)
        self.agent = LocalTallyAgent.objects.create(device=self.device,
            token_hash=hashlib.sha256(self.token.encode()).hexdigest(), browser_device='browser-one')
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        self.robot = APIClient()
        self.robot.credentials(HTTP_X_TALLY_AGENT_TOKEN=self.token)
        self.batch = GSTImportBatch.objects.create(uploaded_by=self.user, file_name='a.json',
            file_type='JSON', company_gstin=self.license.licensed_gstin, product_license=self.license)

    def heartbeat(self, **changes):
        return self.robot.post('/api/gst-tally/local-agent/heartbeat/', {
            'tally_reachable': True, 'company_name': 'Example',
            'company_gstin': self.license.licensed_gstin, 'tally_serial': '123456', **changes}, format='json')

    def test_wrong_company_is_connected_but_not_verified(self):
        from gst_tally.models import ProductLicense
        ProductLicense.objects.all().update(company_restricted=True)
        self.heartbeat(company_gstin='27AAPFU0939F1ZV')
        result = self.client.get('/api/gst-tally/local-agent/status/', HTTP_X_DEVICE_ID='browser-one').json()
        self.assertTrue(result['tally_reachable'])
        self.assertFalse(result['verified'])
        self.assertEqual(result['status'], 'Company Verification Required')

    def test_status_never_selects_another_browser_device(self):
        self.heartbeat()
        result = self.client.get('/api/gst-tally/local-agent/status/', HTTP_X_DEVICE_ID='unknown').json()
        self.assertFalse(result['connected'])

    def test_stale_heartbeat_cannot_claim(self):
        self.heartbeat()
        LocalTallyAgent.objects.filter(pk=self.agent.pk).update(last_seen_at=timezone.now()-timedelta(minutes=5))
        self.assertEqual(self.robot.post('/api/gst-tally/local-agent/next-job/').status_code, 409)

    def test_result_requires_claim_and_real_response(self):
        job = LocalTallyJob.objects.create(agent=self.agent, batch=self.batch, idempotency_key='b'*64)
        url = f'/api/gst-tally/local-agent/jobs/{job.job_id}/result/'
        self.assertEqual(self.robot.post(url, {'success': True}, format='json').status_code, 409)
        job.status = LocalTallyJob.SENDING
        job.save()
        self.assertEqual(self.robot.post(url, {'success': True}, format='json').status_code, 400)

    def test_revoked_license_cannot_claim(self):
        self.heartbeat()
        self.license.status = 'REVOKED'
        self.license.save()
        self.assertEqual(self.robot.post('/api/gst-tally/local-agent/next-job/').status_code, 403)

    def test_enrollment_separates_browser_proof_and_connector_secret(self):
        self.agent.device.delete()
        public = APIClient()
        install = str(uuid.uuid4())
        poll = secrets.token_urlsafe(48)
        proof = secrets.token_urlsafe(48)
        token = secrets.token_urlsafe(48)
        begin = public.post('/api/gst-tally/local-agent/enroll/', {
            'installation_id': install, 'poll_hash': hashlib.sha256(poll.encode()).hexdigest(),
            'proof_hash': hashlib.sha256(proof.encode()).hexdigest()}, format='json')
        self.assertEqual(begin.status_code, 201)
        enrollment = begin.json()['enrollment_id']
        url = '/api/gst-tally/local-agent/pair/'
        self.assertEqual(self.client.post(url, {'enrollment_id': enrollment, 'proof': poll},
            format='json', HTTP_X_DEVICE_ID='browser-one').status_code, 400)
        paired = self.client.post(url, {'enrollment_id': enrollment, 'proof': proof},
            format='json', HTTP_X_DEVICE_ID='browser-one')
        self.assertEqual(paired.status_code, 200)
        claim = public.post('/api/gst-tally/local-agent/enroll/claim/', {
            'enrollment_id': enrollment, 'poll_secret': poll, 'token': token,
            'tally_serial': '123456', 'company_gstin': self.license.licensed_gstin}, format='json')
        self.assertEqual(claim.status_code, 200)
        self.assertNotIn('token', claim.json())
        agent = LocalTallyAgent.objects.get(token_hash=hashlib.sha256(token.encode()).hexdigest())
        self.assertEqual(agent.token_hash, hashlib.sha256(token.encode()).hexdigest())
        self.assertEqual(str(agent.installation_id), install)
        self.client.force_authenticate(self.other)
        self.assertNotEqual(self.client.post(url, {'enrollment_id': enrollment, 'proof': proof},
            format='json', HTTP_X_DEVICE_ID='browser-one').status_code, 200)


class PairRetryTests(TestCase):
    def setUp(self):
        from django.core.cache import cache; cache.clear()   # enrollment throttling is cache-backed and must not leak between tests
        self.user = get_user_model().objects.create_user('pair-owner')
        self.other = get_user_model().objects.create_user('pair-other')
        self.proof = secrets.token_urlsafe(48)
        res = APIClient().post('/api/gst-tally/local-agent/enroll/', {
            'installation_id': str(uuid.uuid4()), 'poll_hash': hashlib.sha256(b'p').hexdigest(),
            'proof_hash': hashlib.sha256(self.proof.encode()).hexdigest()}, format='json')
        self.eid = res.json()['enrollment_id']
        self.url = '/api/gst-tally/local-agent/pair/'

    def pair(self, user, proof=None, fp='browser-a'):
        client = APIClient(); client.force_authenticate(user)
        return client.post(self.url, {'enrollment_id': self.eid, 'proof': proof or self.proof},
                           format='json', HTTP_X_DEVICE_ID=fp)

    def test_duplicate_pair_by_same_user_and_browser_is_idempotent(self):
        self.assertEqual(self.pair(self.user).status_code, 200)
        self.assertEqual(self.pair(self.user).status_code, 200)

    def test_other_user_or_browser_cannot_take_over(self):
        self.assertEqual(self.pair(self.user).status_code, 200)
        self.assertEqual(self.pair(self.other).status_code, 400)
        self.assertEqual(self.pair(self.user, fp='browser-b').status_code, 400)

    def test_wrong_proof_and_expired_give_specific_errors(self):
        bad = self.pair(self.user, proof='x')
        self.assertEqual(bad.status_code, 400)
        self.assertIn('proof', str(bad.json()))
        from gst_tally.models import ConnectorEnrollment
        ConnectorEnrollment.objects.filter(enrollment_id=self.eid).update(expires_at=timezone.now()-timedelta(seconds=1))
        self.assertIn('expired', str(self.pair(self.user).json()))


class ClaimLifecycleTests(PairRetryTests):
    """Claim before/after pairing, company verification reasons, and honest pairing status."""
    POLL = 'p'

    def claim(self, serial='735149529', gstin='33AFHPM6103Q1Z8', token=None, eid=None):
        return APIClient().post('/api/gst-tally/local-agent/enroll/claim/', {
            'enrollment_id': eid or self.eid, 'poll_secret': self.POLL, 'token': token or secrets.token_urlsafe(48)[:64].ljust(64, 'a'),
            'tally_serial': serial, 'company_gstin': gstin}, format='json')

    def status(self, fp='browser-a'):
        client = APIClient(); client.force_authenticate(self.user)
        return client.get('/api/gst-tally/local-agent/status/', HTTP_X_DEVICE_ID=fp).json()

    def test_claim_before_pairing_waits_for_signin(self):
        r = self.claim()
        self.assertEqual((r.status_code, r.json()['status']), (202, 'Waiting for website sign-in'))

    def test_paired_but_unverified_is_not_reported_as_paired(self):
        self.assertEqual(self.pair(self.user).status_code, 200)
        r = self.claim(gstin='')
        self.assertEqual(r.status_code, 202)
        self.assertEqual(r.json()['status'], 'Company Verification Required')
        self.assertIn('GSTIN not detected', r.json()['reason'])
        s = self.status()
        self.assertFalse(s['pairing_persisted'])
        self.assertTrue(s['pairing_pending'])
        self.assertEqual(s['status'], 'Company Verification Required')
        self.assertIn('GSTIN not detected', s['claim_reason'])

    def test_missing_serial_and_unlicensed_company_give_distinct_reasons(self):
        self.pair(self.user)
        self.assertIn('serial', self.claim(serial='').json()['reason'])
        self.assertIn('Nexus', self.claim().json()['reason'])  # valid GSTIN, no licence, not Nexus-authorised

    def test_licensed_claim_succeeds_and_status_becomes_paired(self):
        self.pair(self.user)
        ProductLicense.objects.create(customer=self.user, activation_key_hash='b'*64, licensed_gstin='33AFHPM6103Q1Z8',
            licensed_tally_serial='735149529', status='ACTIVE', allowed_devices=1,
            expiry_date=timezone.localdate()+timedelta(days=30))
        token = 'T' * 64
        r = self.claim(token=token)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()['tally_serial'], '735149529')
        self.assertEqual(self.claim(token=token).status_code, 200)   # lost response recovered with the same credential
        self.assertEqual(self.claim(token='U' * 64).status_code, 400)  # another credential cannot take it over
        self.assertTrue(self.status()['pairing_persisted'])

    def test_wrong_serial_or_gstin_never_claims(self):
        self.pair(self.user)
        ProductLicense.objects.create(customer=self.user, activation_key_hash='c'*64, licensed_gstin='33AFHPM6103Q1Z8',
            licensed_tally_serial='735149529', status='ACTIVE', allowed_devices=1, company_restricted=True,
            expiry_date=timezone.localdate()+timedelta(days=30))
        self.assertEqual(self.claim(serial='111111111').status_code, 202)
        self.assertEqual(self.claim(gstin='27AAPFU0939F1ZV').status_code, 202)

    def test_expired_or_bad_poll_secret_claim_rejected(self):
        self.assertEqual(self.claim(eid=str(uuid.uuid4())).status_code, 404)
        bad = APIClient().post('/api/gst-tally/local-agent/enroll/claim/', {'enrollment_id': self.eid, 'poll_secret': 'zz',
            'token': 'T' * 64, 'tally_serial': '1', 'company_gstin': ''}, format='json')
        self.assertEqual(bad.status_code, 400)

    def test_nexus_authorised_registered_gst_company_completes_pairing(self):
        """Signed-in customer + Nexus-authorised serial + real 15-char GSTIN read from Tally -> credentials issued, paired."""
        from unittest import mock
        self.pair(self.user)
        with mock.patch('gst_tally.connector.nexus_authorized', return_value=True), \
             mock.patch('gst_tally.connector.license_allowed', return_value=True):
            r = self.claim(serial='735149529', gstin='33AFHPM6103Q1Z8', token='N' * 64)
            self.assertEqual(r.status_code, 200)
            self.assertEqual((r.json()['tally_serial'], r.json()['company_gstin']), ('735149529', '33AFHPM6103Q1Z8'))
            self.assertTrue(self.status()['pairing_persisted'])
        # An unauthorised serial for the same account is refused with the exact reason, never paired.
        with mock.patch('gst_tally.connector.nexus_authorized', return_value=False):
            other = self.claim(serial='999999999', gstin='33AFHPM6103Q1Z8', token='M' * 64)
            self.assertIn(other.status_code, (202, 400))

    def test_pending_reasons_have_stable_codes(self):
        self.assertEqual(self.claim().json()['reason_code'], 'SIGN_IN_REQUIRED')           # not yet paired by a signed-in user
        self.pair(self.user)
        self.assertEqual(self.claim(serial='').json()['reason_code'], 'TALLY_SERIAL_UNAVAILABLE')
        self.assertEqual(self.claim(gstin='').json()['reason_code'], 'COMPANY_GSTIN_NOT_DETECTED')
        multi = APIClient().post('/api/gst-tally/local-agent/enroll/claim/', {'enrollment_id': self.eid, 'poll_secret': 'p', 'token': 'T' * 64,
            'tally_serial': '735149529', 'company_gstin': '', 'companies_open': 3}, format='json')
        self.assertEqual((multi.status_code, multi.json()['reason_code']), (202, 'MULTIPLE_COMPANIES_OPEN'))
        self.assertEqual(self.claim().json()['reason_code'], 'NEXUS_NOT_AUTHORIZED')
        from unittest import mock
        with mock.patch('gst_tally.connector.nexus_authorized', return_value=True), \
             mock.patch('gst_tally.connector.license_allowed', return_value=False):
            self.assertEqual(self.claim().json()['reason_code'], 'LICENSE_NOT_FOUND')
        s = self.status()
        self.assertEqual(s['claim_reason_code'], 'LICENSE_NOT_FOUND')
        self.assertFalse(s['pairing_persisted'])
        self.assertEqual(self.claim().status_code, 202)   # 202 is pending, never success

    def test_serial_unavailable_then_tally_ready_then_paired(self):
        """Exact sequence: serial unavailable -> Tally reachable -> serial+GSTIN detected -> valid claim -> paired."""
        self.pair(self.user)
        serial, gstin = '412345678', '29ABCDE1234F1Z5'   # dynamic values, not tied to any customer
        first = self.claim(serial='', gstin='')
        self.assertEqual((first.status_code, first.json()['reason_code']), (202, 'TALLY_SERIAL_UNAVAILABLE'))
        self.assertEqual(self.status()['claim_reason_code'], 'TALLY_SERIAL_UNAVAILABLE')
        second = self.claim(serial=serial, gstin='')
        self.assertEqual(second.json()['reason_code'], 'COMPANY_GSTIN_NOT_DETECTED')
        self.assertEqual(self.status()['claim_reason_code'], 'COMPANY_GSTIN_NOT_DETECTED')   # stale serial reason replaced
        ProductLicense.objects.create(customer=self.user, activation_key_hash='f'*64, licensed_gstin=gstin,
            licensed_tally_serial=serial, status='ACTIVE', allowed_devices=1, expiry_date=timezone.localdate()+timedelta(days=30))
        done = self.claim(serial=serial, gstin=gstin, token='Q' * 64)
        self.assertEqual(done.status_code, 200)
        self.assertEqual((done.json()['tally_serial'], done.json()['company_gstin']), (serial, gstin))
        s = self.status()
        self.assertTrue(s['pairing_persisted'])
        self.assertFalse(s['pairing_pending'])

    def test_expired_enrollment_claim_is_410_so_connector_re_enrols(self):
        from gst_tally.models import ConnectorEnrollment
        ConnectorEnrollment.objects.filter(enrollment_id=self.eid).update(expires_at=timezone.now() - timedelta(seconds=1))
        r = self.claim()
        self.assertEqual((r.status_code, r.json()['reason_code']), (410, 'ENROLLMENT_EXPIRED'))

    def test_end_to_end_enroll_pair_claim_status_paired(self):
        """Enrollment -> signed-in pair -> claim (pending) -> licence appears -> credentials -> heartbeat-less status shows paired."""
        self.assertEqual(self.pair(self.user).status_code, 200)
        self.assertEqual(self.claim().status_code, 202)
        ProductLicense.objects.create(customer=self.user, activation_key_hash='d'*64, licensed_gstin='33AFHPM6103Q1Z8',
            licensed_tally_serial='735149529', status='ACTIVE', allowed_devices=1, expiry_date=timezone.localdate()+timedelta(days=30))
        creds = self.claim(token='E' * 64)
        self.assertEqual(creds.status_code, 200)
        self.assertEqual(creds.json()['company_gstin'], '33AFHPM6103Q1Z8')
        self.assertTrue(self.status()['pairing_persisted'])


class TallyStateReasonTests(ClaimLifecycleTests):
    def claim_state(self, **extra):
        return APIClient().post('/api/gst-tally/local-agent/enroll/claim/', {
            'enrollment_id': self.eid, 'poll_secret': self.POLL, 'token': 'S' * 64, 'tally_serial': '', 'company_gstin': '', **extra}, format='json')

    def test_unreachable_no_company_and_no_gstin_are_distinct(self):
        self.pair(self.user)
        self.assertEqual(self.claim_state(tally_reachable=False).json()['reason_code'], 'TALLY_UNREACHABLE')
        self.assertEqual(self.claim_state(tally_reachable=True, companies_open=0).json()['reason_code'], 'NO_COMPANY_OPEN')
        self.assertEqual(self.claim_state(tally_reachable=True, companies_open=1, tally_serial='412345678').json()['reason_code'], 'COMPANY_GSTIN_NOT_DETECTED')


@override_settings(TALLY_LOCAL_AGENT_REQUIRED=True)
class MultiCompanyRelayTests(ConnectorTests):
    """Serial-based (unrestricted) licence: one licence+device serves several companies; each job is bound to ITS batch GSTIN."""
    OTHER = '27AAPFU0939F1ZV'

    def other_batch(self, **kw):
        return GSTImportBatch.objects.create(uploaded_by=self.user, file_name='b.json', file_type='JSON',
                                             company_gstin=kw.get('gstin', self.OTHER), product_license=kw.get('lic'))

    def job_for(self, batch):
        return LocalTallyJob.objects.create(agent=self.agent, batch=batch, idempotency_key=uuid.uuid4().hex * 2,
                                            expires_at=timezone.now() + timedelta(minutes=5), payload={})

    def test_second_company_job_is_served_with_its_own_gstin_scope(self):
        self.heartbeat(company_gstin=self.OTHER)
        job = self.job_for(self.other_batch())
        r = self.robot.post('/api/gst-tally/local-agent/next-job/')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['scope']['company_gstin'], self.OTHER)
        self.assertEqual(r.json()['scope']['tally_serial'], '123456')
        done = self.robot.post(f'/api/gst-tally/local-agent/jobs/{job.job_id}/result/', {'success': True, 'response': '<R/>'}, format='json')
        self.assertNotEqual(done.status_code, 403)

    def test_job_for_company_not_open_in_tally_is_rejected(self):
        self.heartbeat(company_gstin=self.license.licensed_gstin)
        self.job_for(self.other_batch())
        self.assertEqual(self.robot.post('/api/gst-tally/local-agent/next-job/').status_code, 403)

    def test_other_owner_batch_is_rejected(self):
        self.heartbeat(company_gstin=self.OTHER)
        b = self.other_batch(); b.uploaded_by = self.other; b.save()
        self.job_for(b)
        self.assertEqual(self.robot.post('/api/gst-tally/local-agent/next-job/').status_code, 403)

    def test_restricted_licence_rejects_other_company_job(self):
        ProductLicense.objects.filter(pk=self.license.pk).update(company_restricted=True)
        self.heartbeat(company_gstin=self.OTHER)
        self.job_for(self.other_batch())
        self.assertIn(self.robot.post('/api/gst-tally/local-agent/next-job/').status_code, (403, 409))

    def test_batch_licence_on_different_serial_is_rejected(self):
        foreign = ProductLicense.objects.create(customer=self.user, activation_key_hash='f'*64, licensed_gstin=self.OTHER,
            licensed_tally_serial='999999', status='ACTIVE', expiry_date=timezone.localdate()+timedelta(days=30))
        self.heartbeat(company_gstin=self.OTHER)
        self.job_for(self.other_batch(lic=foreign))
        self.assertEqual(self.robot.post('/api/gst-tally/local-agent/next-job/').status_code, 403)
