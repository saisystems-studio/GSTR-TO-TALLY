from django.db import models


class UniversalRegistration(models.Model):
    """GSTR-side outbox/reference for a Nexus Universal registration (troubleshooting, dedupe, durable retry). No passwords/secrets."""
    external_customer_id = models.CharField(max_length=100, unique=True)
    customer_name = models.CharField(max_length=150, blank=True)
    email = models.EmailField(blank=True)
    contact_number = models.CharField(max_length=20, blank=True)
    status = models.CharField(max_length=32, default="NEW")  # NEW|SENDING|REGISTERED|PENDING_REVIEW|ALREADY_REGISTERED|FAILED|PERMANENT_FAILURE
    nexus_customer_id = models.CharField(max_length=64, blank=True)
    license_type = models.CharField(max_length=20, blank=True)
    license_state = models.CharField(max_length=24, blank=True)
    expires_at = models.CharField(max_length=40, blank=True)
    request_id = models.CharField(max_length=64, blank=True)
    last_error = models.CharField(max_length=200, blank=True)
    attempts = models.PositiveIntegerField(default=0)
    last_synced_at = models.DateTimeField(null=True, blank=True)  # last successful Nexus response (any accepted status)
    next_retry_at = models.DateTimeField(null=True, blank=True)
    claimed_at = models.DateTimeField(null=True, blank=True)  # set while status=SENDING; stale claims are reset by the retry job
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class UniversalCredential(models.Model):
    """The active Nexus Universal client credential, pushed by Nexus on every rotation (see credentials.py / credential_sync.py).
    Secrets are stored only encrypted (Fernet); .env stays the bootstrap/fallback. One row per project code."""
    project_code = models.CharField(max_length=40, unique=True)
    client_id = models.CharField(max_length=64)
    secret_enc = models.TextField()
    secret_hint = models.CharField(max_length=8, blank=True)  # last 4 characters only
    previous_client_id = models.CharField(max_length=64, blank=True)
    previous_secret_enc = models.TextField(blank=True)
    previous_valid_until = models.DateTimeField(null=True, blank=True)  # GSTR-side grace for the last good secret
    rotated_at = models.DateTimeField()  # Nexus clock: orders pushes, older ones are refused
    source = models.CharField(max_length=16, default="push")  # push | manual | env
    status = models.CharField(max_length=16, default="ACTIVE")  # ACTIVE | REJECTED (Nexus answered 401 to it)
    last_error_code = models.CharField(max_length=64, blank=True)
    last_error_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class CredentialSyncEvent(models.Model):
    """Replay protection for credential pushes: every accepted event_id is kept (pruned after a day)."""
    event_id = models.CharField(max_length=80, unique=True)
    received_at = models.DateTimeField(auto_now_add=True, db_index=True)
