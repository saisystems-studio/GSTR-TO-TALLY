"""Two accounts and a Connector whose earlier pairing never completed."""
import hashlib
import uuid
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from gst_tally import connector
from gst_tally.models import ConnectorEnrollment, LicensedDevice, LocalTallyAgent, ProductLicense

SERIALS = {"first": "700111111", "second": "735149529"}


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


class PairingAccountTests(TestCase):
    def setUp(self):
        cache.clear()
        self.users = {name: get_user_model().objects.create_user(name) for name in SERIALS}
        for name, user in self.users.items():
            ProductLicense.objects.create(customer=user, activation_key_hash=sha(name), licensed_gstin="33AFHPM6103Q1Z8",
                                          licensed_tally_serial=SERIALS[name], status="ACTIVE", allowed_devices=1)
        self.public = APIClient()

    def enrollment(self, name, report=None, installation=None):
        poll, proof, installation = f"{name}-poll", f"{name}-proof", installation or str(uuid.uuid4())
        body = {"installation_id": installation, "poll_hash": sha(poll), "proof_hash": sha(proof)}
        eid = self.public.post("/api/gst-tally/local-agent/enroll/", body, format="json").json()["enrollment_id"]
        if report:
            self.discover(eid, poll, report)
        return {"eid": eid, "poll": poll, "proof": proof, "installation": installation}

    def discover(self, eid, poll, serial):
        r = self.public.post("/api/nexus/connector/discovery/", {"enrollment_id": eid, "poll_secret": poll, "tally_reachable": True,
                                                                 "tally_serial": serial}, format="json")
        self.assertEqual(r.status_code, 200)

    def pair(self, name, item, fp=None, proof=None):
        client = APIClient()
        client.force_authenticate(self.users[name])
        return client.post("/api/gst-tally/local-agent/pair/", {"enrollment_id": item["eid"], "proof": proof or item["proof"]}, format="json",
                           HTTP_X_DEVICE_ID=fp or f"{name}-browser")

    def claim(self, item, serial, token="t" * 64):
        return self.public.post("/api/gst-tally/local-agent/enroll/claim/", {
            "enrollment_id": item["eid"], "poll_secret": item["poll"], "token": token, "tally_reachable": True,
            "tally_serial": serial, "company_gstin": "33AFHPM6103Q1Z8"}, format="json")

    def nexus_pair(self, item, fp, proof=None):
        return self.public.post("/api/nexus/connector/pair/", {"enrollment_id": item["eid"], "proof": proof or item["proof"]}, format="json",
                                HTTP_X_DEVICE_FINGERPRINT=fp)

    def test_two_users_pair_two_laptops_independently(self):
        for name, token in (("first", "a" * 64), ("second", "b" * 64)):
            item = self.enrollment(name, SERIALS[name])
            self.assertEqual(self.nexus_pair(item, f"{name}-browser").status_code, 200)
            self.assertEqual(self.pair(name, item).status_code, 200)
            self.assertEqual(self.claim(item, SERIALS[name], token).status_code, 200)
        self.assertEqual(LocalTallyAgent.objects.count(), 2)
        self.assertEqual(LicensedDevice.objects.filter(status=LicensedDevice.ACTIVE).count(), 2)

    def test_account_of_this_serial_takes_over_a_pairing_another_account_could_never_complete(self):
        item = self.enrollment("second", SERIALS["second"])
        self.assertEqual(self.pair("first", item).status_code, 200)            # wrong account signed in on this laptop first
        self.assertEqual(self.claim(item, SERIALS["second"]).status_code, 202)   # it is not licensed for this Tally
        self.assertEqual(self.pair("second", item).status_code, 200)
        self.assertEqual(self.claim(item, SERIALS["second"]).status_code, 200)
        self.assertEqual(LocalTallyAgent.objects.get().device.license.customer, self.users["second"])
        self.assertEqual(self.pair("first", item).status_code, 400)            # completed pairing is never taken over

    def test_the_rightful_account_is_never_displaced(self):
        item = self.enrollment("first", SERIALS["first"])
        self.assertEqual(self.pair("first", item).status_code, 200)
        refused = self.pair("second", item)
        self.assertEqual((refused.status_code, refused.json()["code"]), (400, "pairing_owned_elsewhere"))
        self.assertEqual(ConnectorEnrollment.objects.get().owner, self.users["first"])

    def test_an_authorised_pairing_in_progress_is_protected_until_abandoned(self):
        item = self.enrollment("second", SERIALS["second"])
        self.assertEqual(self.pair("first", item).status_code, 200)
        with mock.patch.object(connector, "serial_authorized", return_value=True):
            refused = self.pair("second", item)
            self.assertEqual((refused.status_code, refused.json()["reason_code"]), (400, "PAIRING_IN_PROGRESS"))
            cache.delete(f"pair-bound:{item['eid']}")   # 15 minutes later
            self.assertEqual(self.pair("second", item).status_code, 200)

    def test_an_expired_pairing_is_replaced_by_the_connectors_fresh_one(self):
        item = self.enrollment("second", SERIALS["second"])
        self.assertEqual(self.pair("first", item).status_code, 200)
        ConnectorEnrollment.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.claim(item, SERIALS["second"]).status_code, 410)   # the Connector discards it and enrols again
        fresh = self.enrollment("second", SERIALS["second"], installation=item["installation"])
        self.assertEqual(self.pair("second", fresh).status_code, 200)
        self.assertEqual(self.claim(fresh, SERIALS["second"]).status_code, 200)

    def test_an_installation_paired_with_one_account_is_never_moved_to_another(self):
        item = self.enrollment("first", SERIALS["first"])
        self.pair("first", item)
        self.assertEqual(self.claim(item, SERIALS["first"], "a" * 64).status_code, 200)
        copy = self.enrollment("second", SERIALS["second"], installation=item["installation"])
        self.assertEqual(self.pair("second", copy).status_code, 200)
        refused = self.claim(copy, SERIALS["second"], "b" * 64)
        self.assertEqual((refused.status_code, refused.json()["reason_code"]), (409, "INSTALLATION_PAIRED_ELSEWHERE"))
        agent = LocalTallyAgent.objects.get()
        self.assertEqual((agent.device.license.customer, agent.token_hash), (self.users["first"], sha("a" * 64)))

    def test_the_same_account_may_pair_its_installation_again(self):
        for number, token in ((1, "a" * 64), (2, "b" * 64)):
            item = self.enrollment("first", SERIALS["first"], installation="11111111-1111-4111-8111-111111111111")
            self.pair("first", item)
            self.assertEqual(self.claim(item, SERIALS["first"], token).status_code, 200, number)
        self.assertEqual(LocalTallyAgent.objects.get().token_hash, sha("b" * 64))

    def test_no_takeover_without_proof_or_a_fresh_serial_from_the_connector(self):
        item = self.enrollment("second")
        self.assertEqual(self.pair("first", item).status_code, 200)
        self.assertEqual(self.pair("second", item).status_code, 400)           # Connector has not reported a serial
        self.discover(item["eid"], item["poll"], SERIALS["second"])
        self.assertEqual(self.pair("second", item, proof="wrong").status_code, 400)
        row = ConnectorEnrollment.objects.get()
        row.discovery.last_seen_at = timezone.now() - timedelta(minutes=10)
        row.discovery.save()
        self.assertEqual(self.pair("second", item).status_code, 400)           # stale report

    def test_same_account_continues_from_a_new_browser(self):
        item = self.enrollment("second", SERIALS["second"])
        self.assertEqual(self.pair("second", item, fp="old").status_code, 200)
        self.assertEqual(self.pair("second", item, fp="new").status_code, 200)
        self.assertEqual(ConnectorEnrollment.objects.get().browser_device, "new")

    def test_registration_pairing_reports_the_exact_reason_only_to_the_proof_holder(self):
        item = self.enrollment("second", SERIALS["second"])
        self.assertEqual(self.nexus_pair(item, "old-browser").status_code, 200)
        self.assertEqual(self.nexus_pair(item, "new-browser").status_code, 200)   # storage cleared or another browser on this PC
        self.assertEqual(self.pair("first", item).status_code, 200)
        self.assertEqual(self.nexus_pair(item, "fresh-profile").status_code, 200)   # reserved elsewhere: serial only, owner kept
        detect = lambda fp: self.public.get("/api/nexus/tally/detect/", HTTP_X_DEVICE_FINGERPRINT=fp).json()
        self.assertEqual(detect("fresh-profile")["tally_serial"], SERIALS["second"])
        self.assertFalse(detect("unrelated")["detected"])
        row = ConnectorEnrollment.objects.get()
        self.assertEqual((row.owner, row.browser_device), (self.users["first"], "first-browser"))
        row.discovery.last_seen_at = timezone.now() - timedelta(minutes=5)
        row.discovery.save()
        self.assertFalse(detect("fresh-profile")["detected"])
        self.assertEqual(self.nexus_pair(item, "new-browser", proof="wrong").json()["code"], "pairing_invalid")
