from django.apps import AppConfig


class DesktopAppConfig(AppConfig):
    name = "desktop_app"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        """Replaces, inside this process only, the two places where the shared code would call a service that needs a server-side
        secret: licence re-validation and the Sandbox GSTIN lookup. The shared source files are unchanged."""
        from django.conf import settings
        if not getattr(settings, "DESKTOP_MODE", False):
            return
        from gst_tally import views as gst_views
        from gst_tally.services.gst_lookup import providers
        from nexus_auth import service

        from . import entitlement
        from .lookup import HostedSandboxProvider
        service.revalidate = entitlement.revalidate      # every caller imports it at call time
        providers.PROVIDERS["sandbox"] = HostedSandboxProvider
        gst_views.SandboxGSTProvider = HostedSandboxProvider
