import hashlib
import re
import secrets
from datetime import timedelta

from django.conf import settings
from django.db.models import Q
from django.utils import timezone
from django.core.cache import cache
from django.utils import timezone
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from gst_tally.connector import fingerprint, online
from gst_tally.models import ConnectorEnrollment, LocalTallyAgent

from .models import ConnectorDiscovery, NexusLink

from . import service
from .client import NexusError, call

TICKET_TTL = 600
USAGE_DEDUPE_SECONDS = 60


class AuthThrottle(AnonRateThrottle):
    scope = "nexus_auth"   # own bucket: sensitive actions (register/login/password/activation) only
    rate = "30/min"


class PollThrottle(AnonRateThrottle):
    """Read-only status endpoints the Login screen polls (config, Tally detect, connector pairing). They previously shared
    the 30/min auth bucket and starved register/login with HTTP 429."""
    scope = "nexus_poll"
    rate = "120/min"


def fail(exc):
    """Translate a NexusError into a response. Unreachable Nexus never grants access."""
    return Response({"detail": exc.message, "code": exc.code, "errors": exc.errors}, status=exc.status if exc.status != 401 else 401)


def bad(message, code, status=400):
    return Response({"detail": message, "code": code}, status=status)


DISCOVERY_FRESH_SECONDS = 45
META_FIELDS = ("edition", "tss_details", "virtual_user_limit", "license_administrator", "gateway_server", "registered_email", "tss_expiry_date", "tss_active", "company_name", "company_gstin")


def digest(value):
    return hashlib.sha256(str(value).encode()).hexdigest()


def fresh_discovery(fp, serial=None):
    if not fp:
        return None
    proven = cache.get(f"presence-enrollment:{digest(fp)}") or 0
    qs = ConnectorDiscovery.objects.filter(Q(enrollment__browser_device=fp) | Q(enrollment_id=proven), last_seen_at__gte=timezone.now() - timedelta(seconds=DISCOVERY_FRESH_SECONDS))
    if serial:
        qs = ConnectorDiscovery.objects.filter(serial=serial, last_seen_at__gte=timezone.now() - timedelta(minutes=10))
    return qs.order_by("-last_seen_at").first()


def licensed_serial(value):
    """A real TallyPrime licence serial is a positive number. TallyPrime reports 0 in Educational Mode or while it is not activated."""
    value = str(value or "").strip()
    return value if value.isdigit() and int(value) > 0 else ""


LICENSE_UNAVAILABLE = {"detected": False, "code": "tally_license_unavailable",
                       "message": "TallyPrime is running but is not reporting a valid license serial number (it may be in Educational Mode "
                                  "or not activated). Activate your TallyPrime license, then click Retry."}


def detected_tally(request):
    """Serial/metadata reported by the local connector for this browser; never invented."""
    fp = fingerprint(request)
    disc = fresh_discovery(fp)
    if not disc and settings.DEBUG and request.META.get("REMOTE_ADDR") in ("127.0.0.1", "::1") and not request.META.get("HTTP_X_FORWARDED_FOR"):
        # Local development only: the browser fingerprint is per-origin (localhost:5173 vs :5174), so a connector paired from
        # another dev port is still the same machine's connector. The serial is still the connector's verified Tally read.
        disc = ConnectorDiscovery.objects.filter(last_seen_at__gte=timezone.now() - timedelta(seconds=DISCOVERY_FRESH_SECONDS)).order_by("-last_seen_at").first()
    if disc:
        if disc.tally_reachable and licensed_serial(disc.serial):
            return {"detected": True, "tally_serial": licensed_serial(disc.serial), "identity": disc.metadata}
        if disc.tally_reachable or (disc.metadata or {}).get("_tally_running"):
            return dict(LICENSE_UNAVAILABLE)
        return {"detected": False, "code": "tally_not_running", "message": "TallyPrime is not running or its serial number could not be verified. Open TallyPrime and retry."}
    agent = LocalTallyAgent.objects.filter(browser_device=fp).order_by("-last_seen_at").first() if fp else None
    if fp and not agent:   # a paired Connector that proved, over this PC's loopback, that it is here (ConnectorPresenceView)
        agent = LocalTallyAgent.objects.filter(pk=cache.get(f"presence:{digest(fp)}") or 0).first()
    if not agent or not online(agent):
        return {"detected": False, "code": "connector_offline", "message": "This server has no report from your Connector. Start the GSTR2Tally Connector and make sure it is set to this same server, then retry."}
    if agent.tally_reachable and not licensed_serial(agent.detected_serial):
        return dict(LICENSE_UNAVAILABLE)
    if not agent.tally_reachable:
        return {"detected": False, "code": "tally_not_running", "message": "TallyPrime is not running or its serial number could not be verified. Open TallyPrime and retry."}
    return {"detected": True, "tally_serial": agent.detected_serial,
            "identity": {**(agent.identity or {}), "company_name": agent.detected_company_name, "company_gstin": agent.detected_company_gstin}}


def tally_details(tally):
    """The Nexus `tally` object, built ONLY from what the Connector actually read from TallyPrime. Missing values stay absent
    (never guessed), so Nexus reports exactly what is still needed."""
    m = tally.get("identity") or {}
    ed = str(m.get("edition") or "")
    out = {"serial": str(tally.get("tally_serial") or ""), "edition": ed.replace("TallyPrime", "").strip() or ed,
           "license_admin": m.get("license_administrator"), "tss_expiry": m.get("tss_expiry_date"),
           "gstin": m.get("company_gstin"), "company_name": m.get("company_name")}
    tss = m.get("tss_active", m.get("tss_details"))
    if tss not in (None, ""):
        out["tss_active"] = tss
    return {k: v for k, v in out.items() if v not in (None, "")}


class PublicView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [AuthThrottle]


class ConfigView(PublicView):
    throttle_classes = [PollThrottle]
    def get(self, request):
        # UNIVERSAL mode always uses the Nexus-style forms (User ID + password; no local password registration), whatever NEXUS_ENABLED says.
        universal = settings.NEXUS_INTEGRATION_MODE == "UNIVERSAL"
        return Response({"enabled": bool(settings.NEXUS_ENABLED or universal), "enforce": settings.NEXUS_ENFORCE, "product": settings.NEXUS_PRODUCT_ID,
                         "mode": settings.NEXUS_INTEGRATION_MODE})


class DetectSerialView(PublicView):
    throttle_classes = [PollThrottle]
    def get(self, request):
        result = detected_tally(request)
        result.pop("identity", None)
        return Response(result)



class RegisterView(PublicView):
    def post(self, request):
        d = request.data
        tally = detected_tally(request)

        if not tally["detected"]:
            return bad(tally["message"], tally["code"], 409)

        # Always use the verified Connector serial.
        # Never trust the serial supplied by the browser.
        payload = {
            "name": str(d.get("name", "")).strip(),
            "email": str(d.get("email", "")).strip(),
            "contact_number": str(d.get("contact_number", "")).strip(),
            "tally_serial": tally["tally_serial"],
            "product": settings.NEXUS_PRODUCT_ID,
        }

        from nexus_universal.routing import (
            is_universal,
            register_universal,
        )

        # UNIVERSAL mode: Register through Universal API only.
        if is_universal():
            return register_universal(d, tally["tally_serial"], tally_details(tally))

        # LEGACY mode: Preserve existing registration behaviour.
        try:
            result = call("POST", "register/", payload)

            # Optional synchronization to Nexus Universal GSTR001.
            # This must not change the successful legacy response.
            if (
                getattr(settings, "NEXUS_UNIVERSAL_ENABLED", False)
                and getattr(settings, "NEXUS_UNIVERSAL_LEGACY_SHADOW", False)
            ):
                try:
                    import logging

                    from nexus_universal import mirror
                    from nexus_universal.routing import external_id

                    registration_body = {
                        "external_customer_id": external_id(
                            tally["tally_serial"]
                        ),
                        "customer_name": payload["name"],
                        "email": payload["email"],
                        "contact_number": payload["contact_number"],
                    }

                    reg, data, err = mirror.register(
                        registration_body
                    )

                    if err is not None:
                        logging.getLogger(__name__).warning(
                            "Nexus Universal sync pending or failed: %s",
                            reg.status,
                        )

                except Exception:
                    import logging

                    logging.getLogger(__name__).exception(
                        "Nexus Universal shadow sync failed"
                    )

            return Response(result, status=201)

        except NexusError as exc:
            if exc.status == 409 or exc.code == "account_exists":
                return bad(
                    "Existing Account: this Tally Serial Number is "
                    "already registered. Sign in with your User ID, "
                    "use Forgot Password, or choose Activate User. "
                    "Registering again cannot replace the existing "
                    "account or its email address.",
                    "account_exists",
                    409,
                )

            return fail(exc)



class LoginView(PublicView):
    def post(self, request):
        d = request.data
        device = service.device_block(d)
        from nexus_universal.routing import is_universal
        if is_universal():  # UNIVERSAL mode: Nexus Universal auth/verify only, never the legacy endpoint (a stale legacy link must not redirect login)
            from nexus_universal import session as _uni
            return _uni.login(d, device)
        user_id = str(d.get("user_id", "")).strip()
        # First-time enrollment only when the Connector's verified Tally read matches the account being signed in to.
        tally = detected_tally(request)
        enroll = bool(tally.get("detected") and user_id and str(tally.get("tally_serial", "")).strip() == user_id)
        try:
            body = call("POST", "auth/login/", {"user_id": str(d.get("user_id", "")).strip(), "password": str(d.get("password", "")), "device": device,
                                                   **({"confirm_transfer": True} if d.get("confirm_transfer") is True else {}),
                                                   **({"enroll_device": True} if enroll else {})})
        except NexusError as exc:
            if exc.code == "device_conflict":  # Nexus tallysl contract: 409 device_conflict; client asks OK/Cancel, retries with confirm_transfer
                return Response({"detail": "Your account is already active on another device. Do you want to continue on this device? The previous device will be logged out.",
                                 "code": "device_conflict"}, status=409)
            return fail(exc)
        token = body["token"]
        if body.get("must_change_password"):
            ticket = secrets.token_urlsafe(24)
            cache.set(f"nexus-chg:{ticket}", token, TICKET_TTL)
            return Response({"detail": "Choose a new password before continuing.", "code": "password_change_required", "ticket": ticket}, status=403)
        lic = body.get("license") or {}
        problem = service.license_error(lic)
        if problem:
            return Response({"detail": problem[1], "code": problem[0], "license": lic}, status=403)
        session = service.establish(body["account"], token, lic, device["client_device_id"])
        if body.get("device_replaced"):  # end every other local session for this serial immediately
            service.record_device_replacement(body["account"], device)
        return Response({"license": lic, **session})


class ChangePasswordView(PublicView):
    def post(self, request):
        d = request.data
        from nexus_universal.routing import is_universal
        if is_universal() and isinstance(cache.get(f"nexus-chg:{d.get('ticket', '')}"), dict):  # ticket type, not a global flag, picks the system
            from nexus_universal import session as _uni
            return _uni.change_password(d)
        token = cache.get(f"nexus-chg:{d.get('ticket', '')}")
        if not token:
            return bad("This request expired. Sign in again.", "invalid_ticket")
        try:
            call("POST", "auth/change-password/", {"current_password": str(d.get("current_password", "")), "new_password": str(d.get("new_password", ""))}, token)
        except NexusError as exc:
            return fail(exc)
        cache.delete(f"nexus-chg:{d.get('ticket')}")
        return Response({"detail": "Password changed. Sign in again."})


RESET_CODE_COOLDOWN = 60        # seconds between code requests for the same identifier
RESET_CODE_HOURLY_LIMIT = 5     # requests per identifier per hour


def _universal_reset(handler, data, identifier):
    """UNIVERSAL mode: Universal-only customers (not a known legacy link) reset through the Nexus Universal API. Legacy accounts and
    LEGACY mode are unchanged."""
    from nexus_universal.routing import is_universal
    from nexus_universal import session as _uni
    if is_universal():
        return getattr(_uni, handler)(data)
    return None


class ForgotPasswordView(PublicView):
    """Sends the reset code through Nexus (which generates, stores, expires and emails it). The response is the
    same whether or not the account exists. Throttled here too, and a failed upstream call never counts against
    the customer or reports success."""

    def post(self, request):
        identifier = str(request.data.get("identifier", "")).strip()[:254]
        from nexus_universal.routing import is_universal
        if is_universal():   # UNIVERSAL: two fields, User ID (Tally Serial) + registered email, both validated before anything is sent
            from nexus_universal import session as _uni
            return _uni.forgot_password(request.data)
        if not identifier:
            return bad("Enter your registered email address or Tally Serial Number.", "identifier_required", 400)
        blocked = _universal_reset('forgot_password', request.data, identifier)
        if blocked:
            return blocked
        who = digest(identifier.lower() + "|" + request.META.get("REMOTE_ADDR", ""))
        cooldown_key, hour_key = f"nexus-fp-cd:{who}", f"nexus-fp-hr:{who}"
        if not cache.add(cooldown_key, int(timezone.now().timestamp()), RESET_CODE_COOLDOWN):
            return Response({"detail": f"Please wait {RESET_CODE_COOLDOWN} seconds before requesting another code.",
                             "code": "resend_too_soon", "retry_after": RESET_CODE_COOLDOWN}, status=429)
        cache.add(hour_key, 0, 3600)
        try:
            count = cache.incr(hour_key)
        except ValueError:
            cache.set(hour_key, 1, 3600)
            count = 1
        if count > RESET_CODE_HOURLY_LIMIT:
            return Response({"detail": "Too many code requests. Please try again later.", "code": "resend_limit", "retry_after": 3600}, status=429)
        try:
            body = call("POST", "auth/forgot-password/", {"identifier": identifier})
        except NexusError as exc:
            cache.delete(cooldown_key)  # nothing was sent: let the customer retry immediately
            cache.set(hour_key, max(count - 1, 0), 3600)
            return fail(exc)
        # Identical neutral answer for every account state; never echo anything that reveals existence.
        return Response({"message": body.get("message") or "If the account exists, a verification code has been emailed to the registered address.",
                         "retry_after": RESET_CODE_COOLDOWN})


class ResetPasswordView(PublicView):
    """Contract: identifier + token (the 6-digit OTP) + new_password. The OTP is verified, spent and all sessions revoked by Nexus."""
    def post(self, request):
        d = request.data
        identifier = str(d.get("identifier", "")).strip()[:254]
        from nexus_universal.routing import is_universal
        if is_universal():
            from nexus_universal import session as _uni
            return _uni.reset_password(d)
        if not identifier:
            return bad("Enter your registered email address or Tally Serial Number.", "identifier_required", 400)
        blocked = _universal_reset('reset_password', d, identifier)
        if blocked:
            return blocked
        try:
            return Response(call("POST", "auth/reset-password/", {"identifier": identifier, "token": str(d.get("token", "")).strip(),
                                                                   "new_password": str(d.get("new_password", ""))}))
        except NexusError as exc:
            return fail(exc)


class VerifyOtpView(PublicView):
    def post(self, request):
        d = request.data
        try:
            return Response(call("POST", "auth/verify-otp/", {"identifier": str(d.get("identifier", "")).strip()[:254], "otp": str(d.get("otp", "")).strip()}))
        except NexusError as exc:
            return fail(exc)


class ResendCredentialsView(PublicView):
    """Retry a failed welcome email for an account that never signed in (Nexus enforces the 60 s cooldown and neutral answer)."""
    def post(self, request):
        try:
            return Response(call("POST", "auth/resend-credentials/", {"user_id": str(request.data.get("user_id", "")).strip()}))
        except NexusError as exc:
            return fail(exc)


class ActivateRequestCodeView(PublicView):
    """Activate User step 1: asks Nexus to email a fresh Activation Key to the registered address (no OTP).
    The key is emailed by Nexus only; it never passes through or is stored by GSTR."""
    def post(self, request):
        try:
            return Response(call("POST", "activate/request-key/", {"user_id": str(request.data.get("user_id", "")).strip()[:60]}))
        except NexusError as exc:
            return fail(exc)


class ActivateVerifyView(PublicView):
    """Activate User step 2: verifies user_id + Activation Key with Nexus. The key is forwarded once and never logged/stored."""
    def post(self, request):
        d = request.data
        try:
            return Response(call("POST", "activate/verify/", {"user_id": str(d.get("user_id", "")).strip()[:60], "activation_key": str(d.get("activation_key", "")).strip()[:40]}))
        except NexusError as exc:
            return fail(exc)


class ActivateConfirmView(PublicView):
    def post(self, request):
        d = request.data
        device = service.device_block(d)
        try:
            body = call("POST", "activate/confirm/", {"ticket": str(d.get("ticket", "")), "device": device, "confirm_transfer": bool(d.get("confirm_transfer"))})
        except NexusError as exc:
            return fail(exc)
        lic = body.get("license") or {}
        problem = service.license_error(lic)
        if problem:
            return Response({"detail": problem[1], "code": problem[0], "license": lic}, status=403)
        session = service.establish(body["account"], body["token"], lic, device["client_device_id"])
        if body.get("device_replaced"):
            service.record_device_replacement(body["account"], device)
        return Response({"license": lic, "device_replaced": body.get("device_replaced", False), **session})


def current_link(request):
    link = NexusLink.objects.filter(pk=(request.auth or {}).get("nexus_link"), user=request.user).first() if request.auth else None
    token = service.decrypt(link.token_enc) if link else ""
    return link, token


class SessionView(APIView):
    """Authoritative session/licence poll. Revocation by Nexus ends the local session at once;
    if Nexus is unreachable the user is allowed only until the signed lease_until."""

    def get(self, request):
        link, token = current_link(request)
        if not link:
            return bad("Not a Nexus session.", "nexus_required", 401)
        from nexus_universal import session as _uni
        # ?live=1 is the browser's 1-second check. A session ended on this server ("Continue here" on another device) is seen at once
        # from the database; Nexus itself is asked at most every LIVE_NEXUS_SECONDS so the fast poll never floods it.
        live = request.query_params.get("live") == "1"
        if _uni.is_universal_link(link):
            return _uni.session_response(link, max_age=service.LIVE_NEXUS_SECONDS if live else 0)
        if live:
            if service.revalidate(link, max_age=service.LIVE_NEXUS_SECONDS):
                return Response({"valid": True, "license": link.license})
            link.refresh_from_db()
            return _uni.ended_response(link)
        try:
            nexus = call("GET", "session/", token=token)
        except NexusError as exc:
            if exc.status == 401:
                service.revoke(link, (exc.errors.get("reason") or ["revoked"])[0])
                return fail(exc)
            if exc.code == "nexus_unreachable" and link.lease_until and link.lease_until > timezone.now():
                return Response({"valid": True, "offline": True, "license": link.license, "lease_until": link.lease_until})
            return fail(exc)
        lic = nexus.get("license") or {}
        link.license, link.last_checked_at = lic, timezone.now()
        from django.utils.dateparse import parse_datetime
        if lic.get("lease_until"):
            link.lease_until = parse_datetime(lic["lease_until"])
        link.save(update_fields=["license", "last_checked_at", "lease_until", "updated_at"])
        problem = service.license_error(lic)
        if problem:
            service.revoke(link, problem[0])  # expired/inactive/mismatch: end the local session now; sign in again after renewal
            return Response({"valid": False, "detail": problem[1], "code": problem[0], "license": lic}, status=403)
        return Response({"valid": True, "license": lic})


class RefreshNexusTokenView(APIView):
    def post(self, request):
        link, token = current_link(request)
        if not link:
            return bad("Not a Nexus session.", "nexus_required", 401)
        from nexus_universal import session as _uni
        if _uni.is_universal_link(link):
            return Response({"refreshed": True})  # Universal sessions have no token rotation (contract: no TTL)
        try:
            new = call("POST", "auth/refresh/", token=token)
        except NexusError as exc:
            if exc.status == 401:
                service.revoke(link, "revoked")
            return fail(exc)
        link.token_enc = service.encrypt(new["token"])
        link.save(update_fields=["token_enc", "updated_at"])
        return Response({"refreshed": True})


class LicenseView(APIView):
    def get(self, request):
        link, token = current_link(request)
        if not link:
            return bad("Not a Nexus session.", "nexus_required", 401)
        from nexus_universal import session as _uni
        if _uni.is_universal_link(link):
            return Response(link.license) if _uni.revalidate(link, max_age=0) else bad("Your session has ended. Please sign in again.", "session_revoked", 401)
        try:
            lic = call("GET", "license/status/", token=token)
        except NexusError as exc:
            if exc.status == 401:
                service.revoke(link, "revoked")
            if exc.code == "nexus_unreachable" and link.lease_until and link.lease_until > timezone.now():
                return Response({**link.license, "offline": True})
            return fail(exc)
        link.license = lic
        link.save(update_fields=["license", "updated_at"])
        problem = service.license_error(lic)
        if problem:
            service.revoke(link, problem[0])
        return Response(lic)


class TallyInfoSyncView(APIView):
    """Sends only values the local connector actually reported; nothing is fabricated."""
    FIELDS = {"edition": ("tally_edition", "edition"), "tss_details": ("tss_status", "tally_software_services"),
              "virtual_user_limit": ("virtual_user_limit",), "license_administrator": ("license_administrator",),
              "gateway_server": ("gateway_server",), "registered_email": ("registered_email", "AdminEmailID"),
              "tss_expiry_date": ("tss_expiry_date",)}

    def post(self, request):
        link, token = current_link(request)
        if not link:
            return bad("Not a Nexus session.", "nexus_required", 401)
        disc = fresh_discovery("x", serial=link.nexus_user_id)
        agent = LocalTallyAgent.objects.filter(device__license__customer=request.user).order_by("-last_seen_at").first()
        identity = disc.metadata if disc else ((agent.identity or {}) if agent and online(agent) and agent.tally_reachable else {})
        payload = {}
        for field, keys in self.FIELDS.items():
            value = next((identity[k] for k in keys if identity.get(k) not in (None, "")), None)
            if value is not None:
                payload[field] = int(value) if field == "virtual_user_limit" and str(value).isdigit() else value
        if not payload:
            return bad("No verified Tally details are available from the connector.", "tally_details_unavailable", 409)
        payload["verified_fields"] = list(payload)
        try:
            return Response(call("POST", "tally-info/", payload, token))
        except NexusError as exc:
            return fail(exc)


class UsageOpenView(APIView):
    def post(self, request):
        link, token = current_link(request)
        if not link:
            return bad("Not a Nexus session.", "nexus_required", 401)
        key = f"nexus-open:{link.pk}"
        if not cache.add(key, 1, USAGE_DEDUPE_SECONDS):
            return Response({"recorded": False})
        from nexus_universal import session as _uni
        if _uni.is_universal_link(link):
            return _uni.usage_open(link)
        try:
            return Response(call("POST", "usage/open/", {"app_version": str(request.data.get("app_version", ""))[:32]}, token))
        except NexusError as exc:
            cache.delete(key)
            if exc.status == 401:
                service.revoke(link, "revoked")
            return fail(exc)


class LogoutView(APIView):
    def post(self, request):
        link, token = current_link(request)
        from nexus_universal import session as _uni
        if link and _uni.is_universal_link(link):
            _uni.logout(link)
            return Response(status=204)
        if link and token:
            try:
                call("POST", "auth/logout/", token=token)
            except NexusError:
                pass
            service.revoke(link, "logout")
        return Response(status=204)


class ConnectorPairView(PublicView):
    throttle_classes = [PollThrottle]
    """Browser proves it holds the enrollment proof shown to it by the connector, binding
    this browser to that enrollment BEFORE any account exists."""

    def post(self, request):
        fp = fingerprint(request)
        row = ConnectorEnrollment.objects.filter(enrollment_id=request.data.get("enrollment_id")).first() if re.fullmatch(r"[0-9a-fA-F-]{36}", str(request.data.get("enrollment_id", ""))) else None
        if not fp or not row or row.expires_at <= timezone.now() or row.proof_hash != digest(request.data.get("proof", "")):
            return bad("Connector pairing is invalid or expired. Reopen the connector.", "pairing_invalid")
        # Only a caller holding this Connector's proof (readable on its own PC) learns why.
        if row.consumed_at:
            return bad("This Connector is already paired with an account. Sign in to continue.", "connector_paired")
        if row.owner:
            # Reserved by an account whose pairing never completed (wrong or since removed account). A new customer may still see
            # this PC's Tally serial and register; who may pair is decided after sign-in (PairView), and the reservation stays.
            cache.set(f"presence-enrollment:{digest(fp)}", row.pk, 900)
            return Response({"paired": True})
        # No account yet: the proof holder's current browser is the one that shows the serial (storage cleared, other browser).
        row.browser_device = fp
        row.save(update_fields=["browser_device"])
        return Response({"paired": True})


class ConnectorPresenceView(PublicView):
    """Registration on a PC whose Connector is already paired: the Connector answers a single-use challenge, and this browser may
    then see the Tally serial it reports. Grants no account, pairing or device access."""
    throttle_classes = [PollThrottle]

    def post(self, request):
        from gst_tally.connector import link_proof
        fp = fingerprint(request)
        if not fp:
            return bad("This browser could not be identified. Reload the page and try again.", "browser_unknown")
        agent, challenge, refused = link_proof(request, f"presence-challenge:{digest(fp)}")
        if refused is not None or agent is None:
            return refused
        cache.set(f"presence:{digest(fp)}", agent.pk, 900)
        return Response({"present": True})


class ConnectorDiscoveryView(PublicView):
    """Connector reports the Tally identity it read locally. Authenticated by the enrollment's poll secret."""
    throttle_classes = []

    def post(self, request):
        d = request.data
        row = ConnectorEnrollment.objects.filter(enrollment_id=d.get("enrollment_id")).first() if re.fullmatch(r"[0-9a-fA-F-]{36}", str(d.get("enrollment_id", ""))) else None
        if not row or row.expires_at <= timezone.now() or row.poll_hash != digest(d.get("poll_secret", "")):
            return bad("Invalid enrollment.", "invalid_enrollment", 401)
        serial = str(d.get("tally_serial", "")).strip()
        reachable = d.get("tally_reachable") is True and bool(re.fullmatch(r"[A-Za-z0-9]{5,30}", serial))
        meta = {k: d[k] for k in META_FIELDS if d.get(k) not in (None, "")}
        if d.get("tally_reachable") is True and not reachable:
            meta["_tally_running"] = True  # Tally answered, but without a valid license serial (e.g. Educational Mode / serial 0)
        ConnectorDiscovery.objects.update_or_create(enrollment=row, defaults={
            "serial": serial if reachable else "", "tally_reachable": reachable, "metadata": meta, "last_seen_at": timezone.now()})
        return Response({"ok": True, "paired": bool(row.browser_device)})
