"""Persist Universal registrations and (optionally) shadow legacy registrations to Nexus Universal.
Shadow mode is best-effort and can never change the legacy registration response."""
import logging
from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from . import client
from .models import UniversalRegistration

log = logging.getLogger(__name__)
DONE = {"REGISTERED", "PENDING_REVIEW", "ALREADY_REGISTERED"}
MAX_ATTEMPTS = 8  # then PERMANENT_FAILURE: visible to staff, never silently dropped, never auto-retried again


def apply_result(body, data=None, err=None):
    ext = str(body.get("external_customer_id", ""))[:100]
    reg, _ = UniversalRegistration.objects.get_or_create(external_customer_id=ext, defaults={"email": str(body.get("email", ""))[:254], "customer_name": str(body.get("customer_name", ""))[:150], "contact_number": str(body.get("contact_number", ""))[:20]})
    reg.attempts += 1
    reg.request_id = client.last_request_id()
    if err is not None:
        if err.code == "CUSTOMER_ALREADY_REGISTERED":
            reg.status, reg.nexus_customer_id = "ALREADY_REGISTERED", str((err.body or {}).get("customer_id", ""))
            reg.last_error = ""
        else:
            permanent = reg.attempts >= MAX_ATTEMPTS or (400 <= err.status < 500 and err.status not in (408, 429))  # non-retryable client errors
            reg.status, reg.last_error = ("PERMANENT_FAILURE" if permanent else "FAILED"), f"{err.status} {err.code}"[:200]
            reg.next_retry_at = None if permanent else timezone.now() + timedelta(minutes=min(2 ** reg.attempts, 240))
    else:
        pending = data.get("status") in ("PENDING_REVIEW", "PENDING_TALLY_VERIFICATION") or data.get("_http_status") == 202
        reg.status = "PENDING_REVIEW" if pending else "REGISTERED"
        reg.nexus_customer_id = str(data.get("customer_id") or reg.nexus_customer_id)
        reg.license_type, reg.license_state = data.get("license_type", ""), data.get("license_state", "") or (
            "PENDING_TALLY" if data.get("status") == "PENDING_TALLY_VERIFICATION" else "")
        reg.expires_at = data.get("expires_at") or ""
        reg.last_error = ""
    if err is None or err.code == "CUSTOMER_ALREADY_REGISTERED":
        reg.last_synced_at = timezone.now()
    reg.claimed_at = None
    reg.save()
    return reg


def register(body, idempotency_key=None):
    """Send one registration to Nexus. The row is claimed atomically (status -> SENDING) so concurrent workers/requests
    can never submit the same customer twice. Returns (registration, data|None, error|None); data is None when nothing was sent."""
    ext = str(body.get("external_customer_id", ""))[:100]
    reg, _ = UniversalRegistration.objects.get_or_create(external_customer_id=ext, defaults={
        "email": str(body.get("email", ""))[:254], "customer_name": str(body.get("customer_name", ""))[:150],
        "contact_number": str(body.get("contact_number", ""))[:20]})
    now = timezone.now()
    claimed = UniversalRegistration.objects.filter(pk=reg.pk).filter(
        Q(status="NEW") | Q(status="FAILED", next_retry_at__isnull=True) | Q(status="FAILED", next_retry_at__lte=now)
    ).update(status="SENDING", claimed_at=now)
    if not claimed:
        reg.refresh_from_db()
        return reg, None, None
    try:
        data = client.call("register", body, idempotency_key=idempotency_key or ext)
    except client.UniversalError as e:
        return apply_result(body, err=e), None, e
    except Exception:  # unexpected: release the claim so the retry job can pick it up
        UniversalRegistration.objects.filter(pk=reg.pk).update(status="FAILED", next_retry_at=now + timedelta(minutes=2))
        raise
    return apply_result(body, data=data), data, None


STALE_CLAIM = timedelta(minutes=10)


def retry_failed(exclude="", limit=50):
    """Scheduled-job entry point. (1) release stale SENDING claims, (2) send due FAILED rows (backoff via next_retry_at),
    (3) check PENDING_REVIEW rows through licenses/validate. Never raises. Returns (retried, permanent_failures)."""
    now, retried = timezone.now(), 0
    UniversalRegistration.objects.filter(status="SENDING", claimed_at__lt=now - STALE_CLAIM).update(status="FAILED", next_retry_at=now)
    due = UniversalRegistration.objects.filter(status="FAILED").filter(Q(next_retry_at__isnull=True) | Q(next_retry_at__lte=now)) \
        .exclude(external_customer_id=exclude).order_by("next_retry_at")[:limit]
    for reg in due:
        try:
            register({"external_customer_id": reg.external_customer_id, "customer_name": reg.customer_name,
                      "email": reg.email, "contact_number": reg.contact_number})
            retried += 1
        except Exception:  # noqa: BLE001
            log.exception("nexus_universal retry failed for %s", reg.external_customer_id)
    if getattr(settings, "NEXUS_UNIVERSAL_ENABLED", False):
        for reg in UniversalRegistration.objects.filter(status="PENDING_REVIEW")[:limit]:
            try:
                refresh_status(reg)
            except Exception:  # noqa: BLE001
                log.exception("nexus_universal status check failed for %s", reg.external_customer_id)
    permanent = list(UniversalRegistration.objects.filter(status="PERMANENT_FAILURE").values_list("external_customer_id", "last_error"))
    if permanent:
        log.error("nexus_universal PERMANENT registration failures needing admin action: %s", permanent)
    return retried, permanent


def _validate(external_id):
    """Nexus resolves a customer by external id OR serial. Migrated customers may carry either form, so a CUSTOMER_NOT_FOUND on the
    external id is retried once by the verified Tally serial (the id's suffix). Never guesses a different customer."""
    try:
        return client.call("validate_license", {"external_customer_id": external_id})
    except client.UniversalError as e:
        serial = external_id.split("-", 1)[1] if external_id.startswith("GSTR-") else ""
        if e.code == "CUSTOMER_NOT_FOUND" and serial.isdigit():
            return client.call("validate_license", {"serial_number": serial})
        raise


def refresh_status(reg):
    """Documented status check (Nexus has no approval callback): licenses/validate by external_customer_id."""
    try:
        d = _validate(reg.external_customer_id)
    except client.UniversalError as e:
        if e.code != "CUSTOMER_NOT_FOUND":
            reg.last_error = f"{e.status} {e.code}"[:200]
            reg.save()
        return reg
    reg.license_type, reg.license_state, reg.expires_at = d.get("license_type", ""), d.get("state", ""), d.get("expires_at") or ""
    reg.nexus_customer_id = str(d.get("customer_id") or reg.nexus_customer_id)
    if d.get("state") == "ACTIVE" and reg.status == "PENDING_REVIEW":
        reg.status = "REGISTERED"
    reg.save()
    return reg
