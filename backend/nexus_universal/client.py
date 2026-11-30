"""Universal Nexus API client (parallel to nexus_auth; never imported by it).
Client secret stays in backend env. Payloads are passed through untouched: field names must come from the
Nexus contract, not from guesses here."""
import json
import logging
import threading
import time
import urllib.error
import urllib.request

from django.conf import settings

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
        super().__init__(message)
        self.status, self.code, self.message, self.body = status, code, message, body or {}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def is_configured():
    s = settings
    return bool(s.NEXUS_UNIVERSAL_CLIENT_ID and s.NEXUS_UNIVERSAL_CLIENT_SECRET and s.NEXUS_UNIVERSAL_PROJECT_CODE)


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
    if not settings.NEXUS_UNIVERSAL_ENABLED:
        raise UniversalError(503, "universal_disabled", "Universal mode is disabled")
    if not is_configured():
        raise UniversalError(503, "not_configured", "Universal credentials are not configured")
    url = settings.NEXUS_UNIVERSAL_BASE_URL.rstrip("/") + "/" + ENDPOINTS[name]
    headers = {
        "Content-Type": "application/json",
        "X-Client-Id": settings.NEXUS_UNIVERSAL_CLIENT_ID,
        "X-Client-Secret": settings.NEXUS_UNIVERSAL_CLIENT_SECRET,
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
