"""One controlled GSTR001 test registration. Dry-run by default; --execute sends the live request.
Credentials come only from backend env; nothing secret is printed."""
import json
import logging
import uuid

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from nexus_universal import client


class Command(BaseCommand):
    help = "Dry-run (default) or send one Universal test registration."

    def add_arguments(self, p):
        p.add_argument("--name", required=True)
        p.add_argument("--email", required=True)
        p.add_argument("--phone", required=True)
        p.add_argument("--external-id", default=f"GSTR-TEST-{uuid.uuid4().hex[:8]}")
        p.add_argument("--execute", action="store_true")

    def handle(self, *a, **o):
        logging.getLogger("nexus_universal").addHandler(logging.StreamHandler(self.stdout))
        logging.getLogger("nexus_universal").setLevel(logging.INFO)
        from nexus_universal import credentials
        creds = credentials.current()
        missing = [n for n in ("ENABLED", "PROJECT_CODE") if not getattr(settings, f"NEXUS_UNIVERSAL_{n}")] + ([] if creds else ["CLIENT_ID/CLIENT_SECRET"])
        body = {"external_customer_id": o["external_id"], "customer_name": o["name"], "email": o["email"], "contact_number": o["phone"]}
        self.stdout.write(f"URL: {settings.NEXUS_UNIVERSAL_BASE_URL}customers/register\nproject: {settings.NEXUS_UNIVERSAL_PROJECT_CODE or '(unset)'}\n"
                          f"client_id: {creds.client_id if creds else 'UNSET'}  secret: {(creds.hint + ' (' + creds.source + ')') if creds else 'UNSET'}\n"
                          f"body: {json.dumps(body)}")
        if missing:
            raise CommandError(f"Missing/disabled settings: {', '.join(missing)}")
        if not o["execute"]:
            self.stdout.write("DRY RUN - add --execute to send.")
            return
        try:
            self.stdout.write(json.dumps(client.call("register", body, idempotency_key=o["external_id"]), indent=2))
        except client.UniversalError as e:
            raise CommandError(f"{e.status} {e.code}: {e.message} {json.dumps(e.body)}")
