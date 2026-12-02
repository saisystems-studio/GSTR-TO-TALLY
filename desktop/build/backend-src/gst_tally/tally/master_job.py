"""Step 4 master preparation as a persistent background job.

The job row is the batch-level lock: it is held from creation until a terminal status. It is released early only when its
heartbeat -- written by a ticker independent of Tally I/O -- has stopped, i.e. the owning process is dead.
"""
import logging
import threading
from datetime import timedelta

from django.db import close_old_connections, transaction
from django.utils import timezone

from gst_tally.models import GSTImportBatch, LocalTallyJob, MasterPreparationJob, TallyImportJob

logger = logging.getLogger(__name__)
ACTIVE = ("PENDING", "RUNNING")
HEARTBEAT_SECONDS = 10
STALE_SECONDS = 60
REUSE_SECONDS = 300
WRITE_SETTLE_SECONDS = 180   # longer than the Connector's own write deadline


class PreparationSuperseded(Exception):
    pass


def is_stale(job):
    return (timezone.now() - job.heartbeat_at).total_seconds() > STALE_SECONDS


def latest(batch):
    return MasterPreparationJob.objects.filter(batch=batch).order_by("-id").first()


def serialize(job):
    stale = job.status in ACTIVE and is_stale(job)
    data = {"job_id": str(job.job_id), "batch_id": job.batch_id, "status": "INTERRUPTED" if stale else job.status,
            "in_progress": job.status in ACTIVE and not stale, "stage": job.stage, "total": job.total,
            "processed": job.processed, "error_code": job.error_code, "error_message": job.error_message,
            "ready": job.status == "COMPLETED"}
    if stale:
        data["error_message"] = "Master preparation was interrupted. Retry: masters already in Tally are reused."
    if job.status not in ACTIVE and job.result is not None:
        data["result"] = job.result
    return data


def _write_in_flight(batch):
    recent = LocalTallyJob.objects.filter(batch=batch, status__in=(LocalTallyJob.CLAIMED, LocalTallyJob.SENDING),
                                          claimed_at__gt=timezone.now() - timedelta(seconds=WRITE_SETTLE_SECONDS))
    return any(str((j.payload or {}).get("operation") or "").startswith("import_") for j in recent)


def start(batch, agent, fingerprint, force=False):
    """Returns (job_or_None, outcome): started | already_running | reused | import_running | write_in_flight."""
    from .import_job import ACTIVE_STATUSES, _is_stale as import_is_stale
    with transaction.atomic():
        GSTImportBatch.objects.select_for_update().get(pk=batch.pk)   # serialises every start for this batch
        job = latest(batch)
        if job and job.status in ACTIVE:
            if not is_stale(job):
                return job, "already_running"
            job.status, job.completed_at = "INTERRUPTED", timezone.now()
            job.save(update_fields=["status", "completed_at"])
        elif (job and not force and job.status == "COMPLETED" and job.fingerprint == fingerprint
              and job.completed_at > timezone.now() - timedelta(seconds=REUSE_SECONDS)):
            return job, "reused"
        if any(not import_is_stale(j) for j in TallyImportJob.objects.filter(batch=batch, status__in=ACTIVE_STATUSES)):
            return None, "import_running"
        if _write_in_flight(batch):
            return None, "write_in_flight"
        # Requests left by a dead run were never claimed, so never reached Tally: make sure they never do.
        LocalTallyJob.objects.filter(batch=batch, status=LocalTallyJob.QUEUED, claimed_at__isnull=True).update(
            status=LocalTallyJob.EXPIRED, error_message="Superseded by a new master preparation; never sent.")
        job = MasterPreparationJob.objects.create(batch=batch, local_agent=agent, fingerprint=fingerprint,
                                                  heartbeat_at=timezone.now())
    return job, "started"


def _update(job_id, **fields):
    """Writes only while this run still owns the batch."""
    return MasterPreparationJob.objects.filter(job_id=job_id, status__in=ACTIVE).update(heartbeat_at=timezone.now(), **fields)


def _ticker(job_id, stop):
    try:
        while not stop.wait(HEARTBEAT_SECONDS):
            if not _update(job_id):
                return
    finally:
        close_old_connections()


def run(job_id):
    from ..connector_context import current_agent, current_batch
    from .client import TallyConnectionError
    from .local_agent_transport import LocalAgentTallyClient
    from .service import prepare_master_results
    if not MasterPreparationJob.objects.filter(job_id=job_id, status="PENDING").update(
            status="RUNNING", heartbeat_at=timezone.now()):
        return
    job = MasterPreparationJob.objects.select_related("batch", "local_agent").get(job_id=job_id)
    stop = threading.Event()
    threading.Thread(target=_ticker, args=(job_id, stop), daemon=True).start()
    agent_token, batch_token = current_agent.set(job.local_agent), current_batch.set(job.batch)

    def progress(stage, processed, total):
        if not _update(job_id, stage=stage, processed=processed, total=total):
            raise PreparationSuperseded()

    try:
        client = LocalAgentTallyClient(job.local_agent, job.batch, run_id=str(job_id)) if job.local_agent_id else None
        result = prepare_master_results(job.batch, client=client, progress=progress)
        lost = next((r for r in result.get("masters", []) if r.get("transport_failed")), None)
        ok = bool(result.get("ready"))
        _update(job_id, status="COMPLETED" if ok else "FAILED", result=result, completed_at=timezone.now(),
                error_code="" if ok else ("TALLY_CONNECTION_LOST" if lost else "MASTER_PREPARATION_FAILED"),
                error_message="" if ok else str((lost or {}).get("message") or result.get("message") or "")[:2000])
    except PreparationSuperseded:
        logger.warning("Master preparation %s no longer owns its batch; stopped.", job_id)
    except Exception as exc:
        if not isinstance(exc, TallyConnectionError):
            logger.exception("Master preparation %s failed", job_id)
        _update(job_id, status="FAILED", error_code=getattr(exc, "code", "MASTER_PREPARATION_FAILED"),
                error_message=(str(exc) or type(exc).__name__)[:2000], completed_at=timezone.now())
    finally:
        stop.set()
        current_agent.reset(agent_token)
        current_batch.reset(batch_token)


def run_in_background(job_id):
    def target():
        try:
            run(job_id)
        finally:
            close_old_connections()
    threading.Thread(target=target, name=f"master-prep-{job_id}", daemon=True).start()
