"""Application-owned loopback server for the Desktop edition.

Serves the bundled, read-only React build and exposes exactly two bridges:
  /api/...              -> https://<release origin>/gstr2tally/api/...   (fixed target, /api/ paths only; no arbitrary URLs)
  /__connector/health   -> http://127.0.0.1:47831/health                  (GET only; the Connector sees the production Origin)
Bound to 127.0.0.1 only. No directory listing, no path traversal, no secrets."""
from __future__ import annotations
import json
import mimetypes
import re
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

PREFERRED_PORT = 47832          # stable so the WebView's localStorage (sign-in, device id) survives restarts; random if busy
CONNECTOR_HEALTH = 'http://127.0.0.1:47831/health'
HOP = {'connection', 'keep-alive', 'transfer-encoding', 'te', 'trailer', 'upgrade', 'proxy-authorization', 'proxy-authenticate',
       'content-length', 'host', 'content-encoding'}
BANNER = b'''<script>(function(){var b=document.createElement('div');b.id='gst-desk-banner';
b.style.cssText='position:fixed;bottom:10px;left:10px;z-index:99999;font:600 12px Segoe UI,sans-serif;padding:7px 12px;border-radius:8px;display:none;background:#0d3177;color:#fff;box-shadow:0 2px 8px rgba(0,0,0,.25)';
document.addEventListener('DOMContentLoaded',function(){document.body.appendChild(b)});
var tally=false;function paint(){if(navigator.onLine){b.style.display='none';return}
b.style.display='block';b.textContent=tally?'Offline Mode \\u2014 Local TallyPrime Connected. Internet Connection Required for sign-in and server features.':'Offline Mode \\u2014 Internet Connection Required for server features.'}
function poll(){fetch('/__connector/health',{cache:'no-store'}).then(function(r){return r.json()}).then(function(h){tally=!!(h.tally&&h.tally.reachable);paint()}).catch(function(){tally=false;paint()})}
window.addEventListener('offline',paint);window.addEventListener('online',paint);poll();setInterval(poll,5000)})();</script>'''


def safe_file(root: Path, url_path: str):
    rel = url_path.split('?', 1)[0].split('#', 1)[0].lstrip('/')
    if '\x00' in rel or '\\' in rel or any(part in ('..', '') for part in rel.split('/')[:-1] if part == '..'):
        return None
    candidate = (root / rel).resolve()
    try:
        candidate.relative_to(root.resolve())
    except ValueError:
        return None
    return candidate if candidate.is_file() else None


def rewrite_cookie(value: str) -> str:
    """Make a production Set-Cookie valid for the loopback origin: drop Domain/Secure, keep the rest."""
    parts = [p.strip() for p in value.split(';')]
    kept = [parts[0]]
    for p in parts[1:]:
        low = p.lower()
        if low.startswith('domain=') or low == 'secure' or low.startswith('path='):
            continue
        if low.startswith('samesite='):
            p = 'SameSite=Lax'
        kept.append(p)
    kept.append('Path=/')
    return '; '.join(kept)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def make_handler(root: Path, origin: str):
    api_base = origin.rstrip('/') + '/gstr2tally'
    host = urlsplit(origin).netloc
    opener = urllib.request.build_opener(NoRedirect())

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        server_version = 'GSTR2TallyUI'

        def log_message(self, *args):   # never log URLs/headers (tokens)
            pass

        def _send(self, status, body=b'', ctype='text/plain; charset=utf-8', extra=()):
            self.send_response(status)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            for k, v in extra:
                self.send_header(k, v)
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(body)

        def _static(self):
            path = self.path.split('?', 1)[0]
            f = safe_file(root, path)
            if f is None:
                if re.search(r'\.[A-Za-z0-9]{1,8}$', path):
                    return self._send(404, b'Not found')
                f = root / 'index.html'   # SPA route fallback
                if not f.is_file():
                    return self._send(500, b'Local UI files are missing. Repair or reinstall GSTR2Tally.')
            data = f.read_bytes()
            if f.name == 'index.html':
                data = data.replace(b'</body>', BANNER + b'</body>', 1) if b'</body>' in data else data + BANNER
            self._send(200, data, mimetypes.guess_type(f.name)[0] or 'application/octet-stream')

        def _bridge_health(self):
            req = urllib.request.Request(CONNECTOR_HEALTH, headers={'Origin': origin})   # an origin the Connector already allows
            try:
                with urllib.request.urlopen(req, timeout=2) as r:
                    return self._send(200, r.read(65536), 'application/json')
            except (OSError, urllib.error.URLError):
                return self._send(503, json.dumps({'running': False}).encode(), 'application/json')

        def _proxy(self):
            path = self.path
            if not path.startswith('/api/') or '..' in path or '\\' in path or '\r' in path or '\n' in path:
                return self._send(404, b'Not found')
            length = int(self.headers.get('Content-Length') or 0)
            if length > 64 * 1024 * 1024:
                return self._send(413, b'Request too large')
            body = self.rfile.read(length) if length else None
            headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP | {'origin', 'referer', 'accept-encoding'}}
            headers['Origin'] = origin
            headers['Referer'] = origin + '/gstr2tally/'
            req = urllib.request.Request(api_base + path, data=body, headers=headers, method=self.command)
            try:
                resp = opener.open(req, timeout=120)
            except urllib.error.HTTPError as exc:
                resp = exc
            except (OSError, urllib.error.URLError):
                return self._send(502, json.dumps({'detail': 'Internet Connection Required: the GSTR2Tally server cannot be reached.', 'code': 'offline'}).encode(),
                                  'application/json')
            payload = resp.read()
            self.send_response(resp.status if hasattr(resp, 'status') else resp.code)
            for k, v in resp.headers.items():
                low = k.lower()
                if low in HOP or low == 'set-cookie':
                    continue
                self.send_header(k, v)
            for cookie in resp.headers.get_all('Set-Cookie') or []:
                self.send_header('Set-Cookie', rewrite_cookie(cookie))
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(payload)

        def do_GET(self):
            if self.path.split('?', 1)[0] == '/__connector/health':
                return self._bridge_health()
            if self.path.startswith('/api/'):
                return self._proxy()
            return self._static()
        do_HEAD = do_GET

        def do_POST(self):
            return self._proxy()
        do_PUT = do_PATCH = do_DELETE = do_POST

    return Handler


def start(root: Path, origin: str) -> tuple[ThreadingHTTPServer, int]:
    handler = make_handler(root, origin)
    try:
        server = ThreadingHTTPServer(('127.0.0.1', PREFERRED_PORT), handler)
    except OSError:
        server = ThreadingHTTPServer(('127.0.0.1', 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]
