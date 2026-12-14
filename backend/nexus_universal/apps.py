from django.apps import AppConfig


class NexusUniversalConfig(AppConfig):
    name = "nexus_universal"

    def ready(self):
        from . import credentials, redact
        redact.install_log_redaction()
        credentials.connect_signals()
