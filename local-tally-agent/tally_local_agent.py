"""Silent outbound-only GSTR2Tally Windows connector. No customer configuration."""
from __future__ import annotations
import hashlib
import hmac
import json
import re
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import random
import secrets
import socket
import ssl
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit, urlunsplit
import uuid
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from datetime import datetime, timezone
from xml.etree import ElementTree as ET
from typing import Any, Optional, TypedDict

if not getattr(sys, 'frozen', False):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'backend'))
from gst_tally.tally.connector_protocol import prepare_request, MAX_BYTES
from gst_tally.tally.read_requests import build_company_query_xml, build_license_query_xml
from windows_runtime import protect, unprotect, single_instance

APP_DIR = Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'GSTR2TallyConnector'
CONFIG_PATH = APP_DIR / 'credentials.dat'
TALLY_URL = 'http://127.0.0.1:9000'
API_PREFIX = '/api/gst-tally/local-agent/'
HEALTH_PORT = 47831
CONNECTOR_VERSION = '1.3.4'
PROTOCOL_VERSION = 2   # /health exposes version, protocol and server.origin from this level
class HealthState(TypedDict):
    paired: bool
    enrollment: Optional[dict[str, str]]   # {'enrollment_id', 'proof'} while waiting to be paired
    tally: Optional[dict[str, Any]]        # last real Tally read: {'reachable': bool, 'serial': str}
    server: Optional[dict[str, Any]]       # backend this Connector reports to: {'origin', 'last_status'}
    claim: Optional[dict[str, Any]]        # last claim attempt: {'status', 'reason_code'} (never secrets)


LICENSE_CACHE: dict[str, Any] = {}   # last real licence read ('public' without email, 'full' for authenticated use only)
HEALTH: HealthState = {'paired': False, 'enrollment': None, 'tally': None, 'server': None, 'claim': None}   # updated by run(); read by the loopback health server
ALLOWED_ORIGINS: set[str] = set()                              # web origins allowed to call the health endpoint
# Local development pages may read liveness and the real Tally state/serial (display only; registration is still
# verified server-side). The pairing offer is never given to them unless the origin is also in ALLOWED_ORIGINS.
LOCAL_DEV_ORIGINS = frozenset({'http://localhost:5173', 'http://127.0.0.1:5173', 'http://localhost:5174', 'http://127.0.0.1:5174'})


def pairing_offer(config: dict[str, Any]) -> Optional[dict[str, str]]:
    """The enrollment a browser may pair with, only while this Connector has no token yet."""
    pending = config.get('enrollment')
    if config.get('token') or not isinstance(pending, dict):
        return None
    enrollment_id, proof = pending.get('enrollment_id'), pending.get('proof')
    return {'enrollment_id': str(enrollment_id), 'proof': str(proof)} if enrollment_id and proof else None


CHALLENGE_RE = re.compile(r'[A-Za-z0-9_-]{20,80}')
LINK: dict[str, Any] = {'token': '', 'agent_id': None}   # credentials of the running pairing; never leave this process
SWITCH = threading.Event()


def link_signature(purpose, challenge):
    """Answers a server-issued challenge with the pairing credential (the server holds only its SHA-256)."""
    key = hashlib.sha256(LINK['token'].encode()).hexdigest().encode()
    return hmac.new(key, f'{purpose}|{challenge}'.encode(), hashlib.sha256).hexdigest()


class HealthHandler(BaseHTTPRequestHandler):
    # Loopback-only liveness probe so the website can tell "installed and running"
    # apart from "not installed" without relying on pairing. Only the configured
    # web origin may read it (CORS); the pairing secret is only exposed while unpaired.
    def log_message(self, format: str, *args: Any) -> None:
        pass

    def _cors(self):
        origin = self.headers.get('Origin', '')
        if origin in ALLOWED_ORIGINS or origin in LOCAL_DEV_ORIGINS:
            self.send_header('Access-Control-Allow-Origin', origin)
            self.send_header('Access-Control-Allow-Private-Network', 'true')
            self.send_header('Vary', 'Origin')
            return True
        return False

    def do_OPTIONS(self):
        ok = self.headers.get('Origin', '') in ALLOWED_ORIGINS or self.headers.get('Origin', '') in LOCAL_DEV_ORIGINS
        self.send_response(204 if ok else 403)
        self._cors()
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.send_header('Content-Length', '0')
        self.end_headers()

    def do_POST(self):
        """Account switch on this PC. Needs the allowed web origin and the server's ticket, signed with this pairing's own
        credential and issued only to an account authorised for this PC's Tally serial."""
        status = 403
        length = int(self.headers.get('Content-Length') or 0)
        if (self.path == '/switch' and self.headers.get('Origin', '') in ALLOWED_ORIGINS and 0 < length < 2048
                and 'application/json' in self.headers.get('Content-Type', '')):
            try:
                data = json.loads(self.rfile.read(length))
                challenge, ticket = str(data.get('challenge', '')), str(data.get('ticket', ''))
                if LINK['token'] and CHALLENGE_RE.fullmatch(challenge) and hmac.compare_digest(ticket.encode(), link_signature('switch', challenge).encode()):
                    SWITCH.set()
                    status = 202
            except (ValueError, AttributeError):
                status = 400
        self.send_response(status)
        self._cors()
        self.send_header('Content-Length', '0')
        self.end_headers()

    def do_GET(self):
        if self.path.split('?')[0] != '/health':
            self.send_response(404); self.send_header('Content-Length', '0'); self.end_headers(); return
        origin = self.headers.get('Origin', '')
        allowed = origin in ALLOWED_ORIGINS
        local_only = origin in LOCAL_DEV_ORIGINS and not allowed
        body: dict[str, Any] = {'app': 'GSTR2TallyConnector', 'running': True, 'paired': bool(HEALTH['paired']),
                                'version': CONNECTOR_VERSION, 'protocol': PROTOCOL_VERSION}
        if allowed and not HEALTH['paired'] and HEALTH['enrollment']:
            body['enrollment'] = HEALTH['enrollment']
        challenge = self.path.partition('?challenge=')[2]
        if allowed and HEALTH['paired'] and LINK['token'] and CHALLENGE_RE.fullmatch(challenge):
            body['link'] = {'agent_id': LINK['agent_id'], 'signature': link_signature('relink', challenge)}
        if allowed and HEALTH['tally'] is not None:
            body['tally'] = HEALTH['tally']   # only the allowed web origin sees it; the serial is never invented here
        elif local_only and HEALTH['tally'] is not None:
            body['tally'] = HEALTH['tally']   # dev origins see the real Tally state/serial, but never the pairing offer
        if (allowed or local_only) and HEALTH['claim'] is not None:
            body['claim'] = HEALTH['claim']   # non-sensitive status/reason code of the last enrollment claim
        if HEALTH['server'] is not None:
            body['server'] = HEALTH['server']   # lets the web app detect a Connector bound to a different backend
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(data)))
        self._cors()
        self.end_headers()
        self.wfile.write(data)


def refresh_license(force=False):
    """Re-read licence info on startup, Tally (re)connection, serial change and every 10 minutes. When Tally is
    unreachable the last verified read is kept but marked stale, never re-labelled as freshly verified."""
    now = time.time()
    last = LICENSE_CACHE.get('at', 0)
    tally = HEALTH.get('tally') or {}
    serial_changed = bool(tally.get('serial')) and tally.get('serial') != LICENSE_CACHE.get('serial')
    reconnected = bool(tally.get('reachable')) and LICENSE_CACHE.get('reachable') is False
    if tally.get('reachable') is False and LICENSE_CACHE.get('full'):
        LICENSE_CACHE['public'] = {**LICENSE_CACHE['public'], 'stale': True}
        LICENSE_CACHE['reachable'] = False
        return
    if not (force or not LICENSE_CACHE or serial_changed or reconnected or now - last > 600):
        return
    if not tally.get('serial'):
        return
    full = read_license_details()
    LICENSE_CACHE.update(full=full, public={**public_license(full), 'stale': False}, at=now, serial=tally['serial'], reachable=True)


TALLY_CHANGED = threading.Event()   # set when TallyPrime starts or stops: the heartbeat reports it at once


def tally_reachable():
    return bool((HEALTH['tally'] or {}).get('reachable'))


def tally_port_open(timeout=0.5):
    """Cheap check that something listens on TallyPrime's port; no request is sent and nothing is logged."""
    parts = urlsplit(TALLY_URL)
    try:
        socket.create_connection((parts.hostname, parts.port or 80), timeout=timeout).close()
        return True
    except OSError:
        return False


def watch_tally(interval=10, max_age=8, closed_interval=1.0):
    """Keeps the health endpoint's real Tally state fresh, independent of whether the web server is reachable. While
    TallyPrime is closed it is asked every second, so opening Tally is noticed (and reported to the server) within about
    a second, with no manual step; once it answers, every few seconds is enough."""
    def loop():
        while True:
            before = tally_reachable()
            try:
                refresh_license()
                stale = time.monotonic() - IDENTITY['at'] > max_age   # the paired heartbeat already reads every few seconds
                if stale or (not before and tally_port_open()):
                    read_tally_identity()   # records the real reachable/serial result in HEALTH['tally']
            except Exception:
                logging.info('Tally watcher read failed; will retry.')
            if tally_reachable() != before:
                TALLY_CHANGED.set()
            time.sleep(interval if tally_reachable() else closed_interval)
    threading.Thread(target=loop, daemon=True).start()


def start_health_server():
    """Bind the loopback health port. Retries in the background so a briefly busy port (previous instance still
    exiting after an upgrade) never leaves the Connector running without its health API."""
    def bind():
        delay = 0.5
        while True:
            try:
                server = ThreadingHTTPServer(('127.0.0.1', HEALTH_PORT), HealthHandler)
            except OSError:
                logging.warning('Health endpoint port %d unavailable; retrying.', HEALTH_PORT)
                time.sleep(delay)
                delay = min(delay * 2, 10)
                continue
            logging.info('Health endpoint listening on 127.0.0.1:%d', HEALTH_PORT)
            delay = 0.5
            try:
                server.serve_forever()
            except Exception as exc:   # never leave the Connector running with its health port refusing connections
                logging.error('Health endpoint stopped (%s); restarting.', type(exc).__name__)
            finally:
                server.server_close()
    threading.Thread(target=bind, daemon=True).start()


WEB_URL = ''  # set only by the loopback developer override in main(); empty = origin + /gstr2tally/


def save_private(path, value, encrypt=protect):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix('.tmp')
    with temp.open('wb') as stream:
        stream.write(encrypt(json.dumps(value).encode()))
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


class Journal:
    def __init__(self, path, protect=protect, unprotect=unprotect):
        self.path, self.protect = path, protect
        self.rows = json.loads(unprotect(path.read_bytes())) if path.exists() else {}

    def previous(self, job_id):
        row = self.rows.get(job_id)
        if row is None:
            return None
        return row.get('result') or {'success': False,
            'error': 'Tally write outcome is uncertain after interruption; reconcile before retrying.'}

    def begin(self, job_id):
        self.rows[job_id] = {'started': time.time()}
        save_private(self.path, self.rows, self.protect)

    def finish(self, job_id, result):
        self.rows[job_id]['result'] = result
        save_private(self.path, self.rows, self.protect)

    def acknowledged(self, job_id):
        self.rows[job_id]['acknowledged'] = time.time()
        self.rows = {key: row for key, row in self.rows.items()
                     if not row.get('acknowledged') or row['acknowledged'] > time.time()-7*86400}
        # The server has the answer. Keeping every Tally response made each later job rewrite tens of megabytes.
        for row in self.rows.values():
            if row.get('acknowledged') and len(str(row.get('result') or '')) > 300:
                row['result'] = {'success': False, 'error': 'Already answered; reconcile before retrying.'}
        save_private(self.path, self.rows, self.protect)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('Redirects are not allowed for connector traffic.')


def bounded_read(response, deadline=None):
    # Read in chunks against a wall-clock deadline: a per-socket-operation timeout alone never fires while Tally keeps
    # trickling bytes, which could block the Connector indefinitely.
    chunks, total = [], 0
    while True:
        if deadline is not None and time.monotonic() > deadline:
            raise TimeoutError('Tally did not finish the response in time.')
        chunk = response.read(65536)
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
        if total > MAX_BYTES:
            raise ValueError('Tally response exceeds the supported size.')
    return b''.join(chunks)


def build_server_api_url(origin, path):
    parts = urlsplit(origin)
    host = (parts.hostname or '').lower()
    if not path.startswith('/api/'):
        raise ValueError('Unexpected API path')
    if host in ('localhost', '127.0.0.1', '::1'):
        server_path = path
    elif host == 'saiinfosysmdu.in':
        if parts.scheme != 'https':
            raise ValueError('Production API requires HTTPS')
        server_path = '/gstr2tally' + path
    else:
        raise ValueError('Unconfigured API server')
    return urlunsplit((parts.scheme, parts.netloc, server_path, '', ''))


def api(origin, path, payload=None, token=''):
    parsed = urlsplit(origin)
    # HTTPS only. Plain HTTP is accepted solely for a loopback origin (developer builds talking to a local backend).
    loopback_dev = parsed.scheme == 'http' and parsed.hostname in ('127.0.0.1', 'localhost')
    if (parsed.scheme != 'https' and not loopback_dev) or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ('', '/'):
        raise ValueError('A valid release HTTPS origin is required.')
    if not path.startswith((API_PREFIX, '/api/nexus/connector/')):
        raise ValueError('Unsupported API operation.')
    headers = {'Content-Type': 'application/json'}
    if token:
        headers['X-Tally-Agent-Token'] = token
    request = urllib.request.Request(build_server_api_url(origin, path), data=json.dumps(payload or {}).encode(),
                                     headers=headers, method='POST')
    opener = urllib.request.build_opener(NoRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    with opener.open(request, timeout=25) as response:
        return response.status, json.loads(bounded_read(response).decode() or '{}')


TALLY_LOCK = threading.Lock()   # Tally is single-threaded: exactly one in-flight request from this Connector, ever.
TALLY_STATE = {'last_ok': 0.0, 'last_fail': 0.0}


class TallyBusy(OSError):
    pass


def tally_post(body, headers=None, timeout=30, wait_for_slot=True):
    deadline = time.monotonic() + timeout
    # Heartbeat and job execution used to hit Tally concurrently; a wedged/slow Tally then accumulated a backlog of queued
    # connections (CLOSE_WAIT on port 9000) that outlived every client timeout. Now requests are strictly serialised, and the
    # time spent waiting for the slot counts against the same deadline.
    if not TALLY_LOCK.acquire(timeout=max(0.0, timeout) if wait_for_slot else 0):
        raise TallyBusy('Tally is busy with another request.')
    try:
        return _tally_post_locked(body, headers, deadline, timeout)
    finally:
        TALLY_LOCK.release()


def _tally_post_locked(body, headers, deadline, timeout):
    timeout = max(1.0, deadline - time.monotonic())
    request = urllib.request.Request(TALLY_URL, data=body,
        headers=headers or {'Content-Type': 'application/xml; charset=utf-8'}, method='POST')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(request, timeout=timeout) as response:
            raw = bounded_read(response, deadline)
        TALLY_STATE['last_ok'] = time.monotonic()
        return raw
    except Exception:
        TALLY_STATE['last_fail'] = time.monotonic()
        raise


GSTIN_RE = re.compile(r'[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]')


def company_gstins(company):
    """Distinct valid GSTINs of a company: older company-level field plus TallyPrime 3.0+ GST registration list entries
    (GSTREGNUMBER / GSTIN / GSTREGISTRATIONNUMBER anywhere under the company)."""
    found = []
    for tag in ('GSTREGISTRATIONNUMBER', 'GSTREGNUMBER', 'GSTIN'):
        for node in company.iter(tag):
            value = ''.join((node.text or '').split()).upper()   # Tally may pad/wrap the value
            if GSTIN_RE.fullmatch(value) and value not in found:
                found.append(value)
    return found


def _json_gstins(value):
    """Valid GSTINs anywhere in a Tally JSON object (same rule as the backend json_company_reader)."""
    found = []
    if isinstance(value, dict):
        for child in value.values(): found.extend(_json_gstins(child))
    elif isinstance(value, list):
        for child in value: found.extend(_json_gstins(child))
    else:
        candidate = ''.join(str(value or '').split()).upper()
        if GSTIN_RE.fullmatch(candidate) and candidate not in found: found.append(candidate)
    return list(dict.fromkeys(found))


def _json_value(value):
    return value.get('value') if isinstance(value, dict) and 'value' in value else value


def _tally_json_object(company_name, subtype, object_id):
    body = {'static_variables': [{'name': 'svExportFormat', 'value': 'jsonex'}, {'name': 'svCurrentCompany', 'value': company_name}], 'fetch_list': ['*']}
    headers = {'Content-Type': 'application/json', 'version': '1', 'tallyrequest': 'Export', 'type': 'Object',
               'subtype': subtype, 'id': object_id, 'detailed-response': 'Yes'}
    payload = json.loads(tally_post(json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode(), headers, timeout=8, wait_for_slot=False).decode('utf-8-sig', 'replace'))
    rows = payload.get('tallymessage', []) if isinstance(payload, dict) else []
    return rows


def read_company_gstins_via_json(company_name, state=''):
    """GST registrations of the named company read the way the server's company verification reads them: TallyPrime keeps
    the GSTIN on the native TaxUnit object (gstregnumber) and the XML company collection does not return it. Only values
    Tally returns are used; nothing is guessed. Returns a de-duplicated list of GSTINs ([] if none/unsupported)."""
    if not company_name:
        return []
    found = []
    try:
        rows = _tally_json_object(company_name, 'Company', company_name)
        company = rows[0] if rows else {}
        found.extend(_json_gstins(company))
        active_unit = str(_json_value(company.get('exciseunitname')) or '').strip()
        state = str(_json_value(company.get('statename')) or state or '').strip()
        for unit in dict.fromkeys(filter(None, (active_unit, f'{state} Registration' if state else '', 'Default Tax Unit'))):
            try:
                for row in _tally_json_object(company_name, 'TaxUnit', unit):
                    found.extend(g for g in _json_gstins(_json_value(row.get('gstregnumber')) or row) if g not in found)
            except TallyBusy:
                raise
            except (OSError, ValueError, TypeError, urllib.error.URLError):
                continue
    except TallyBusy:
        raise   # not an answer from Tally: the caller keeps the last real reading
    except (OSError, ValueError, TypeError, urllib.error.URLError):
        logging.info('Company GST registration (JSON) is unavailable.')
    return list(dict.fromkeys(found))


IDENTITY_LOCK = threading.RLock()   # the watcher, the heartbeat and enrolment never interleave their reads
IDENTITY: dict[str, Any] = {'values': {}, 'at': float('-inf')}   # last complete reading per expected GSTIN, and when Tally was last read
IDENTITY_KEEP_SECONDS = 240   # a Tally job (bounded at 150 s) may hold the single Tally slot this long


def read_tally_identity(expected_gstin='', wait=False):
    """What TallyPrime on this PC reports now. While a job holds the single Tally slot nothing was asked, so the last real
    reading is kept: 'busy' used to be reported as 'not running' or as a missing serial. A write (wait=True) never uses it."""
    with IDENTITY_LOCK:
        previous = HEALTH['tally']
        try:
            result = _read_tally_identity(expected_gstin, wait)
        except TallyBusy:
            HEALTH['tally'] = previous
            kept, at = IDENTITY['values'].get(expected_gstin, (None, 0.0))
            if not wait and kept and time.monotonic() - at < IDENTITY_KEEP_SECONDS:
                return dict(kept)
            return {'tally_reachable': bool(previous and previous.get('reachable')), 'company_name': '', 'company_gstin': '', 'tally_serial': ''}
        IDENTITY['at'] = time.monotonic()
        IDENTITY['values'][expected_gstin] = (dict(result), IDENTITY['at'])
        return result


def _read_tally_identity(expected_gstin, wait):
    result: dict[str, Any] = {'tally_reachable': False, 'company_name': '', 'company_gstin': '', 'tally_serial': ''}
    try:
        raw = tally_post(build_company_query_xml(), timeout=20 if wait else 8, wait_for_slot=wait)
        result['tally_reachable'] = True
        root = ET.fromstring(raw)
        companies = [c for c in root.iter('COMPANY') if c.get('NAME') or c.findtext('NAME')]  # skip the <CMPINFO><COMPANY>n</COMPANY> counter
        result['companies_open'] = len(companies)
        # Only match by GSTIN when one is expected: an empty expected value used to match every company with a blank
        # legacy GSTIN field and could pick the wrong company during enrollment.
        matches = [c for c in companies if (c.findtext('GSTREGISTRATIONNUMBER') or '').strip().upper() == expected_gstin] if expected_gstin else []
        company = matches[0] if len(matches) == 1 else companies[0] if len(companies) == 1 else None
        if company is None and expected_gstin and len(companies) > 1:
            # Several companies open and the legacy XML field was blank: read each company's registrations (TaxUnit JSON) and
            # select the one that really holds the expected GSTIN. Nothing is guessed when zero or several match.
            held = [c for c in companies if expected_gstin in read_company_gstins_via_json((c.get('NAME') or c.findtext('NAME') or '').strip(), (c.findtext('STATENAME') or '').strip())]
            company = held[0] if len(held) == 1 else None
        # ##SVFromDate/##SVToDate describe the one period TallyPrime has open (Alt+F2); they are identical for
        # every loaded company, so report them even when several companies are open and none can be singled out.
        for source in ([company] if company is not None else companies[:1]):
            result.update(financial_year_from=(source.findtext('FINANCIALYEARFROM') or '').strip(),
                          financial_year_to=(source.findtext('FINANCIALYEARTO') or '').strip())
        if company is not None:
            gstins = company_gstins(company)
            if not gstins:   # this TallyPrime build does not return the GSTIN in the XML collection: use the TaxUnit object read
                gstins = read_company_gstins_via_json((company.get('NAME') or company.findtext('NAME') or '').strip(), (company.findtext('STATENAME') or '').strip())
            result['gstin_count'] = len(gstins)
            # Sanitized diagnostics only: counts and tag presence, never the GSTIN, company name or any credential.
            logging.info('Tally identity: companies=%d gstin_tags_in_xml=%d gstins_found=%d serial_read=%s', len(companies),
                         sum(1 for _ in company.iter('GSTREGISTRATIONNUMBER')), len(gstins), bool(result.get('tally_serial')))
            result.update(company_name=(company.get('NAME') or company.findtext('NAME') or '').strip(),
                # Exactly one registration -> that GSTIN. Several (TallyPrime 3.0+) -> none is guessed; the server reports it.
                company_gstin=gstins[0] if len(gstins) == 1 else '',
                company_state=(company.findtext('STATENAME') or '').strip(),
                financial_year_from=(company.findtext('FINANCIALYEARFROM') or '').strip(),
                financial_year_to=(company.findtext('FINANCIALYEARTO') or '').strip(),
                books_from=(company.findtext('BOOKSFROM') or '').strip())
    except TallyBusy:
        raise
    except (OSError, ValueError, urllib.error.URLError, ET.ParseError):
        logging.info('Tally company identity is unavailable or incomplete.')
    # License discovery must work even with no usable company response.
    try:
        serial = ET.fromstring(tally_post(build_license_query_xml(), timeout=20 if wait else 8, wait_for_slot=wait))
        if serial.findtext('.//HEADER/STATUS') == '1':
            value = (serial.findtext('.//DATA/RESULT') or serial.findtext('.//RESULT') or '').strip()
            # TallyPrime answers 0 in Educational Mode or before its licence is active: that is no serial, never an identity.
            result['tally_serial'] = value if value.isdigit() and int(value) > 0 else ''
    except TallyBusy:
        raise
    except (OSError, ValueError, urllib.error.URLError, ET.ParseError):
        logging.info('Tally identity is unavailable or incomplete.')
    HEALTH['tally'] = {'reachable': bool(result.get('tally_reachable')), 'serial': str(result.get('tally_serial') or ''),
                       'license': LICENSE_CACHE.get('public'),
                       # Real values read from TallyPrime, so the app can show Party Details instead of a guess.
                       'company': str(result.get('company_name') or ''), 'gstin': str(result.get('company_gstin') or ''),
                       'company_selected': bool(result.get('company_name')), 'companies_open': int(result.get('companies_open') or 0)}
    return result


LICENSE_META_CACHE: dict[str, Any] = {}


def read_license_meta():
    """Optional TallyPrime licence details via $$LicenseInfo. Only values Tally actually returns are
    included; unsupported parameters are skipped (never guessed). Experimental: see docs."""
    def param(name):
        try:
            root = ET.fromstring(tally_post(build_license_query_xml(name), timeout=8, wait_for_slot=False))
            if root.findtext('.//HEADER/STATUS') == '1':
                return (root.findtext('.//DATA/RESULT') or root.findtext('.//RESULT') or '').strip()
        except (OSError, ValueError, urllib.error.URLError, ET.ParseError):
            pass
        return ''
    meta = {}
    gold, silver = param('IsGold').lower(), param('IsSilver').lower()
    if gold == 'yes':
        meta['edition'] = 'TallyPrime Gold'
    elif silver == 'yes':
        meta['edition'] = 'TallyPrime Silver'
    admin = param('AdminEmailID')
    if admin:
        meta['license_administrator'] = admin
    # TSS (subscription) status/expiry is NOT readable through any supported TallyPrime interface ($$LicenseInfo IsLicensedMode only says
    # the product is licensed, NOT that TSS is active), so it is never reported here.
    return meta


# TSS validity is NOT exposed by any $$LicenseInfo parameter tested on TallyPrime (TSSExpiry, TSSEndDate, SubscriptionExpiry,
# RenewalDate... all fail with "Function Execution Failed"). It is never guessed; the status below says so explicitly.
TSS_UNAVAILABLE_REASON = 'TallyPrime does not expose Tally Software Services validity through its XML/$$LicenseInfo interface.'


def read_license_details(read_meta=None):
    """Structured licence info. Values are only what Tally returned; the TSS date is reported unavailable, never invented."""
    meta = (read_meta or read_license_meta)()
    edition = {'TallyPrime Gold': 'Gold', 'TallyPrime Silver': 'Silver'}.get(meta.get('edition', ''), '')
    return {'edition': edition, 'administrator_email': meta.get('license_administrator', ''),
            'tss_valid_until': None, 'tss_read_status': 'UNAVAILABLE', 'tss_unavailable_reason': TSS_UNAVAILABLE_REASON,
            'detected_at': time.strftime('%Y-%m-%dT%H:%M:%S%z')}


def public_license(details):
    """What the unauthenticated loopback health endpoint may show: never the administrator email."""
    return {k: v for k, v in details.items() if k != 'administrator_email'}


def validate_job(job, scope, identity):
    job_scope = job.get('scope') or {}
    # The installation, user and device must match exactly. The company GSTIN and the Tally serial are per job: the server
    # sends what it verified for THIS PC, and both are checked below against the TallyPrime really open now.
    live = ('company_gstin', 'tally_serial')
    if {k: v for k, v in job_scope.items() if k not in live} != {k: v for k, v in scope.items() if k not in live}:
        raise ValueError('Job belongs to another installation, user or device.')
    scope = {**scope, **{k: job_scope.get(k) or scope.get(k) for k in live}}
    uuid.UUID(job['job_id'])
    expires = datetime.fromisoformat(job['expires_at'])
    if expires.tzinfo is None or expires <= datetime.now(timezone.utc):
        raise ValueError('Job expired before execution.')
    if not identity.get('tally_reachable') or not identity.get('company_name'):
        raise ValueError('Tally company is unavailable.')
    if any(not scope.get(k) or identity.get(k) != scope[k] for k in ('company_gstin', 'tally_serial')):
        raise ValueError('Registered serial and company GSTIN must both match.')
    return prepare_request(job['payload'], identity['company_name'])


def judge_tally_response(text, operation):
    """READ and WRITE acknowledgements differ. A write (import_*) must report no errors and at least one created/altered
    object. A read (read_*) legitimately has no CREATED/ALTERED counts; it fails only on a genuine Tally error."""
    # Tally emits control characters (e.g. &#4;) and undeclared prefixes (UDF:Field) that strict XML rejects.
    text = re.sub(r'&#(?:x0*[0-8bcef]|x0*1[0-9a-f]|0*(?:[0-8]|1[124-9]|2[0-9]|3[01]));', '', text, flags=re.IGNORECASE)
    text = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f]', '', text)
    text = re.sub(r'(</?)([A-Za-z_][\w.-]*):([A-Za-z_])', r'\1\2_\3', text)
    response = ET.fromstring(text)
    status = (response.findtext('.//HEADER/STATUS') or response.findtext('.//STATUS') or '1').strip()
    errors = int(response.findtext('.//ERRORS') or response.findtext('.//LINEERRORS') or '0')
    if str(operation or '').startswith('read_'):
        if status == '0' or errors > 0 or (response.findtext('.//LINEERROR') or '').strip():
            return False, 'Tally rejected the read request: ' + ((response.findtext('.//LINEERROR') or '').strip() or 'error response') + '.'
        return True, ''
    created = int(response.findtext('.//CREATED') or response.findtext('.//ALTERED') or '0')
    if status == '1' and errors == 0 and created > 0:
        return True, ''
    return False, 'Tally acknowledged the request with errors or no created/altered objects.'


def execute_job(job, scope, identity):
    try:
        body, headers = validate_job(job, scope, identity)
        is_read = str((job.get('payload') or {}).get('operation') or '').startswith('read_')
        # Reads must finish inside the backend's 25 s read window; writes (one bulk import) get a longer, still bounded, window.
        raw = tally_post(body, headers, timeout=20 if is_read else 150)
        if not raw.strip():
            raise ValueError('Empty Tally response; outcome uncertain.')
        text = raw.decode('utf-8', 'replace')
        accepted, error = True, ''
        if headers.get('Content-Type', '').startswith('application/xml'):
            accepted, error = judge_tally_response(text, (job.get('payload') or {}).get('operation'))
        return {'success': accepted, 'acknowledgement': {'raw_response': text},
                **({} if accepted else {'error': error})}
    except (OSError, ValueError, urllib.error.URLError, ET.ParseError) as exc:
        detail = f'{type(exc).__name__}: {str(exc)[:200]}'
        if str((job.get('payload') or {}).get('operation') or '').startswith('read_'):
            return {'success': False, 'error': f'Tally read failed ({detail}). Nothing was changed in Tally; safe to retry.'}
        return {'success': False, 'error': f'Tally request rejected or outcome uncertain ({detail}); reconciliation required.'}


def enroll(origin, config):
    if not config.get('enrollment') or config['enrollment']['created'] < time.time()-23*3600:
        poll, proof, token = (secrets.token_urlsafe(48) for _ in range(3))
        _, row = api(origin, API_PREFIX+'enroll/', {'installation_id': config['installation_id'],
            'poll_hash': hashlib.sha256(poll.encode()).hexdigest(), 'proof_hash': hashlib.sha256(proof.encode()).hexdigest()})
        config['enrollment'] = {**row, 'poll': poll, 'proof': proof, 'token': token, 'created': time.time(), 'opened': False}
        save_private(CONFIG_PATH, config)
    pending = config['enrollment']
    # No browser is launched: the already-open GSTR2Tally tab pairs through the loopback health endpoint.
    identity = read_tally_identity()
    # First-time discovery: lets a not-yet-registered customer see the verified Tally serial in GSTR.
    try:
        api(origin, '/api/nexus/connector/discovery/', {
            'enrollment_id': pending['enrollment_id'], 'poll_secret': pending['poll'],
            'tally_reachable': identity.get('tally_reachable', False) and bool(identity.get('tally_serial')),
            'tally_serial': identity.get('tally_serial', ''),
            'company_name': identity.get('company_name', ''), 'company_gstin': identity.get('company_gstin', ''), **(read_license_meta() if identity.get('tally_serial') else {})})
    except (urllib.error.URLError, OSError, ValueError):
        logging.info('Discovery report will retry.')
    try:
        status, response = api(origin, API_PREFIX+'enroll/claim/', {
            'enrollment_id': pending['enrollment_id'], 'poll_secret': pending['poll'],
            'token': pending['token'], **identity})
    except urllib.error.HTTPError as exc:
        if exc.code == 410:   # enrollment expired on the server: discard it so the next loop creates a fresh one
            config.pop('enrollment', None)
            save_private(CONFIG_PATH, config)
            HEALTH['claim'] = {'status': 410, 'reason_code': 'ENROLLMENT_EXPIRED'}
            return
        HEALTH['claim'] = {'status': exc.code, 'reason_code': 'CLAIM_REJECTED'}
        raise
    # Record the server's real reason on every attempt (never the proof/token) so the app can show it.
    HEALTH['claim'] = {'status': status, 'reason_code': str(response.get('reason_code', '')) if status != 200 else '',
                       'gstin_sent': bool(identity.get('company_gstin')), 'serial_sent': bool(identity.get('tally_serial'))}
    if status == 200:
        config.update(token=pending['token'], scope=response)
        del config['enrollment']
        save_private(CONFIG_PATH, config)


HEARTBEAT_SECONDS = 3
HB: dict[str, Any] = {'lock': threading.Lock(), 'denied': 0, 'busy': False, 'identity': None, 'identity_at': 0.0, 'health': None, 'health_at': 0.0}


def heartbeat_loop(origin, config):
    """Independent of job execution: keeps the server's view of this Connector fresh even while a job is running or Tally is
    slow. While a job is executing, Tally is not re-queried (it is single-threaded); the last real identity is re-sent."""
    while True:
        try:
            token, scope = config.get('token'), config.get('scope')
            if token and scope:
                with HB['lock']:
                    busy, identity = HB['busy'], HB['identity']
                if not busy or identity is None:
                    identity = read_tally_identity(scope['company_gstin'])
                    if identity.get('tally_serial') and time.time() - LICENSE_META_CACHE.get('at', 0) > 60:
                        LICENSE_META_CACHE.update(at=time.time(), meta=read_license_meta())
                    with HB['lock']:
                        HB['identity'], HB['identity_at'] = identity, time.monotonic()
                _, health = api(origin, API_PREFIX+'heartbeat/', {**identity, **(LICENSE_META_CACHE.get('meta') or {})}, token)
                with HB['lock']:
                    HB['health'], HB['health_at'], HB['denied'] = health, time.monotonic(), 0
        except urllib.error.HTTPError as exc:
            HB['denied'] = HB['denied'] + 1 if credential_denied(exc) else 0
            logging.warning('Heartbeat refused (HTTP %d).', exc.code)
        except Exception as exc:
            logging.warning('Heartbeat failed (%s: %s).', type(exc).__name__, str(exc)[:120])
        # Every few seconds, or at once when TallyPrime has just started or stopped.
        if TALLY_CHANGED.wait(HEARTBEAT_SECONDS):
            TALLY_CHANGED.clear()


DENIED_LIMIT = 15   # consecutive definite refusals of this credential (about a minute)


def credential_denied(exc):
    """The server itself says this credential is unknown or its device is no longer active; never a proxy or network fault."""
    if exc.code != 401:
        return False
    try:
        return 'Invalid connector credential' in exc.read(2000).decode('utf-8', 'replace')
    except (OSError, ValueError):
        return False


def start_new_pairing(config, reason):
    """Keeps the previous pairing in a backup file and offers a fresh pairing. Licence, device and account checks all apply again."""
    save_private(CONFIG_PATH.with_name(f"credentials.{str(config.get('installation_id'))[:8]}.bak"), config)
    config.clear()
    config['installation_id'] = str(uuid.uuid4())
    save_private(CONFIG_PATH, config)
    with HB['lock']:
        HB['health'], HB['identity'], HB['denied'] = None, None, 0
    logging.info('%s; waiting for a new pairing.', reason)


def load_config() -> dict[str, Any]:
    """Saved pairing. A file this Windows user can no longer decrypt (profile copied, password reset by an administrator,
    damaged) is set aside so the Connector offers a fresh pairing instead of failing forever."""
    if CONFIG_PATH.exists():
        try:
            data = CONFIG_PATH.read_bytes()   # a locked file raises here: retried later, never replaced
            config = json.loads(unprotect(data))
            if isinstance(config, dict) and config.get('installation_id'):
                return config
        except PermissionError:
            raise
        except (OSError, ValueError):
            pass
        os.replace(CONFIG_PATH, CONFIG_PATH.with_name(f'credentials.unreadable-{int(time.time())}.bak'))
        logging.error('Saved pairing is unreadable; it was set aside and a new pairing is offered.')
    return {'installation_id': str(uuid.uuid4())}


def run(origin):
    config = load_config()
    save_private(CONFIG_PATH, config)
    journal = Journal(APP_DIR/'execution-journal.dat')
    failures = 0
    handled_job = False
    hb_started = False
    last_job_at = float('-inf')
    while True:
        handled_job = False
        try:
            if SWITCH.is_set():   # between jobs only; the previous pairing is kept in a backup, nothing is revoked
                SWITCH.clear()
                start_new_pairing(config, 'Account switch accepted')
            elif config.get('token') and HB['denied'] >= DENIED_LIMIT:
                start_new_pairing(config, 'The server no longer accepts this pairing')
            LINK.update(token=config.get('token') or '', agent_id=(config.get('scope') or {}).get('agent_id'))
            HEALTH['paired'] = bool(config.get('token'))
            HEALTH['enrollment'] = pairing_offer(config)
            if not config.get('token'):
                enroll(origin, config)
                HEALTH['paired'] = bool(config.get('token'))
                HEALTH['enrollment'] = pairing_offer(config)
            else:
                token, scope = config['token'], config['scope']
                for job_id, row in list(journal.rows.items()):
                    if not row.get('acknowledged'):
                        try:
                            api(origin, API_PREFIX+f'jobs/{job_id}/result/', journal.previous(job_id), token)
                        except urllib.error.HTTPError as refused:
                            # The server definitively refuses this result (job expired / already finalised / unknown). Retrying it on
                            # every poll would wedge the queue behind it; the backend reconciles writes by Tally read-back.
                            if refused.code not in (403, 404, 409, 410):
                                raise
                            logging.warning('Server refused stale result for a finished job (HTTP %d); dropping it locally.', refused.code)
                        journal.acknowledged(job_id)
                if not hb_started:
                    threading.Thread(target=heartbeat_loop, args=(origin, config), daemon=True).start()
                    hb_started = True
                with HB['lock']:
                    health = HB['health'] if time.monotonic() - HB['health_at'] < 30 else None
                if health is None:
                    time.sleep(1)   # no fresh heartbeat yet; the heartbeat thread is establishing it
                elif health.get('verified'):
                    status, job = api(origin, API_PREFIX+'next-job/', token=token)
                    if status == 200 and job.get('job_id'):
                        result = journal.previous(job['job_id'])
                        if result is None:
                            journal.begin(job['job_id'])
                            with HB['lock']:
                                HB['busy'] = True
                            try:
                                job_gstin = ((job.get('scope') or {}).get('company_gstin') or scope['company_gstin'])
                                with HB['lock']:
                                    cached = HB['identity'] if time.monotonic() - HB['identity_at'] < 20 else None
                                # A write must never rely on a cached company: re-read what is actually open right now.
                                is_read = str((job.get('payload') or {}).get('operation') or '').startswith('read_')
                                identity = cached if is_read and cached and cached.get('company_gstin') == job_gstin else read_tally_identity(job_gstin, wait=True)   # a job waits for Tally instead of being refused
                                result = execute_job(job, scope, identity)
                            finally:
                                with HB['lock']:
                                    HB['busy'] = False
                            journal.finish(job['job_id'], result)
                        api(origin, API_PREFIX+f"jobs/{job['job_id']}/result/", result, token)
                        journal.acknowledged(job['job_id'])
                        handled_job = True   # more vouchers are probably queued: claim the next one now, no idle wait
            failures = 0
            if HEALTH['server']: HEALTH['server']['last_status'] = 'ok'
        except urllib.error.HTTPError as exc:
            if HEALTH['server']: HEALTH['server']['last_status'] = exc.code
            if exc.code in (404, 410) and not config.get('token') and config.get('enrollment'):
                # The server no longer knows this pending enrollment (database reset, other backend, expiry). Retrying
                # it forever would leave the Connector invisible, so discard it and enrol afresh on the next pass.
                del config['enrollment']
                save_private(CONFIG_PATH, config)
                HEALTH['enrollment'] = None
                logging.info('Pending enrollment is unknown to the server; re-enrolling.')
                failures = 0
            else:
                failures += 1
                logging.warning('VPS request rejected: HTTP %d', exc.code)
        except Exception as exc:
            if HEALTH['server']: HEALTH['server']['last_status'] = 'unreachable'
            failures += 1
            logging.warning('Connector will retry (%s).', type(exc).__name__)
        if handled_job:
            last_job_at = time.monotonic()
        # A run sends its next request only after receiving the previous result: poll quickly while one is in progress.
        in_run = not failures and time.monotonic() - last_job_at < 15
        time.sleep(0 if handled_job and not failures else 0.3 if in_run else random.uniform(2, 4) if not failures else random.uniform(1, min(60, 2**min(failures, 6))))


def main():
    APP_DIR.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(APP_DIR/'connector.log', maxBytes=1024*1024, backupCount=3)
    logging.basicConfig(handlers=[handler], level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    with single_instance() as acquired:
        if not acquired:
            return
        # Serve /health first: release.json / config problems below must never leave port 47831 refusing connections.
        start_health_server()
        # PyInstaller 6 onedir keeps bundled code in <app>\_internal, but the installer places release.json next
        # to the executable; accept either location (executable folder first).
        candidates = [Path(sys.executable).parent/'release.json', Path(__file__).parent/'release.json']
        release_file = next((c for c in candidates if c.exists()), candidates[-1])
        try:
            release = json.loads(release_file.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            logging.error('release.json unreadable; using default origin.')
            release = {'origin': 'https://saiinfosysmdu.in'}
        # Developer-only: run from source against a LOCAL backend/web app instead of production.
        # Loopback http origins only; anything else is ignored, so the packaged connector cannot be redirected.
        global WEB_URL
        def loopback(value):
            parts = urlsplit(value)
            return parts.scheme == 'http' and parts.hostname in ('127.0.0.1', 'localhost')
        dev_origin = os.environ.get('GSTR_CONNECTOR_DEV_ORIGIN', '').strip()
        if dev_origin and loopback(dev_origin):
            release['origin'] = dev_origin.rstrip('/')
            dev_web = os.environ.get('GSTR_CONNECTOR_DEV_WEB_URL', '').strip()
            WEB_URL = dev_web if dev_web and loopback(dev_web) else ''
            logging.info('Developer origin override active: %s', release['origin'])
        parts = urlsplit(release['origin'])
        HEALTH['server'] = {'origin': f'{parts.scheme}://{parts.netloc}', 'last_status': None}
        ALLOWED_ORIGINS.add(f'{parts.scheme}://{parts.netloc}')
        if dev_origin and loopback(dev_origin):
            ALLOWED_ORIGINS.update({'http://127.0.0.1:5173', 'http://localhost:5173', 'http://127.0.0.1:5174', 'http://localhost:5174'})
        watch_tally()
        while True:
            try:
                run(release['origin'])
            except Exception as exc:
                logging.error('Connector recovery pending (%s).', type(exc).__name__)
                time.sleep(30)


if __name__ == '__main__':
    main()
