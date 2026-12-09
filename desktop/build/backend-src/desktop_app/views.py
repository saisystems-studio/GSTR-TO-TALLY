"""Account views of the Desktop edition. Same paths, bodies and answers as the hosted ones; the hosted backend decides."""
import time

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from django.utils.dateparse import parse_date
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from gst_tally.connector import fingerprint
from gst_tally.views import MyProfileView
from nexus_auth import service
from nexus_auth.models import NexusLink
from nexus_auth.views import AuthThrottle, PollThrottle, current_link, detected_tally

from . import entitlement, gateway, sync
from .models import SyncItem

OFFLINE_DETAIL = "Internet connection required. GSTR2Tally could not reach its server; nothing was changed."


def offline_response(detail=OFFLINE_DETAIL, **extra):
    return Response({"detail": detail, "code": "offline", **extra}, status=503)


def forward(reply):
    headers = {"Retry-After": reply.headers["Retry-After"]} if reply.headers.get("Retry-After") else None
    if reply.status == 204:
        return Response(status=204)
    return Response(reply.data, status=reply.status, headers=headers)


class PublicView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    throttle_classes = [AuthThrottle]


class PassthroughView(PublicView):
    hosted_path = ""

    def post(self, request):
        try:
            return forward(gateway.request("POST", f"nexus/{self.hosted_path}", dict(request.data), device_id=fingerprint(request), timeout=45))
        except gateway.Offline as exc:
            return offline_response("No answer from the GSTR2Tally server. The request may have been received; check before repeating it."
                                    if exc.sent else OFFLINE_DETAIL)


def passthrough(hosted_path):
    return PassthroughView.as_view(hosted_path=hosted_path)


class ConfigView(PublicView):
    throttle_classes = [PollThrottle]

    def get(self, request):
        try:
            reply = gateway.request("GET", "nexus/config/", timeout=5)
            if reply.ok:
                entitlement.put_state("nexus-config", reply.data)
                return Response(reply.data)
        except gateway.Offline:
            pass
        # The Desktop edition only has Nexus accounts, so the sign-in form is known without internet. The mode is the hosted one.
        return Response({**(entitlement.get_state("nexus-config") or {"mode": ""}), "enabled": True, "offline": True})


class RegisterView(PublicView):
    def post(self, request):
        tally = detected_tally(request)   # read by this PC's Connector; a serial sent by the page is never used
        if not tally["detected"]:
            return Response({"detail": tally["message"], "code": tally["code"]}, status=409)
        form = {"name": str(request.data.get("name", "")).strip()[:150], "email": str(request.data.get("email", "")).strip()[:254],
                "contact_number": str(request.data.get("contact_number", "")).strip()[:20]}
        device = fingerprint(request)
        try:
            return forward(sync.send_registration(form, tally, device))
        except gateway.Offline:
            sync.enqueue(SyncItem.REGISTRATION, str(tally["tally_serial"]), {"form": form, "tally": tally, "device_id": device})
            return Response({"detail": "Not registered yet: no internet connection. Your details are saved on this PC and will be sent automatically.",
                             "message": "Registration Pending Sync. No internet connection: you are not registered yet. Your details are saved on this PC "
                                        "and will be sent automatically when internet is available.",
                             "code": "registration_queued", "registration_status": "PENDING_SYNC"}, status=202)


def local_session(reply, device_id):
    """The hosted backend accepted this sign-in: create the local session bound to it, with a signed offline entitlement."""
    user, lic = reply.data.get("user") or {}, reply.data.get("license") or {}
    problem = service.license_error(lic)
    if problem:
        return Response({"detail": problem[1], "code": problem[0], "license": lic}, status=403)
    if not (user.get("tally_serial") and reply.data.get("access") and reply.data.get("refresh") and device_id):
        return Response({"detail": "The server's answer was incomplete. Please try again.", "code": "bad_response"}, status=502)
    session = service.establish({"user_id": user["tally_serial"], "email": user.get("email", ""), "contact_number": user.get("phone_number", "")},
                                "pending", lic, device_id)
    link = NexusLink.objects.get(nexus_user_id=str(user["tally_serial"]), client_device_id=device_id)
    gateway.store_tokens(link, reply.data["access"], reply.data["refresh"])
    entitlement.issue(link, lic)
    if user.get("email") and link.user.email != user["email"]:
        link.user.email = user["email"]
        link.user.save(update_fields=["email"])
    return Response({"license": lic, **session})


class LoginView(PublicView):
    def post(self, request):
        data = dict(request.data)
        device = service.device_block(data)
        device_id = device["client_device_id"]
        data["device"] = {**device, "device_name": f"{device['device_name'] or 'Windows'} (Desktop)"[:100], "app_version": settings.DESKTOP_VERSION}
        try:
            # LEGACY sign-in enrols a first device only when the Connector's Tally serial is known to the server.
            if (entitlement.get_state("nexus-config") or {}).get("mode") == "LEGACY":
                tally = detected_tally(request)
                if tally.get("detected") and tally["tally_serial"] == str(data.get("user_id", "")).strip():
                    sync.cloud_present(device_id, tally)
            reply = gateway.request("POST", "nexus/login/", data, device_id=device_id, timeout=45)
        except gateway.Offline:
            return offline_response("Internet connection required to sign in. Once signed in, GSTR2Tally also works without internet "
                                    "for the period allowed by your license.")
        return local_session(reply, device_id) if reply.ok else forward(reply)


class ActivateConfirmView(PublicView):
    def post(self, request):
        data = dict(request.data)
        device_id = service.device_block(data)["client_device_id"]
        try:
            reply = gateway.request("POST", "nexus/activate/confirm/", data, device_id=device_id, timeout=45)
        except gateway.Offline:
            return offline_response()
        return local_session(reply, device_id) if reply.ok else forward(reply)


class ResendCredentialsView(PublicView):
    def post(self, request):
        user_id = str(request.data.get("user_id", "")).strip()[:60]
        try:
            return forward(gateway.request("POST", "nexus/credentials/resend/", {"user_id": user_id}))
        except gateway.Offline:
            sync.enqueue(SyncItem.CREDENTIALS_EMAIL, user_id, {"user_id": user_id})
            return Response({"detail": "No internet connection. The e-mail has not been sent; the request is saved and will be sent automatically.",
                             "code": "email_queued"}, status=202)


LIVE_ONLINE_SECONDS = 3   # the window's 1-second check asks the hosted server at most this often; in between the local, signed state answers
_live_asked = {}


class SessionView(APIView):
    def get(self, request):
        link, _ = current_link(request)
        if not link:
            return Response({"detail": "Not a Nexus session.", "code": "nexus_required"}, status=401)
        live = request.query_params.get("live") == "1"
        if live and time.monotonic() - _live_asked.get(link.pk, float("-inf")) < LIVE_ONLINE_SECONDS:
            allowed, reason = entitlement.check(link)
            if allowed:
                return Response({"valid": True, "license": link.license})
            return Response({"valid": False, "detail": entitlement.MESSAGES.get(reason, entitlement.MESSAGES["session_revoked"]), "code": reason}, status=401)
        _live_asked[link.pk] = time.monotonic()
        verdict = entitlement.online_check(link, live=live)
        link.refresh_from_db()
        if verdict is False:
            code = "device_replaced" if link.revoked_reason == "device_replaced" else (link.revoked_reason or "session_revoked")
            return Response({"valid": False, "detail": entitlement.MESSAGES.get(code, entitlement.MESSAGES["session_revoked"]), "code": code}, status=401)
        allowed, reason = entitlement.check(link)
        if not allowed:
            return Response({"valid": False, "detail": entitlement.MESSAGES[reason], "code": reason}, status=401)
        return Response({"valid": True, "license": link.license, **({} if verdict else {"offline": True, "lease_until": link.lease_until})})


class LicenseView(APIView):
    def get(self, request):
        link, _ = current_link(request)
        if not link:
            return Response({"detail": "Not a Nexus session.", "code": "nexus_required"}, status=401)
        try:
            return forward(gateway.authed(link, "GET", "nexus/license/"))
        except gateway.Offline:
            return Response({**link.license, "offline": True, "lease_until": link.lease_until})
        except gateway.SessionEnded as exc:
            return Response({"detail": str(exc), "code": exc.code}, status=401)


class AuthedPassthroughView(APIView):
    """POST to the hosted backend with this device's hosted session."""
    hosted_path = ""
    timeout = 45

    def post(self, request):
        link, _ = current_link(request)
        try:
            return forward(gateway.authed(link, "POST", self.hosted_path, dict(request.data), self.timeout))
        except gateway.Offline as exc:
            return offline_response("No answer from the GSTR2Tally server. The request may have been received; check before repeating it."
                                    if exc.sent else OFFLINE_DETAIL)
        except gateway.SessionEnded as exc:
            return Response({"detail": str(exc), "code": exc.code}, status=401)


class RefreshNexusTokenView(AuthedPassthroughView):
    hosted_path = "nexus/token/refresh/"


class TallyInfoSyncView(AuthedPassthroughView):
    hosted_path = "nexus/tally-info/sync/"


class ChangePasswordView(AuthedPassthroughView):
    """The password lives in Nexus; the hosted backend changes it there."""
    hosted_path = "gst-tally/me/change-password/"


class UsageOpenView(APIView):
    def post(self, request):
        link, _ = current_link(request)
        if not link:
            return Response({"detail": "Not a Nexus session.", "code": "nexus_required"}, status=401)
        if not cache.add(f"desktop-open:{link.pk}", 1, 60):
            return Response({"recorded": False})
        version = settings.DESKTOP_VERSION
        try:
            reply = gateway.authed(link, "POST", "nexus/usage/open/", {"app_version": version}, timeout=10)
            return Response({"recorded": reply.ok and bool(reply.data.get("recorded"))})
        except gateway.Offline:
            sync.enqueue(SyncItem.USAGE_OPEN, f"{link.pk}:{timezone.localdate()}", {"link": link.pk, "app_version": version})
        except gateway.SessionEnded:
            pass
        return Response({"recorded": False})


class NexusLogoutView(APIView):
    def post(self, request):
        link, _ = current_link(request)
        if link:
            try:
                gateway.authed(link, "POST", "nexus/logout/", {}, timeout=10)
            except (gateway.Offline, gateway.SessionEnded):
                pass
            service.revoke(link, "logout")
        return Response(status=204)


class SubscriptionView(APIView):
    """The account's subscription is kept by the hosted backend; its dates and state are mirrored so they also apply offline."""

    def get(self, request):
        from subscriptions.models import Subscription
        from subscriptions.services import serialize_status
        link, _ = current_link(request)
        row, _created = Subscription.objects.get_or_create(user=request.user)
        try:
            reply = gateway.authed(link, "GET", "subscriptions/me/", timeout=10)
        except (gateway.Offline, gateway.SessionEnded):
            reply = None
        if reply is not None and reply.ok and "subscription_status" in reply.data:
            d = reply.data
            for field in ("purchase_date", "activation_date", "expiry_date"):
                setattr(row, field, parse_date(d[field]) if d.get(field) else None)
            row.is_activated, row.is_suspended = bool(d.get("is_activated")), bool(d.get("is_suspended"))
            row.plan = str(d.get("plan") or row.plan)[:50]
            row.save()
        return Response(serialize_status(row))


class ProfileView(MyProfileView):
    def patch(self, request):
        link, _ = current_link(request)
        try:
            reply = gateway.authed(link, "PATCH", "gst-tally/me/profile/", dict(request.data))
        except gateway.Offline:
            return offline_response()
        except gateway.SessionEnded as exc:
            return Response({"detail": str(exc), "code": exc.code}, status=401)
        return super().patch(request) if reply.ok else forward(reply)


class SupportContactView(APIView):
    def get(self, request):
        link, _ = current_link(request)
        try:
            reply = gateway.authed(link, "GET", "gst-tally/support-contact/", timeout=10)
            if reply.ok:
                entitlement.put_state("support-contact", reply.data)
                return Response(reply.data)
        except (gateway.Offline, gateway.SessionEnded):
            pass
        return Response(entitlement.get_state("support-contact") or {"support_email": "", "support_phone": ""})


KIND_TEXT = {SyncItem.REGISTRATION: "Customer registration", SyncItem.CREDENTIALS_EMAIL: "Credentials e-mail", SyncItem.USAGE_OPEN: "Usage record"}


class StatusView(PublicView):
    """What the Desktop banner shows. No account data: only connection, lease and the state of pending online operations."""
    throttle_classes = []

    def get(self, request):
        link = gateway.active_link()
        allowed, reason = entitlement.check(link) if link else (False, "signed_out")
        rows = SyncItem.objects.filter(status__in=(SyncItem.PENDING, SyncItem.SENDING, SyncItem.FAILED)).exclude(
            kind=SyncItem.USAGE_OPEN).order_by("created_at")[:50]
        return Response({
            "online": gateway.STATE["online"], "version": settings.DESKTOP_VERSION, "signed_in": bool(link), "authorized": allowed, "reason": reason,
            "offline_until": link.lease_until if link and allowed else None,
            "pending": [{"id": r.pk, "what": KIND_TEXT.get(r.kind, r.kind), "status": r.status, "attempts": r.attempts,
                         "error": r.last_error, "created_at": r.created_at} for r in rows]})


class SyncRetryView(PublicView):
    def post(self, request):
        SyncItem.objects.filter(status__in=(SyncItem.PENDING, SyncItem.FAILED)).update(
            status=SyncItem.PENDING, next_attempt_at=timezone.now(), updated_at=timezone.now())
        gateway.STATE["checked_at"] = min(gateway.STATE["checked_at"], time.time() - 60)
        sync.wake()
        return Response({"queued": SyncItem.objects.filter(status=SyncItem.PENDING).count()})


class SyncDiscardView(PublicView):
    """The user gives up a refused operation. The record is kept as DISCARDED."""

    def post(self, request, pk):
        n = SyncItem.objects.filter(pk=pk, status=SyncItem.FAILED).update(status=SyncItem.DISCARDED, updated_at=timezone.now())
        return Response({"discarded": bool(n)}, status=200 if n else 404)
