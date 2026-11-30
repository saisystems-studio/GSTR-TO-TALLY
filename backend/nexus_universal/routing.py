"""Single-path registration routing. NEXUS_INTEGRATION_MODE=UNIVERSAL sends registration to Nexus Universal ONLY;
LEGACY (default) never touches this module's network code. No fallback between systems, ever."""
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


def nexus_customer(ext):
    """The live (non-deleted) Nexus customer for this external id, or None. Raises UniversalError when Nexus cannot answer."""
    try:
        return mirror.client.call("validate_license", {"external_customer_id": ext})
    except mirror.client.UniversalError as e:
        if e.code == "CUSTOMER_NOT_FOUND":
            return None
        raise


def register_universal(form, tally_serial):
    if not settings.NEXUS_UNIVERSAL_ENABLED or not mirror.client.is_configured():
        return Response({"detail": "Universal licensing is not configured. Registration was not sent anywhere.", "code": "universal_unavailable"}, status=503)
    ext = external_id(tally_serial)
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
    # Only rows not synced in the last minute: a just-sent registration (Nexus may lag) is never re-sent, so no duplicates.
    UniversalRegistration.objects.filter(external_customer_id=ext, status__in=tuple(mirror.DONE)).filter(
        Q(last_synced_at__isnull=True) | Q(last_synced_at__lt=timezone.now() - timedelta(seconds=60))).update(status="NEW", attempts=0, next_retry_at=None, claimed_at=None)
    body = {"external_customer_id": external_id(tally_serial), "customer_name": str(form.get("name", "")).strip(),
            "email": str(form.get("email", "")).strip(), "contact_number": str(form.get("contact_number", "")).strip()}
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
        return Response({"detail": err.message, "code": err.code.lower(), "errors": (err.body or {}).get("fields", {})}, status=err.status if err.status < 500 else 502)
    if data is None and reg.status in ("SENDING", "FAILED", "NEW"):  # in flight elsewhere, or waiting for its backoff: never lost, never re-sent now
        return Response({"detail": "Registration is awaiting synchronization.", "code": "registration_queued", "message": "Registration Pending Sync. Your details are saved and will be sent to the licensing server automatically.", "registration_status": reg.status}, status=202)
    if reg.status == "PERMANENT_FAILURE":
        return Response({"detail": "Registration could not be completed. Please contact support.", "code": "registration_failed"}, status=502)
    if reg.status == "PENDING_REVIEW":
        return Response({"detail": "Waiting for Admin Approval. You will receive your User ID and password by email once approved.",
                         "code": "pending_admin_approval", "message": "Waiting for Admin Approval. You will receive your User ID and password by email once approved.", "registration_status": reg.status}, status=202)
    return Response({"detail": "Registered. Your credentials have been emailed by Nexus.", "message": "Registration Approved. Check your email for your User ID and temporary password.", "registration_status": reg.status,
                     "license_state": reg.license_state}, status=201)
