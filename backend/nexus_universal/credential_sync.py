"""Signed + encrypted push of a rotated Nexus client secret (protocol v1). Nexus builds it with build_push() at the moment it generates
a secret (it keeps only a hash, so it cannot be fetched later); GSTR checks it with verify_push().

Shared key: NEXUS_CREDENTIAL_SYNC_KEY on both sides, a long-lived random string (>= 32 chars) that is NOT the client secret. Two
sub-keys are derived from it with HKDF-SHA256: one for the HMAC, one for AES-256-GCM.
  headers  X-Nexus-Timestamp: <unix seconds>   X-Nexus-Signature: v1=<hex HMAC-SHA256(mac_key, "<timestamp>." + raw body)>
  body     {"v": 1, "event_id", "project_code", "client_id", "rotated_at" (ISO-8601), "nonce" (b64), "ciphertext" (b64, GCM tag included)}
  AAD      "v1|event_id|project_code|client_id|rotated_at|timestamp"
Replay: timestamp within NEXUS_CREDENTIAL_SYNC_SKEW_SECONDS, event_id accepted once, rotated_at must be newer than the stored one.
This file is self-contained (stdlib + cryptography) so the same build_push() can be copied into Nexus unchanged."""
import base64
import hashlib
import hmac
import json
import os
import re
import time
import uuid
from datetime import datetime, timezone as dt_timezone

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

VERSION = 1
MIN_KEY_LEN = 32
MAX_BODY = 4096
TS_HEADER, SIG_HEADER = "X-Nexus-Timestamp", "X-Nexus-Signature"
ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,80}")
CLIENT_ID_RE = re.compile(r"nxc_[A-Za-z0-9]{8,60}")
SECRET_RE = re.compile(r"nxs_[A-Za-z0-9_\-]{20,200}")


class SyncError(Exception):
    """Carries only a code, an HTTP status and a fixed message: never key or secret material."""

    def __init__(self, code, status, message):
        super().__init__(message)
        self.code, self.status, self.message = code, status, message


def _subkey(key, purpose):
    if not key or len(key) < MIN_KEY_LEN:
        raise SyncError("SYNC_NOT_CONFIGURED", 503, "Credential sync key is missing or too short.")
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=b"nexus-credential-sync",
                info=f"{purpose}.v{VERSION}".encode()).derive(key.encode())


def _aad(event_id, project_code, client_id, rotated_at, ts):
    return f"v{VERSION}|{event_id}|{project_code}|{client_id}|{rotated_at}|{ts}".encode()


def build_push(key, project_code, client_id, secret, rotated_at=None, event_id=None, ts=None):
    """-> (raw_body_bytes, headers). rotated_at: aware datetime or ISO string (default now, UTC)."""
    ts = str(int(ts if ts is not None else time.time()))
    event_id = event_id or uuid.uuid4().hex
    if isinstance(rotated_at, datetime):
        rotated_at = rotated_at.astimezone(dt_timezone.utc).isoformat()
    rotated_at = rotated_at or datetime.now(dt_timezone.utc).isoformat()
    nonce = os.urandom(12)
    ct = AESGCM(_subkey(key, "enc")).encrypt(nonce, secret.encode(), _aad(event_id, project_code, client_id, rotated_at, ts))
    body = json.dumps({"v": VERSION, "event_id": event_id, "project_code": project_code, "client_id": client_id, "rotated_at": rotated_at,
                       "nonce": base64.b64encode(nonce).decode(), "ciphertext": base64.b64encode(ct).decode()},
                      separators=(",", ":")).encode()
    sig = hmac.new(_subkey(key, "mac"), ts.encode() + b"." + body, hashlib.sha256).hexdigest()
    return body, {TS_HEADER: ts, SIG_HEADER: f"v{VERSION}={sig}", "Content-Type": "application/json"}


def verify_push(key, body, timestamp, signature, skew=300, now=None):
    """Checks size, timestamp, HMAC, shape, then decrypts. -> dict(event_id, project_code, client_id, rotated_at: datetime, secret)."""
    if not isinstance(body, (bytes, bytearray)) or not body or len(body) > MAX_BODY:
        raise SyncError("INVALID_BODY", 400, "Invalid credential sync body.")
    mac_key = _subkey(key, "mac")
    try:
        ts = int(str(timestamp or ""))
    except ValueError:
        raise SyncError("SIGNATURE_INVALID", 401, "Missing or invalid signature.")
    expected = f"v{VERSION}=" + hmac.new(mac_key, str(ts).encode() + b"." + bytes(body), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, str(signature or "")):
        raise SyncError("SIGNATURE_INVALID", 401, "Missing or invalid signature.")
    if abs((now if now is not None else time.time()) - ts) > skew:  # checked after the HMAC, so the timestamp is authentic
        raise SyncError("TIMESTAMP_SKEW", 401, "Credential sync timestamp outside the allowed window.")
    try:
        d = json.loads(bytes(body).decode())
        event_id, project_code, client_id, rotated_at = d["event_id"], d["project_code"], d["client_id"], d["rotated_at"]
        nonce, ct = base64.b64decode(d["nonce"], validate=True), base64.b64decode(d["ciphertext"], validate=True)
        when = datetime.fromisoformat(str(rotated_at).replace("Z", "+00:00"))
    except (ValueError, KeyError, TypeError, AttributeError):
        raise SyncError("INVALID_BODY", 422, "Invalid credential sync payload.")
    if d.get("v") != VERSION or not ID_RE.fullmatch(str(event_id)) or not ID_RE.fullmatch(str(project_code)) \
            or not CLIENT_ID_RE.fullmatch(str(client_id)) or len(nonce) != 12 or when.tzinfo is None:
        raise SyncError("INVALID_BODY", 422, "Invalid credential sync payload.")
    try:
        secret = AESGCM(_subkey(key, "enc")).decrypt(nonce, ct, _aad(event_id, project_code, client_id, rotated_at, ts)).decode()
    except (InvalidTag, UnicodeDecodeError):
        raise SyncError("DECRYPT_FAILED", 400, "Credential sync payload could not be decrypted.")
    if not SECRET_RE.fullmatch(secret):
        raise SyncError("INVALID_BODY", 422, "Invalid credential sync payload.")
    return {"event_id": event_id, "project_code": project_code, "client_id": client_id, "rotated_at": when, "secret": secret}
