"""Universal Nexus API client (parallel to nexus_auth; never imported by it).
Client credential comes from credentials.current() (encrypted store pushed by Nexus, else backend .env). Payloads are passed through untouched: field names must come from the
Nexus contract, not from guesses here."""
import json
import logging
import threading
import time
import urllib.error
import urllib.request

from django.conf import settings
from django.views.decorators.debug import sensitive_variables

from . import credentials, redact

log = logging.getLogger(__name__)
_tl = threading.local()


def last_request_id():
    return getattr(_tl, "request_id", "")

SAFE_RETRY = {"session_introspect", "validate_license", "usage"}  # idempotent reads only; never register/login/authorize

ENDPOINTS = {
    "register": "customers/register",
    "tally_submit": "tally/submit",
    "reconcile": "customers/reconcile",
    "login": "auth/verify",
    "change_password": "auth/change-password",
    "forgot_password": "auth/forgot-password",
    "reset_password": "auth/reset-password",
    "validate_license": "licenses/validate",
    "activation_request": "activation/request",
    "activation_verify": "activation/verify",
    "device_transfer": "devices/transfer/confirm",
    "session_introspect": "sessions/introspect",
    "logout": "sessions/logout",
    "device_authorize": "devices/authorize",
    "usage": "usage/events",
}


class UniversalError(Exception):
    def __init__(self, status, code, message, body=None):
        message = redact.redact(message)  # error text and Nexus bodies reach API responses: never a secret
        super().__init__(message)
        self.status, self.code, self.message, self.body = status, code, message, redact.redact(body or {})


AUTH_REJECTED = {"UNAUTHENTICATED", "UNAUTHORIZED", "HTTP_ERROR"}  # NOT INVALID_CREDENTIALS: that is a customer's wrong password
REJECTED_MESSAGE = ("Nexus rejected GSTR's client credentials (expired or revoked). Rotate the secret in Nexus so the new one is pushed "
                    "to GSTR, or set it with `manage.py nexus_credentials set`.")


def _auth_rejected(e):
    return e.status == 401 and str(e.code).upper() in AUTH_REJECTED


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def is_configured():
    return bool(settings.NEXUS_UNIVERSAL_PROJECT_CODE and credentials.current())


def call(name, payload=None, idempotency_key=None):
    tries = 3 if name in SAFE_RETRY else 1
    for i in range(tries):
        try:
            return _call(name, payload, idempotency_key)
        except UniversalError as e:
            retryable = e.status in (502, 503, 504, 429) and e.code != "universal_disabled" and e.code != "not_configured"
            if i + 1 >= tries or not retryable:
                raise
            time.sleep(0.5 * (2 ** i))


def _call(name, payload=None, idempotency_key=None):
    """One attempt. A 401 for the client credential (rotated/revoked) is retried with a freshly read credential (store bypassing the
    cache, then the previous secret inside its grace window, then .env); a 401 is raised before Nexus does any work, so this is safe
    for non-idempotent calls too."""
    if not settings.NEXUS_UNIVERSAL_ENABLED:
        raise UniversalError(503, "universal_disabled", "Universal mode is disabled")
    creds = credentials.current() if settings.NEXUS_UNIVERSAL_PROJECT_CODE else None
    if creds is None:
        raise UniversalError(503, "not_configured", "Universal credentials are not configured")
    try:
        data = _send(name, payload, idempotency_key, creds)
        if creds.source == "store" and creds.status != "ACTIVE":
            credentials.mark_ok(creds)
        return data
    except UniversalError as e:
        if not _auth_rejected(e):
            raise
        first = e
    for alt in credentials.fallbacks(creds):
        log.warning("nexus_universal %s: client credential %s (%s) rejected; retrying with %s credential %s",
                    name, creds.hint, creds.source, alt.source, alt.hint)
        try:
            data = _send(name, payload, idempotency_key, alt)
        except UniversalError as e:
            if not _auth_rejected(e):
                raise
            continue
        credentials.mark_ok(alt)
        return data
    credentials.mark_rejected(creds, first.code)
    raise UniversalError(401, "NEXUS_CREDENTIALS_REJECTED", REJECTED_MESSAGE, {"code": "NEXUS_CREDENTIALS_REJECTED"})


@sensitive_variables("creds", "headers")
def _send(name, payload, idempotency_key, creds):
    url = settings.NEXUS_UNIVERSAL_BASE_URL.rstrip("/") + "/" + ENDPOINTS[name]
    headers = {
        "Content-Type": "application/json",
        "X-Client-Id": creds.client_id,
        "X-Client-Secret": creds.secret,
    }
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key  # contract: not persisted on Universal register; external_customer_id is the dedupe
    req = urllib.request.Request(url, data=json.dumps({**(payload or {}), "project_code": settings.NEXUS_UNIVERSAL_PROJECT_CODE}).encode(), headers=headers, method="POST")
    try:
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=settings.NEXUS_UNIVERSAL_TIMEOUT) as r:
            body = json.loads(r.read().decode() or "{}")
        if not body.get("ok", True):
            err = body.get("error") or {}
            raise UniversalError(200, err.get("code") or "error", err.get("message") or "error", err)
        _tl.request_id = body.get("request_id") or ""
        log.info("nexus_universal %s ok request_id=%s", name, body.get("request_id"))
        if name == "register" and getattr(r, "status", 200) == 202:
            body.setdefault("data", {})["_http_status"] = 202
        return body.get("data", body)
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode() or "{}")
        except ValueError:
            body = {}
        err = body.get("error") or body
        _tl.request_id = body.get("request_id") or ""
        log.warning("nexus_universal %s http=%s code=%s request_id=%s", name, exc.code, err.get("code"), body.get("request_id"))
        raise UniversalError(exc.code, err.get("code") or "http_error", err.get("message") or f"HTTP {exc.code}", err)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise UniversalError(502, "unreachable", "Nexus unreachable") from exc
