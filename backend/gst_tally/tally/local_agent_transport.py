"""TallyClient-compatible relay through a customer's outbound local agent."""
import hashlib
import json
import time
import uuid
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

from .client import TallyConnectionError, assert_vouchers_balanced
from .json_response_parser import parse_json_response
from .response_parser import parse_response
from gst_tally.models import LocalTallyJob
from .connector_protocol import is_read_operation, operation


# The Connector re-checks the open company immediately before every write. When that check collides with its own background
# Tally read it refuses the request with one of these reasons, always before anything is sent to Tally.
NOT_SENT_REASONS = ("ValueError: Tally company is unavailable.", "ValueError: Registered serial and company GSTIN must both match.")
NOT_SENT_ATTEMPTS = 4
NOT_SENT_PAUSE_SECONDS = 2


class RefusedBeforeSending(TallyConnectionError):
    """The Connector refused the request before sending it to Tally."""


def refused_before_sending(job):
    return job.status == LocalTallyJob.FAILED and any(reason in (job.error_message or "") for reason in NOT_SENT_REASONS)


class LocalAgentTallyClient:
    """Send a single Tally HTTP request to the assigned Windows agent.

    A request is never re-enqueued after it has been claimed. If the result is
    unknown, the existing import reconciliation/query-back logic decides the
    safe next action rather than blindly creating another voucher.
    """
    def __init__(self, agent, batch, run_id=""):
        self.agent, self.batch, self.run_id = agent, batch, run_id
        self.last_http_status = None

    def post(self, payload, headers=None):
        body = payload.decode("utf-8") if isinstance(payload, bytes) else str(payload)
        return self._relay(body, headers or {"Content-Type": "application/xml; charset=utf-8"})

    def _relay(self, body, headers):
        """Delivers one request. A request the Connector refused before sending is offered again, each time re-checked by the
        Connector against the company really open; a request that may have reached Tally is never offered again."""
        for attempt in range(1, NOT_SENT_ATTEMPTS + 1):
            try:
                return self._deliver(body, headers)
            except RefusedBeforeSending:
                if attempt == NOT_SENT_ATTEMPTS:
                    raise
            time.sleep(NOT_SENT_PAUSE_SECONDS)
        raise AssertionError("unreachable")

    def _deliver(self, body, headers):
        operation_name = operation(body, headers)
        read = is_read_operation(operation_name)
        from gst_tally.connector import online
        self.agent.refresh_from_db(fields=["last_seen_at"])
        if read:
            # READ: a fresh job every call (a reused idempotency key returned stale results or a job stuck from an earlier call), a short
            # expiry so an unanswered read can never sit in the queue and block newer work, and a short bounded wait.
            if not online(self.agent):
                raise TallyConnectionError("TALLY_AGENT_OFFLINE", "The Connector has not reported in the last 45 seconds. Start the Connector and TallyPrime, then retry. Nothing was sent to Tally.")
            key = hashlib.sha256((str(self.batch.pk) + chr(10) + body + chr(10) + uuid.uuid4().hex).encode()).hexdigest()
            wait = float(getattr(settings, "TALLY_AGENT_READ_TIMEOUT", 25))
            expires = timezone.now() + timedelta(seconds=wait + 30)
        else:
            # WRITE: deterministic key, so an identical resend attaches to the SAME job and can never create a second write.
            # Master writes are scoped to their preparation run (each run first re-reads what exists), so an old run's stored
            # result is never replayed as if it were new. Only the preparation job sets run_id, and it never sends vouchers;
            # voucher keys stay batch-wide.
            scope = self.run_id + chr(10) if self.run_id else ""
            key = hashlib.sha256((scope + str(self.batch.pk) + chr(10) + body).encode()).hexdigest()
            wait = float(getattr(settings, "TALLY_AGENT_RESULT_TIMEOUT", 90))
            # Never outlives the caller: a write nobody is waiting for must not run late.
            expires = timezone.now() + timedelta(seconds=wait)
        from django.core.cache import cache
        breaker = f"agent-tally-unresponsive:{self.agent.id}"
        # Circuit breaker: after repeated read timeouts the Connector's Tally is wedged. Further reads/writes would only pile up
        # behind it (and a queued write could execute much later), so refuse them immediately until a read succeeds again.
        if (cache.get(breaker) or 0) >= 2:
            raise TallyConnectionError("TALLY_AGENT_UNRESPONSIVE", "Tally is not answering the Connector (repeated read timeouts). Nothing was sent. "
                                       "Close any open Tally dialog or restart TallyPrime, then retry.")
        if not read:
            # A refused job never reached Tally, and the Connector answers a known job id from its journal: the same write
            # continues under the next deterministic key, so identical resends still share one job.
            base, refusals = key, 0
            while True:
                previous = LocalTallyJob.objects.filter(idempotency_key=key).first()
                if previous is None or not refused_before_sending(previous):
                    break
                refusals += 1
                key = hashlib.sha256((base + chr(10) + str(refusals)).encode()).hexdigest()
        job, created = LocalTallyJob.objects.get_or_create(
            idempotency_key=key,
            defaults={"agent": self.agent, "batch": self.batch, "payload": {"operation": operation_name, "body": body, "headers": headers},
                      "expires_at": expires},
        )
        if job.agent_id != self.agent.id:
            raise TallyConnectionError("TALLY_AGENT_SCOPE_MISMATCH", "The Tally request belongs to another device.")
        if not read and not created and job.status == LocalTallyJob.EXPIRED and job.claimed_at is None:
            # Never claimed, so never sent: safe to queue the same write again.
            LocalTallyJob.objects.filter(pk=job.pk, status=LocalTallyJob.EXPIRED, claimed_at__isnull=True).update(
                status=LocalTallyJob.QUEUED, expires_at=expires, error_message="")
        if not job.payload.get("operation"):
            job.payload = {**job.payload, "operation": operation_name}
            job.save(update_fields=["payload"])
        deadline = time.monotonic() + wait
        last_beat = 0.0
        while time.monotonic() < deadline:
            if time.monotonic() - last_beat >= 5:
                last_beat = time.monotonic()
                self._heartbeat()
            job.refresh_from_db()
            if job.status == LocalTallyJob.SUCCESS:
                raw = str((job.acknowledgement or {}).get("raw_response", ""))
                if raw:
                    cache.delete(breaker)
                    self.last_http_status = 200
                    return raw.encode("utf-8")
                raise TallyConnectionError("TALLY_AGENT_INVALID_ACK", "Agent returned no Tally response.")
            if refused_before_sending(job):
                raise RefusedBeforeSending(
                    "TALLY_AGENT_WRITE_NOT_SENT", "The Connector could not confirm the company open in Tally, so this request was "
                    f"not sent to Tally: {job.error_message}")
            if job.status in (LocalTallyJob.FAILED, LocalTallyJob.RETRYABLE, LocalTallyJob.EXPIRED):
                raise TallyConnectionError("TALLY_AGENT_JOB_FAILED", job.error_message or "Local Tally agent could not complete the request.")
            time.sleep(0.3)   # 0.2s polling cost 5 DB queries/s per waiting request
        if read:
            # Safe to drop: a read changes nothing. Expire it so the Connector never picks it up late or blocks behind it.
            LocalTallyJob.objects.filter(pk=job.pk, status__in=(LocalTallyJob.QUEUED, LocalTallyJob.CLAIMED, LocalTallyJob.SENDING)).update(
                status=LocalTallyJob.EXPIRED, error_message="Read request timed out waiting for the Connector.")
            cache.set(breaker, (cache.get(breaker) or 0) + 1, 90)
            raise TallyConnectionError("TALLY_AGENT_READ_TIMEOUT", f"The Connector did not answer a read request within {int(wait)} seconds. Nothing was changed in Tally. Check that the Connector and TallyPrime are running, then retry.")
        if LocalTallyJob.objects.filter(pk=job.pk, status=LocalTallyJob.QUEUED, claimed_at__isnull=True).update(
                status=LocalTallyJob.EXPIRED, error_message="Write expired before the Connector claimed it; never sent."):
            raise TallyConnectionError("TALLY_AGENT_WRITE_NOT_SENT", "The Connector did not pick up the request, so it was cancelled. Nothing was sent to Tally.")
        raise TallyConnectionError("TALLY_AGENT_RESULT_UNKNOWN", "Tally acknowledgement is pending; reconciliation is required before retrying. The write was NOT retried; check Tally before sending again.")

    def _heartbeat(self):
        # Keep the import job alive while waiting for the agent, otherwise a
        # slow acknowledgement makes the job look abandoned (INTERRUPTED).
        from gst_tally.models import TallyImportJob
        TallyImportJob.objects.filter(batch=self.batch, status__in=("PENDING", "RUNNING", "VERIFYING")).update(
            heartbeat_at=timezone.now())

    def import_data(self, payload):
        assert_vouchers_balanced(payload)
        return parse_response(self.post(payload))

    def import_data_batch(self, payload):
        assert_vouchers_balanced(payload)
        return parse_response(self.post(payload))

    def import_json(self, payload, object_id="All Masters"):
        body = json.dumps(payload, ensure_ascii=True, separators=(",", ":"))
        return parse_json_response(self._relay(body, {
            "Content-Type": "application/json", "version": "1", "tallyrequest": "Import",
            "type": "Data", "id": object_id, "detailed-response": "Yes",
        }))
