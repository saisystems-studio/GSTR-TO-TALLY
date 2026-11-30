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
