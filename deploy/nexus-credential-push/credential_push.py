"""Nexus -> project backend push of a freshly generated client secret (protocol v1, same as GSTR nexus_universal/credential_sync.py).
Drop into D:\\SaiInfosysNexus\\backend\\apps\\integrations\\credential_push.py.

Nexus keeps only a SHA-256 of a secret, so the only moment the clear secret exists is when it is generated (create / rotate / handoff
redeem). At that moment push_rotated() sends it, HMAC-signed and AES-256-GCM encrypted with a long-lived shared key, to the project's
configured receiver. Configuration (env, never in the DB; keys only as env-variable REFERENCES like every other Nexus secret):
  INTEGRATION_CREDENTIAL_PUSH={"GSTR001": {"url": "https://<gstr host>/api/nexus-universal/credentials/sync/", "key_env": "GSTR001_CREDENTIAL_SYNC_KEY"}}
  GSTR001_CREDENTIAL_SYNC_KEY=<same value as NEXUS_CREDENTIAL_SYNC_KEY in GSTR backend .env>
The result never contains the secret or the key."""
import base64
import hashlib
import hmac
import json
import logging
import os
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone as dt_timezone
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

VERSION = 1
MIN_KEY_LEN = 32
TS_HEADER, SIG_HEADER = "X-Nexus-Timestamp", "X-Nexus-Signature"
log = logging.getLogger(__name__)


# ------------------------------------------------------------------ protocol (pure; identical to GSTR credential_sync.build_push)
def _subkey(key, purpose):
    if not key or len(key) < MIN_KEY_LEN:
        raise ValueError("credential sync key missing or shorter than 32 characters")
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=b"nexus-credential-sync",
                info=f"{purpose}.v{VERSION}".encode()).derive(key.encode())


def build_push(key, project_code, client_id, secret, rotated_at=None, event_id=None, ts=None):
    ts = str(int(ts if ts is not None else time.time()))
    event_id = event_id or uuid.uuid4().hex
    if isinstance(rotated_at, datetime):
        rotated_at = rotated_at.astimezone(dt_timezone.utc).isoformat()
    rotated_at = rotated_at or datetime.now(dt_timezone.utc).isoformat()
    nonce = os.urandom(12)
    aad = f"v{VERSION}|{event_id}|{project_code}|{client_id}|{rotated_at}|{ts}".encode()
    ct = AESGCM(_subkey(key, "enc")).encrypt(nonce, secret.encode(), aad)
    body = json.dumps({"v": VERSION, "event_id": event_id, "project_code": project_code, "client_id": client_id, "rotated_at": rotated_at,
                       "nonce": base64.b64encode(nonce).decode(), "ciphertext": base64.b64encode(ct).decode()},
                      separators=(",", ":")).encode()
    sig = hmac.new(_subkey(key, "mac"), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    return body, {TS_HEADER: ts, SIG_HEADER: f"v{VERSION}={sig}", "Content-Type": "application/json"}


# ------------------------------------------------------------------ delivery
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _target(project_code):
    from django.conf import settings
    raw = str(getattr(settings, "INTEGRATION_CREDENTIAL_PUSH", "") or os.environ.get("INTEGRATION_CREDENTIAL_PUSH", "") or "").strip()
    try:
        cfg = (json.loads(raw) if raw else {}).get(project_code)
    except ValueError:
        log.error("INTEGRATION_CREDENTIAL_PUSH is not valid JSON")
        return None, None
    if not isinstance(cfg, dict) or not cfg.get("url"):
        return None, None
    url = str(cfg["url"])
    parts = urlsplit(url)
    if parts.scheme != "https" and parts.hostname not in ("localhost", "127.0.0.1"):
        log.error("credential push for %s refused: receiver URL must be https", project_code)
        return None, None
    return url, os.environ.get(str(cfg.get("key_env") or ""), "")


def push_rotated(project, client_id, secret, actor="", attempts=3, timeout=10):
    """Call right AFTER the new secret is committed. -> {"configured", "pushed", "code", "message"}; never raises."""
    from . import services as s
    url, key = _target(project.code)
    if not url:
        return {"configured": False, "pushed": False, "code": "PUSH_NOT_CONFIGURED",
                "message": "No automatic push is configured for this project; copy the secret to its backend."}
    if not key or len(key) < MIN_KEY_LEN:
        s.audit(project, "credentials.push_failed", client_id, ok=False, detail="sync key env missing/short", actor=actor)
        return {"configured": True, "pushed": False, "code": "PUSH_KEY_MISSING", "message": "The push key environment variable is not set on Nexus."}
    rotated_at = datetime.now(dt_timezone.utc)
    event_id = uuid.uuid4().hex
    code, message = "PUSH_FAILED", "The project backend did not accept the new secret."
    for i in range(attempts):
        body, headers = build_push(key, project.code, client_id, secret, rotated_at=rotated_at, event_id=f"{event_id}-{i}")
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.build_opener(_NoRedirect()).open(req, timeout=timeout) as r:
                ok = 200 <= getattr(r, "status", 200) < 300 and (json.loads(r.read().decode() or "{}") or {}).get("ok") is True
            if ok:
                s.audit(project, "credentials.pushed", client_id, detail=f"attempt {i + 1}", actor=actor)
                return {"configured": True, "pushed": True, "code": "PUSHED", "message": "The project backend received the new secret."}
            code = "PUSH_REJECTED"
        except urllib.error.HTTPError as exc:
            try:
                code = ((json.loads(exc.read().decode() or "{}").get("error") or {}).get("code") or f"HTTP_{exc.code}")[:40]
            except ValueError:
                code = f"HTTP_{exc.code}"
            if exc.code < 500 and exc.code != 429:
                break  # signature/project/stale errors will not fix themselves
        except (urllib.error.URLError, TimeoutError, OSError):
            code = "PUSH_UNREACHABLE"
        if i + 1 < attempts:
            time.sleep(0.5 * (2 ** i))
    log.warning("credential push for %s failed code=%s", project.code, code)
    s.audit(project, "credentials.push_failed", client_id, ok=False, detail=code, actor=actor)
    return {"configured": True, "pushed": False, "code": code, "message": message + " Copy the secret shown here to its backend."}
