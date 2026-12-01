from django.core.mail.backends.base import BaseEmailBackend


class HostedOnlyEmailBackend(BaseEmailBackend):
    """E-mail is sent by Nexus / the hosted backend, which hold the SMTP account. This PC has none, so a local send fails
    openly instead of being reported as delivered."""

    def send_messages(self, email_messages):
        raise RuntimeError("E-mail is sent by the GSTR2Tally server; this PC has no mail account.")
