"""Scheduled job (e.g. every 5 minutes via Task Scheduler/cron): retry failed Universal registrations, report permanent failures."""
from django.core.management.base import BaseCommand

from nexus_universal import mirror


class Command(BaseCommand):
    help = "Retry FAILED Universal registrations (backoff, max attempts) and list PERMANENT_FAILURE rows."

    def handle(self, *a, **o):
        retried, permanent = mirror.retry_failed()
        self.stdout.write(f"retried={retried} permanent_failures={len(permanent)}")
        for ext, err in permanent:
            self.stdout.write(f"  PERMANENT {ext}: {err}")
