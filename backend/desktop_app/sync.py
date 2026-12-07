"""Durable retry queue for online operations. Independent of Tally imports; a failed operation never deletes local data."""
import hashlib
import json
import logging
import secrets
import threading
import time
import uuid
from datetime import timedelta

from django.db import IntegrityError, close_old_connections, transaction
from django.utils import timezone

from . import entitlement, gateway
from .models import SyncItem

logger = logging.getLogger(__name__)
ALREADY_DONE = {"account_exists"}
PERMANENT = {400, 401, 403, 404, 409, 410, 422}


def enqueue(kind, dedupe_key, payload):
    """One row per operation: repeating it updates the waiting row instead of adding a second request."""
    from nexus_auth import service
    sealed = service.encrypt(json.dumps(payload))
    fields = {"payload_enc": sealed, "status": SyncItem.PENDING, "attempts": 0, "next_attempt_at": timezone.now(), "last_error": "", "result_code": ""}
    rows = SyncItem.objects.filter(kind=kind, dedupe_key=dedupe_key)
    # Repeated after an earlier one ended (sent, refused or discarded): a new operation with a new idempotency key.
    if not rows.exclude(status__in=(SyncItem.PENDING, SyncItem.SENDING)).update(
            **fields, idempotency_key=uuid.uuid4(), sent_at=None, updated_at=timezone.now()):
        if not rows.filter(status=SyncItem.PENDING).update(payload_enc=sealed, updated_at=timezone.now()) and not rows.exists():
            try:
                with transaction.atomic():
                    SyncItem.objects.create(kind=kind, dedupe_key=dedupe_key, idempotency_key=uuid.uuid4(), **fields)
            except IntegrityError:
                pass   # the same operation was queued at the same moment
    return rows.get()


# --- Tally identity for the hosted registration (existing Connector enrolment contract) ---------------------------------------
def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def cloud_present(device_id, tally):
    """Makes the Tally identity read on THIS PC known to the hosted backend, exactly as the Connector does for the web application:
    enrol, pair this device, report the discovery. Only values the local Connector read from TallyPrime are sent."""
    key = f"cloud-enrollment:{_digest(device_id)[:32]}"
    row = reply = None
    for fresh in (False, True):
        row = None if fresh else entitlement.get_secret_state(key)
        if not row or row["created"] < time.time() - 20 * 3600:
            poll, proof = secrets.token_urlsafe(48), secrets.token_urlsafe(48)
            reply = gateway.request("POST", "gst-tally/local-agent/enroll/", {
                "installation_id": str(uuid.uuid4()), "poll_hash": _digest(poll), "proof_hash": _digest(proof)})
            if not reply.ok:
                return reply
            row = {"id": reply.data["enrollment_id"], "poll": poll, "proof": proof, "created": time.time()}
            entitlement.put_secret_state(key, row)
        reply = gateway.request("POST", "nexus/connector/pair/", {"enrollment_id": row["id"], "proof": row["proof"]}, device_id=device_id)
        if reply.ok:
            break
        if reply.status == 429:
            return reply
    if not reply.ok:
        return reply
    identity = {k: v for k, v in (tally.get("identity") or {}).items() if not k.startswith("_")}
    return gateway.request("POST", "nexus/connector/discovery/", {
        **identity, "enrollment_id": row["id"], "poll_secret": row["poll"], "tally_reachable": True, "tally_serial": tally["tally_serial"]})


def send_registration(form, tally, device_id, idempotency_key=""):
    """Returns the hosted reply of the registration (or of the step that was refused)."""
    reply = cloud_present(device_id, tally)
    if not reply.ok:
        return reply
    return gateway.request("POST", "nexus/register/", form, device_id=device_id, timeout=45, idempotency_key=idempotency_key)


def _send(item, payload):
    key = str(item.idempotency_key)
    if item.kind == SyncItem.REGISTRATION:
        return send_registration(payload["form"], payload["tally"], payload["device_id"], key)
    if item.kind == SyncItem.CREDENTIALS_EMAIL:
        return gateway.request("POST", "nexus/credentials/resend/", payload, idempotency_key=key)
    if item.kind == SyncItem.USAGE_OPEN:
        from nexus_auth.models import NexusLink
        link = NexusLink.objects.filter(pk=payload["link"], revoked_reason="").first()
        return gateway.authed(link, "POST", "nexus/usage/open/", {"app_version": payload.get("app_version", "")})
    raise ValueError(f"Unknown operation {item.kind}.")


def backoff(attempts):
    return timedelta(seconds=min(3600, 30 * 2 ** min(attempts, 7)))


def process_due(limit=20):
    """Sends what is due. Returns the number of operations completed."""
    from nexus_auth import service
    now = timezone.now()
    # A crash while sending: the operation is repeated with its idempotency key; the server side is unique per Tally serial.
    SyncItem.objects.filter(status=SyncItem.SENDING, updated_at__lt=now - timedelta(minutes=5)).update(status=SyncItem.PENDING)
    done = 0
    for item in SyncItem.objects.filter(status=SyncItem.PENDING, next_attempt_at__lte=now).order_by("created_at")[:limit]:
        if not SyncItem.objects.filter(pk=item.pk, status=SyncItem.PENDING).update(status=SyncItem.SENDING, updated_at=timezone.now()):
            continue
        attempts, error, code, status, offline = item.attempts + 1, "", "", SyncItem.PENDING, False
        try:
            reply = _send(item, json.loads(service.decrypt(item.payload_enc) or "{}"))
            code = reply.code[:60]
            if reply.ok or (item.kind == SyncItem.REGISTRATION and code in ALREADY_DONE):
                status = SyncItem.SENT
            else:
                error = str(reply.data.get("detail") or reply.data.get("message") or f"HTTP {reply.status}")[:300]
                if reply.status in PERMANENT:
                    status = SyncItem.FAILED   # kept, visible, retried only when the user asks
        except gateway.Offline as exc:
            error, offline = str(exc)[:300], True
        except gateway.SessionEnded as exc:
            error, code, status = str(exc)[:300], exc.code[:60], SyncItem.FAILED
        except Exception as exc:   # noqa: BLE001 - recorded; the queue continues
            logger.exception("Pending operation %s could not be processed.", item.kind)
            error = type(exc).__name__
            status = SyncItem.FAILED if attempts >= 10 else SyncItem.PENDING
        SyncItem.objects.filter(pk=item.pk).update(
            status=status, attempts=attempts, last_error=error, result_code=code, updated_at=timezone.now(),
            next_attempt_at=timezone.now() + backoff(attempts), sent_at=timezone.now() if status == SyncItem.SENT else None)
        logger.info("Pending operation %s attempt %d: %s %s", item.kind, attempts, status, code)
        done += status == SyncItem.SENT
        if offline:
            break   # no connection: the rest would only wait for the same timeout
    return done


class Worker(threading.Thread):
    """Background loop of the local backend. It wakes rarely and talks to the server only when something is due."""
    LICENCE_SECONDS = 900

    def __init__(self, stop_event, interval=30):
        super().__init__(name="desktop-sync", daemon=True)
        self.stop_event, self.interval, self.next_licence = stop_event, interval, 0.0
        self.wake = threading.Event()

    def run(self):
        while not self.stop_event.is_set():
            try:
                close_old_connections()
                entitlement.mark_time()
                self.tick()
            except Exception:   # noqa: BLE001
                logger.exception("Background synchronisation will retry.")
            finally:
                close_old_connections()
            self.wake.wait(self.interval)
            self.wake.clear()

    def tick(self):
        back_online = False
        if gateway.STATE["online"] is not True and time.time() - gateway.STATE["checked_at"] >= self.interval - 1:
            try:   # one small request detects that internet is back
                gateway.request("GET", "nexus/config/", timeout=8)
            except gateway.Offline:
                return
            SyncItem.objects.filter(status=SyncItem.PENDING).update(next_attempt_at=timezone.now())
            self.next_licence, back_online = 0.0, True
        if SyncItem.objects.filter(status__in=(SyncItem.PENDING, SyncItem.SENDING)).exists():
            process_due()
        if time.monotonic() >= self.next_licence:
            link = gateway.active_link()
            if link:
                entitlement.revalidate(link, max_age=60 if back_online else self.LICENCE_SECONDS - 60)
            self.next_licence = time.monotonic() + self.LICENCE_SECONDS


WORKER = None


def start_worker(stop_event):
    global WORKER
    WORKER = Worker(stop_event)
    WORKER.start()
    return WORKER


def wake():
    if WORKER:
        WORKER.wake.set()
