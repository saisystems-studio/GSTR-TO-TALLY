import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
import tally_local_agent as agent


class ConnectorSafetyTests(unittest.TestCase):
    def test_serial_read_survives_invalid_company_response(self):
        with patch.object(agent, 'tally_post', side_effect=[b'not xml', b'<ENVELOPE><HEADER><STATUS>1</STATUS></HEADER><BODY><DATA><RESULT>700123456</RESULT></DATA></BODY></ENVELOPE>']):
            self.assertEqual(agent.read_tally_identity()['tally_serial'], '700123456')

    def _company_xml(self, *companies):
        body = ''.join(f'<COMPANY NAME="{n}"><GSTREGISTRATIONNUMBER>{g}</GSTREGISTRATIONNUMBER></COMPANY>' for n, g in companies)
        return f'<ENVELOPE><BODY><DATA><COLLECTION>{body}</COLLECTION></DATA></BODY></ENVELOPE>'.encode()

    def test_empty_expected_gstin_never_picks_a_blank_company_among_several(self):
        xml = self._company_xml(('A', ''), ('B', '33AFHPM6103Q1Z8'))
        with patch.object(agent, 'tally_post', side_effect=[xml, b'<x/>']):
            r = agent.read_tally_identity()
        self.assertEqual((r['company_gstin'], r['company_name']), ('', ''))   # ambiguous: reported, never guessed

    def test_single_company_gstin_still_read_for_enrollment(self):
        with patch.object(agent, 'tally_post', side_effect=[self._company_xml(('B', '33AFHPM6103Q1Z8')), b'<x/>']):
            r = agent.read_tally_identity()
        self.assertEqual((r['company_gstin'], r['company_name']), ('33AFHPM6103Q1Z8', 'B'))

    def test_expected_gstin_selects_the_matching_company(self):
        with patch.object(agent, 'tally_post', side_effect=[self._company_xml(('A', ''), ('B', '33AFHPM6103Q1Z8')), b'<x/>']):
            r = agent.read_tally_identity('33AFHPM6103Q1Z8')
        self.assertEqual(r['company_name'], 'B')

    def test_gstin_read_from_taxunit_when_xml_collection_returns_none(self):
        # Real TallyPrime behaviour observed: the XML company collection has no GSTIN; it lives on the TaxUnit object.
        company = json.dumps({'tallymessage': [{'name': 'Sai', 'statename': 'Tamil Nadu'}]}).encode()
        unit = json.dumps({'tallymessage': [{'gstregnumber': '33AFHPM6103Q1Z8'}]}).encode()
        with patch.object(agent, 'tally_post', side_effect=[self._company_xml(('Sai', '')), company, unit, unit, b'<x/>']):
            r = agent.read_tally_identity()
        self.assertEqual((r['company_name'], r['company_gstin'], r['gstin_count']), ('Sai', '33AFHPM6103Q1Z8', 1))

    def test_no_gstin_anywhere_is_reported_empty_never_invented(self):
        empty = json.dumps({'tallymessage': [{'name': 'Sai'}]}).encode()
        with patch.object(agent, 'tally_post', side_effect=[self._company_xml(('Sai', '')), empty, empty, empty, empty, b'<x/>']):
            r = agent.read_tally_identity()
        self.assertEqual((r['company_gstin'], r['gstin_count']), ('', 0))

    def test_several_taxunit_registrations_are_not_guessed(self):
        company = json.dumps({'tallymessage': [{'name': 'Sai'}]}).encode()
        unit = json.dumps({'tallymessage': [{'gstregnumber': '33AFHPM6103Q1Z8'}, {'gstregnumber': '29AFHPM6103Q1ZB'}]}).encode()
        with patch.object(agent, 'tally_post', side_effect=[self._company_xml(('Sai', '')), company, unit, unit, unit, b'<x/>']):
            r = agent.read_tally_identity()
        self.assertEqual(r['company_gstin'], '')   # ambiguity is reported through gstin_count, never chosen arbitrarily
        self.assertGreater(r['gstin_count'], 1)

    def setUp(self):
        self.scope = {'installation_id': 'installation', 'agent_id': 1, 'user_id': 2,
                      'device_id': 3, 'company_gstin': '33AFHPM6103Q1Z8', 'tally_serial': '123456'}
        self.job = {'job_id': '12345678-1234-1234-1234-123456789abc', 'scope': self.scope,
                    'expires_at': (datetime.now(timezone.utc)+timedelta(minutes=2)).isoformat(),
                    'payload': {'operation': 'import_xml', 'body': '<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER><BODY><IMPORTDATA><REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME><STATICVARIABLES><SVCURRENTCOMPANY>Example</SVCURRENTCOMPANY></STATICVARIABLES></REQUESTDESC><REQUESTDATA><TALLYMESSAGE><VOUCHER ACTION="Create"><NARRATION>Invoice</NARRATION></VOUCHER></TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>'}}
        self.identity = {'tally_reachable': True, 'company_name': 'Example',
                         'company_gstin': self.scope['company_gstin'], 'tally_serial': '123456'}

    def test_rejects_another_user_before_tally_write(self):
        other = {**self.scope, 'user_id': 4}
        with self.assertRaises(ValueError):
            agent.validate_job(self.job, other, self.identity)

    def test_rejects_company_switch_and_expired_job(self):
        with self.assertRaises(ValueError):
            agent.validate_job(self.job, self.scope, {**self.identity, 'company_gstin': '27AAPFU0939F1ZV'})
        self.job['expires_at'] = '2020-01-01T00:00:00+00:00'
        with self.assertRaises(ValueError):
            agent.validate_job(self.job, self.scope, self.identity)

    def test_second_company_same_serial_job_is_accepted_only_when_open_in_tally(self):
        second = '27AAPFU0939F1ZV'
        job = {**self.job, 'scope': {**self.scope, 'company_gstin': second}}
        identity = {**self.identity, 'company_gstin': second, 'company_name': 'Example'}
        agent.validate_job(job, self.scope, identity)          # paired scope is the first company; job is the second
        with self.assertRaises(ValueError):                      # second company's job while the first is open
            agent.validate_job(job, self.scope, self.identity)
        with self.assertRaises(ValueError):                      # same GSTIN but another Tally serial
            agent.validate_job(job, self.scope, {**identity, 'tally_serial': '999999'})
        with self.assertRaises(ValueError):                      # another device/user is never accepted
            agent.validate_job({**job, 'scope': {**job['scope'], 'user_id': 9}}, self.scope, identity)

    def test_job_follows_the_serial_verified_for_this_pc_not_the_one_at_pairing(self):
        job = {**self.job, 'scope': {**self.scope, 'tally_serial': '777777'}}   # Tally was relicensed after pairing
        agent.validate_job(job, self.scope, {**self.identity, 'tally_serial': '777777'})
        with self.assertRaises(ValueError):                      # the TallyPrime really open is another one
            agent.validate_job(job, self.scope, self.identity)

    def test_busy_tally_is_never_reported_as_closed_or_without_a_serial(self):
        reading = [self._company_xml(('B', '33AFHPM6103Q1Z8')), b'<E><HEADER><STATUS>1</STATUS></HEADER><DATA><RESULT>700123456</RESULT></DATA></E>']
        with patch.object(agent, 'tally_post', side_effect=reading):
            first = agent.read_tally_identity()
        for partial in ([agent.TallyBusy('x')], [reading[0], agent.TallyBusy('x')]):
            with patch.object(agent, 'tally_post', side_effect=partial):
                self.assertEqual(agent.read_tally_identity(), first)
            self.assertEqual((agent.HEALTH['tally']['reachable'], agent.HEALTH['tally']['serial']), (True, '700123456'))
        with patch.object(agent, 'tally_post', side_effect=reading):
            agent.read_tally_identity('33AFHPM6103Q1Z8')      # a read for another purpose does not replace the kept one
        with patch.object(agent, 'tally_post', side_effect=agent.TallyBusy('x')):
            self.assertEqual(agent.read_tally_identity(), first)
        with patch.object(agent, 'tally_post', side_effect=agent.TallyBusy('x')):
            self.assertEqual(agent.read_tally_identity(wait=True)['company_gstin'], '')   # a write never relies on an old reading
        with patch.object(agent, 'tally_post', side_effect=ConnectionRefusedError()):
            self.assertFalse(agent.read_tally_identity()['tally_reachable'])              # really closed
        self.assertEqual(agent.HEALTH['tally'], {**agent.HEALTH['tally'], 'reachable': False, 'serial': ''})

    def test_unreadable_saved_pairing_is_set_aside_and_a_new_one_offered(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'credentials.dat'
            path.write_bytes(b'damaged')
            with patch.object(agent, 'CONFIG_PATH', path), patch.object(agent, 'unprotect', side_effect=OSError('DPAPI')):
                self.assertTrue(agent.load_config()['installation_id'])
            self.assertFalse(path.exists())
            self.assertEqual(len(list(Path(folder).glob('credentials.unreadable-*.bak'))), 1)

    def test_read_response_without_created_counts_is_accepted_write_is_not(self):
        report = '<ENVELOPE><COMPANY NAME="Example"/><LEDGER NAME="A"/></ENVELOPE>'
        self.assertTrue(agent.judge_tally_response(report, 'read_xml')[0])
        self.assertTrue(agent.judge_tally_response('<RESPONSE><CREATED>0</CREATED></RESPONSE>', 'read_json')[0])
        self.assertFalse(agent.judge_tally_response(report, 'import_xml')[0])
        self.assertFalse(agent.judge_tally_response('<RESPONSE><CREATED>0</CREATED><ERRORS>0</ERRORS></RESPONSE>', 'import_xml')[0])
        self.assertTrue(agent.judge_tally_response('<RESPONSE><CREATED>2</CREATED><ERRORS>0</ERRORS></RESPONSE>', 'import_xml')[0])

    def test_tally_control_characters_and_undeclared_prefixes_are_accepted(self):
        raw = '<ENVELOPE><LEDGER NAME="A"><PARENT>&#4; Primary</PARENT><X>&#x4;</X><UDF:F>1</UDF:F><N>&#10;&#8377;</N></LEDGER></ENVELOPE>'
        self.assertTrue(agent.judge_tally_response(raw, 'read_xml')[0])

    def test_genuine_read_errors_and_write_errors_are_preserved(self):
        self.assertFalse(agent.judge_tally_response('<RESPONSE><LINEERROR>Company not found</LINEERROR></RESPONSE>', 'read_xml')[0])
        self.assertFalse(agent.judge_tally_response('<RESPONSE><ERRORS>1</ERRORS></RESPONSE>', 'read_xml')[0])
        self.assertFalse(agent.judge_tally_response('<RESPONSE><CREATED>1</CREATED><ERRORS>1</ERRORS></RESPONSE>', 'import_xml')[0])

    def test_bounded_read_enforces_wall_clock_deadline(self):
        import io, time as _t
        class Slow(io.BytesIO):
            def read(self, n=-1):
                _t.sleep(0.05); return b'x'
        with self.assertRaises(TimeoutError):
            agent.bounded_read(Slow(), deadline=_t.monotonic()+0.2)

    def test_read_failure_returns_actual_error_and_is_marked_safe_to_retry(self):
        self.job['payload']['operation'] = 'read_xml'
        with patch.object(agent, 'validate_job', return_value=(b'<x/>', {'Content-Type': 'application/xml'})),              patch.object(agent, 'tally_post', side_effect=TimeoutError('Tally did not finish the response in time.')):
            result = agent.execute_job(self.job, self.scope, self.identity)
        self.assertFalse(result['success'])
        self.assertIn('TimeoutError', result['error']); self.assertIn('safe to retry', result['error'])

    def test_write_failure_still_requires_reconciliation(self):
        with patch.object(agent, 'tally_post', side_effect=TimeoutError('slow')):
            result = agent.execute_job(self.job, self.scope, self.identity)
        self.assertIn('reconciliation required', result['error'])

    def test_heartbeat_continues_while_a_job_is_blocked_in_tally(self):
        import threading, time as _t
        real_sleep = _t.sleep
        beats, release = [], threading.Event()
        cfg = {'token': 't', 'scope': dict(self.scope)}
        def fake_api(origin, path, payload=None, token=''):
            beats.append(_t.monotonic()); return 200, {'verified': True}
        def blocked_job():
            with agent.HB['lock']: agent.HB['busy'] = True
            release.wait(2)
            with agent.HB['lock']: agent.HB['busy'] = False
        with patch.object(agent, 'api', fake_api), patch.object(agent, 'read_tally_identity', return_value=self.identity),              patch.object(agent, 'read_license_meta', return_value={}), patch.object(agent.time, 'sleep', lambda s: real_sleep(0.05)), patch.object(agent, 'HEARTBEAT_SECONDS', 0.05):
            threading.Thread(target=agent.heartbeat_loop, args=('https://x', cfg), daemon=True).start()
            real_sleep(0.2); job = threading.Thread(target=blocked_job); job.start()
            before = len(beats); real_sleep(0.5)
            self.assertGreater(len(beats), before + 3)   # heartbeats keep flowing during the blocked job
            release.set(); job.join()
            cfg.clear()   # the daemon loop outlives this test: stop it reading Tally in the next ones
            real_sleep(0.2)

    def test_rejects_arbitrary_tdl_and_company_creation(self):
        for dangerous in ('<TDL><TDLMESSAGE><FUNCTION NAME="Run"/></TDLMESSAGE></TDL>',
                          '<COMPANY NAME="Unrelated"/>', '<VOUCHER ACTION="Delete"/>'):
            self.job['payload']['body'] = self.job['payload']['body'].replace('<NARRATION>Invoice</NARRATION>', dangerous)
            with self.assertRaises(ValueError):
                agent.validate_job(self.job, self.scope, self.identity)

    def test_valid_import_preserves_real_full_ack(self):
        raw = b'<RESPONSE><CREATED>1</CREATED><ERRORS>0</ERRORS>'+b' '*25000+b'</RESPONSE>'
        with patch.object(agent, 'tally_post', return_value=raw):
            result = agent.execute_job(self.job, self.scope, self.identity)
        self.assertEqual(result['acknowledgement']['raw_response'], raw.decode())

    def test_execution_journal_never_repeats_uncertain_write(self):
        with tempfile.TemporaryDirectory() as folder:
            journal = agent.Journal(Path(folder)/'journal.json', protect=lambda b: b, unprotect=lambda b: b)
            journal.begin(self.job['job_id'])
            restarted = agent.Journal(Path(folder)/'journal.json', protect=lambda b: b, unprotect=lambda b: b)
            result = restarted.previous(self.job['job_id'])
            self.assertFalse(result['success'])
            self.assertIn('uncertain', result['error'].lower())

    def test_journal_replays_response_after_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            journal = agent.Journal(Path(folder)/'journal.json', protect=lambda b: b, unprotect=lambda b: b)
            result = {'success': True, 'acknowledgement': {'raw_response': '<RESPONSE><CREATED>1</CREATED></RESPONSE>'}}
            journal.begin(self.job['job_id'])
            journal.finish(self.job['job_id'], result)
            restarted = agent.Journal(Path(folder)/'journal.json', protect=lambda b: b, unprotect=lambda b: b)
            self.assertEqual(restarted.previous(self.job['job_id']), result)


if __name__ == '__main__':
    unittest.main()


class GstinRegressionTests(unittest.TestCase):
    def test_company_gstins_tolerates_padding_and_dedupes(self):
        import xml.etree.ElementTree as ET
        from tally_local_agent import company_gstins
        node = ET.fromstring('<COMPANY><GSTREGISTRATIONNUMBER> 33ABCDE1234F1Z5\n</GSTREGISTRATIONNUMBER><GSTIN>33ABCDE1234F1Z5</GSTIN></COMPANY>')
        self.assertEqual(company_gstins(node), ['33ABCDE1234F1Z5'])

    def test_blank_xml_gstin_falls_back_to_taxunit_json_and_never_guesses(self):
        import time
        import tally_local_agent as t
        xml = b'<ENVELOPE><COLLECTION><COMPANY NAME="Sai"><STATENAME>Tamil Nadu</STATENAME><GSTREGISTRATIONNUMBER></GSTREGISTRATIONNUMBER></COMPANY></COLLECTION></ENVELOPE>'
        with patch.object(t, 'tally_post', return_value=xml), patch.object(t, 'read_company_gstins_via_json', return_value=['33ABCDE1234F1Z5']):
            self.assertEqual(t.read_tally_identity()['company_gstin'], '33ABCDE1234F1Z5')
        with patch.object(t, 'tally_post', return_value=xml), patch.object(t, 'read_company_gstins_via_json', return_value=[]):
            self.assertEqual(t.read_tally_identity()['company_gstin'], '')


class TallyStartDetectionTests(unittest.TestCase):
    def test_tally_opening_is_noticed_within_about_a_second_and_wakes_the_heartbeat(self):
        import time
        import tally_local_agent as t
        state = {'open': False}
        def read(*_a, **_k):
            t.HEALTH['tally'] = {'reachable': state['open'], 'serial': '1' if state['open'] else ''}
            t.IDENTITY['at'] = time.monotonic()
            return {}
        t.HEALTH['tally'] = {'reachable': False, 'serial': ''}
        t.TALLY_CHANGED.clear()
        with patch.object(t, 'read_tally_identity', side_effect=read), patch.object(t, 'refresh_license'), \
                patch.object(t, 'tally_port_open', side_effect=lambda: state['open']):
            t.watch_tally(interval=10, max_age=8, closed_interval=0.05)
            time.sleep(0.2)
            self.assertFalse(t.TALLY_CHANGED.is_set())   # closed Tally: nothing to report, no full read either
            state['open'] = True
            self.assertTrue(t.TALLY_CHANGED.wait(1.0))   # opened: seen and reported at once
            self.assertTrue(t.HEALTH['tally']['reachable'])


class DevConnectorInstanceTests(unittest.TestCase):
    """The local-backend Connector is a separate instance, like the Desktop one: it never shares the installed Connector's
    port, data folder, single-instance name or backend."""
    def test_separate_port_folder_lock_and_backend(self):
        import subprocess, sys, os
        probe = ("import dev_connector as d, tally_local_agent as a;"
                 "print(a.HEALTH_PORT, a.APP_DIR.name, a.single_instance.args[0], d.BACKEND);"
                 "\ntry:\n a.api('https://saiinfosysmdu.in', '/x')\nexcept ValueError: print('refused')")
        out = subprocess.run([sys.executable, '-c', probe], cwd=os.path.dirname(os.path.abspath(__file__)), capture_output=True, text=True, timeout=60).stdout.split()
        self.assertEqual(out, ['47835', 'GSTR2TallyDevConnector', 'Local\\GSTR2TallyDevConnector', 'http://127.0.0.1:8000', 'refused'])
