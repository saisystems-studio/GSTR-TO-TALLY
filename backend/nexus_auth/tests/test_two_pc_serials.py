"""Acceptance flow: two PCs with different TallyPrime serials, each with its own Connector, on one hosted site.
Enrol -> pair -> claim -> heartbeat -> Step 3 -> import job. Nexus and the Windows Connectors are simulated."""
import hashlib
import uuid
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from gst_tally.models import GSTImportBatch, LocalTallyAgent, LocalTallyJob
from gst_tally.services.product_license import pre_import_security_check
from nexus_auth.models import NexusLink

A = "/api/gst-tally/local-agent/"


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


@override_settings(TALLY_LOCAL_AGENT_REQUIRED=True, NEXUS_ENABLED=False)
class TwoPcTests(TestCase):
    def setUp(self):
        cache.clear()
        patcher = mock.patch("subscriptions.services.check_request_block", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.public = APIClient()

    def account(self, user_id, *devices):
        user = get_user_model().objects.create_user("nexus_" + user_id)
        for device in devices:
            NexusLink.objects.create(user=user, nexus_user_id=user_id, client_device_id=device, token_enc="x",
                                     license={"authorized": True}, lease_until=timezone.now() + timedelta(days=1))
        return user

    def pc(self, user, device, serial, gstin, name="Co"):
        """One Windows PC: its Connector enrols, the signed-in browser pairs it, it claims and reports its own TallyPrime."""
        token = sha(device)
        poll, proof = device + "-poll", device + "-proof"
        eid = self.public.post(A + "enroll/", {"installation_id": str(uuid.uuid4()), "poll_hash": sha(poll), "proof_hash": sha(proof)},
                               format="json").json()["enrollment_id"]
        web = APIClient()
        web.force_authenticate(user)
        paired = web.post(A + "pair/", {"enrollment_id": eid, "proof": proof}, format="json", HTTP_X_DEVICE_ID=device)
        self.assertEqual(paired.status_code, 200, paired.content)
        status = web.get(A + "status/", HTTP_X_DEVICE_ID=device).json()
        if not LocalTallyAgent.objects.filter(browser_device=device).exists():
            self.assertFalse(status["connected"] or status["pairing_persisted"])   # HTTP 200 from pair/ proves nothing yet
        claim = self.public.post(A + "enroll/claim/", {"enrollment_id": eid, "poll_secret": poll, "token": token, "tally_reachable": True,
                                                       "tally_serial": serial, "company_gstin": gstin, "companies_open": 1}, format="json")
        self.assertEqual(claim.status_code, 200, claim.content)
        robot = APIClient()
        robot.credentials(HTTP_X_TALLY_AGENT_TOKEN=token)
        self.beat(robot, serial, gstin, name)
        return web, robot

    def beat(self, robot, serial, gstin, name="Co", **extra):
        return robot.post(A + "heartbeat/", {"tally_reachable": True, "tally_serial": serial, "company_gstin": gstin, "company_name": name,
                                             "companies_open": 1, "edition": "TallyPrime Silver", **extra}, format="json").json()

    def step3(self, user, device, gstin):
        batch = GSTImportBatch.objects.create(uploaded_by=user, file_name="r.json", file_type="JSON", company_gstin=gstin)
        return batch, pre_import_security_check(batch, user, device_fingerprint=device, device_name=device)

    def import_once(self, robot, device, batch):
        agent = LocalTallyAgent.objects.get(browser_device=device)
        LocalTallyJob.objects.create(agent=agent, batch=batch, idempotency_key=uuid.uuid4().hex, payload={},
                                     expires_at=timezone.now() + timedelta(minutes=1))
        return robot.post(A + "next-job/")

    def test_two_customers_each_use_their_own_tally(self):
        pcs = [("700000001", "pc-one", "111111111", "33AAAAA0000A1Z5"), ("700000002", "pc-two", "222222222", "29BBBBB0000B1Z5")]
        for user_id, device, serial, gstin in pcs:
            user = self.account(user_id, device)
            _, robot = self.pc(user, device, serial, gstin)
            batch, result = self.step3(user, device, gstin)
            self.assertTrue(result["ready"], result["errors"])
            self.assertEqual((result["detected_tally_serial"], result["company"]["tally_gstin"], result["edition"]),
                             (serial, gstin, "TallyPrime Silver"))
            job = self.import_once(robot, device, batch)
            self.assertEqual(job.status_code, 200, job.content)
            self.assertEqual((job.json()["scope"]["tally_serial"], job.json()["scope"]["company_gstin"]), (serial, gstin))

    def test_one_account_on_two_authorised_pcs_with_different_serials(self):
        user = self.account("700000001", "pc-one", "pc-two")
        robots = {d: self.pc(user, d, s, "33AAAAA0000A1Z5")[1] for d, s in (("pc-one", "111111111"), ("pc-two", "222222222"))}
        for device, serial in (("pc-one", "111111111"), ("pc-two", "222222222")):
            batch, result = self.step3(user, device, "33AAAAA0000A1Z5")
            self.assertTrue(result["ready"], result["errors"])
            self.assertEqual(result["detected_tally_serial"], serial)
            self.assertEqual(self.import_once(robots[device], device, batch).status_code, 200)

    def test_tally_relicensed_after_pairing_keeps_working(self):
        user = self.account("700000001", "pc-one")
        _, robot = self.pc(user, "pc-one", "111111111", "33AAAAA0000A1Z5")
        self.assertTrue(self.beat(robot, "333333333", "33AAAAA0000A1Z5")["verified"])
        batch, result = self.step3(user, "pc-one", "33AAAAA0000A1Z5")
        self.assertTrue(result["ready"], result["errors"])
        self.assertEqual(self.import_once(robot, "pc-one", batch).json()["scope"]["tally_serial"], "333333333")

    def test_repaired_connector_on_the_same_authorised_device_is_not_locked_out(self):
        user = self.account("700000001", "pc-one")
        for _ in range(2):   # new installation id each time, same serial and company
            self.pc(user, "pc-one", "111111111", "33AAAAA0000A1Z5", name="Co")
            LocalTallyAgent.objects.filter(token_hash=sha(sha("pc-one"))).update(token_hash=uuid.uuid4().hex)   # credential lost
        self.assertTrue(self.step3(user, "pc-one", "33AAAAA0000A1Z5")[1]["tally_connected"])

    def test_licence_device_company_and_serial_checks_still_block(self):
        user = self.account("700000001", "pc-one")
        web, robot = self.pc(user, "pc-one", "111111111", "33AAAAA0000A1Z5")
        codes = lambda gstin="33AAAAA0000A1Z5", device="pc-one": [e["code"] for e in self.step3(user, device, gstin)[1]["errors"]]
        self.assertIn("COMPANY_GSTIN_MISMATCH", codes("29BBBBB0000B1Z5"))
        self.assertIn("DEVICE_NOT_AUTHORIZED", codes(device="unknown-pc"))
        self.assertIn("CONNECTOR_NOT_PAIRED", codes(device="unknown-pc"))
        self.beat(robot, "", "33AAAAA0000A1Z5")
        self.assertEqual(codes(), ["TALLY_LICENSE_DATA_UNAVAILABLE"])
        self.assertEqual(robot.post(A + "next-job/").status_code, 409)
        self.beat(robot, "111111111", "", "", companies_open=0)
        self.assertEqual(codes()[0], "NO_COMPANY_OPEN")
        self.assertEqual(web.get(A + "status/", HTTP_X_DEVICE_ID="pc-one").json()["status"], "Open a Tally Company")
        self.beat(robot, "", "", "", tally_reachable=False)
        self.assertEqual(codes()[0], "TALLY_NOT_RUNNING")
        LocalTallyAgent.objects.update(last_seen_at=timezone.now() - timedelta(minutes=5))
        self.assertEqual(codes()[0], "CONNECTOR_NOT_RUNNING")
        self.beat(robot, "111111111", "33AAAAA0000A1Z5")
        NexusLink.objects.update(license={"authorized": False, "state": "expired"})
        self.assertIn("NEXUS_LICENSE_NOT_AUTHORIZED", codes())
        self.assertEqual(robot.post(A + "next-job/").status_code, 403)

    def test_another_customers_connector_is_never_used(self):
        first, second = self.account("700000001", "pc-one"), self.account("700000002", "pc-two")
        self.pc(first, "pc-one", "111111111", "33AAAAA0000A1Z5")
        result = self.step3(second, "pc-two", "33AAAAA0000A1Z5")[1]
        self.assertEqual((result["ready"], result["detected_tally_serial"]), (False, ""))
