"""Offline authorisation. A successful online check issues a signed entitlement bound to this PC, device and account, valid for the
period Nexus granted (24 h when it names none, never more than 7 days, never past the licence expiry). Without internet the app
works only inside that period; turning the PC clock back does not extend it."""
import hashlib
import hmac
import json
import logging
import time
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from . import gateway
from .models import DesktopEntitlement, DesktopState

logger = logging.getLogger(__name__)
CLOCK_TOLERANCE = timedelta(minutes=10)
MARK_EVERY = 60
_marks = {"local": float("-inf"), "server": float("-inf")}


def _sign(purpose, text):
    key = hashlib.sha256(f"desktop-entitlement:{settings.SECRET_KEY}".encode()).digest()
    return hmac.new(key, f"{purpose}|{text}".encode(), hashlib.sha256).hexdigest()


def machine_id():
    """Stable identity of this Windows installation (hashed; the raw value never leaves the PC)."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            guid = winreg.QueryValueEx(key, "MachineGuid")[0]
    except (ImportError, OSError):
        guid = ""
    return hashlib.sha256(f"gstr2tally|{guid}|{settings.DESKTOP_INSTALL_ID}".encode()).hexdigest()


# --- signed key/value state ----------------------------------------------------------------------------------------------------
def put_state(key, value):
    text = json.dumps(value, sort_keys=True)
    DesktopState.objects.update_or_create(key=key, defaults={"value": text, "signature": _sign(key, text)})


def get_state(key):
    row = DesktopState.objects.filter(pk=key).first()
    if not row or not hmac.compare_digest(row.signature, _sign(key, row.value)):
        return None
    return json.loads(row.value)


def put_secret_state(key, value):
    from nexus_auth import service
    put_state(key, {"enc": service.encrypt(json.dumps(value))})


def get_secret_state(key):
    from nexus_auth import service
    try:
        return json.loads(service.decrypt((get_state(key) or {}).get("enc", "")) or "null")
    except ValueError:
        return None


# --- clock ------------------------------------------------------------------------------------------------------------------------
def high_water():
    """Latest time seen on this PC. A removed or altered row counts as 'unknown' and stops offline use until an online check."""
    if not DesktopEntitlement.objects.exists():
        return None
    value = (get_state("clock") or {}).get("at")
    return parse_datetime(value) if value else timezone.now() + timedelta(days=3650)


def mark_time(force=False):
    """Records the latest time seen on this PC, so the clock cannot be turned back to lengthen the offline period."""
    if not force and time.monotonic() - _marks["local"] < MARK_EVERY:
        return
    _marks["local"] = time.monotonic()
    now, value = timezone.now(), (get_state("clock") or {}).get("at")
    if (value and now > parse_datetime(value)) or (force and not value):
        put_state("clock", {"at": now.isoformat()})


def note_server_time(when):
    """Only the hosted server (over TLS) may correct a high-water mark that was recorded while the PC clock was wrong."""
    if time.monotonic() - _marks["server"] < MARK_EVERY:
        return
    _marks["server"] = time.monotonic()
    try:
        value = (get_state("clock") or {}).get("at")
        seen = parse_datetime(value) if value else None
        if abs(timezone.now() - when) < CLOCK_TOLERANCE and seen and seen > when + CLOCK_TOLERANCE:
            put_state("clock", {"at": when.isoformat()})
    except Exception:   # noqa: BLE001 - never fails the request that carried the header
        logger.exception("Clock reference could not be updated.")


# --- entitlement -------------------------------------------------------------------------------------------------------------------
def _aware(text):
    value = parse_datetime(str(text)) if text else None
    return timezone.make_aware(value) if value and timezone.is_naive(value) else value


def lease_end(lic, now):
    """When offline use ends, from what Nexus returned."""
    granted = int(lic.get("offline_lease_seconds") or 0)
    if granted > 0:   # Universal: a duration counted from this successful check
        end = now + timedelta(seconds=granted)
    else:
        end = _aware(lic.get("lease_until")) or now + timedelta(seconds=settings.DESKTOP_OFFLINE_DEFAULT_SECONDS)
    end = min(end, now + timedelta(seconds=settings.DESKTOP_OFFLINE_MAX_SECONDS))
    expires = _aware(lic.get("expires_at"))
    return min(end, expires) if expires else end


@transaction.atomic
def issue(link, lic):
    """Called only after the hosted backend confirmed this session and licence over verified TLS."""
    now = timezone.now()
    end = lease_end(lic, now)
    payload = json.dumps({"v": 1, "account": link.nexus_user_id, "device": link.client_device_id, "machine": machine_id(),
                          "link": link.pk, "state": lic.get("state", ""), "issuer": settings.DESKTOP_HOSTED_BASE,
                          "issued_at": now.isoformat(), "valid_until": end.isoformat()}, sort_keys=True)
    DesktopEntitlement.objects.update_or_create(link=link, defaults={"payload": payload, "signature": _sign("entitlement", payload)})
    link.license, link.lease_until, link.last_checked_at = lic, end, now
    link.save(update_fields=["license", "lease_until", "last_checked_at", "updated_at"])
    # A fresh online confirmation is the reference again (it also repairs a lost or altered clock row).
    put_state("clock", {"at": now.isoformat()})
    return end


def check(link):
    """(allowed, reason) from local, signed information only."""
    if link is None or link.revoked_reason:
        return False, "device_replaced" if link is not None and link.revoked_reason == "device_replaced" else "session_revoked"
    if not (link.license or {}).get("authorized"):
        return False, "license_inactive"
    row = DesktopEntitlement.objects.filter(link=link).first()
    if not row or not hmac.compare_digest(row.signature, _sign("entitlement", row.payload)):
        return False, "entitlement_invalid"
    p = json.loads(row.payload)
    if (p["account"], p["device"], p["machine"], p["link"], p["issuer"]) != (
            link.nexus_user_id, link.client_device_id, machine_id(), link.pk, settings.DESKTOP_HOSTED_BASE):
        return False, "entitlement_invalid"
    now, seen = timezone.now(), high_water()
    if now < parse_datetime(p["issued_at"]) - CLOCK_TOLERANCE or (seen and now < seen - CLOCK_TOLERANCE):
        return False, "clock_turned_back"
    if now >= parse_datetime(p["valid_until"]):
        return False, "lease_expired"
    return True, "ok"


def online_check(link, live=False):
    """Asks the hosted backend. True = confirmed, False = refused (the link is ended), None = no answer.
    live=True uses the hosted 1-second check, which sees "Continue here" on another device at once and asks Nexus at most every 10 s."""
    from nexus_auth import service
    try:
        reply = gateway.authed(link, "GET", "nexus/session/?live=1" if live else "nexus/session/", timeout=12)
    except gateway.SessionEnded as exc:
        # The server also answers session_revoked while IT cannot reach Nexus. Its refresh endpoint tells the two apart: a session
        # that was really ended can no longer be renewed.
        try:
            if exc.code == "session_revoked" and gateway.renewable(link):
                return None
        except gateway.Offline:
            return None
        service.revoke(link, (exc.code or "session_revoked")[:60])
        return False
    except gateway.Offline:
        return None
    lic = reply.data.get("license")
    if reply.ok and reply.data.get("valid") and isinstance(lic, dict):
        if reply.data.get("offline"):   # the server itself could not reach Nexus: not a fresh confirmation
            return None
        problem = service.license_error(lic)
        if problem:
            service.revoke(link, problem[0][:60])
            return False
        issue(link, lic)
        return True
    if reply.status == 403:
        service.revoke(link, (reply.code or "license_inactive")[:60])
        return False
    return None   # 429 / 5xx: no verdict


def revalidate(link, max_age=60, grace=None):
    """Desktop replacement for nexus_auth.service.revalidate: same online rule, but without internet the signed lease decides."""
    link.refresh_from_db()
    if link.revoked_reason or not link.token_enc:
        return False
    if link.last_checked_at and timedelta(0) <= timezone.now() - link.last_checked_at < timedelta(seconds=max_age):
        return check(link)[0]
    # A PC without internet must not wait for a timeout on every Tally job: ask again at most every 30 s while offline.
    if gateway.STATE["online"] is False and time.time() - gateway.STATE["checked_at"] < 30:
        return check(link)[0]
    verdict = online_check(link)
    return check(link)[0] if verdict is None else verdict


MESSAGES = {
    "lease_expired": "The offline period has ended. Connect to the internet to continue.",
    "clock_turned_back": "The date or time of this PC is earlier than when GSTR2Tally was last used. Correct it, or connect to the internet.",
    "entitlement_invalid": "The saved authorisation is not valid on this PC. Connect to the internet and sign in again.",
    "license_inactive": "Your license is not active.",
    "session_revoked": "This session has ended. Please sign in again.",
    "device_replaced": "You were signed out because your account was opened on another device.",
}
