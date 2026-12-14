"""The ONE accessor for the Nexus Universal client credential.

Order: the encrypted store row (written by a Nexus push, credential_sync.py, or `manage.py nexus_credentials set`) -> .env bootstrap
(NEXUS_UNIVERSAL_CLIENT_ID / _SECRET). Store reads are cached in-process for NEXUS_CREDENTIAL_CACHE_SECONDS, so a rotation reaches every
worker within seconds without a restart; on a 401 the client calls fallbacks(), which bypasses the cache.
Secrets never leave this module in clear except to the HTTP header in client.py; logs only ever carry redact.hint()."""
import base64
import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import timedelta

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings
from django.db import DatabaseError, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from . import redact

log = logging.getLogger(__name__)
_lock = threading.Lock()
_cache = {"at": None, "creds": None}


class StaleRotation(Exception):
    """A push older than (or as old as) the stored rotation."""


@dataclass(frozen=True)
class Creds:
    client_id: str
    secret: str = field(repr=False)
    source: str = "env"  # store | env | previous
    status: str = "ACTIVE"
    previous_client_id: str = ""
    previous_secret: str = field(default="", repr=False)
    previous_valid_until: float = 0.0

    @property
    def hint(self):
        return redact.hint(self.secret)

    def previous(self):
        if self.previous_secret and self.previous_client_id and time.time() < self.previous_valid_until:
            return Creds(self.previous_client_id, self.previous_secret, "previous")
        return None


# ------------------------------------------------------------------ encryption at rest
def _fernet():
    raw = str(settings.NEXUS_CREDENTIAL_ENCRYPTION_KEY or "").strip()
    if raw:
        return Fernet(raw.encode())
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"gstr.nexus_universal.credential",
               info=b"fernet.v1").derive(settings.SECRET_KEY.encode())
    return Fernet(base64.urlsafe_b64encode(key))


@sensitive_variables("secret")
def encrypt(secret):
    return _fernet().encrypt(secret.encode()).decode()


def decrypt(token):
    return _fernet().decrypt(token.encode()).decode()


# ------------------------------------------------------------------ reading
def _env():
    cid, sec = settings.NEXUS_UNIVERSAL_CLIENT_ID, settings.NEXUS_UNIVERSAL_CLIENT_SECRET
    if not (cid and sec):
        return None
    redact.register(sec)
    return Creds(cid, sec, "env")


def _row():
    from .models import UniversalCredential
    code = settings.NEXUS_UNIVERSAL_PROJECT_CODE
    if not code:
        return None
    try:
        return UniversalCredential.objects.filter(project_code=code).first()
    except DatabaseError:
        log.warning("nexus_universal credential store unavailable; using the .env credential")
    except Exception:  # e.g. DB access forbidden in SimpleTestCase, apps not ready
        log.debug("nexus_universal credential store not readable here; using the .env credential")
    return None


@sensitive_variables("secret", "prev")
def _load_store():
    row = _row()
    if row is None:
        return None
    try:
        secret = decrypt(row.secret_enc)
    except (InvalidToken, ValueError):
        log.error("nexus_universal stored credential cannot be decrypted (encryption key changed?); using the .env credential")
        return None
    prev, until = "", 0.0
    if row.previous_secret_enc and row.previous_valid_until and row.previous_valid_until > timezone.now():
        try:
            prev, until = decrypt(row.previous_secret_enc), row.previous_valid_until.timestamp()
        except (InvalidToken, ValueError):
            prev = ""
    redact.register(secret, prev)
    return Creds(row.client_id, secret, "store", row.status, row.previous_client_id if prev else "", prev, until)


def current(force=False):
    """Active credential (store, else .env) or None. force=True skips the in-process cache."""
    now = time.monotonic()
    with _lock:
        fresh = _cache["at"] is not None and now - _cache["at"] < max(0, settings.NEXUS_CREDENTIAL_CACHE_SECONDS)
        if force or not fresh:
            _cache["creds"], _cache["at"] = _load_store(), now
        stored = _cache["creds"]
    return stored or _env()


def invalidate():
    with _lock:
        _cache["at"], _cache["creds"] = None, None


def fallbacks(failed):
    """Distinct credentials to try after `failed` got a 401: a freshly read store value (another worker may have received a push),
    the previous secret inside its grace window, then the .env bootstrap."""
    fresh = current(force=True)
    out, seen = [], {(failed.client_id, failed.secret)}
    for c in (fresh, fresh.previous() if fresh else None, _env()):
        if c and (c.client_id, c.secret) not in seen:
            seen.add((c.client_id, c.secret))
            out.append(c)
    return out


# ------------------------------------------------------------------ writing
@sensitive_variables("secret", "enc")
def store(client_id, secret, rotated_at=None, source="push", project_code=None):
    """Make (client_id, secret) the active credential. The one it replaces stays usable as `previous` for the grace window
    (only if it was not already rejected by Nexus). Raises StaleRotation for an out-of-order push."""
    from .models import UniversalCredential
    code = project_code or settings.NEXUS_UNIVERSAL_PROJECT_CODE
    rotated_at = rotated_at or timezone.now()
    grace_until = timezone.now() + timedelta(seconds=max(0, settings.NEXUS_CREDENTIAL_GRACE_SECONDS))
    enc = encrypt(secret)
    with transaction.atomic():
        row = UniversalCredential.objects.select_for_update().filter(project_code=code).first()
        if row is None:
            env = _env()
            row = UniversalCredential(project_code=code)
            if env and (env.client_id, env.secret) != (client_id, secret):  # the .env value was the last good one
                row.previous_client_id, row.previous_secret_enc, row.previous_valid_until = env.client_id, encrypt(env.secret), grace_until
        else:
            try:
                same = row.client_id == client_id and decrypt(row.secret_enc) == secret
            except (InvalidToken, ValueError):
                same = False
            if same and source == "push":
                return row  # a re-delivered push (Nexus retries when it lost our answer): idempotent
            if source == "push" and rotated_at <= row.rotated_at:
                raise StaleRotation()
            if not same and row.status == "ACTIVE":
                row.previous_client_id, row.previous_secret_enc, row.previous_valid_until = row.client_id, row.secret_enc, grace_until
        row.client_id, row.secret_enc, row.secret_hint = client_id, enc, secret[-4:]
        row.rotated_at, row.source, row.status, row.last_error_code, row.last_error_at = rotated_at, source, "ACTIVE", "", None
        row.save()
    invalidate()
    redact.register(secret)
    log.info("nexus_universal credential updated source=%s client_id=%s secret=%s", source, client_id, redact.hint(secret))
    return row


def clear(project_code=None):
    """Forget the stored credential: the .env bootstrap is used again."""
    from .models import UniversalCredential
    n = UniversalCredential.objects.filter(project_code=project_code or settings.NEXUS_UNIVERSAL_PROJECT_CODE).delete()[0]
    invalidate()
    return n


def mark_ok(creds):
    """A call succeeded with `creds`. Clears a REJECTED mark; an .env credential that works while the store's does not is adopted."""
    from .models import UniversalCredential
    try:
        if creds.source == "store" and creds.status != "ACTIVE":
            UniversalCredential.objects.filter(project_code=settings.NEXUS_UNIVERSAL_PROJECT_CODE, client_id=creds.client_id).update(
                status="ACTIVE", last_error_code="", last_error_at=None)
            invalidate()
        elif creds.source == "env" and _row() is not None:
            store(creds.client_id, creds.secret, source="env")
    except Exception:
        log.warning("nexus_universal could not record the credential state", exc_info=True)


def mark_rejected(creds, code):
    from .models import UniversalCredential
    log.error("nexus_universal credentials rejected by Nexus code=%s client_id=%s secret=%s source=%s",
              code, creds.client_id, creds.hint, creds.source)
    try:
        UniversalCredential.objects.filter(project_code=settings.NEXUS_UNIVERSAL_PROJECT_CODE).update(
            status="REJECTED", last_error_code=str(code)[:64], last_error_at=timezone.now())
        invalidate()
    except Exception:
        pass


def status():
    """Non-secret diagnostics (hints only)."""
    row = _row()
    c = current()
    out = {"source": c.source if c else None, "client_id": c.client_id if c else None, "secret_hint": c.hint if c else None,
           "sync_enabled": bool(settings.NEXUS_CREDENTIAL_SYNC_KEY), "env_fallback": bool(_env())}
    if row is not None:
        out.update({"stored_status": row.status, "stored_source": row.source, "rotated_at": row.rotated_at.isoformat(),
                    "last_error_code": row.last_error_code or None,
                    "last_error_at": row.last_error_at.isoformat() if row.last_error_at else None,
                    "previous_valid_until": row.previous_valid_until.isoformat() if row.previous_valid_until else None})
    return out


def connect_signals():
    from django.core.signals import setting_changed

    def _on_change(setting, **kw):
        if setting.startswith("NEXUS_") or setting == "SECRET_KEY":
            invalidate()
    setting_changed.connect(_on_change, weak=False, dispatch_uid="nexus_universal.credentials")
