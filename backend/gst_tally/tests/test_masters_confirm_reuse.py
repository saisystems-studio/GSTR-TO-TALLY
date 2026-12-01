"""Step 4 master preparation: one persistent background job per batch, bulk reads, only missing masters created."""
import json
from datetime import timedelta
from unittest.mock import patch
from xml.etree import ElementTree as ET

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from gst_tally.models import GSTImportBatch, LocalTallyJob, MasterPreparationJob
from gst_tally.tally import master_job
from gst_tally.tally.client import TallyConnectionError
from gst_tally.tally.connector_protocol import prepare_request
from gst_tally.tally.local_agent_transport import LocalAgentTallyClient
from gst_tally.tally.service import _ensure_master_rows, _is_live
from .test_connector import ConnectorTests

PREP = "gst_tally.tally.service.prepare_master_results"


@override_settings(TALLY_LOCAL_AGENT_REQUIRED=False)
class MasterJobTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user(username="u", password="x")
        self.batch = GSTImportBatch.objects.create(uploaded_by=self.user, company_gstin="G1")
        self.api = APIClient()
        self.api.force_authenticate(self.user)
        self.url = f"/api/gst-tally/import-batches/{self.batch.pk}/tally-masters/prepare/"
        patcher = patch("gst_tally.tally.master_job.run_in_background")
        self.spawn = patcher.start()
        self.addCleanup(patcher.stop)

    def post(self, **body):
        return self.api.post(self.url, {"tally_company_name": "A", **body}, format="json")

    def run_job(self, result=None, error=None):
        job = master_job.latest(self.batch)
        with patch(PREP, return_value=result, side_effect=error), \
             patch("gst_tally.tally.master_job.threading.Thread"):   # no ticker thread inside the test transaction
            master_job.run(job.job_id)
        job.refresh_from_db()
        return job

    def test_post_returns_202_with_a_job_id_without_doing_the_work(self):
        with patch(PREP) as prep:
            response = self.post()
        self.assertEqual(response.status_code, 202)
        self.assertTrue(response.json()["job_id"])
        prep.assert_not_called()
        self.spawn.assert_called_once()

    def test_repeated_posts_attach_to_the_one_job_even_when_it_runs_long(self):
        first = self.post().json()["job_id"]
        MasterPreparationJob.objects.update(started_at=timezone.now() - timedelta(hours=1))   # old, but heartbeat is fresh
        self.assertEqual(self.post(force=True).json()["job_id"], first)
        self.spawn.assert_called_once()

    def test_get_reports_progress_and_never_starts_work(self):
        self.assertEqual(self.api.get(self.url).json()["status"], "none")
        self.post()
        MasterPreparationJob.objects.update(stage="Creating missing masters", processed=5, total=9)
        body = self.api.get(self.url).json()
        self.assertEqual((body["in_progress"], body["processed"], body["total"]), (True, 5, 9))
        self.spawn.assert_called_once()

    def test_success_is_reused_and_force_reruns(self):
        self.post()
        self.assertEqual(self.run_job({"ready": True, "masters": []}).status, "COMPLETED")
        self.assertEqual(self.post().status_code, 200)
        self.assertEqual(self.post(force=True).status_code, 202)
        self.assertEqual(self.spawn.call_count, 2)

    def test_failure_is_reported_never_ready_and_retryable(self):
        self.post()
        job = self.run_job(error=TallyConnectionError("TALLY_AGENT_READ_TIMEOUT", "no answer"))
        self.assertEqual((job.status, job.error_code), ("FAILED", "TALLY_AGENT_READ_TIMEOUT"))
        self.assertFalse(self.api.get(self.url).json()["ready"])
        self.assertEqual(self.post().status_code, 202)

    def test_dead_run_is_released_and_cannot_write_its_result_later(self):
        self.post()
        dead = master_job.latest(self.batch)
        MasterPreparationJob.objects.update(heartbeat_at=timezone.now() - timedelta(seconds=120))
        self.assertEqual(self.api.get(self.url).json()["status"], "INTERRUPTED")
        self.assertNotEqual(self.post().json()["job_id"], str(dead.job_id))
        self.assertEqual(master_job._update(dead.job_id, status="COMPLETED"), 0)


class FakeTally:
    """Stateful Tally behind the real relay client; every request also passes the Connector's own allowlist."""
    def __init__(self, existing=()):
        self.ledgers, self.reads, self.writes, self.fail_after = dict(existing), 0, [], None

    def relay(self, client, body, headers):
        from gst_tally.tally.connector_protocol import operation
        prepare_request({"body": body, "headers": headers, "operation": operation(body, headers)}, "Co")
        if self.fail_after is not None and self.reads + len(self.writes) >= self.fail_after:
            raise TallyConnectionError("TALLY_AGENT_READ_TIMEOUT", "no answer")
        if operation(body, headers) == "import_json":
            messages = json.loads(body)["tallymessage"]
            self.writes.append([m["metadata"]["name"] for m in messages])
            for m in messages:
                self.ledgers[m["metadata"]["name"]] = m
            return json.dumps({"status": "1", "data": {"import_result": {"created": len(messages)}}}).encode()
        self.reads += 1
        root = ET.fromstring(body)
        if root.findtext("./HEADER/SUBTYPE") == "Company":
            return b"<ENVELOPE><BODY><COMPANY><BOOKSFROM>20250401</BOOKSFROM></COMPANY></BODY></ENVELOPE>"
        kind = root.findtext(".//COLLECTION/TYPE")
        assert kind in ("Ledger", "Stock Item", "Unit"), f"unsafe collection type {kind}"
        rows = "".join(f'<LEDGER NAME="{n}"><PARENT>Indirect Expenses</PARENT></LEDGER>' for n in self.ledgers) if kind == "Ledger" else ""
        return f"<ENVELOPE><HEADER><VERSION>1</VERSION><STATUS>1</STATUS></HEADER><BODY><DATA><COLLECTION>{rows}</COLLECTION></DATA></BODY></ENVELOPE>".encode()


@override_settings(TALLY_LOCAL_AGENT_REQUIRED=True)
class BulkMasterTests(ConnectorTests):
    def ensure(self, tally, count=60):
        masters = [{"master_type": "Charge", "name": f"L{i}", "group": "Indirect Expenses"} for i in range(count)]
        client = LocalAgentTallyClient(self.agent, self.batch, run_id="r1")
        with patch.object(LocalAgentTallyClient, "_relay", lambda c, b, h: tally.relay(c, b, h)), \
             patch("gst_tally.tally.service.ledger_details", return_value={"exists": True, "parent": "Indirect Expenses"}):
            return _ensure_master_rows(masters, "Co", client)[0]

    def test_relay_is_live_and_never_gets_assumed_properties(self):
        self.assertTrue(_is_live(LocalAgentTallyClient(self.agent, self.batch)))
        with patch("gst_tally.tally.service._mock_master_properties") as mock:
            self.ensure(FakeTally(), 2)
        mock.assert_not_called()

    def test_only_missing_masters_are_created_in_bulk_and_a_rerun_writes_nothing(self):
        tally = FakeTally({f"L{i}": {} for i in range(10)})
        rows = self.ensure(tally)
        self.assertEqual([len(w) for w in tally.writes], [25, 25])
        self.assertEqual(sorted({r["status"] for r in rows}), ["Created", "Existing"])
        self.assertEqual(sum(r["status"] == "Created" for r in rows), 50)
        self.assertEqual(tally.reads, 3)   # ledgers before, books date, ledgers after; none per master
        tally.writes.clear()
        self.assertEqual({r["status"] for r in self.ensure(tally)}, {"Existing"})
        self.assertEqual(tally.writes, [])

    def test_failed_lookup_creates_nothing(self):
        tally = FakeTally()
        tally.fail_after = 0
        rows = self.ensure(tally)
        self.assertEqual(tally.writes, [])
        self.assertTrue(all(r["transport_failed"] for r in rows))

    def test_connection_loss_while_creating_stops_immediately(self):
        tally = FakeTally()
        tally.fail_after = 3   # ledgers, books date, first chunk, then Tally stops answering
        rows = self.ensure(tally)
        self.assertEqual(len(tally.writes), 1)
        self.assertTrue(all(r["status"] == "Failed" for r in rows))

    @override_settings(TALLY_AGENT_RESULT_TIMEOUT=0.2)
    def test_unclaimed_write_is_cancelled_never_run_late_and_can_be_retried(self):
        self.heartbeat()
        client = LocalAgentTallyClient(self.agent, self.batch)
        for _ in range(2):
            with self.assertRaises(TallyConnectionError) as ctx:
                client.import_json({"tallymessage": []}, "All Masters")
            self.assertEqual(ctx.exception.code, "TALLY_AGENT_WRITE_NOT_SENT")
        self.assertEqual(list(LocalTallyJob.objects.values_list("status", flat=True)), [LocalTallyJob.EXPIRED])
        self.assertEqual(self.robot.post("/api/gst-tally/local-agent/next-job/").status_code, 204)

    def test_new_preparation_waits_for_an_unresolved_write(self):
        LocalTallyJob.objects.create(agent=self.agent, batch=self.batch, idempotency_key="k" * 64, status=LocalTallyJob.SENDING,
                                     claimed_at=timezone.now(), payload={"operation": "import_json"})
        self.assertEqual(master_job.start(self.batch, self.agent, "f"), (None, "write_in_flight"))
