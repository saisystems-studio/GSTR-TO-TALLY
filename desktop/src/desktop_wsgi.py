"""Loopback host of the Desktop edition: bundled UI, local Django API and the bridge to this PC's Desktop Connector."""
import json
import mimetypes
import re
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import desktop_common as common

mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("font/woff2", ".woff2")
HOSTS = {f"127.0.0.1:{common.PORT}", f"localhost:{common.PORT}"}
ORIGINS = {f"http://{host}" for host in HOSTS}
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; "
       "connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'")
REASONS = {200: "OK", 202: "Accepted", 204: "No Content", 302: "Found", 400: "Bad Request", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed", 503: "Service Unavailable"}

BANNER_JS = r"""(function(){
var box=document.createElement('div');box.setAttribute('role','status');
box.style.cssText='position:fixed;bottom:10px;left:10px;z-index:99999;max-width:420px;font:600 12px Segoe UI,sans-serif;padding:8px 12px;border-radius:8px;display:none;background:#0d3177;color:#fff;box-shadow:0 2px 8px rgba(0,0,0,.25)';
function button(text,run){var b=document.createElement('button');b.type='button';b.textContent=text;b.style.cssText='margin:6px 6px 0 0;border:0;border-radius:6px;padding:4px 10px;font:600 11px Segoe UI,sans-serif;cursor:pointer;background:#fff;color:#0d3177';b.onclick=run;return b}
function post(path){return fetch(path,{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'}).then(poll)}
function paint(s){box.textContent='';var lines=[];
if(s.online===false){lines.push('Offline Mode - local TallyPrime features work without internet.');
if(s.offline_until)lines.push('Authorised offline until '+new Date(s.offline_until).toLocaleString('en-IN')+'.');
else if(s.signed_in)lines.push('Internet connection required: the offline period has ended.');
else lines.push('Internet connection required to sign in.')}
var waiting=s.pending.filter(function(p){return p.status!=='FAILED'}),failed=s.pending.filter(function(p){return p.status==='FAILED'});
waiting.forEach(function(p){lines.push(p.what+': pending, not completed yet.')});
failed.forEach(function(p){lines.push(p.what+': not accepted. '+(p.error||''))});
if(!lines.length){box.style.display='none';return}
lines.forEach(function(t){var d=document.createElement('div');d.textContent=t;box.appendChild(d)});
if(s.pending.length)box.appendChild(button('Retry now',function(){post('/api/desktop/sync/retry/')}));
if(failed.length)box.appendChild(button('Dismiss',function(){failed.forEach(function(p){post('/api/desktop/sync/'+p.id+'/discard/')})}));
box.style.display='block'}
function poll(){return fetch('/api/desktop/status/',{cache:'no-store'}).then(function(r){if(r.ok)return r.json().then(paint)}).catch(function(){})}
function badge(){fetch('/__desktop/health',{cache:'no-store'}).then(function(r){return r.json()}).then(function(h){
var b=document.createElement('div');b.id='gx-build';b.textContent='v'+h.version+' \u00b7 UI '+h.ui_build;
b.style.cssText='position:fixed;right:8px;bottom:6px;z-index:99998;font:600 11px Segoe UI,sans-serif;color:#46607f;background:rgba(255,255,255,.85);padding:2px 8px;border-radius:6px;pointer-events:none';
document.body.appendChild(b)}).catch(function(){})}
function start(){badge();document.body.appendChild(box);poll();setInterval(function(){if(!document.hidden)poll()},15000)}
if(document.body)start();else document.addEventListener('DOMContentLoaded',start)})();"""


def ui_build(ui):
    """(stamp, problem). A UI from another release, or with files missing, is never shown."""
    try:
        stamp = json.loads((Path(ui) / "build.json").read_text(encoding="utf-8"))
        version, files = stamp["version"], stamp["files"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}, "The application screens have no build information."
    if version != common.VERSION:
        return stamp, f"The application screens are from version {version}, the program is {common.VERSION}."
    if any(not (Path(ui) / name).is_file() for name in files):
        return stamp, "Some application screen files are missing."
    return stamp, ""


class State:
    def __init__(self):
        self.ready, self.error, self.django = False, "Starting.", None


def safe_file(root, url_path):
    rel = url_path.lstrip("/")
    if "\x00" in rel or "\\" in rel or ":" in rel or ".." in rel.split("/"):
        return None
    candidate = (root / rel).resolve()
    if root.resolve() not in candidate.parents:
        return None
    return candidate if candidate.is_file() else None


class DesktopApp:
    def __init__(self, ui_dir, state, install_id, active_jobs=lambda: 0):
        self.ui, self.state, self.active_jobs = Path(ui_dir), state, active_jobs
        self.boot = ("try{localStorage.setItem('gst-device-id'," + json.dumps(install_id) + ")}catch(e){}").encode()

    def __call__(self, environ, start_response):
        method, path = environ["REQUEST_METHOD"], environ.get("PATH_INFO", "/")

        def send(status, body=b"", ctype="application/json", extra=()):
            headers = [("Content-Type", ctype), ("Content-Length", str(len(body))), ("X-Content-Type-Options", "nosniff"),
                       ("Referrer-Policy", "no-referrer"), *([] if any(k == "Cache-Control" for k, _ in extra) else [("Cache-Control", "no-store")]), *extra]
            start_response(f"{status} {REASONS.get(status, 'Status')}", headers)
            return [] if method == "HEAD" else [body]

        # Only this PC's own page, launcher and Connector: a foreign Host (DNS rebinding) or web origin is refused.
        if environ.get("HTTP_HOST", "").lower() not in HOSTS or environ.get("REMOTE_ADDR") not in ("127.0.0.1", "::1"):
            return send(403, b'{"detail":"Forbidden."}')
        origin = environ.get("HTTP_ORIGIN")
        if (origin and origin not in ORIGINS) or environ.get("HTTP_SEC_FETCH_SITE") == "cross-site" and path.startswith(("/api/", "/__")):
            return send(403, b'{"detail":"Forbidden."}')
        if path.startswith("/api/"):
            if not self.state.ready:
                return send(503, json.dumps({"detail": self.state.error, "code": "backend_starting"}).encode(), extra=[("Retry-After", "2")])
            return self.state.django(environ, start_response)
        if path == "/__desktop/health":
            return send(200, json.dumps({"app": "GSTR2TallyDesktopBackend", "version": common.VERSION, "ready": self.state.ready,
                                         "error": "" if self.state.ready else self.state.error,
                                         "ui_build": ui_build(self.ui)[0].get("build", ""), "ui_problem": ui_build(self.ui)[1],
                                         "connector_installed": (common.install_dir() / "Connector" / "GSTR2TallyDesktopConnector.exe").is_file()}).encode())
        if path == "/__desktop/activity":
            return send(200, json.dumps({"active_jobs": self.active_jobs() if self.state.ready else 0}).encode())
        if path == "/__connector/health" and method == "GET":
            return self.connector("GET", "/health" + (f"?{environ['QUERY_STRING']}" if environ.get("QUERY_STRING") else ""), None, send)
        if path == "/__connector/switch" and method == "POST":
            length = int(environ.get("CONTENT_LENGTH") or 0)
            if not 0 < length < 2048:
                return send(400, b"{}")
            return self.connector("POST", "/switch", environ["wsgi.input"].read(length), send)
        if method not in ("GET", "HEAD"):
            return send(405, b"{}")
        if path == "/__desktop/boot.js":
            return send(200, self.boot, "text/javascript; charset=utf-8")
        if path == "/__desktop/banner.js":
            return send(200, BANNER_JS.encode(), "text/javascript; charset=utf-8")
        if path.startswith("/gstr2tally/downloads/"):
            return send(204)   # the Connector is part of this installation; there is nothing to download
        if path.startswith(("/superadmin", "/admin")):
            return send(302, b"", "text/plain", [("Location", "/")])   # administration is done in the web application
        return self.static(path, send)

    def static(self, path, send):
        found = safe_file(self.ui, path)
        if found is None:
            if re.search(r"\.[A-Za-z0-9]{1,8}$", path):
                return send(404, b"Not found", "text/plain")
            found = self.ui / "index.html"   # application route
            if not found.is_file():
                return send(503, b"The application files are incomplete. Run GSTR2Tally Setup again.", "text/plain")
        data = found.read_bytes()
        if found.name == "index.html":
            problem = ui_build(self.ui)[1]
            if problem:
                return send(503, f"{problem} Run the latest GSTR2Tally Setup to repair.".encode(), "text/plain; charset=utf-8")
            data = data.replace(b"<head>", b'<head><base href="/"><script src="/__desktop/boot.js"></script>', 1)
            data = data.replace(b"</body>", b'<script src="/__desktop/banner.js" defer></script></body>', 1)
            return send(200, data, "text/html; charset=utf-8", [("Content-Security-Policy", CSP)])
        cache = "public, max-age=31536000, immutable" if path.startswith("/assets/") else "no-cache"
        return send(200, data, mimetypes.guess_type(found.name)[0] or "application/octet-stream", [("Cache-Control", cache)])

    @staticmethod
    def connector(method, path, body, send):
        """The Connector answers only its configured origin, which is this application."""
        request = urllib.request.Request(f"http://127.0.0.1:{common.CONNECTOR_PORT}{path}", data=body, method=method,
                                         headers={"Origin": common.ORIGIN, **({"Content-Type": "application/json"} if body else {})})
        try:
            with common.local_opener().open(request, timeout=3) as response:
                return send(response.status if response.status in REASONS else 200, response.read(65536))
        except urllib.error.HTTPError as exc:
            return send(exc.code if exc.code in REASONS else 503, b"{}")
        except OSError:
            return send(503, b'{"running":false}')


def prepare_django(state, stop, log):
    """Waits for SQL Server and a migrated database, then opens the API. Runs in its own thread."""
    try:
        import django
        django.setup()
        from django.core.wsgi import get_wsgi_application
        application = get_wsgi_application()
    except Exception as exc:   # noqa: BLE001
        log.exception("The backend could not start.")
        state.error = f"The application could not start ({type(exc).__name__}). Run GSTR2Tally Setup again."
        return
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor
    while not stop.is_set():
        try:
            connection.ensure_connection()
            executor = MigrationExecutor(connection)
            if executor.migration_plan(executor.loader.graph.leaf_nodes()):
                state.error = "The database needs an update. Run GSTR2Tally Setup again."
            else:
                from desktop_app import sync
                from gst_tally.models import TallyImportJob
                # Jobs of a previous run that ended without finishing (power cut): no thread owns them any more.
                # They are shown as interrupted; the user resumes and every voucher is first checked in Tally.
                TallyImportJob.objects.filter(status__in=("PENDING", "RUNNING", "VERIFYING")).update(status="INTERRUPTED")
                state.django, state.ready, state.error = application, True, ""
                sync.start_worker(stop)
                log.info("Backend ready on port %d.", common.PORT)
                return
        except Exception as exc:   # noqa: BLE001
            log.warning("Database is not available yet (%s).", type(exc).__name__)
            state.error = "Waiting for the local database (SQL Server) to start."
        finally:
            connection.close()
        stop.wait(2)


def count_active_jobs():
    from django.db import close_old_connections
    from gst_tally.models import MasterPreparationJob, TallyImportJob
    try:
        n = TallyImportJob.objects.filter(status__in=("PENDING", "RUNNING", "VERIFYING")).count()
        return n + MasterPreparationJob.objects.filter(status__in=("PENDING", "RUNNING")).count()
    finally:
        close_old_connections()


def pause_jobs(timeout, log):
    """Safe stop: the voucher batch in flight finishes and is verified, the rest stays resumable."""
    from django.db import close_old_connections
    from gst_tally.models import TallyImportJob
    from gst_tally.tally.import_job import ACTIVE_STATUSES, request_pause
    try:
        for job_id in list(TallyImportJob.objects.filter(status__in=ACTIVE_STATUSES).values_list("job_id", flat=True)):
            request_pause(job_id)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and TallyImportJob.objects.filter(status__in=ACTIVE_STATUSES).exists():
            time.sleep(0.5)
    except Exception:   # noqa: BLE001
        log.exception("Running imports could not be paused.")
    finally:
        close_old_connections()


def serve(data_dir, stop, log, ui_dir=None):
    """Runs until `stop` is set. Raises OSError when the port is taken (a second backend, or another program)."""
    import socket

    from waitress.server import create_server
    config = common.apply_environment(data_dir)
    state = State()
    app = DesktopApp(ui_dir or common.install_dir() / "ui", state, config["install_id"], count_active_jobs)
    # Exclusive bind: no second process can share or take over the port while this backend runs.
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    listener.bind(("127.0.0.1", common.PORT))
    server = create_server(app, sockets=[listener], threads=24, ident="GSTR2Tally", channel_timeout=300, connection_limit=300,
                           max_request_body_size=64 * 1024 * 1024, clear_untrusted_proxy_headers=True)
    threading.Thread(target=prepare_django, args=(state, stop, log), daemon=True, name="prepare").start()

    def run():
        try:
            server.run()
        except Exception:   # noqa: BLE001
            log.exception("The local server stopped unexpectedly.")
        finally:
            stop.set()
    threading.Thread(target=run, daemon=True, name="http").start()
    stop.wait()
    if state.ready:
        pause_jobs(100, log)   # requests (and the Connector) are still answered while the batch in flight finishes
    listener.close()
    server.task_dispatcher.shutdown(timeout=5)
    log.info("Backend stopped.")
