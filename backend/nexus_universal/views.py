import uuid

from django.conf import settings
from django.core.cache import cache
from rest_framework.permissions import AllowAny, IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView

from . import client, guard, mirror

STATUS_KEY = "nexus_universal:verification"
STEPS = ["registration", "authentication", "license_validation", "device_activation"]


# Fields each public route may forward (contract s1). Anything else is rejected, never passed to Nexus.
FIELDS = {
    "register": {"external_customer_id", "customer_name", "email", "contact_number", "tally", "idempotency_key"},
    "login": {"user_id", "password", "device_id"},
    "change_password": {"user_id", "current_password", "new_password"},
    "validate_license": set(),  # identity comes from the verified session, not the client
    "activation_request": set(), "activation_verify": set(),  # disabled on Universal projects (USE_DEVICE_AUTHORIZE)
    "device_authorize": {"user_id", "password", "device_id", "device_name", "confirm_transfer"},
    "device_transfer": {"user_id", "transfer_token", "confirm"},
    "session_introspect": {"session_token"},
    "logout": {"session_token"},
    "usage": {"event_type", "event_id", "occurred_at", "device_id", "events"},
}
REQUIRED = {
    "register": {"external_customer_id", "customer_name", "email", "contact_number"},
    "login": {"user_id", "password"},
    "change_password": {"user_id", "current_password", "new_password"},
    "device_authorize": {"user_id", "password", "device_id"},
    "device_transfer": {"user_id", "transfer_token", "confirm"},
    "session_introspect": {"session_token"},
    "logout": {"session_token"},
}
SESSION_BOUND = {"validate_license", "usage"}  # need a live Nexus session (X-Nexus-Session header)
THROTTLE = {"register": (5, 3600), "login": (10, 300), "change_password": (10, 300),
            "device_authorize": (10, 300), "device_transfer": (10, 300)}  # (calls, seconds) per client IP


def _ip(request):
    return request.META.get("REMOTE_ADDR", "?")


def _throttled(op, request):
    if op not in THROTTLE:
        return False
    n, sec = THROTTLE[op]
    k = f"nu:thr:{op}:{_ip(request)}"
    cache.add(k, 0, sec)
    try:
        return cache.incr(k) > n
    except ValueError:
        return False


class _Base(APIView):
    """Test-only: 404 unless NEXUS_UNIVERSAL_ENABLED. Denied login never falls back to legacy auth."""
    permission_classes = [AllowAny]
    op = None
    step = None

    def post(self, request):
        if not settings.NEXUS_UNIVERSAL_ENABLED:
            return Response({"detail": "Not found"}, status=404)
        body = request.data
        if not isinstance(body, dict) and not hasattr(body, "items"):
            return Response({"code": "INVALID_BODY", "message": "JSON object required"}, status=400)
        body = {k: v for k, v in body.items()}
        extra = set(body) - FIELDS[self.op]
        if extra:
            return Response({"code": "VALIDATION_ERROR", "message": "Unexpected fields", "fields": sorted(extra)}, status=422)
        missing = sorted(f for f in REQUIRED.get(self.op, ()) if body.get(f) in (None, ""))
        if missing:
            return Response({"code": "VALIDATION_ERROR", "message": "Missing fields", "fields": missing}, status=422)
        if _throttled(self.op, request):
            return Response({"code": "RATE_LIMITED", "message": "Too many requests"}, status=429)
        if self.op in SESSION_BOUND:
            token = request.headers.get("X-Nexus-Session", "")
            try:
                intro = client.call("session_introspect", {"session_token": token}) if token else {}
            except client.UniversalError as e:
                return Response({"code": e.code, "message": e.message}, status=e.status)
            if not intro.get("active"):
                return Response({"code": "SESSION_INACTIVE", "message": "Session not active", "reason": intro.get("reason")}, status=401)
            body["user_id"] = intro.get("user_id")  # server-derived; client cannot query another user
            body["session_token"] = token
        key = None
        if self.op == "register":
            key = body.pop("idempotency_key", None) or body["external_customer_id"]
            reg, rdata, rerr = mirror.register(body, key)
            if rerr:
                return Response({"code": rerr.code, "message": rerr.message, "nexus": rerr.body, "registration_status": reg.status}, status=rerr.status)
            if rdata is None:  # accepted earlier: dedupe, no second Nexus call
                return Response({"status": reg.status, "duplicate": True, "license_state": reg.license_state}, status=409)
            if reg.status == "PENDING_REVIEW":  # awaiting Nexus admin Save & Allow: no licence/credentials yet, not verified
                return Response({**{k: v for k, v in rdata.items() if k != "_http_status"}, "registration_status": reg.status}, status=202)
            st = cache.get(STATUS_KEY, {})
            st["registration"] = True
            cache.set(STATUS_KEY, st, None)
            return Response({**{k: v for k, v in rdata.items() if k != "_http_status"}, "registration_status": reg.status}, status=201)
        try:
            data = client.call(self.op, body, idempotency_key=key)
        except client.UniversalError as e:
            return Response({"code": e.code, "message": e.message, "nexus": e.body}, status=e.status)
        if self.op == "login" and not data.get("authorized"):
            return Response(data, status=403)  # never a silent success; reason is in data
        if self.op == "device_authorize" and data.get("session_token"):
            guard.remember_lease(data["session_token"], data.get("offline_lease_seconds"))
        if self.step and not (self.op in ("device_transfer", "device_authorize") and not data.get("session_token") and not data.get("transferred")):
            st = cache.get(STATUS_KEY, {})
            st[self.step] = True
            cache.set(STATUS_KEY, st, None)
        return Response(data)


def _mk(op, step=None):
    return type(f"U_{op}", (_Base,), {"op": op, "step": step})


Register = _mk("register", "registration")
Login = _mk("login", "authentication")
ChangePassword = _mk("change_password")
ValidateLicense = _mk("validate_license", "license_validation")
ActivationRequest = _mk("activation_request")
ActivationVerify = _mk("activation_verify", "device_activation")
DeviceAuthorize = _mk("device_authorize", "device_activation")
DeviceTransfer = _mk("device_transfer")
Introspect = _mk("session_introspect")
Logout = _mk("logout")
Usage = _mk("usage")


class SessionGuard(APIView):
    """Enforcement probe: 200 only while Nexus says session + licence are ACTIVE."""
    permission_classes = [guard.UniversalSessionRequired]

    def get(self, request):
        return Response({"allowed": True})


class RegistrationStatus(APIView):
    """Staff-only status check via documented licenses/validate (Nexus documents no approval callback)."""
    permission_classes = [IsAdminUser]

    def get(self, request):
        from .models import UniversalRegistration
        reg = UniversalRegistration.objects.filter(external_customer_id=request.query_params.get("external_customer_id", "")).first()
        if not reg:
            return Response({"detail": "unknown"}, status=404)
        if settings.NEXUS_UNIVERSAL_ENABLED:
            reg = mirror.refresh_status(reg)
        keys = ("external_customer_id", "status", "nexus_customer_id", "license_type", "license_state", "expires_at", "request_id", "last_error", "attempts", "last_synced_at")
        return Response({k: getattr(reg, k) for k in keys})


class TestConnection(APIView):
    """Staff-only. 'verified' requires every flow to have succeeded; reachability alone never verifies."""
    permission_classes = [IsAdminUser]

    def get(self, request):
        st = cache.get(STATUS_KEY, {})
        configured = client.is_configured()
        reachable = creds_valid = None
        if settings.NEXUS_UNIVERSAL_ENABLED and configured:
            try:
                client.call("session_introspect", {"session_token": "nxt_connectivity_probe"})
                reachable = creds_valid = True
            except client.UniversalError as e:
                reachable = e.status != 502
                creds_valid = (e.status not in (401, 403)) if reachable else None
        from . import credentials
        cs = credentials.status()
        out = {
            "enabled": settings.NEXUS_UNIVERSAL_ENABLED, "configured": configured,
            "credential_source": cs["source"], "secret_hint": cs["secret_hint"], "credential_sync_enabled": cs["sync_enabled"],
            "credentials_valid": creds_valid, "nexus_reachable": reachable,
            **{f"{s}_tested": bool(st.get(s)) for s in STEPS},
        }
        out["integration_verified"] = bool(creds_valid) and all(st.get(s) for s in STEPS)
        return Response(out)


class CredentialSync(APIView):
    """Receives a rotated client secret pushed by Nexus (credential_sync.py protocol v1). No session/JWT auth: the HMAC over the raw
    body with NEXUS_CREDENTIAL_SYNC_KEY is the authentication. 404 while the key is not configured. Responses never echo the secret."""
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        import datetime
        import logging
        from django.db import IntegrityError, transaction
        from django.utils import timezone
        from . import credential_sync as cs, credentials
        from .models import CredentialSyncEvent
        log = logging.getLogger("nexus_universal.credential_sync")
        key = settings.NEXUS_CREDENTIAL_SYNC_KEY
        if not key:
            return Response({"detail": "Not found"}, status=404)

        def fail(code, status, message):
            log.warning("nexus credential push refused code=%s ip=%s", code, _ip(request))
            return Response({"ok": False, "error": {"code": code, "message": message}}, status=status)

        k = f"nu:thr:credsync:{_ip(request)}"
        cache.add(k, 0, 60)
        try:
            if cache.incr(k) > 30:
                return fail("RATE_LIMITED", 429, "Too many requests")
        except ValueError:
            pass
        try:
            raw = request.body
            p = cs.verify_push(key, raw, request.headers.get(cs.TS_HEADER), request.headers.get(cs.SIG_HEADER),
                               skew=settings.NEXUS_CREDENTIAL_SYNC_SKEW_SECONDS)
        except cs.SyncError as e:
            return fail(e.code, e.status, e.message)
        if p["project_code"] != settings.NEXUS_UNIVERSAL_PROJECT_CODE:
            return fail("PROJECT_MISMATCH", 403, "This GSTR backend is not configured for that project.")
        try:
            with transaction.atomic():
                CredentialSyncEvent.objects.filter(received_at__lt=timezone.now() - datetime.timedelta(days=1)).delete()
                CredentialSyncEvent.objects.create(event_id=p["event_id"])
                row = credentials.store(p["client_id"], p["secret"], p["rotated_at"], source="push")
        except IntegrityError:
            return fail("REPLAY", 409, "This credential push was already received.")
        except credentials.StaleRotation:
            return fail("STALE_ROTATION", 409, "A newer credential is already active.")
        credentials.invalidate()  # again after commit: no worker thread may cache the pre-commit row
        log.info("nexus credential push accepted event_id=%s client_id=%s", p["event_id"], p["client_id"])
        return Response({"ok": True, "data": {"client_id": row.client_id, "secret_hint": f"…{row.secret_hint}",
                                              "rotated_at": row.rotated_at.isoformat(), "accepted": True}})


class CredentialStatus(APIView):
    """Staff-only, non-secret: which credential is in use (source + last-4 hint), sync state and the last Nexus rejection."""
    permission_classes = [IsAdminUser]

    def get(self, request):
        from . import credentials
        return Response(credentials.status())
