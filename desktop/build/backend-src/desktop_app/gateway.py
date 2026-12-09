"""HTTPS client for the existing hosted GSTR2Tally API (unchanged contracts). It holds no product key or secret."""
import json
import logging
import ssl
import threading
import time
import urllib.error
import urllib.request
from email.utils import parsedate_to_datetime

from django.conf import settings

logger = logging.getLogger(__name__)
STATE = {"online": None, "checked_at": 0.0}
MAX_RESPONSE = 8 * 1024 * 1024


class Offline(Exception):
    """The hosted backend did not answer. `sent` is True when the request may have been processed."""

    def __init__(self, message="The GSTR2Tally server cannot be reached.", sent=False):
        super().__init__(message)
        self.sent = sent


class SessionEnded(Exception):
    """The hosted backend (or Nexus behind it) no longer accepts this device's session."""

    def __init__(self, code="session_revoked", detail=""):
        super().__init__(detail or "This session has ended. Please sign in again.")
        self.code = code


class Reply:
    def __init__(self, status, data, headers):
        self.status, self.headers = status, headers
        self.data = data if isinstance(data, dict) else {"items": data}

    @property
    def ok(self):
        return 200 <= self.status < 300

    @property
    def code(self):
        return str(self.data.get("code", ""))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _context():
    context = ssl.create_default_context()
    try:   # a fresh Windows may not have downloaded the public root yet; certifi adds roots, verification stays on
        import certifi
        context.load_verify_locations(certifi.where())
    except (ImportError, OSError):
        pass
    return context


def _open(request, timeout):
    opener = urllib.request.build_opener(_NoRedirect(), urllib.request.HTTPSHandler(context=_context()))
    return opener.open(request, timeout=timeout)


def mark(online):
    if STATE["online"] is not online:
        logger.info("Hosted API is %s.", "reachable" if online else "unreachable")
    STATE.update(online=online, checked_at=time.time())


def request(method, path, body=None, token="", device_id="", timeout=25, idempotency_key=""):
    """One request to <hosted>/api/<path>. Raises Offline when no answer arrived, otherwise returns a Reply (any status)."""
    path = path.lstrip("/")
    if ".." in path or "://" in path or "\\" in path:
        raise ValueError("Unexpected API path.")
    headers = {"Accept": "application/json", "User-Agent": f"GSTR2TallyDesktop/{settings.DESKTOP_VERSION}"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if device_id:
        headers["X-Device-ID"] = headers["X-Device-Fingerprint"] = device_id
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    req = urllib.request.Request(f"{settings.DESKTOP_HOSTED_BASE}/api/{path}", data=data, headers=headers, method=method)
    try:
        try:
            response = _open(req, timeout)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            raw = response.read(MAX_RESPONSE)
            status, reply_headers = response.status, response.headers
    except urllib.error.URLError as exc:
        mark(False)
        # Name resolution, refusal and TLS failures happen before anything is sent; a timeout may not.
        raise Offline(sent=isinstance(getattr(exc, "reason", None), TimeoutError)) from None
    except OSError:
        mark(False)
        raise Offline(sent=True) from None
    try:
        parsed = json.loads(raw.decode("utf-8") or "{}")
    except ValueError:
        if status >= 500 or status < 400:   # a captive portal or a proxy error page is not our API
            mark(False)
            raise Offline("The GSTR2Tally server did not answer correctly.", sent=True) from None
        parsed = {}
    mark(True)
    try:
        when = parsedate_to_datetime(reply_headers.get("Date") or "")
    except (TypeError, ValueError):
        when = None
    if when:
        from . import entitlement
        entitlement.note_server_time(when)
    return Reply(status, parsed, reply_headers)


# --- Requests on behalf of the signed-in account -----------------------------------------------------------------------------
_refresh_lock = threading.Lock()


def _tokens(link):
    from nexus_auth import service
    try:
        value = json.loads(service.decrypt(link.token_enc) or "{}")
    except ValueError:
        value = {}
    return value if isinstance(value, dict) else {}


def store_tokens(link, access, refresh):
    from nexus_auth import service
    from nexus_auth.models import NexusLink
    link.token_enc = service.encrypt(json.dumps({"access": access, "refresh": refresh}))
    NexusLink.objects.filter(pk=link.pk).update(token_enc=link.token_enc)


def _refresh(link, stale):
    with _refresh_lock:
        link.refresh_from_db(fields=["token_enc"])
        current = _tokens(link)
        if current.get("access") and current["access"] != stale:
            return current["access"]   # another thread already renewed it
        if not current.get("refresh"):
            raise SessionEnded()
        reply = request("POST", "auth/refresh/", {"refresh": current["refresh"], "device_id": link.client_device_id}, device_id=link.client_device_id)
        if reply.status in (400, 401, 403):
            raise SessionEnded(reply.code or "session_revoked")
        if not reply.ok or not reply.data.get("access"):
            raise Offline("The GSTR2Tally server could not renew the session.")
        store_tokens(link, reply.data["access"], reply.data.get("refresh") or current["refresh"])
        return reply.data["access"]


def renewable(link):
    try:
        link.refresh_from_db(fields=["token_enc"])
        return bool(_refresh(link, _tokens(link).get("access", "")))
    except SessionEnded:
        return False


ENDED = ("session_revoked", "device_replaced", "nexus_required", "lease_expired", "user_not_found")


def authed(link, method, path, body=None, timeout=25):
    """Request with the hosted session of this link. A refused session raises SessionEnded; nothing is decided here locally."""
    if link is None or not link.token_enc:
        raise SessionEnded()
    access = _tokens(link).get("access") or _refresh(link, "")
    reply = request(method, path, body, access, link.client_device_id, timeout)
    if reply.status == 401:
        if reply.code in ENDED:
            raise SessionEnded(reply.code, str(reply.data.get("detail", "")))
        access = _refresh(link, access)
        reply = request(method, path, body, access, link.client_device_id, timeout)
        if reply.status == 401:
            raise SessionEnded(reply.code or "session_revoked", str(reply.data.get("detail", "")))
    return reply


def active_link():
    from nexus_auth.models import NexusLink
    return NexusLink.objects.filter(revoked_reason="").exclude(token_enc="").order_by("-last_checked_at", "-pk").first()
