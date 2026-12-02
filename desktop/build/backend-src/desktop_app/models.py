from django.db import models


class DesktopEntitlement(models.Model):
    """Signed proof of the last successful online licence check, bound to this PC, device and account."""
    link = models.OneToOneField("nexus_auth.NexusLink", related_name="desktop_entitlement", on_delete=models.CASCADE)
    payload = models.TextField()
    signature = models.CharField(max_length=64)
    updated_at = models.DateTimeField(auto_now=True)


class DesktopState(models.Model):
    """Small signed values kept across restarts (clock high-water mark, hosted configuration, support contact)."""
    key = models.CharField(max_length=64, primary_key=True)
    value = models.TextField()
    signature = models.CharField(max_length=64)
    updated_at = models.DateTimeField(auto_now=True)


class SyncItem(models.Model):
    """Online operation waiting for internet. The payload is encrypted; rows are kept after failure and never auto-deleted."""
    PENDING, SENDING, SENT, FAILED, DISCARDED = "PENDING", "SENDING", "SENT", "FAILED", "DISCARDED"
    STATUSES = [("PENDING", "PENDING"), ("SENDING", "SENDING"), ("SENT", "SENT"), ("FAILED", "FAILED"), ("DISCARDED", "DISCARDED")]
    REGISTRATION, CREDENTIALS_EMAIL, USAGE_OPEN = "registration", "credentials_email", "usage_open"

    kind = models.CharField(max_length=32)
    dedupe_key = models.CharField(max_length=120)
    idempotency_key = models.UUIDField(unique=True)
    payload_enc = models.TextField()
    status = models.CharField(max_length=12, choices=STATUSES, default="PENDING")
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField()
    last_error = models.CharField(max_length=300, blank=True)
    result_code = models.CharField(max_length=60, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["status", "next_attempt_at"], name="desktop_sync_due_idx")]
        constraints = [models.UniqueConstraint(fields=["kind", "dedupe_key"], name="desktop_sync_dedupe_uniq")]
