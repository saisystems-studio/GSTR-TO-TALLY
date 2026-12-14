"""Automatic Nexus client-secret sync: signed push -> encrypted store -> live pickup, 401 refetch/retry, grace fallback,
revoked-key error, and no secret in responses or logs. All secrets here are random test values."""
import io
import json
import logging
import secrets
import time
import urllib.error
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from nexus_universal import client, credential_sync as cs, credentials, redact
from nexus_universal.models import UniversalCredential

SYNC_KEY = "test-sync-key-" + "x" * 40
ENV_ID, ENV_SECRET = "nxc_0000000000000001", "nxs_" + secrets.token_urlsafe(32)
ON = dict(NEXUS_UNIVERSAL_ENABLED=True, NEXUS_UNIVERSAL_PROJECT_CODE="GSTR001", NEXUS_UNIVERSAL_CLIENT_ID=ENV_ID,
          NEXUS_UNIVERSAL_CLIENT_SECRET=ENV_SECRET, NEXUS_CREDENTIAL_SYNC_KEY=SYNC_KEY, NEXUS_CREDENTIAL_CACHE_SECONDS=60,
          NEXUS_CREDENTIAL_GRACE_SECONDS=600)
URL = "/api/nexus-universal/credentials/sync/"


def new_secret():
    return "nxs_" + secrets.token_urlsafe(32)


class FakeNexus:
    """Accepts exactly the (client_id, secret) pairs in `valid`; anything else gets Nexus's 401 UNAUTHENTICATED."""

    def __init__(self, *valid, reject_code="UNAUTHENTICATED"):
        self.valid, self.reject_code, self.seen = set(valid), reject_code, []

    def open(self, opener, req, timeout=None):
        h = dict(req.header_items())
        pair = (h.get("X-client-id"), h.get("X-client-secret"))
        self.seen.append(pair)
        if pair not in self.valid:
            body = json.dumps({"ok": False, "error": {"code": self.reject_code, "message": "Missing or wrong X-Client-Id / X-Client-Secret."}})
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(body.encode()))

        class R:
            status = 200
            def read(self): return b'{"ok":true,"data":{"active":false}}'
            def __enter__(self): return self
            def __exit__(self, *a): pass
        return R()

    def patch(self):
        fake = self
        return mock.patch("urllib.request.OpenerDirector.open", lambda opener, req, timeout=None: fake.open(opener, req, timeout))


@override_settings(**ON)
class CredentialSyncTests(TestCase):
    def setUp(self):
        cache.clear()
        credentials.invalidate()
        self.api = APIClient()

    def tearDown(self):
        credentials.invalidate()

    def push(self, client_id, secret, key=SYNC_KEY, **kw):
        body, headers = cs.build_push(key, kw.pop("project_code", "GSTR001"), client_id, secret, **kw)
        return self.api.generic("POST", URL, body, content_type="application/json",
                                HTTP_X_NEXUS_TIMESTAMP=headers[cs.TS_HEADER], HTTP_X_NEXUS_SIGNATURE=headers[cs.SIG_HEADER])

    def assertNoSecret(self, text, *secrets_):
        for s in secrets_:
            self.assertNotIn(s, text)

    # ---------------------------------------------------------------- push -> store -> live pickup
    def test_push_is_stored_encrypted_and_used_without_restart(self):
        sec = new_secret()
        nexus = FakeNexus((ENV_ID, ENV_SECRET), ("nxc_0000000000000002", sec))
        with nexus.patch():
            client.call("session_introspect", {"session_token": "t"})
            self.assertEqual(nexus.seen[-1], (ENV_ID, ENV_SECRET))  # bootstrap from .env (current behaviour)
            with self.assertLogs(level="DEBUG") as logs:
                r = self.push("nxc_0000000000000002", sec)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["data"]["secret_hint"], "…" + sec[-4:])
            self.assertNoSecret(r.content.decode(), sec)
            self.assertNoSecret("\n".join(logs.output), sec)
            client.call("session_introspect", {"session_token": "t"})
            self.assertEqual(nexus.seen[-1], ("nxc_0000000000000002", sec))  # same process, no restart, cache already refreshed
        row = UniversalCredential.objects.get(project_code="GSTR001")
        self.assertNotIn(sec, row.secret_enc)
        self.assertEqual(credentials.decrypt(row.secret_enc), sec)

    def test_other_worker_picks_rotation_up_within_cache_ttl(self):
        sec = new_secret()
        credentials.current()  # this worker cached "no stored credential"
        with self.settings(NEXUS_CREDENTIAL_CACHE_SECONDS=0):
            UniversalCredential.objects.create(project_code="GSTR001", client_id="nxc_0000000000000002", rotated_at=timezone.now(),
                                               secret_enc=credentials.encrypt(sec), secret_hint=sec[-4:])
            self.assertEqual(credentials.current().secret, sec)

    # ---------------------------------------------------------------- 401 -> refetch -> retry
    def test_401_refetches_fresh_secret_and_retries_once(self):
        sec = new_secret()
        credentials.current()  # cached: nothing stored -> .env secret, which Nexus already revoked
        UniversalCredential.objects.create(project_code="GSTR001", client_id="nxc_0000000000000002", rotated_at=timezone.now(),
                                           secret_enc=credentials.encrypt(sec), secret_hint=sec[-4:])  # pushed to another worker
        nexus = FakeNexus(("nxc_0000000000000002", sec))
        with nexus.patch():
            data = client.call("register", {"external_customer_id": "E1"})  # non-idempotent: a 401 is refused before any work
        self.assertEqual(data, {"active": False})
        self.assertEqual(nexus.seen, [(ENV_ID, ENV_SECRET), ("nxc_0000000000000002", sec)])

    def test_wrong_customer_password_401_is_not_retried(self):
        nexus = FakeNexus(reject_code="INVALID_CREDENTIALS")
        with nexus.patch(), self.assertRaises(client.UniversalError) as ctx:
            client.call("login", {"user_id": "u", "password": "p"})
        self.assertEqual(ctx.exception.code, "INVALID_CREDENTIALS")
        self.assertEqual(len(nexus.seen), 1)

    # ---------------------------------------------------------------- sync failures keep the last good secret
    def test_refused_pushes_keep_last_good_secret(self):
        good = new_secret()
        self.assertEqual(self.push("nxc_0000000000000002", good).status_code, 200)
        bad = new_secret()
        cases = [
            (self.push("nxc_0000000000000003", bad, key="another-key-" + "y" * 40), 401, "SIGNATURE_INVALID"),
            (self.push("nxc_0000000000000003", bad, ts=time.time() - 3600), 401, "TIMESTAMP_SKEW"),
            (self.push("nxc_0000000000000003", bad, project_code="OTHER01"), 403, "PROJECT_MISMATCH"),
            (self.push("nxc_0000000000000003", bad, rotated_at=timezone.now() - timedelta(days=1)), 409, "STALE_ROTATION"),
        ]
        for r, status, code in cases:
            self.assertEqual((r.status_code, r.json()["error"]["code"]), (status, code))
            self.assertNoSecret(r.content.decode(), bad, good)
        tampered = self.api.generic("POST", URL, b'{"v":1}', content_type="application/json",
                                    HTTP_X_NEXUS_TIMESTAMP=str(int(time.time())), HTTP_X_NEXUS_SIGNATURE="v1=00")
        self.assertEqual(tampered.status_code, 401)
        c = credentials.current(force=True)
        self.assertEqual((c.client_id, c.secret), ("nxc_0000000000000002", good))

    def test_replayed_push_is_refused(self):
        sec = new_secret()
        body, h = cs.build_push(SYNC_KEY, "GSTR001", "nxc_0000000000000002", sec)
        send = lambda: self.api.generic("POST", URL, body, content_type="application/json",
                                        HTTP_X_NEXUS_TIMESTAMP=h[cs.TS_HEADER], HTTP_X_NEXUS_SIGNATURE=h[cs.SIG_HEADER])
        self.assertEqual(send().status_code, 200)
        r = send()
        self.assertEqual((r.status_code, r.json()["error"]["code"]), (409, "REPLAY"))

    def test_redelivered_push_is_idempotent(self):
        sec, when = new_secret(), timezone.now()
        self.assertEqual(self.push("nxc_0000000000000002", sec, rotated_at=when, event_id="e-0").status_code, 200)
        r = self.push("nxc_0000000000000002", sec, rotated_at=when, event_id="e-1")  # Nexus retry after a lost answer
        self.assertEqual(r.status_code, 200)
        self.assertEqual(UniversalCredential.objects.get().previous_client_id, ENV_ID)  # not shifted onto itself

    def test_nexus_side_module_interoperates(self):
        import importlib.util
        from pathlib import Path
        from django.conf import settings as dj
        path = Path(dj.BASE_DIR).parent / "deploy" / "nexus-credential-push" / "credential_push.py"
        if not path.exists():
            self.skipTest("Nexus-side module not present")
        spec = importlib.util.spec_from_file_location("nexus_credential_push", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sec = new_secret()
        body, h = mod.build_push(SYNC_KEY, "GSTR001", "nxc_0000000000000002", sec)
        r = self.api.generic("POST", URL, body, content_type="application/json",
                             HTTP_X_NEXUS_TIMESTAMP=h[mod.TS_HEADER], HTTP_X_NEXUS_SIGNATURE=h[mod.SIG_HEADER])
        self.assertEqual(r.status_code, 200)
        self.assertEqual(credentials.current().secret, sec)

    def test_endpoint_hidden_without_sync_key(self):
        with self.settings(NEXUS_CREDENTIAL_SYNC_KEY=""):
            self.assertEqual(self.push("nxc_0000000000000002", new_secret(), key=SYNC_KEY).status_code, 404)

    def test_bad_pushed_secret_falls_back_to_previous_inside_grace(self):
        bad = new_secret()
        self.assertEqual(self.push("nxc_0000000000000002", bad).status_code, 200)  # previous = the .env credential
        nexus = FakeNexus((ENV_ID, ENV_SECRET))
        with nexus.patch():
            client.call("session_introspect", {"session_token": "t"})
        self.assertEqual(nexus.seen, [("nxc_0000000000000002", bad), (ENV_ID, ENV_SECRET)])

    # ---------------------------------------------------------------- expired / revoked key
    def test_revoked_everywhere_gives_clear_masked_error_and_status(self):
        sec = new_secret()
        self.assertEqual(self.push("nxc_0000000000000002", sec).status_code, 200)
        UniversalCredential.objects.update(previous_valid_until=timezone.now() - timedelta(seconds=1))  # grace over
        credentials.invalidate()
        nexus = FakeNexus()
        with nexus.patch(), self.assertLogs(level="DEBUG") as logs:
            r = self.api.post("/api/nexus-universal/session/introspect/", {"session_token": "t"}, format="json")
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.json()["code"], "NEXUS_CREDENTIALS_REJECTED")
        self.assertNoSecret(r.content.decode(), sec, ENV_SECRET)
        self.assertNoSecret("\n".join(logs.output), sec, ENV_SECRET)
        self.assertEqual(UniversalCredential.objects.get().status, "REJECTED")
        admin = get_user_model().objects.create_user("adm", "adm@example.com", "x", is_staff=True)
        self.api.force_authenticate(admin)
        st = self.api.get("/api/nexus-universal/credentials/status/")
        self.assertEqual((st.json()["stored_status"], st.json()["last_error_code"]), ("REJECTED", "UNAUTHENTICATED"))
        self.assertNoSecret(st.content.decode(), sec, ENV_SECRET)
        nexus = FakeNexus(("nxc_0000000000000002", sec))  # Nexus accepts it again (e.g. integration re-enabled): mark cleared
        with nexus.patch():
            client.call("session_introspect", {"session_token": "t"})
        self.assertEqual(UniversalCredential.objects.get().status, "ACTIVE")

    # ---------------------------------------------------------------- masking
    def test_secret_masked_in_any_log_and_error(self):
        sec = new_secret()
        with self.assertLogs(level="DEBUG") as logs:
            logging.getLogger("anything").warning("leak %s / %r", sec, {"s": sec})
            logging.getLogger("anything").error("plain " + sec)
            try:
                raise ValueError(sec)
            except ValueError:
                logging.getLogger("anything").exception("boom")
        out = "\n".join(logs.output) + "".join(r.exc_text or "" for r in logs.records)
        self.assertNoSecret(out, sec)
        self.assertIn(redact.MASK, out)
        e = client.UniversalError(401, "X", f"bad {sec}", {"echo": sec})
        self.assertNoSecret(e.message + json.dumps(e.body) + str(e), sec)
        self.assertNotIn(sec, repr(credentials.Creds("nxc_1", sec)))

    def test_manual_set_and_status_command_never_print_secret(self):
        sec = new_secret()
        out = io.StringIO()
        with mock.patch("sys.stdin", io.StringIO(sec + "\n")):
            call_command("nexus_credentials", "set", "--client-id", "nxc_0000000000000009", stdout=out)
        call_command("nexus_credentials", "status", stdout=out)
        self.assertNoSecret(out.getvalue(), sec)
        self.assertEqual(credentials.current().secret, sec)
        call_command("nexus_credentials", "clear", stdout=out)
        self.assertEqual(credentials.current().secret, ENV_SECRET)


class LegacyModeUnchangedTests(TestCase):
    @override_settings(NEXUS_UNIVERSAL_ENABLED=False, NEXUS_CREDENTIAL_SYNC_KEY="")
    def test_disabled_universal_and_sync_stay_off(self):
        credentials.invalidate()
        self.assertEqual(APIClient().post("/api/nexus-universal/login/", {"user_id": "9", "password": "p"}, format="json").status_code, 404)
        self.assertEqual(APIClient().post(URL, {}, format="json").status_code, 404)
        with self.assertRaises(client.UniversalError) as ctx:
            client.call("login", {})
        self.assertEqual(ctx.exception.code, "universal_disabled")
