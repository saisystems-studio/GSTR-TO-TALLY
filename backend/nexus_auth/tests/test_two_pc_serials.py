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

from gst_tally import connector
from gst_tally.models import ConnectorEnrollment, GSTImportBatch, LocalTallyAgent, LocalTallyJob, ProductLicense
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

    def enrolled(self, name):
        return self.public.post(A + "enroll/", {"installation_id": str(uuid.uuid4()), "poll_hash": sha(name + "-poll"),
                                                "proof_hash": sha(name + "-proof")}, format="json").json()["enrollment_id"]

    def pair(self, user, name, eid, device):
        web = APIClient()
        web.force_authenticate(user)
        return web.post(A + "pair/", {"enrollment_id": eid, "proof": name + "-proof"}, format="json", HTTP_X_DEVICE_ID=device)

    def claim(self, name, eid, serial="111111111"):
        return self.public.post(A + "enroll/claim/", {
            "enrollment_id": eid, "poll_secret": name + "-poll", "token": sha(name), "tally_reachable": True,
            "tally_serial": serial, "company_gstin": "33AAAAA0000A1Z5", "companies_open": 1}, format="json")

    def transfer(self, user, old, new):
        """What the Nexus sign-in/Activate User flow leaves behind after a confirmed transfer."""
        NexusLink.objects.filter(user=user, client_device_id=old).update(revoked_reason="device_replaced", token_enc="")
        NexusLink.objects.create(user=user, nexus_user_id=user.username[6:], client_device_id=new, token_enc="x",
                                 license={"authorized": True}, lease_until=timezone.now() + timedelta(days=1))

    def test_authorised_current_device_pairs(self):
        user = self.account("700000001", "pc-one")
        eid = self.enrolled("c")
        self.assertEqual(self.pair(user, "c", eid, "pc-one").status_code, 200)
        self.assertEqual(self.claim("c", eid).status_code, 200)

    def test_another_authorised_device_is_not_enough_to_pair(self):
        user = self.account("700000001", "pc-one")
        eid = self.enrolled("c")
        r = self.pair(user, "c", eid, "pc-two")
        self.assertEqual((r.status_code, r.json()["code"], r.json()["reason_code"]), (403, "DEVICE_NOT_AUTHORIZED", "DEVICE_TRANSFER_REQUIRED"))
        self.assertIsNone(ConnectorEnrollment.objects.get(enrollment_id=eid).owner_id)
        self.assertEqual(self.claim("c", eid).json()["reason_code"], "SIGN_IN_REQUIRED")
        self.assertFalse(LocalTallyAgent.objects.exists())

    def test_claim_checks_the_paired_device_and_completes_after_the_nexus_transfer(self):
        user = self.account("700000001", "pc-one")
        eid = self.enrolled("c")
        ConnectorEnrollment.objects.update(owner=user, browser_device="pc-two")   # reserved before this check existed
        r = self.claim("c", eid)
        self.assertEqual((r.status_code, r.json()["reason_code"]), (202, "DEVICE_TRANSFER_REQUIRED"))
        self.assertFalse(LocalTallyAgent.objects.exists() or ProductLicense.objects.exists())
        self.transfer(user, "pc-one", "pc-two")
        self.assertEqual(self.claim("c", eid).status_code, 200)

    def test_device_transfer_moves_pairing_to_the_new_pc_with_the_same_serial(self):
        user = self.account("700000001", "pc-one")
        self.pc(user, "pc-one", "111111111", "33AAAAA0000A1Z5")
        eid = self.enrolled("n")
        self.assertEqual(self.pair(user, "n", eid, "pc-two").status_code, 403)
        self.transfer(user, "pc-one", "pc-two")
        self.pc(user, "pc-two", "111111111", "33AAAAA0000A1Z5")
        self.assertTrue(self.step3(user, "pc-two", "33AAAAA0000A1Z5")[1]["ready"])
        self.assertIn("DEVICE_NOT_AUTHORIZED", [e["code"] for e in self.step3(user, "pc-one", "33AAAAA0000A1Z5")[1]["errors"]])
        self.assertEqual(self.pair(user, "n", eid, "pc-one").status_code, 403)   # the replaced PC cannot pair again

    def relink(self, user, agent, device):
        web = APIClient()
        web.force_authenticate(user)

        def send(body):
            return web.post(A + "relink/", body, format="json", HTTP_X_DEVICE_ID=device)
        challenge = send({}).json()["challenge"]
        return send({"challenge": challenge, "agent_id": agent.pk, "signature": connector.link_signature(agent, "relink", challenge)})

    def test_relink_and_account_switch_need_the_current_device(self):
        first, second = self.account("700000001", "pc-one"), self.account("700000002", "pc-two")
        self.pc(first, "pc-one", "111111111", "33AAAAA0000A1Z5")
        agent = LocalTallyAgent.objects.get()
        for user, device in ((second, "pc-one"), (first, "pc-two")):   # licensed, but on another device
            r = self.relink(user, agent, device)
            self.assertEqual((r.status_code, r.json()["code"]), (403, "DEVICE_NOT_AUTHORIZED"))
            self.assertNotIn("switch_ticket", r.json())
        agent.refresh_from_db()
        self.assertEqual(agent.browser_device, "pc-one")
        self.assertEqual(self.relink(first, agent, "pc-one").status_code, 200)
        r = self.relink(second, agent, "pc-two")   # this device is authorised for the second account
        self.assertEqual((r.status_code, r.json()["can_switch"]), (409, True))

    def test_unauthorised_device_cannot_take_over_or_retry_a_pending_pairing(self):
        first, second = self.account("700000001", "pc-one"), self.account("700000002", "pc-two")
        eid = self.enrolled("c")
        self.assertEqual(self.pair(first, "c", eid, "pc-one").status_code, 200)
        self.assertEqual(self.pair(second, "c", eid, "pc-one").status_code, 403)
        NexusLink.objects.filter(user=first).update(revoked_reason="device_replaced")
        self.assertEqual(self.pair(first, "c", eid, "pc-one").status_code, 403)   # not even the idempotent retry

    def test_mirror_licences_never_stand_in_for_device_authorisation(self):
        user = self.account("700000001", "pc-one")
        self.pc(user, "pc-one", "111111111", "33AAAAA0000A1Z5")
        self.assertTrue(connector.serial_authorized(user, "111111111", "pc-one"))
        self.assertFalse(connector.serial_authorized(user, "111111111", "pc-two"))
        self.assertFalse(connector.serial_authorized(user, "111111111"))

    def test_local_product_license_keeps_its_serial_restriction(self):
        user = get_user_model().objects.create_user("local")
        ProductLicense.objects.create(customer=user, activation_key_hash="a" * 64, licensed_gstin="33AAAAA0000A1Z5",
                                      licensed_tally_serial="555555555", status="ACTIVE", allowed_devices=1)
        eid = self.enrolled("c")
        self.assertEqual(self.pair(user, "c", eid, "any-browser").status_code, 200)
        self.assertEqual(self.claim("c", eid, "111111111").status_code, 202)
        self.assertEqual(self.claim("c", eid, "555555555").status_code, 200)
        robot = APIClient()
        robot.credentials(HTTP_X_TALLY_AGENT_TOKEN=sha("c"))
        self.assertTrue(self.beat(robot, "555555555", "33AAAAA0000A1Z5")["verified"])
        self.assertFalse(self.beat(robot, "111111111", "33AAAAA0000A1Z5")["verified"])
