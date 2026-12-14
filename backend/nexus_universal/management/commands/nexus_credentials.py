"""Nexus Universal client credential: status / manual set / clear / sync-key generation. Never prints a secret (hints only).

  manage.py nexus_credentials status
  manage.py nexus_credentials set --client-id nxc_...      (secret read from a hidden prompt, or stdin when piped)
  manage.py nexus_credentials clear                         (forget the stored value; .env is used again)
  manage.py nexus_credentials gen-sync-key                  (new random NEXUS_CREDENTIAL_SYNC_KEY for BOTH .env files)"""
import getpass
import json
import secrets
import sys

from django.core.management.base import BaseCommand, CommandError

from nexus_universal import credentials
from nexus_universal.credential_sync import CLIENT_ID_RE, SECRET_RE


class Command(BaseCommand):
    help = "Show or manage the Nexus Universal client credential used by GSTR (secrets are never printed)."

    def add_arguments(self, parser):
        parser.add_argument("action", choices=["status", "set", "clear", "gen-sync-key"])
        parser.add_argument("--client-id", default="")

    def handle(self, action, client_id="", **_):
        if action == "status":
            self.stdout.write(json.dumps(credentials.status(), indent=2, ensure_ascii=False))
        elif action == "set":
            if not CLIENT_ID_RE.fullmatch(client_id or ""):
                raise CommandError("--client-id nxc_... is required")
            secret = (getpass.getpass("Client secret (hidden): ") if sys.stdin.isatty() else sys.stdin.readline()).strip()
            if not SECRET_RE.fullmatch(secret):
                raise CommandError("That does not look like a Nexus client secret (nxs_...). Nothing was stored.")
            row = credentials.store(client_id, secret, source="manual")
            self.stdout.write(f"Stored client_id={row.client_id} secret=…{row.secret_hint} (encrypted). Picked up within seconds; no restart.")
        elif action == "clear":
            n = credentials.clear()
            self.stdout.write("Stored credential removed; the .env value is used again." if n else "Nothing stored.")
        else:
            self.stdout.write(secrets.token_urlsafe(48))
