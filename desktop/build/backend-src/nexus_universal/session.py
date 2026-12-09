"""UNIVERSAL-mode login, device authorization, session and password-change flows for the existing GSTR login UI.
Only reached when NEXUS_INTEGRATION_MODE=UNIVERSAL (login) or for links whose license carries universal=True.
Legacy links never enter this module. Nexus owns identity/licensing; GSTR only mirrors the result in a NexusLink."""
import logging
import secrets
from datetime import timedelta

from django.core.cache import cache
from django.utils import timezone
from rest_framework.response import Response

from nexus_auth import service
from nexus_auth.models import NexusLink

from . import client, guard

log = logging.getLogger(__name__)
TICKET_TTL = 600
TRANSFER_TEXT = ("Your account is currently active on another device. Would you like to close the previous session "
                 "and continue on this device?")


def _out(detail, code, status, **extra):
    return Response({"detail": detail, "code": code, **extra}, status=status)


def _error(e):
    """Distinct, honest messages: licence and device problems are never reported as bad credentials."""
    if e.code == "INVALID_CREDENTIALS":
        return _out("Invalid User ID or password.", "invalid_credentials", 401)
    if e.code == "ACCOUNT_LOCKED":
        return _out("Too many failed attempts. Try again later.", "account_locked", 423, retry_after=(e.body or {}).get("retry_after_seconds"))
    if e.code == "LICENSE_EXPIRED" and str(((e.body or {}).get("license") or {}).get("license_type", "")).upper() == "TRIAL":
        return _out("Your trial has expired. Please contact Sai Infosys to activate your license.", "license_expired", 403)
    if e.code.startswith("LICENSE_"):
        return _out(e.message or "Your license is not active.", e.code.lower(), 403)
    if e.code == "unreachable":
        return _out("The licensing server is unreachable. Please try again shortly.", "nexus_unreachable", 502)
    if e.code in ("universal_disabled", "not_configured"):
        return _out("Universal licensing is not configured.", "universal_unavailable", 503)
    return _out(e.message or "The request could not be completed.", e.code.lower(), e.status if 400 <= e.status < 600 else 502)


def _ticket(user_id):
    t = secrets.token_urlsafe(24)
    cache.set(f"nexus-chg:{t}", {"universal_user_id": user_id}, TICKET_TTL)
    return _out("Choose a new password before continuing.", "password_change_required", 403, ticket=t)


def _lic(license_obj, authz):
    lease = int(authz.get("offline_lease_seconds") or guard.DEFAULT_LEASE)
    lease_until = timezone.now() + timedelta(seconds=lease)
    exp = (license_obj or {}).get("expires_at")
    if exp:
        from django.utils.dateparse import parse_datetime
        e = parse_datetime(exp)
        if e and e < lease_until:
            lease_until = e  # never lease beyond the licence expiry
    return {"authorized": True, "universal": True, "state": "active", "license_type": (license_obj or {}).get("license_type", ""),
            "expires_at": exp, "lease_until": lease_until.isoformat(), "offline_lease_seconds": lease}


def serial_of(verify):
    """The verified Tally serial that GSTR bound at registration (external_customer_id = GSTR-<serial>)."""
    ext = str(verify.get("external_customer_id") or "")
    return ext[5:] if ext.startswith("GSTR-") else ""


def login(d, device):
    user_id, password = str(d.get("user_id", "")).strip(), str(d.get("password", ""))
    device_id = device.get("client_device_id", "")
    if not (user_id and password and device_id):
        return _out("User ID, password and device are required.", "validation_error", 400)
    try:
        v = client.call("login", {"user_id": user_id, "password": password, "device_id": device_id})
    except client.UniversalError as e:
        return _error(e)
    # No mandatory first-login password change: Nexus credentials work as issued; changing the password is voluntary (My Profile).
    if not v.get("authorized"):
        return _out("Your license is not active.", "license_inactive", 403, reason=v.get("denial_reason"))
    serial = serial_of(v)
    if not serial:
        return _out("This account is not linked to a verified Tally serial.", "serial_missing", 403)
    body = {"user_id": user_id, "password": password, "device_id": device_id, "device_name": device.get("device_name", "")}
    if d.get("confirm_transfer") is True:
        body["confirm_transfer"] = True
    elif d.get("confirm_transfer") is False:  # user pressed Cancel: tell Nexus so nothing transfers
        try:
            client.call("device_authorize", {**body, "confirm_transfer": False})
        except client.UniversalError:
            pass
        return _out("Sign-in cancelled. Your other device remains active.", "transfer_cancelled", 409)
    try:
        a = client.call("device_authorize", body)
    except client.UniversalError as e:
        if e.code == "TRANSFER_CONFIRMATION_REQUIRED":
            return _out(TRANSFER_TEXT, "device_conflict", 409, mode="universal")
        # Nexus no longer enforces a first-login password change (contract 808f32d): never redirect Universal accounts to a change page.
        if e.code == "PASSWORD_CHANGE_REQUIRED":   # legacy behaviour Nexus has removed; never surface it as a redirect code
            return _out("Sign-in could not be completed. Please contact Sai Infosys.", "login_unavailable", 403)
        return _error(e)
    token = a.get("session_token")
    if not token or a.get("authorization") != "ACTIVE":
        return _out("This device was not authorized.", "device_mismatch", 403)
    ok, reason = guard.check_session(token)  # validate the returned session before trusting it
    if not ok:
        return _out("The session could not be validated.", "session_invalid", 403, reason=reason)
    guard.remember_lease(token, a.get("offline_lease_seconds"))
    lic = _lic(a.get("license") or v.get("license"), a)
    lic["universal_user_id"] = user_id   # needed by My Profile -> Change Password (Nexus identifies the account by User ID)
    session = service.establish({"user_id": serial, "email": v.get("email", ""), "contact_number": ""}, token, lic, device_id)
    # "Continue here" was confirmed: end every other device's local session now, so its 1-second live check signs it out at once
    # (not only when Nexus happens to list revoked_sessions).
    if a.get("revoked_sessions") or body.get("confirm_transfer") is True:
        for link in NexusLink.objects.filter(nexus_user_id=serial).exclude(client_device_id=device_id):
            service.revoke(link, "device_replaced")
    return Response({"license": lic, **session})


def change_password(d):
    t = cache.get(f"nexus-chg:{d.get('ticket', '')}")
    if not isinstance(t, dict) or not t.get("universal_user_id"):
        return _out("This request expired. Sign in again.", "invalid_ticket", 400)
    try:
        client.call("change_password", {"user_id": t["universal_user_id"], "current_password": str(d.get("current_password", "")),
                                        "new_password": str(d.get("new_password", ""))})
    except client.UniversalError as e:
        return _error(e)
    cache.delete(f"nexus-chg:{d.get('ticket')}")
    return Response({"detail": "Password changed. Sign in again."})


def _reset_identity(d):
    """Nexus contract: forgot {user_id, email}; reset {user_id, reset_code, new_password}. The User ID is the serial for migrated customers
    or the Nexus-issued ID from the credentials e-mail. The e-mail is taken from the request or, for a known serial, from our own records."""
    ident = str(d.get("identifier", "")).strip()[:254]
    user_id = str(d.get("user_id") or (ident if ident.isdigit() else "")).strip()
    email = str(d.get("email") or (ident if "@" in ident else "")).strip().lower()
    return user_id, email


_EMAIL_RE = __import__("re").compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _validate_identity(d, need_email):
    """Field errors for the two-field form: User ID (Tally Serial Number) and Registered Email."""
    user_id, email = _reset_identity(d)
    errors = {}
    if not user_id:
        errors["user_id"] = "Enter your User ID (your Tally Serial Number)."
    elif not user_id.isdigit():
        errors["user_id"] = "The User ID is your numeric Tally Serial Number."
    if need_email and not email:
        errors["email"] = "Enter the registered email address."
    elif email and not _EMAIL_RE.match(email):
        errors["email"] = "Enter a valid email address."
    return user_id, email, errors


def forgot_password(d):
    user_id, email, errors = _validate_identity(d, need_email=True)
    if errors:
        return _out(next(iter(errors.values())), "validation_error", 400, errors=errors)
    try:
        r = client.call("forgot_password", {"user_id": user_id, "email": email}) or {}
    except client.UniversalError as e:
        if e.code == "RATE_LIMITED":
            return _out("Too many codes were requested. Please try again later.", "resend_limit", 429, retry_after=3600)
        return _error(e)
    # Nexus answers identically for unknown/mismatched accounts (no enumeration), so the wording stays neutral.
    return Response({"detail": "If the User ID and email match an account, a 6-digit code has been emailed. It is valid for 10 minutes.",
                     "sent": True, "retry_after": 60, "expires_in_seconds": r.get("expires_in_seconds", 600), "code_length": r.get("code_length", 6)})


def reset_password(d):
    user_id, email, errors = _validate_identity(d, need_email=False)
    code = str(d.get("token") or d.get("reset_code") or "").strip()
    pw = str(d.get("new_password", ""))
    if not errors and not (code.isdigit() and len(code) == 6):
        errors["code"] = "Enter the 6-digit code from the email."
    if not errors and len(pw) < 8:
        errors["new_password"] = "The new password must be at least 8 characters."
    if errors:
        return _out(next(iter(errors.values())), "validation_error", 400, errors=errors)
    body = {"user_id": user_id, "reset_code": code, "new_password": pw}
    if email:
        body["email"] = email
    try:
        client.call("reset_password", body)
    except client.UniversalError as e:
        if e.code == "RESET_CODE_INVALID":
            return _out("The code is invalid or has expired. Request a new code.", "reset_code_invalid", 400)
        return _error(e)
    return Response({"detail": "Password reset. Sign in with your new password."})


def profile_change_password(link, d):
    """My Profile -> Change Password for a Universal account: changed in Nexus (single authority), never in a local/legacy store."""
    uid = (link.license or {}).get("universal_user_id", "")
    if not uid:
        return _out("Please sign in again to change your password.", "session_revoked", 401)
    try:
        client.call("change_password", {"user_id": uid, "current_password": str(d.get("current_password", "")), "new_password": str(d.get("new_password", ""))})
    except client.UniversalError as e:
        r = _error(e)
        if r.status_code == 401:   # wrong current password is a validation problem here, the session itself is fine
            return _out("Current password is incorrect.", "invalid_credentials", 400)
        return r
    return Response({"detail": "Password changed successfully."})


def is_universal_link(link):
    return bool(link and (link.license or {}).get("universal"))


def revalidate(link, max_age=60, grace=900):
    if link.revoked_reason or not link.token_enc:   # ended here (logout, "Continue here" elsewhere): never trust the cached answer
        return False
    now = timezone.now()
    cached_ok = bool((link.license or {}).get("authorized")) and not (link.lease_until and link.lease_until < now)
    if link.last_checked_at and now - link.last_checked_at < timedelta(seconds=max_age):
        return cached_ok
    token = service.decrypt(link.token_enc)
    ok, reason = guard.check_session(token)
    if reason in ("offline_lease", "offline_lease_expired"):
        return bool(cached_ok and ok and link.last_checked_at and now - link.last_checked_at < timedelta(seconds=grace))
    if not ok:
        service.revoke(link, str(reason)[:60])
        return False
    link.last_checked_at = now
    lic = dict(link.license or {})
    link.lease_until = now + timedelta(seconds=int(lic.get("offline_lease_seconds") or guard.DEFAULT_LEASE))
    link.save(update_fields=["last_checked_at", "lease_until", "updated_at"])
    return True


def session_response(link, max_age=0):
    if revalidate(link, max_age=max_age):
        return Response({"valid": True, "license": link.license})
    return ended_response(link)


def ended_response(link):
    """401 for an ended session; code device_replaced when "Continue here" was pressed on another device."""
    if link.revoked_reason == "device_replaced":
        return _out("You were signed out because your account was opened on another device.", "device_replaced", 401)
    return _out("Your session has ended. Please sign in again.", "session_revoked", 401)


def logout(link):
    try:
        client.call("logout", {"session_token": service.decrypt(link.token_enc)})
    except client.UniversalError:
        pass
    service.revoke(link, "logout")


def usage_open(link):
    try:
        client.call("usage", {"session_token": service.decrypt(link.token_enc), "event_type": "APP_OPEN"})
    except client.UniversalError:
        pass
    return Response({"recorded": True})
