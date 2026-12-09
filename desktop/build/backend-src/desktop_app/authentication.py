import time

from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication

from nexus_auth.authentication import NexusAwareJWTAuthentication
from nexus_auth.models import NexusLink

from . import entitlement, gateway

_tried = {}


class DesktopAuthentication(NexusAwareJWTAuthentication):
    """Shared checks plus the signed entitlement. When the offline period is over, the licence is first asked for online."""

    def authenticate(self, request):
        result = JWTAuthentication.authenticate(self, request)
        if not result:
            return result
        entitlement.mark_time()
        link = NexusLink.objects.filter(pk=result[1].get("nexus_link") or 0, user=result[0]).first()
        if link is None:
            raise AuthenticationFailed("Nexus sign-in required.", code="nexus_required")
        allowed, reason = entitlement.check(link)
        # Not more often than every 20 s per session, and never straight after a failed connection attempt.
        due = time.monotonic() - _tried.get(link.pk, float("-inf")) > 20
        just_failed = gateway.STATE["online"] is False and time.time() - gateway.STATE["checked_at"] < 5
        if not allowed and reason not in ("session_revoked", "device_replaced", "license_inactive") and due and not just_failed:
            _tried[link.pk] = time.monotonic()
            entitlement.online_check(link)
            link.refresh_from_db()
            allowed, reason = entitlement.check(link)
        if not allowed:
            raise AuthenticationFailed(entitlement.MESSAGES.get(reason, entitlement.MESSAGES["session_revoked"]), code=reason)
        return super().authenticate(request)
