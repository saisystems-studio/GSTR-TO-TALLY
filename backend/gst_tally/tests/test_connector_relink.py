"""Real Connector 1.3.1 loopback server against the real API: rediscovery from another browser and account switch."""
import hashlib
import io
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import timedelta
from pathlib import Path
from unittest import mock
from http.server import ThreadingHTTPServer

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from gst_tally.models import LicensedDevice, LocalTallyAgent, ProductLicense

try:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "local-tally-agent"))
    import tally_local_agent as app
except (ImportError, AttributeError, OSError):   # Windows only
    app = None
ORIGIN = "https://saiinfosysmdu.in"
URL = "/api/gst-tally/local-agent/relink/"


@unittest.skipIf(app is None, "Windows Connector runtime not available")
class RelinkTests(TestCase):
    def setUp(self):
        cache.clear()
        self.users, self.agents, self.tokens = [], [], []
        for i, serial in enumerate(("700111111", "735149529")):
            user = get_user_model().objects.create_user(f"relink{i}")
            lic = ProductLicense.objects.create(customer=user, activation_key_hash=str(i) * 64, licensed_gstin="33AFHPM6103Q1Z8",
                                                licensed_tally_serial=serial, status="ACTIVE", allowed_devices=1)
            device = LicensedDevice.objects.create(license=lic, device_fingerprint=f"install-{i}")
            token = f"tok{i}" * 16
            self.users.append(user); self.tokens.append(token)
            self.agents.append(LocalTallyAgent.objects.create(device=device, token_hash=hashlib.sha256(token.encode()).hexdigest(),
                                                              browser_device=f"old-{i}", detected_serial=serial))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), app.HealthHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        app.ALLOWED_ORIGINS.add(ORIGIN)
        app.SWITCH.clear()
        self.paired_with(0)

    def tearDown(self):
        self.server.shutdown(); self.server.server_close()
        app.ALLOWED_ORIGINS.discard(ORIGIN); app.SWITCH.clear()
        app.LINK.update(token="", agent_id=None); app.HEALTH["paired"] = False

    def paired_with(self, i):
        app.LINK.update(token=self.tokens[i], agent_id=self.agents[i].pk); app.HEALTH["paired"] = True

    def local(self, path, origin=ORIGIN, body=None):
        request = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                         headers={"Origin": origin, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, {}

    def api(self, i, body, fp="new-browser"):
        client = APIClient(); client.force_authenticate(self.users[i])
        return client.post(URL, body, format="json", HTTP_X_DEVICE_ID=fp)

    def relink(self, i, fp="new-browser"):
        challenge = self.api(i, {}, fp).json()["challenge"]
        return self.api(i, {"challenge": challenge, **self.local(f"/health?challenge={challenge}")[1]["link"]}, fp)

    def test_same_account_is_found_again_from_another_browser(self):
        self.assertEqual(self.relink(0).status_code, 200)
        self.assertEqual(LocalTallyAgent.objects.get(pk=self.agents[0].pk).browser_device, "new-browser")
        self.assertEqual(LocalTallyAgent.objects.get(pk=self.agents[1].pk).browser_device, "old-1")

    def test_two_users_two_connectors_stay_independent(self):
        for i in (0, 1):
            self.paired_with(i)
            self.assertEqual(self.relink(i, f"browser-{i}").status_code, 200)
        self.assertEqual(list(LocalTallyAgent.objects.order_by("pk").values_list("browser_device", flat=True)), ["browser-0", "browser-1"])

    def test_forged_replayed_or_foreign_proof_is_refused(self):
        challenge = self.api(0, {}).json()["challenge"]
        self.assertEqual(self.api(0, {"challenge": challenge, "agent_id": self.agents[0].pk, "signature": "0" * 64}).status_code, 403)
        challenge = self.api(0, {}).json()["challenge"]
        link = self.local(f"/health?challenge={challenge}")[1]["link"]
        self.assertEqual(self.api(0, {"challenge": challenge, **link}).status_code, 200)
        self.assertEqual(self.api(0, {"challenge": challenge, **link}).status_code, 400)          # single use
        challenge = self.api(0, {}).json()["challenge"]
        self.assertEqual(self.api(0, {"challenge": challenge, **link}).status_code, 403)          # answer to an older challenge
        challenge = self.api(0, {}, "b1").json()["challenge"]
        self.assertEqual(self.api(0, {"challenge": challenge, **link}, "b2").status_code, 400)    # another browser's challenge

    def test_local_proof_is_only_for_the_web_origin(self):
        challenge = "x" * 43
        for origin in ("https://evil.example", "http://localhost:5173"):
            self.assertNotIn("link", self.local(f"/health?challenge={challenge}", origin)[1])
        self.assertNotIn("link", self.local("/health")[1])

    def test_revoked_device_is_not_relinked(self):
        LicensedDevice.objects.filter(pk=self.agents[0].device_id).update(status="REVOKED")
        self.assertEqual(self.relink(0).json()["code"], "DEVICE_NOT_AUTHORIZED")

    def presence(self, body, fp="fresh-profile"):
        return APIClient().post("/api/nexus/connector/presence/", body, format="json", HTTP_X_DEVICE_FINGERPRINT=fp)

    def test_new_customer_can_register_on_a_pc_whose_connector_is_already_paired(self):
        LocalTallyAgent.objects.filter(pk=self.agents[0].pk).update(tally_reachable=True, last_seen_at=timezone.now(), detected_serial="799999999")
        detect = lambda fp: APIClient().get("/api/nexus/tally/detect/", HTTP_X_DEVICE_FINGERPRINT=fp).json()
        self.assertFalse(detect("fresh-profile")["detected"])
        challenge = self.presence({}).json()["challenge"]
        link = self.local(f"/health?challenge={challenge}")[1]["link"]
        self.assertEqual(self.presence({"challenge": challenge, **link}, "another-browser").status_code, 400)
        challenge = self.presence({}).json()["challenge"]
        link = self.local(f"/health?challenge={challenge}")[1]["link"]
        self.assertEqual(self.presence({"challenge": challenge, **link}).status_code, 200)
        self.assertEqual(detect("fresh-profile")["tally_serial"], "799999999")
        self.assertFalse(detect("another-browser")["detected"])
        self.assertEqual(LocalTallyAgent.objects.get(pk=self.agents[0].pk).browser_device, "old-0")   # no access granted
        LocalTallyAgent.objects.filter(pk=self.agents[0].pk).update(last_seen_at=timezone.now() - timedelta(minutes=5))
        self.assertFalse(detect("fresh-profile")["detected"])   # never a stale serial

    def test_presence_needs_the_connectors_answer(self):
        challenge = self.presence({}).json()["challenge"]
        self.assertEqual(self.presence({"challenge": challenge, "agent_id": self.agents[0].pk, "signature": "0" * 64}).status_code, 403)

    def test_connector_renews_only_a_definitely_refused_credential(self):
        def refusal(code, body):
            return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(body))
        self.assertTrue(app.credential_denied(refusal(401, b'{"detail":"Invalid connector credential."}')))
        for code, body in ((401, b"<html>proxy</html>"), (403, b"Invalid connector credential"), (502, b"")):
            self.assertFalse(app.credential_denied(refusal(code, body)))
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(app, "CONFIG_PATH", Path(folder) / "credentials.dat"):
            config = {"installation_id": "abcdefgh-1", "token": "t", "scope": {"agent_id": 1}}
            app.HB["denied"] = 99
            app.start_new_pairing(config, "test")
            self.assertEqual((set(config), app.HB["denied"]), ({"installation_id"}, 0))
            self.assertNotEqual(config["installation_id"], "abcdefgh-1")
            kept = json.loads(app.unprotect((Path(folder) / "credentials.abcdefgh.bak").read_bytes()))
            self.assertEqual(kept["token"], "t")

    def test_unlicensed_account_cannot_switch_the_pc(self):
        r = self.relink(1)
        self.assertEqual((r.status_code, r.json()["can_switch"]), (409, False))
        self.assertNotIn("switch_ticket", r.json())
        self.assertEqual(self.local("/switch", body={"challenge": "x" * 43, "ticket": "0" * 64})[0], 403)
        self.assertFalse(app.SWITCH.is_set())

    def test_licensed_account_switches_the_pc_without_revoking_anyone(self):
        LocalTallyAgent.objects.filter(pk=self.agents[0].pk).update(detected_serial="735149529")   # this PC runs the second user's Tally
        r = self.relink(1).json()
        ticket = {"challenge": r["challenge"], "ticket": r["switch_ticket"]}
        self.assertEqual(self.local("/switch", "https://evil.example", ticket)[0], 403)
        self.assertEqual(self.local("/switch", body=ticket)[0], 202)
        self.assertTrue(app.SWITCH.is_set())
        self.assertEqual(LicensedDevice.objects.filter(status="ACTIVE").count(), 2)
        self.assertEqual(LocalTallyAgent.objects.get(pk=self.agents[0].pk).browser_device, "old-0")
