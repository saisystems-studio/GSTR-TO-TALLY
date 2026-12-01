"""Outbound connector API. Credentials never enter browser responses or logs."""
import hashlib
import hmac
import re
import secrets
from django.core.cache import cache
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from rest_framework.views import APIView

from .models import ConnectorEnrollment, LicensedDevice, LocalTallyAgent, LocalTallyJob, ProductLicense


def digest(value):
    return hashlib.sha256(str(value).encode()).hexdigest()


def fingerprint(request):
    return str(request.headers.get('X-Device-Fingerprint') or request.headers.get('X-Device-ID') or '')[:128]


def online(agent):
    return bool(agent and agent.last_seen_at and
                (timezone.now() - agent.last_seen_at).total_seconds() <= 45)


NEXUS_MANAGED = 'NEXUS-MANAGED'   # marker on a local ProductLicense row that only mirrors a Nexus license


def nexus_authorized(user, device_id=''):
    """True only while Nexus (the licensing authority) still authorises this account, on ``device_id`` when given. Each link
    is re-validated with Nexus (bounded age), so a revoked/transferred/expired device stops being authorised promptly.
    The Nexus User ID identifies the product licence; it says nothing about which TallyPrime serial this PC runs."""
    if not user or not getattr(user, 'nexus_links', None):
        return False
    from nexus_auth.service import revalidate
    links = user.nexus_links.filter(revoked_reason='')
    if device_id:
        links = links.filter(client_device_id=device_id[:64])
    return any(revalidate(link) for link in links)


def nexus_managed(license):
    return getattr(license, 'display_activation_key', '') == NEXUS_MANAGED


def serial_accepted(agent):
    """The serial TallyPrime reports now. For Nexus accounts any real serial is accepted (Nexus authorises the account and
    device). A locally sold ProductLicense is itself issued per Tally serial, so that entitlement still applies."""
    license = agent.device.license
    return bool(agent.detected_serial) and (nexus_managed(license) or agent.detected_serial == license.licensed_tally_serial)


def license_allowed(license):
    from subscriptions.services import check_request_block
    if nexus_managed(license):
        # A mirror row is never trusted by itself: it is valid only while the live Nexus link is authorised.
        return bool(license.customer.is_active and nexus_authorized(license.customer)
                    and check_request_block(license.customer) is None)
    return (license.customer.is_active and license.status in ('ACTIVE', 'EXPIRING')
            and (not license.expiry_date or license.expiry_date >= timezone.localdate())
            and check_request_block(license.customer) is None)


def verified(agent):
    return bool(online(agent) and agent.tally_reachable and license_allowed(agent.device.license)
                and agent.device.status == LicensedDevice.ACTIVE
                and agent.detected_company_gstin and serial_accepted(agent)
                and (not agent.device.license.company_restricted
                     or agent.detected_company_gstin == agent.device.license.licensed_gstin))


def find_agent(user, device_fingerprint):
    if not device_fingerprint:
        return None
    return LocalTallyAgent.objects.select_related('device__license__customer').filter(
        device__license__customer=user, browser_device=device_fingerprint,
        device__status=LicensedDevice.ACTIVE).order_by('-last_seen_at').first()


def verify_for_batch(user, device_fingerprint, batch=None):
    """Single authoritative, fresh Connector verification used by Step 3, the
    connection endpoint and the Step 6 import start. Returns (agent_or_None,
    snapshot, reason_code). Same freshness rule (online()) and same readiness
    rule (verified()) everywhere; the batch GSTIN is compared normalised."""
    agent = find_agent(user, device_fingerprint)
    if agent is not None:
        agent.refresh_from_db()
    snap = snapshot(agent)
    if not agent:
        return None, snap, 'CONNECTOR_NOT_FOUND'
    if not online(agent):
        return None, snap, 'CONNECTOR_OFFLINE'
    if not agent.tally_reachable:
        return None, snap, 'TALLY_NOT_RUNNING'
    if not verified(agent):
        return None, snap, 'COMPANY_VERIFICATION_REQUIRED'
    if batch is not None:
        want = str(batch.company_gstin or '').strip().upper()
        have = str(agent.detected_company_gstin or '').strip().upper()
        if want and want != have:
            return None, snap, 'WRONG_COMPANY_OPEN'
        sel = str((getattr(batch, 'company_details', None) or {}).get('selected_tally_company') or '').strip().lower()
        cur = str(agent.detected_company_name or '').strip().lower()
        if sel and cur and sel != cur:
            return None, snap, 'WRONG_COMPANY_NAME'
    return agent, snap, ''


def snapshot(agent):
    connected = online(agent)
    reachable = bool(connected and agent.tally_reachable)
    ready = verified(agent)
    # These labels intentionally remain customer-facing. Connector internals
    # never belong in the normal import UI.
    label = ('Connector Required' if not agent else 'Connecting to Tally...' if not connected
             else 'TallyPrime Not Running' if not reachable else
             'Ready to Import' if ready else
             'Open a Tally Company' if (agent.identity or {}).get('companies_open') == '0' else 'Company Verification Required')
    from .tally.odbc import period_fields
    identity = agent.identity if agent and reachable else {}
    period = period_fields(identity.get('financial_year_from'), identity.get('financial_year_to')) if reachable else {}
    return {**identity, **period, 'status': label, 'agent_status': label, 'connected': connected, 'verified': ready,
            'tally_reachable': reachable, 'tally_connected': reachable,
            'company_open': bool(reachable and agent.detected_company_name), 'connector_known': bool(agent),
            'read_connected': reachable, 'http_connected': reachable, 'can_import': ready,
            'company_name': agent.detected_company_name if reachable else '',
            'company_gstin': agent.detected_company_gstin if reachable else '',
            'serial_number': agent.detected_serial if reachable else '',
            'message': label, 'transport': 'XML', 'odbc_connected': reachable,
            'download_url': getattr(settings, 'CONNECTOR_DOWNLOAD_URL', ''),
            'last_seen_at': agent.last_seen_at.isoformat() if agent and agent.last_seen_at else None}


def authenticated_agent(request):
    token = request.headers.get('X-Tally-Agent-Token', '')
    agent = LocalTallyAgent.objects.select_related('device__license__customer').filter(
        token_hash=digest(token), device__status=LicensedDevice.ACTIVE).first() if token else None
    if not agent:
        exc = APIException('Invalid connector credential.')
        exc.status_code = 401
        raise exc
    return agent


class EnrollmentThrottle(AnonRateThrottle):
    rate = '30/hour'


class PublicConnectorView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]


class EnrollView(PublicConnectorView):
    throttle_classes = [EnrollmentThrottle]

    def post(self, request):
        try:
            installation = uuid.UUID(str(request.data.get('installation_id')))
        except (ValueError, TypeError):
            raise ValidationError('Invalid installation identity.')
        hashes = [str(request.data.get(key, '')) for key in ('poll_hash', 'proof_hash')]
        if not all(re.fullmatch('[a-f0-9]{64}', value) for value in hashes):
            raise ValidationError('Invalid enrollment proof.')
        row = ConnectorEnrollment.objects.create(installation_id=installation, poll_hash=hashes[0],
            proof_hash=hashes[1], expires_at=timezone.now()+timedelta(hours=24))
        return Response({'enrollment_id': str(row.enrollment_id)}, status=201)


DEVICE_TRANSFER_TEXT = ('Your Nexus license is not authorised on this device. Sign in again on this PC and confirm the device '
                        'transfer, or use Activate User, then retry.')


def nexus_device_allowed(user, device_id):
    """Nexus accounts need Nexus's authorisation for this exact device; another device of the account is never enough, and an
    unidentified device never passes. Accounts without Nexus links follow their local ProductLicense rules."""
    if not user.nexus_links.exists():
        return True
    return bool(device_id) and nexus_authorized(user, device_id)


def device_refusal(user, device_id):
    return None if nexus_device_allowed(user, device_id) else Response(
        {'code': 'DEVICE_NOT_AUTHORIZED', 'reason_code': 'DEVICE_TRANSFER_REQUIRED', 'detail': DEVICE_TRANSFER_TEXT}, status=403)


def serial_authorized(user, serial, device_id=''):
    """May this account use the PC whose TallyPrime reports ``serial``? A Nexus account may use any real serial, but only on
    a device Nexus authorises; its mirror licence rows never stand in for that."""
    if not (user and serial):
        return False
    if user.nexus_links.exists():
        return nexus_device_allowed(user, device_id)
    return any(
        license_allowed(row) for row in ProductLicense.objects.filter(customer=user, licensed_tally_serial=serial))


PAIRING_ABANDONED_SECONDS = 900


def pending_takeover_refusal(row, user, device_id):
    """'' when ``user`` may take over a pairing that was started but never completed (nothing was linked, no device exists):
    the account must be authorised for the very Tally serial this Connector reports now, and the present holder must be
    another browser of the same account, not authorised for that serial, or idle for 15 minutes. Otherwise the reason."""
    from nexus_auth.models import ConnectorDiscovery
    found = ConnectorDiscovery.objects.filter(enrollment=row, tally_reachable=True, last_seen_at__gt=timezone.now() - timedelta(minutes=2)).first()
    if not (found and found.serial):
        return 'TALLY_SERIAL_UNAVAILABLE'
    if not serial_authorized(user, found.serial, device_id):
        return 'ACCOUNT_NOT_AUTHORIZED'
    if row.owner_id == user.pk or not serial_authorized(row.owner, found.serial, row.browser_device):
        return ''
    return 'PAIRING_IN_PROGRESS' if cache.get(f'pair-bound:{row.enrollment_id}') else ''


TAKEOVER_REFUSALS = {
    'TALLY_SERIAL_UNAVAILABLE': 'Open TallyPrime on this PC, wait a few seconds, then click Pair Connector.',
    'ACCOUNT_NOT_AUTHORIZED': 'Your account has no active GSTR2Tally license for this PC. Sign in with a licensed account.',
    'PAIRING_IN_PROGRESS': 'Another authorised account is pairing it now. Finish there, or try again in 15 minutes.'}


class PairView(APIView):
    @transaction.atomic
    def post(self, request):
        row = get_object_or_404(ConnectorEnrollment.objects.select_for_update(),
                              enrollment_id=request.data.get('enrollment_id'))
        fp = fingerprint(request)
        if not fp:
            raise ValidationError('This browser could not be identified. Reload the page and try again.')
        if row.expires_at <= timezone.now():
            raise ValidationError('This pairing request has expired. The Connector will issue a new one automatically.')
        if row.proof_hash != digest(request.data.get('proof', '')):
            raise ValidationError('The pairing proof does not match this Connector.')
        if row.consumed_at:
            raise ValidationError('This Connector is already paired. Reload the page to continue.')
        refused = device_refusal(request.user, fp)   # returned, not raised: a revocation learnt from Nexus here must be kept
        if refused is not None:
            return refused
        if row.owner_id:
            # Idempotent retry by the SAME signed-in user on the SAME browser; anyone else is refused.
            if row.owner_id == request.user.pk and row.browser_device == fp:
                return Response({'paired': True})
            refusal = pending_takeover_refusal(row, request.user, fp)
            if refusal:
                raise ValidationError({'code': 'pairing_owned_elsewhere', 'reason_code': refusal,
                                       'detail': 'This Connector is already being paired by another account or browser. '
                                                 + TAKEOVER_REFUSALS[refusal]})
        row.owner, row.browser_device = request.user, fp
        row.save(update_fields=['owner', 'browser_device'])
        cache.set(f'pair-bound:{row.enrollment_id}', 1, PAIRING_ABANDONED_SECONDS)
        return Response({'paired': True})


def link_signature(agent, purpose, challenge):
    return hmac.new(agent.token_hash.encode(), f'{purpose}|{challenge}'.encode(), hashlib.sha256).hexdigest()


def link_proof(request, slot):
    """(agent, challenge, None) when the Connector on this PC answered this caller's single-use challenge, else (None, '', response)."""
    challenge = str(request.data.get('challenge', ''))
    if not challenge:
        challenge = secrets.token_urlsafe(32)
        cache.set(slot, challenge, 120)
        return None, '', Response({'challenge': challenge})
    expected = cache.get(slot)
    cache.delete(slot)
    if not expected or not hmac.compare_digest(expected.encode(), challenge.encode()):
        return None, '', Response({'code': 'CHALLENGE_EXPIRED', 'detail': 'The Connector check expired. Retry.'}, status=400)
    agent = LocalTallyAgent.objects.select_related('device__license__customer').filter(
        pk=request.data.get('agent_id') if str(request.data.get('agent_id', '')).isdigit() else 0).first()
    if not agent or not hmac.compare_digest(link_signature(agent, 'relink', challenge).encode(), str(request.data.get('signature', '')).encode()):
        return None, '', Response({'code': 'CONNECTOR_PROOF_INVALID', 'detail': "This Connector's pairing is no longer valid on the server. "
                                   'It renews itself within about two minutes (Connector 1.3.2), then retry.'}, status=403)
    return agent, challenge, None


class RelinkView(APIView):
    """Rediscovery of an already paired Connector by another browser on its PC. The Connector, reachable only over that PC's
    loopback, answers a single-use challenge with its pairing credential; the signed-in account must own the device."""

    def post(self, request):
        fp = fingerprint(request)
        if not fp:
            raise ValidationError('This browser could not be identified. Reload the page and try again.')
        agent, challenge, refused = link_proof(request, f'relink:{request.user.pk}:{digest(fp)}')
        if refused is not None or agent is None:
            return refused
        refused = device_refusal(request.user, fp)   # same account or account switch: this very device must be authorised
        if refused is not None:
            return refused
        sign = lambda purpose: link_signature(agent, purpose, challenge)
        if agent.device.license.customer_id != request.user.pk:
            allowed = serial_authorized(request.user, agent.detected_serial, fp)
            return Response({'code': 'CONNECTOR_OTHER_ACCOUNT', 'can_switch': allowed,
                             'detail': 'The Connector on this PC is paired with another account.' + (
                                 ' You can switch this PC to your account.' if allowed else
                                 ' Your account has no active GSTR2Tally license for this PC.'),
                             **({'challenge': challenge, 'switch_ticket': sign('switch')} if allowed else {})}, status=409)
        if agent.device.status != LicensedDevice.ACTIVE or not license_allowed(agent.device.license):
            return Response({'code': 'DEVICE_NOT_AUTHORIZED', 'detail': 'This device or its license is not authorised. Use device transfer.'}, status=403)
        LocalTallyAgent.objects.filter(pk=agent.pk).update(browser_device=fp)
        agent.refresh_from_db()
        return Response({'linked': True, **snapshot(agent)})


class ClaimEnrollmentView(PublicConnectorView):
    @transaction.atomic
    def post(self, request):
        row = get_object_or_404(ConnectorEnrollment.objects.select_for_update(),
                              enrollment_id=request.data.get('enrollment_id'))
        token = str(request.data.get('token', ''))
        if row.expires_at <= timezone.now():
            return Response({'status': 'expired', 'reason_code': 'ENROLLMENT_EXPIRED',
                             'detail': 'This enrollment expired. The Connector will create a new one.'}, status=410)
        if (row.poll_hash != digest(request.data.get('poll_secret', '')) or not re.fullmatch(r'[A-Za-z0-9_-]{64}', token)):
            raise ValidationError('Invalid enrollment.')
        # Client chooses and securely saves a random credential before exchange.
        # Lost responses can be recovered without storing plaintext on the VPS.
        if row.consumed_at:
            if row.agent and row.agent.token_hash == digest(token):
                return Response(self.credentials(row.agent))
            raise ValidationError('Enrollment already consumed.')
        if not row.owner_id:
            cache.delete(f'claim-reason:{row.enrollment_id}')
            return Response({'status': 'Waiting for website sign-in', 'reason_code': 'SIGN_IN_REQUIRED',
                             'message': 'Sign in to GSTR2Tally to finish pairing this Connector.'}, status=202)
        if nexus_authorized(row.owner) and not nexus_device_allowed(row.owner, row.browser_device):
            # Pending, not final: the same enrollment completes once Nexus has transferred the licence to this device.
            cache.set(f'claim-reason:{row.enrollment_id}', {'code': 'DEVICE_TRANSFER_REQUIRED', 'message': DEVICE_TRANSFER_TEXT}, 600)
            return Response({'status': 'Device Transfer Required', 'reason': DEVICE_TRANSFER_TEXT, 'message': DEVICE_TRANSFER_TEXT,
                             'reason_code': 'DEVICE_TRANSFER_REQUIRED'}, status=202)
        claim_serial = str(request.data.get('tally_serial', '')).strip()
        claim_gstin = str(request.data.get('company_gstin', '')).strip().upper()
        license = ProductLicense.objects.select_for_update().filter(customer=row.owner,
            licensed_tally_serial=claim_serial, licensed_gstin=claim_gstin).first()
        if not license:
            # Serial-based licence: reuse the owner's authorised, unrestricted licence for any company on this serial.
            license = ProductLicense.objects.select_for_update().filter(customer=row.owner,
                licensed_tally_serial=claim_serial, company_restricted=False).exclude(status=ProductLicense.REVOKED).order_by('created_at').first() if claim_serial else None
        if not license:
            license = self.nexus_mirror(row.owner, claim_serial, claim_gstin)
        if not license or not license_allowed(license) or not nexus_device_allowed(row.owner, row.browser_device):
            # Say exactly why (never a secret): stable reason_code + human message; the Connector keeps polling.
            opened = int(request.data.get('companies_open') or 0) if str(request.data.get('companies_open') or '').isdigit() else 0
            reachable = request.data.get('tally_reachable')
            if reachable is False:
                code, reason = 'TALLY_UNREACHABLE', 'TallyPrime is not reachable on this PC (open TallyPrime and enable its XML/ODBC port 9000).'
            elif reachable is True and not claim_serial and str(request.data.get('companies_open', '')) == '0':
                code, reason = 'NO_COMPANY_OPEN', 'TallyPrime is running but no company is open. Open the GST-registered company and retry.'
            elif reachable is True and str(request.data.get('companies_open', '')) == '0':
                code, reason = 'NO_COMPANY_OPEN', 'TallyPrime is running but no company is open. Open the GST-registered company and retry.'
            elif not claim_serial:
                code, reason = 'TALLY_SERIAL_UNAVAILABLE', 'TallyPrime did not report a license serial number.'
            elif not re.fullmatch(r'[0-9A-Z]{15}', claim_gstin):
                if str(request.data.get('gstin_count') or '').isdigit() and int(request.data.get('gstin_count')) > 1:
                    code, reason = 'MULTIPLE_GST_REGISTRATIONS', 'This company has several GST registrations. Select the registration to use in TallyPrime and retry.'
                elif opened > 1:
                    code, reason = 'MULTIPLE_COMPANIES_OPEN', 'Several companies are open in TallyPrime. Keep only the GST-registered company open and retry.'
                else:
                    code, reason = 'COMPANY_GSTIN_NOT_DETECTED', 'No GST-registered company is selected in TallyPrime (company GSTIN not detected). Open the GST-registered company and retry.'
            elif not nexus_authorized(row.owner):
                code, reason = 'NEXUS_NOT_AUTHORIZED', 'This account has no active Nexus product license.'
            else:
                code, reason = 'LICENSE_NOT_FOUND', 'No active product license was found for this account.'
            cache.set(f'claim-reason:{row.enrollment_id}', {'code': code, 'message': reason}, 600)
            return Response({'status': 'Company Verification Required', 'reason': reason, 'reason_code': code, 'message': reason}, status=202)
        device = LicensedDevice.objects.filter(license=license, device_fingerprint=str(row.installation_id)).first()
        # One installation belongs to one device; it is never moved away from the account that already paired it.
        if LocalTallyAgent.objects.filter(installation_id=row.installation_id).exclude(device=device).exists():
            return Response({'detail': 'This Connector installation is already paired with another account or license.',
                             'reason_code': 'INSTALLATION_PAIRED_ELSEWHERE'}, status=409)
        if device and device.status != LicensedDevice.ACTIVE:
            return Response({'detail': 'Device requires administrator authorization.'}, status=403)
        if not device:
            # Nexus decides which devices a Nexus account may use (and revokes a replaced one); the mirror row's own counter
            # must not lock out the replacement PC, or this PC after its Connector was re-paired.
            by_nexus = nexus_managed(license) and nexus_authorized(row.owner, row.browser_device)
            if not by_nexus and license.licensed_devices.filter(status=LicensedDevice.ACTIVE).count() >= license.allowed_devices:
                return Response({'detail': 'Device limit reached.'}, status=403)
            device = LicensedDevice.objects.create(license=license, device_fingerprint=str(row.installation_id),
                                                  device_name='GSTR2Tally Windows Connector')
        agent, _ = LocalTallyAgent.objects.update_or_create(device=device, defaults={
            'token_hash': digest(token), 'installation_id': row.installation_id,
            'browser_device': row.browser_device,
            'last_seen_at': None, 'tally_reachable': False})
        cache.delete(f'claim-reason:{row.enrollment_id}')
        row.agent, row.consumed_at = agent, timezone.now()
        row.save(update_fields=['agent', 'consumed_at'])
        return Response(self.credentials(agent))

    @staticmethod
    def nexus_mirror(owner, serial, gstin):
        """Nexus-only accounts have no local licence. Create a mirror only when Nexus has authorised this owner
        and the Connector itself read a serial and a GSTIN from this PC's TallyPrime. No licence is invented:
        license_allowed() keeps re-checking the live Nexus link. An existing local licence is never touched."""
        if not (re.fullmatch(r'[0-9A-Z]{15}', gstin) and serial and nexus_authorized(owner)):
            return None
        key_hash = digest(f'nexus-managed|{owner.pk}|{serial}|{gstin}')
        license, _ = ProductLicense.objects.select_for_update().get_or_create(
            customer=owner, licensed_tally_serial=serial, licensed_gstin=gstin,
            defaults={'activation_key_hash': key_hash, 'display_activation_key': NEXUS_MANAGED, 'plan': 'Nexus',
                      'allowed_devices': 1, 'status': ProductLicense.ACTIVE, 'activated_at': timezone.now()})
        return license

    @staticmethod
    def credentials(agent, company_gstin=None):
        return {'agent_id': agent.pk, 'user_id': agent.device.license.customer_id,
                'device_id': agent.device_id, 'installation_id': str(agent.installation_id),
                'company_gstin': company_gstin or agent.device.license.licensed_gstin,
                'tally_serial': (agent.detected_serial if nexus_managed(agent.device.license) else '') or agent.device.license.licensed_tally_serial}


class HeartbeatView(PublicConnectorView):
    def post(self, request):
        agent = authenticated_agent(request)
        identity = {key: str(request.data.get(key, ''))[:100] for key in
                    ('company_state', 'financial_year_from', 'financial_year_to', 'books_from', 'edition', 'license_administrator', 'companies_open')}
        LocalTallyAgent.objects.filter(pk=agent.pk).update(
            identity=identity,
            detected_serial=str(request.data.get('tally_serial', '')).strip()[:64],
            detected_company_gstin=str(request.data.get('company_gstin', '')).strip().upper()[:15],
            detected_company_name=str(request.data.get('company_name', ''))[:255],
            tally_reachable=request.data.get('tally_reachable') is True, last_seen_at=timezone.now())
        agent.refresh_from_db()
        return Response(snapshot(agent))


class StatusView(APIView):
    def get(self, request):
        agent = find_agent(request.user, fingerprint(request))
        result = snapshot(agent)
        pending = ConnectorEnrollment.objects.filter(owner=request.user,
                browser_device=fingerprint(request), consumed_at__isnull=True,
                expires_at__gt=timezone.now()).exists()
        # Read-only diagnostics for the connection popup: is the pairing persisted, and does
        # this account own a usable license (the Connector cannot finish registering without one)?
        license = ProductLicense.objects.filter(customer=request.user).first()
        # Nexus is the licensing authority for Nexus-linked accounts: they hold no local ProductLicense row, so the
        # authorised, unrevoked, unexpired NexusLink (verified by Nexus at sign-in/poll) is what proves a linked licence.
        nexus_ok = nexus_authorized(request.user)
        # Persisted pairing means the Connector actually received credentials (an agent exists); a browser-side pair
        # that is still waiting for company verification is NOT pairing.
        result.update(pairing_persisted=bool(agent), pairing_pending=bool(not agent and pending),
                      license_linked=bool((license and license_allowed(license)) or nexus_ok))
        if not agent and pending:
            enrollment = ConnectorEnrollment.objects.filter(owner=request.user, browser_device=fingerprint(request),
                                                           consumed_at__isnull=True, expires_at__gt=timezone.now()).first()
            cached = cache.get(f'claim-reason:{enrollment.enrollment_id}') if enrollment else None
            reason = (cached or {}).get('message', '') if isinstance(cached, dict) else (cached or '')
            code = (cached or {}).get('code', '') if isinstance(cached, dict) else ''
            result.update(status='Company Verification Required' if reason else 'Connecting...',
                          message=reason or 'Waiting for the Connector to verify the Tally company.', claim_reason=reason, claim_reason_code=code)
        return Response(result)


class NextJobView(PublicConnectorView):
    @transaction.atomic
    def post(self, request):
        agent = authenticated_agent(request)
        if not license_allowed(agent.device.license):
            return Response({'detail': 'License is unavailable.'}, status=403)
        if not verified(agent):
            return Response({'detail': 'Connector or company is not ready.'}, status=409)
        # Lock the agent row as well as the job: only one outstanding job/device.
        LocalTallyAgent.objects.select_for_update().get(pk=agent.pk)
        jobs = LocalTallyJob.objects.filter(agent=agent)
        jobs.filter(status=LocalTallyJob.QUEUED, expires_at__lte=timezone.now()).update(status=LocalTallyJob.EXPIRED)
        # A READ stuck in SENDING (Connector crashed after claiming it, or its result was lost) would otherwise be handed back first on
        # every poll and starve everything queued behind it. Reads change nothing in Tally, so they are expired. Writes are never touched.
        from .tally.connector_protocol import is_read_operation
        stale = timezone.now() - timedelta(seconds=120)
        for stuck in jobs.filter(status__in=(LocalTallyJob.SENDING, LocalTallyJob.CLAIMED), claimed_at__lt=stale)[:50]:
            if is_read_operation((stuck.payload or {}).get('operation')):
                LocalTallyJob.objects.filter(pk=stuck.pk).update(status=LocalTallyJob.EXPIRED, error_message='Read request was not completed by the Connector.')
        job = jobs.select_for_update().filter(status=LocalTallyJob.SENDING).order_by('created_at').first()
        if not job:
            job = jobs.select_for_update().filter(status=LocalTallyJob.QUEUED,
                expires_at__gt=timezone.now()).order_by('created_at').first()
        if not job:
            return Response(status=204)
        lic = agent.device.license
        batch = job.batch
        if lic.company_restricted:
            scope_ok = (batch.company_gstin == lic.licensed_gstin and batch.product_license_id == agent.device.license_id)
        else:
            # Serial-based: any company of this owner on this serial. The job is bound to ITS batch GSTIN, which must be
            # the company currently open in Tally; a batch licence, when set, must be on the same serial.
            blic = batch.product_license
            batch_gstin = str(batch.company_gstin or '').strip().upper()
            scope_ok = bool(batch_gstin and batch_gstin == str(agent.detected_company_gstin or '').strip().upper()
                            and (blic is None or nexus_managed(lic) or blic.licensed_tally_serial == lic.licensed_tally_serial))
        if batch.uploaded_by_id != lic.customer_id or not scope_ok:
            job.status, job.error_message = LocalTallyJob.FAILED, 'Job scope mismatch.'
            job.save(update_fields=['status', 'error_message'])
            return Response({'detail': 'Job scope mismatch.'}, status=403)
        job.status = LocalTallyJob.SENDING
        job.claimed_at = job.claimed_at or timezone.now()
        job.save(update_fields=['status', 'claimed_at'])
        return Response({'job_id': str(job.job_id), 'idempotency_key': job.idempotency_key,
            'expires_at': job.expires_at.isoformat(), 'scope': ClaimEnrollmentView.credentials(agent, job.batch.company_gstin if not lic.company_restricted else None),
            'payload': job.payload})


class ResultView(PublicConnectorView):
    @transaction.atomic
    def post(self, request, job_id):
        agent = authenticated_agent(request)
        job = get_object_or_404(LocalTallyJob.objects.select_for_update(), job_id=job_id, agent=agent)
        if job.status in (LocalTallyJob.SUCCESS, LocalTallyJob.FAILED, LocalTallyJob.RETRYABLE):
            return Response({'accepted': True, 'status': job.status})
        if job.status != LocalTallyJob.SENDING:
            return Response({'detail': 'Job was not claimed.'}, status=409)
        success = request.data.get('success')
        ack = request.data.get('acknowledgement') or {}
        raw = ack.get('raw_response') if isinstance(ack, dict) else None
        if type(success) is not bool or (success and (not isinstance(raw, str) or not raw.strip())):
            raise ValidationError('A real Tally response is required.')
        if isinstance(raw, str) and len(raw.encode()) > 16 * 1024 * 1024:
            raise ValidationError('Response exceeds limit.')
        job.status = LocalTallyJob.SUCCESS if success else LocalTallyJob.FAILED
        job.acknowledgement = {'raw_response': raw} if raw else {}
        job.error_message = str(request.data.get('error', ''))[:1000]
        job.completed_at = timezone.now()
        job.save(update_fields=['status', 'acknowledgement', 'error_message', 'completed_at'])
        return Response({'accepted': True, 'status': job.status})
