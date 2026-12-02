"""Idempotent API backfill: register existing LEGACY GSTR customers in Nexus Universal (GSTR001 Customer List).
Dry-run by default; --execute sends. Reads only local NexusLink/User rows, writes ONLY via the Universal API
(mirror.register: unique external id + atomic claim + CUSTOMER_ALREADY_REGISTERED handling => safe to re-run).
Legacy licences, links, devices and expiry dates are never modified. No secrets are printed."""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from nexus_auth.models import NexusLink
from nexus_universal import mirror
from nexus_universal.routing import external_id


class Command(BaseCommand):
    help = "Dry-run (default) or send existing legacy customers to Nexus Universal."

    def add_arguments(self, p):
        p.add_argument("--execute", action="store_true")
        p.add_argument("--limit", type=int, default=0)

    def handle(self, *a, **o):
        if o["execute"]:
            # customers/register issues a NEW trial in Nexus. Existing customers must be migrated on the Nexus side with
            # `migrate_tallysl_to_universal` (preserves User ID, password, licence and exact expiry; never issues a trial).
            raise CommandError("Disabled: this would create a second trial. Use Nexus `migrate_tallysl_to_universal` instead.")
        if o["execute"] and not (settings.NEXUS_UNIVERSAL_ENABLED and mirror.client.is_configured()):
            raise CommandError("Universal API is not enabled/configured (NEXUS_UNIVERSAL_*). Nothing was sent.")
        links = NexusLink.objects.exclude(license__has_key="universal").filter(revoked_reason="").select_related("user").order_by("pk")
        seen, counts = set(), {}
        for link in links:
            serial = str(link.nexus_user_id).strip()
            if not serial or serial in seen:
                continue
            seen.add(serial)
            if o["limit"] and len(seen) > o["limit"]:
                break
            u, lic = link.user, link.license or {}
            body = {"external_customer_id": external_id(serial),
                    "customer_name": (lic.get("customer_name") or u.get_full_name() or u.get_username())[:150],
                    "email": u.email or lic.get("email", ""), "contact_number": str(lic.get("contact_number", ""))[:20]}
            if not o["execute"]:
                self.stdout.write(f"DRY-RUN would register {body['external_customer_id']} <{body['email'] or 'no email'}>")
                continue
            reg, data, err = mirror.register(body)
            counts[reg.status] = counts.get(reg.status, 0) + 1
            self.stdout.write(f"{body['external_customer_id']}: {reg.status}{' ' + reg.last_error if reg.last_error else ''}")
        self.stdout.write(f"customers={len(seen)} " + " ".join(f"{k}={v}" for k, v in counts.items()))
