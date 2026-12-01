import xml.etree.ElementTree as ET
from datetime import timedelta
from time import sleep as mock_sleep
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from gst_tally.models import LocalTallyJob
from gst_tally.tally.client import TallyConnectionError
from gst_tally.tally.local_agent_transport import LocalAgentTallyClient

from .test_connector import ConnectorTests

READ = '<ENVELOPE><HEADER><TALLYREQUEST>Export Data</TALLYREQUEST></HEADER><BODY><EXPORTDATA/></BODY></ENVELOPE>'
WRITE = '<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER><BODY><IMPORTDATA/></BODY></ENVELOPE>'


@override_settings(TALLY_LOCAL_AGENT_REQUIRED=True, TALLY_AGENT_READ_TIMEOUT=1, TALLY_AGENT_RESULT_TIMEOUT=1)
class RelayLifecycleTests(ConnectorTests):
    def setUp(self):
        super().setUp()
        from django.core.cache import cache
        cache.delete(f"agent-tally-unresponsive:{self.agent.id}")   # agent ids repeat across tests; the cache persists

    """Inherits the Connector fixture (agent, license, batch). Re-runs of inherited tests are harmless."""
    def fresh_agent(self):
        self.heartbeat()
        self.agent.refresh_from_db()
        return LocalAgentTallyClient(self.agent, self.batch)

    def test_each_read_is_a_fresh_job_never_a_reused_one(self):
        client = self.fresh_agent()
        for _ in range(2):
            with self.assertRaises(TallyConnectionError):
                client.post(READ)
        self.assertEqual(LocalTallyJob.objects.count(), 2)   # identical body, two independent jobs: no stale result, no stuck job reuse

    def test_read_timeout_is_bounded_expires_the_job_and_says_it_is_safe(self):
        client = self.fresh_agent()
        with self.assertRaises(TallyConnectionError) as ctx:
            client.post(READ)
        self.assertEqual(ctx.exception.code, "TALLY_AGENT_READ_TIMEOUT")
        self.assertIn("Nothing was changed", str(ctx.exception))
        self.assertEqual(LocalTallyJob.objects.get().status, LocalTallyJob.EXPIRED)   # can never block the queue or run late

    def test_read_with_stale_heartbeat_fails_fast_without_queueing(self):
        client = self.fresh_agent()
        LocalTallyAgent = type(self.agent)
        LocalTallyAgent.objects.filter(pk=self.agent.pk).update(last_seen_at=timezone.now() - timedelta(minutes=5))
        with self.assertRaises(TallyConnectionError) as ctx:
            client.post(READ)
        self.assertEqual(ctx.exception.code, "TALLY_AGENT_OFFLINE")
        self.assertEqual(LocalTallyJob.objects.count(), 0)

    def test_unconfirmed_write_is_never_blindly_retried_or_duplicated(self):
        client = self.fresh_agent()
        for _ in range(2):   # an identical resend attaches to the SAME job
            # The Connector claims it (so it may have reached Tally) but its result never arrives.
            def claim(_seconds):
                LocalTallyJob.objects.filter(status=LocalTallyJob.QUEUED).update(status=LocalTallyJob.SENDING, claimed_at=timezone.now())
                mock_sleep(0.05)
            with mock.patch("gst_tally.tally.local_agent_transport.time.sleep", claim), self.assertRaises(TallyConnectionError) as ctx:
                client.post(WRITE)
            self.assertEqual(ctx.exception.code, "TALLY_AGENT_RESULT_UNKNOWN")
            self.assertIn("NOT retried", str(ctx.exception))
        job = LocalTallyJob.objects.get()
        self.assertNotEqual(job.status, LocalTallyJob.EXPIRED)   # a write is never dropped; reconciliation decides

    def test_stuck_read_does_not_starve_the_next_queued_job(self):
        self.heartbeat()
        old = timezone.now() - timedelta(minutes=10)
        stuck = LocalTallyJob.objects.create(agent=self.agent, batch=self.batch, idempotency_key='c' * 64, status=LocalTallyJob.SENDING,
                                             claimed_at=old, expires_at=timezone.now() + timedelta(minutes=5),
                                             payload={"operation": "read_xml", "body": READ, "headers": {}})
        LocalTallyJob.objects.create(agent=self.agent, batch=self.batch, idempotency_key='d' * 64, expires_at=timezone.now() + timedelta(minutes=5),
                                     payload={"operation": "read_xml", "body": READ, "headers": {}})
        r = self.robot.post('/api/gst-tally/local-agent/next-job/')
        stuck.refresh_from_db()
        self.assertEqual(stuck.status, LocalTallyJob.EXPIRED)
        self.assertEqual(r.status_code, 200)
        self.assertNotEqual(r.json()['job_id'], str(stuck.job_id))

    def test_stuck_write_is_still_handed_back_not_dropped(self):
        self.heartbeat()
        stuck = LocalTallyJob.objects.create(agent=self.agent, batch=self.batch, idempotency_key='e' * 64, status=LocalTallyJob.SENDING,
                                             claimed_at=timezone.now() - timedelta(minutes=10), expires_at=timezone.now() + timedelta(minutes=5),
                                             payload={"operation": "import_xml", "body": WRITE, "headers": {}})
        r = self.robot.post('/api/gst-tally/local-agent/next-job/')
        stuck.refresh_from_db()
        self.assertEqual(stuck.status, LocalTallyJob.SENDING)
        self.assertEqual(r.json()['job_id'], str(stuck.job_id))   # Connector's journal resolves it idempotently

    def test_license_identity_comes_from_the_fresh_heartbeat_without_relay_jobs(self):
        from gst_tally.connector_context import current_agent
        from gst_tally.tally.license_reader import read_tally_license
        self.heartbeat(edition='TallyPrime Silver', license_administrator='a@b.co')
        self.agent.refresh_from_db()
        token = current_agent.set(self.agent)
        try:
            r = read_tally_license()
        finally:
            current_agent.reset(token)
        self.assertEqual((r['license_available'], r['serial_number'], r['edition'], r['license_administrator']), (True, '123456', 'Silver', 'a@b.co'))
        self.assertEqual(r['tally_software_services'], '')       # TSS is never inferred
        self.assertEqual(LocalTallyJob.objects.count(), 0)        # no relay round trips


class UnresponsiveTallyBreakerTests(RelayLifecycleTests):
    def test_repeated_read_timeouts_open_a_breaker_that_stops_cascading_requests(self):
        from django.core.cache import cache
        from gst_tally.models import LocalTallyJob
        from gst_tally.tally.client import TallyConnectionError
        cache.clear()
        self.heartbeat()
        cache.set(f"agent-tally-unresponsive:{self.agent.id}", 2, 90)
        before = LocalTallyJob.objects.count()
        with self.assertRaises(TallyConnectionError) as ctx:
            LocalAgentTallyClient(self.agent, self.batch).post("<ENVELOPE><HEADER><TALLYREQUEST>Export Data</TALLYREQUEST></HEADER></ENVELOPE>")
        self.assertIn("UNRESPONSIVE", str(getattr(ctx.exception, "code", "")) + str(ctx.exception.args))
        self.assertEqual(LocalTallyJob.objects.count(), before)   # nothing queued behind a wedged Tally
