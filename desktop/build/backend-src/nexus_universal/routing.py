"""Single-path registration routing. NEXUS_INTEGRATION_MODE=UNIVERSAL sends registration to Nexus Universal ONLY;
LEGACY (default) never touches this module's network code. No fallback between systems, ever."""
import re

from django.conf import settings
from rest_framework.response import Response

from . import mirror


def is_universal():
    return settings.NEXUS_INTEGRATION_MODE == "UNIVERSAL"


def is_legacy_account(user_id):
    """Decided locally BEFORE any call (never a fallback after a denial): legacy User ID = Tally serial with a non-universal link."""
    from nexus_auth.models import NexusLink
    return bool(user_id) and NexusLink.objects.filter(nexus_user_id=user_id).exclude(license__has_key="universal").exists()


def external_id(tally_serial):
    return f"GSTR-{tally_serial}"  # verified Tally serial = stable customer identity


FIELD_MAP = {"customer_name": "name"}   # Nexus field name -> the registration form's field name
_NAME_RE = re.compile(r"^[^\W\d_][\w .,'\-]*$", re.UNICODE)


def validate_form(form):
    """Same rules the registration form promises; checked before any record is created. Returns {field: [message]} or {}."""
    name = str(form.get("name", "")).strip()
    errors = {}
    if len(name) < 2 or len(name) > 150 or not _NAME_RE.match(name) or not any(ch.isalpha() for ch in name):
        errors["name"] = ["Enter your full name (letters, spaces, . ' - only; 2 to 150 characters)."]
    return errors


def nexus_customer(ext):
    """The live (non-deleted) Nexus customer for this external id, or None. Raises UniversalError when Nexus cannot answer."""
    try:
        return mirror.client.call("validate_license", {"external_customer_id": ext})
    except mirror.client.UniversalError as e:
        if e.code == "CUSTOMER_NOT_FOUND":
            return None
        raise


def _submit_tally(reg, ext, tally, first):
    """HTTP 202 from customers/register: send the verified Tally details through tally/submit (contract). Returns the final data."""
    if not tally:
        return first
    try:
        res = mirror.client.call("tally_submit", {"external_customer_id": ext, "tally": tally})
    except mirror.client.UniversalError:
        return first   # stays pending; the next submission retries
    if res.get("status") == "REGISTERED":
        mirror.apply_result({"external_customer_id": ext}, data=res)
        reg.refresh_from_db()
    return res if res.get("status") == "REGISTERED" else {**res, "problems": res.get("problems") or first.get("problems") or []}


def register_universal(form, tally_serial, tally=None):
    if not settings.NEXUS_UNIVERSAL_ENABLED or not mirror.client.is_configured():
        return Response({"detail": "Universal licensing is not configured. Registration was not sent anywhere.", "code": "universal_unavailable"}, status=503)
    ext = external_id(tally_serial)
    invalid = validate_form(form)
    if invalid:   # rejected before any registration record exists, so nothing can be left behind to block the corrected form
        return Response({"detail": next(iter(invalid.values()))[0], "code": "validation_error", "errors": invalid}, status=422)
    # UNIVERSAL mode: Nexus GSTR001 is the sole authority. No local NexusLink/legacy table can block or allow registration.
    try:
        existing = nexus_customer(ext)
    except mirror.client.UniversalError:
        return Response({"detail": "Registration is temporarily unavailable. Please try again shortly.", "code": "universal_unavailable"}, status=503)
    if existing is not None:   # ACTIVE / INACTIVE / EXPIRED / PENDING: the account exists in Nexus; never re-register it
        return Response({"detail": "Customer Already Registered. This Tally Serial Number already has an account. Sign in with your User ID.", "code": "account_exists"}, status=409)
    # Not found in Nexus (never registered, or soft-deleted). A stale local outbox row must not suppress a genuine new registration.
    from .models import UniversalRegistration
    from datetime import timedelta
    from django.db.models import Q
    from django.utils import timezone
    # Obsolete local mapping (row says registered, Nexus no longer holds it): ask Nexus via customers/reconcile before dropping it.
    stale = UniversalRegistration.objects.filter(external_customer_id=ext, status__in=tuple(mirror.DONE)).filter(
        Q(last_synced_at__isnull=True) | Q(last_synced_at__lt=timezone.now() - timedelta(seconds=60)))
    if stale.exists():
        try:
            state = ((mirror.client.call("reconcile", {"external_customer_ids": [ext]}) or {}).get("results") or {}).get(ext)
        except mirror.client.UniversalError:
            state = None
        if state == "DELETED":
            return Response({"detail": "This account was removed by an administrator. Please contact support to restore it.", "code": "account_deleted"}, status=409)
    # Only rows not synced in the last minute: a just-sent registration (Nexus may lag) is never re-sent, so no duplicates.
    UniversalRegistration.objects.filter(external_customer_id=ext, status__in=tuple(mirror.DONE)).filter(
        Q(last_synced_at__isnull=True) | Q(last_synced_at__lt=timezone.now() - timedelta(seconds=60))).update(status="NEW", attempts=0, next_retry_at=None, claimed_at=None)
    body = {"external_customer_id": external_id(tally_serial), "customer_name": str(form.get("name", "")).strip(),
            "email": str(form.get("email", "")).strip(), "contact_number": str(form.get("contact_number", "")).strip()}
    if tally:
        body["tally"] = tally   # verified details read from TallyPrime by the Connector (contract: customers/register `tally`)
    # A previous submission rejected for validation (4xx, never accepted by Nexus) must not block the corrected form. Successful
    # registrations are untouched (DONE statuses), so duplicate protection is preserved.
    UniversalRegistration.objects.filter(external_customer_id=ext, status__in=("PERMANENT_FAILURE", "FAILED"), last_error__startswith="4").exclude(
        last_error__startswith="429").exclude(last_error__startswith="408").update(
        status="NEW", attempts=0, next_retry_at=None, claimed_at=None, last_error="", customer_name=body["customer_name"][:150],
        email=body["email"][:254], contact_number=body["contact_number"][:20])
    reg, data, err = mirror.register(body)
    if err:
        if err.code == "CUSTOMER_ALREADY_REGISTERED":
            # Nexus does not list it (validate said not found) yet refuses the id: the account was deleted (soft-deleted) in Nexus.
            # Deletion protection is never bypassed here; an authorised Nexus admin must Restore it.
            return Response({"detail": "This account was removed by an administrator. Please contact support to restore it.",
                             "code": "account_deleted"}, status=409)
        if err.status in (502, 503, 504):  # saved durably, will be retried; never silently lost
            return Response({"detail": "Registration saved; Nexus is temporarily unreachable and it will be retried. Please try again shortly.",
                             "code": "registration_queued", "message": "Registration Pending Sync. Your details are saved and will be sent to the licensing server automatically.", "registration_status": reg.status}, status=202)
        fields = {FIELD_MAP.get(k, k): v for k, v in ((err.body or {}).get("fields") or {}).items()}
        first = next((v[0] if isinstance(v, (list, tuple)) and v else str(v) for v in fields.values()), "")
        return Response({"detail": first or err.message, "code": err.code.lower(), "errors": fields}, status=err.status if err.status < 500 else 502)
    if data is not None and data.get("status") == "PENDING_TALLY_VERIFICATION":
        data = _submit_tally(reg, ext, tally, data)
        if data.get("status") == "PENDING_TALLY_VERIFICATION":
            problems = data.get("problems") or []
            return Response({"detail": "Tally verification is incomplete. " + " ".join(problems) if problems else "Tally verification is incomplete.",
                             "code": "tally_verification_pending", "problems": problems, "registration_status": "PENDING_TALLY_VERIFICATION"}, status=202)
    if data is None and reg.status in ("SENDING", "FAILED", "NEW"):  # in flight elsewhere, or waiting for its backoff: never lost, never re-sent now
        return Response({"detail": "Registration is awaiting synchronization.", "code": "registration_queued", "message": "Registration Pending Sync. Your details are saved and will be sent to the licensing server automatically.", "registration_status": reg.status}, status=202)
    if reg.status == "PERMANENT_FAILURE":
        return Response({"detail": "Registration could not be completed. Please contact support.", "code": "registration_failed"}, status=502)
    if reg.status == "PENDING_REVIEW" and (reg.license_state != "PENDING_TALLY"):
        return Response({"detail": "Waiting for Admin Approval. You will receive your User ID and password by email once approved.",
                         "code": "pending_admin_approval", "message": "Waiting for Admin Approval. You will receive your User ID and password by email once approved.", "registration_status": reg.status}, status=202)
    return Response({"detail": "Registration successful. Please check your email for your User ID and password.", "message": "Registration successful. Please check your email for your User ID (your Tally Serial Number) and password.", "registration_status": reg.status,
                     "license_state": reg.license_state}, status=201)
