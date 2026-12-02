"""Backend-side enforcement of Nexus session/licence state (Universal mode only).
Nexus has no signed offline lease (contract s5): the only bounded-offline mechanism is `offline_lease_seconds`
(advisory, from devices/authorize). We enforce it server-side on OUR clock, so PC clock changes are irrelevant."""
import hashlib
import time

from django.conf import settings
from django.core.cache import cache
from rest_framework.permissions import BasePermission

from . import client

DEFAULT_LEASE = 86400


def _k(kind, token):
    return f"nu:{kind}:" + hashlib.sha256(token.encode()).hexdigest()


def remember_lease(token, seconds):
    cache.set(_k("lease", token), int(seconds or DEFAULT_LEASE), None)


def check_session(token):
    """-> (allowed, reason). Inactive from Nexus => denied now. Unreachable => allowed only inside the lease."""
    if not token:
        return False, "no_session"
    try:
        d = client.call("session_introspect", {"session_token": token})
    except client.UniversalError as e:
        if e.code == "unreachable":
            last = cache.get(_k("ok", token))
            lease = cache.get(_k("lease", token), DEFAULT_LEASE)
            if last and time.time() - last <= lease:
                return True, "offline_lease"
            return False, "offline_lease_expired"
        return False, e.code
    if d.get("active") and d.get("license_state") == "ACTIVE":
        cache.set(_k("ok", token), time.time(), None)
        return True, "active"
    cache.delete(_k("ok", token))
    return False, d.get("reason") or d.get("license_state") or "inactive"


class UniversalSessionRequired(BasePermission):
    """Attach to protected views in Universal mode. Token from the X-Nexus-Session header."""
    message = "Universal session not authorized"

    def has_permission(self, request, view):
        if not settings.NEXUS_UNIVERSAL_ENABLED:
            return False
        ok, reason = check_session(request.headers.get("X-Nexus-Session", ""))
        self.message = reason
        return ok
