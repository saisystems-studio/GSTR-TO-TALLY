"""Local acceptance run: the real backend code on real SQL Server, the Connector, a simulated TallyPrime (company and licence
reads only) and a simulated hosted API. Nothing contacts production and no real Tally company is touched.
Usage: e2e_local.py <data dir made by make_test_install.py> <stage/Connector/GSTR2TallyDesktopConnector.exe>"""
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT.parent / "backend")]
import desktop_common as common  # noqa: E402

DATA, CONNECTOR = Path(sys.argv[1]), str(Path(sys.argv[2]).resolve())   # its release.json is used
SERIAL, GSTIN, COMPANY = "790012345", "33ABCDE1234F1Z5", "E2E TRADERS"
HOSTED_PORT, TALLY_PORT = 47899, 47898
hosted = {"up": True, "calls": [], "revoked": False, "registered": 0}
LIC = {"authorized": True, "universal": True, "state": "active", "offline_lease_seconds": 86400, "expires_at": None}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class Hosted(Handler):
    def do_GET(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}") if n else {}
        path = self.path.replace("/gstr2tally/api/", "").split("?")[0]
        if not hosted["up"]:
            self.connection.close()
            return
        hosted["calls"].append((path, body))
        session = (401, {"valid": False, "code": "session_revoked"}) if hosted["revoked"] else (200, {"valid": True, "license": LIC})
        table = {"nexus/config/": (200, {"enabled": True, "mode": "UNIVERSAL"}), "nexus/session/": session,
                 "auth/refresh/": (401, {}) if hosted["revoked"] else (200, {"access": "a2", "refresh": "r2"}),
                 "gst-tally/local-agent/enroll/": (201, {"enrollment_id": "11111111-1111-4111-8111-111111111111"}),
                 "nexus/connector/pair/": (200, {"paired": True}), "nexus/connector/discovery/": (200, {"ok": True}),
                 "subscriptions/me/": (200, {"subscription_status": "TRIAL", "is_activated": False, "plan": "Annual"}),
                 "nexus/usage/open/": (200, {"recorded": True})}
        if path == "nexus/register/":
            hosted["registered"] += 1
            return self.reply(201, {"message": "Registration successful."})
        if path == "nexus/login/":
            if body.get("password") != "right":
                return self.reply(401, {"detail": "Invalid User ID or password.", "code": "invalid_credentials"})
            return self.reply(200, {"license": LIC, "access": "a1", "refresh": "r1", "user": {"tally_serial": SERIAL, "email": "e2e@example.com"}})
        self.reply(*table.get(path, (404, {"detail": "x"})))
    do_POST = do_PATCH = do_GET


class Tally(Handler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8", "replace")
        if "LicenseInfo" in body:
            value = SERIAL if "SerialNumber" in body else "Yes" if "IsGold" in body else "admin@example.com" if "AdminEmailID" in body else "No"
            return self.reply(200, f"<ENVELOPE><HEADER><STATUS>1</STATUS></HEADER><BODY><DATA><RESULT>{value}</RESULT></DATA></BODY></ENVELOPE>".encode(), "text/xml")
        self.reply(200, (f'<ENVELOPE><HEADER><STATUS>1</STATUS></HEADER><BODY><DATA><COLLECTION><COMPANY NAME="{COMPANY}"><NAME>{COMPANY}</NAME>'
                         f"<GSTREGISTRATIONNUMBER>{GSTIN}</GSTREGISTRATIONNUMBER><STATENAME>Tamil Nadu</STATENAME><FINANCIALYEARFROM>20250401</FINANCIALYEARFROM>"
                         "<FINANCIALYEARTO>20260331</FINANCIALYEARTO><BOOKSFROM>20250401</BOOKSFROM></COMPANY></COLLECTION></DATA></BODY></ENVELOPE>").encode(), "text/xml")


def serve(port, handler):
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def api(method, path, body=None, token="", raw=None, ctype="application/json"):
    headers = {"Content-Type": ctype, "X-Device-ID": DEVICE, "X-Device-Fingerprint": DEVICE, "Origin": common.ORIGIN}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = raw if raw is not None else json.dumps(body).encode() if body is not None else None
    try:
        with common.local_opener().open(urllib.request.Request(common.ORIGIN + path, data=data, headers=headers, method=method), timeout=60) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        text = exc.read()
        try:
            return exc.code, json.loads(text or b"{}")
        except ValueError:
            return exc.code, {"raw": text[:200]}


passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    passed, failed = passed + bool(ok), failed + (not ok)
    print(("PASS " if ok else "FAIL ") + name + (f"   {str(detail)[:300]}" if not ok else ""))


def wait(fn, seconds=40):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = fn()
        if value:
            return value
        time.sleep(0.5)
    return None


def backend():
    code = (f"import sys;sys.path[:0]={sys.path[:2]!r};import desktop_common as c;c.HOSTED_BASE='http://127.0.0.1:{HOSTED_PORT}/gstr2tally';"
            f"import desktop_backend as b;sys.exit(b.main(['serve','--data-dir',{str(DATA)!r},'--ui',{str(ROOT / 'stage' / 'ui')!r}]))")
    return subprocess.Popen([sys.executable, "-B", "-c", code], creationflags=common.NO_WINDOW, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def ready():
    return wait(lambda: (common.get_json(common.ORIGIN + "/__desktop/health") or {}).get("ready"), 60)


DEVICE = common.load_config(DATA)["install_id"]
serve(HOSTED_PORT, Hosted)
serve(TALLY_PORT, Tally)   # never 9000: a web Connector on this PC would report the simulated company to the live server
connector_dir = tempfile.mkdtemp(prefix="gstr-e2e-connector-")
process = backend()
agent_code = (f"import sys;sys.path[:0]={sys.path[:2]!r}+[{str(ROOT.parent / 'local-tally-agent')!r}];sys.executable={CONNECTOR!r};import desktop_connector as d;"
              f"d.agent.TALLY_URL='http://127.0.0.1:{TALLY_PORT}';d.agent.main()")
agent = subprocess.Popen([sys.executable, "-B", "-c", agent_code], env={**os.environ, "GSTR_DESKTOP_CONNECTOR_DIR": connector_dir}, creationflags=common.NO_WINDOW)
try:
    check("backend ready on SQL Server", ready())
    health = wait(lambda: (lambda h: h if h and (h.get("tally") or {}).get("serial") and h.get("enrollment") else None)(common.get_json(common.ORIGIN + "/__connector/health")))
    check("Connector reads Tally serial, company and GSTIN", health and health["tally"]["serial"] == SERIAL and health["tally"]["company"] == COMPANY
          and health["tally"]["gstin"] == GSTIN, health)
    api("POST", "/api/nexus/connector/pair/", health["enrollment"])
    detect = wait(lambda: (lambda r: r if r[1].get("detected") else None)(api("GET", "/api/nexus/tally/detect/")))
    check("registration page shows the verified serial", detect and detect[1]["tally_serial"] == SERIAL, detect)

    # Registration without internet: saved, not claimed, sent once.
    form = {"name": "E2E Customer", "email": "e2e@example.com", "contact_number": "9876543210"}
    hosted["up"] = False
    status, body = api("POST", "/api/nexus/register/", form)
    check("offline registration is queued, not claimed", status == 202 and body.get("code") == "registration_queued", (status, body))
    status, body = api("POST", "/api/nexus/login/", {"user_id": SERIAL, "password": "right", "device": {"client_device_id": DEVICE}})
    check("offline sign-in is refused", status == 503, (status, body))
    hosted["up"] = True
    api("POST", "/api/desktop/sync/retry/", {})
    sent = wait(lambda: hosted["registered"] and not api("GET", "/api/desktop/status/")[1]["pending"], 60)
    check("pending registration is sent when internet returns, once", sent and hosted["registered"] == 1, hosted["registered"])

    status, body = api("POST", "/api/nexus/login/", {"user_id": SERIAL, "password": "wrong", "device": {"client_device_id": DEVICE}})
    check("wrong password is refused", status == 401, (status, body))
    status, body = api("POST", "/api/nexus/login/", {"user_id": SERIAL, "password": "right", "device": {"client_device_id": DEVICE}})
    check("online sign-in", status == 200, (status, body))
    token = body["access"]

    # A pairing for the signed-in account (same calls as the Import page).
    health = common.get_json(common.ORIGIN + "/__connector/health")
    status, body = api("POST", "/api/gst-tally/local-agent/pair/", health["enrollment"], token)
    check("Connector pairing accepted", status == 200, (status, body))
    paired = wait(lambda: (lambda r: r[1] if r[1].get("verified") else None)(api("GET", "/api/gst-tally/local-agent/status/", token=token)), 60)
    check("Connector verified: company, GSTIN and serial", paired and paired["company_gstin"] == GSTIN and paired["serial_number"] == SERIAL,
          paired or api("GET", "/api/gst-tally/local-agent/status/", token=token))

    hosted["up"] = False   # ---------------- from here on without internet ----------------
    time.sleep(1)
    import openpyxl
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "B2B"
    rows = [["GSTIN of supplier", "Trade/Legal name", "Invoice number", "Invoice type", "Invoice Date", "Invoice Value", "Place of supply", "Rate(%)", "Taxable Value",
             "Integrated Tax", "Central Tax", "State/UT Tax", "Cess"],
            ["33AABCU9603R1ZJ", "SUPPLIER ONE", "INV-1", "Regular", "10/05/2025", 1180, "Tamil Nadu", 18, 1000, 0, 90, 90, 0],
            ["33AABCU9603R1ZJ", "SUPPLIER ONE", "INV-2", "Regular", "11/05/2025", 2360, "Tamil Nadu", 18, 2000, 0, 180, 180, 0]]
    for row in rows:
        sheet.append(row)
    buffer = io.BytesIO()
    book.save(buffer)
    boundary = "----e2e"
    raw = b""
    for key, value in (("return_type", "GSTR2B"), ("return_period", "052025")):
        raw += f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
    raw += (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="e2e_{int(time.time())}.xlsx"\r\n'
            "Content-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet\r\n\r\n").encode() + buffer.getvalue() + f"\r\n--{boundary}--\r\n".encode()
    status, body = api("POST", "/api/gst-tally/import/", token=token, raw=raw, ctype=f"multipart/form-data; boundary={boundary}")
    check("offline: upload and parse a return", status in (200, 201), (status, body))
    batch = body.get("id") or body.get("batch_id") or (body.get("batch") or {}).get("id")
    if batch:
        status, body = api("GET", f"/api/gst-tally/batches/{batch}/preview/", token=token)
        check("offline: invoice preview", status == 200 and "INV-1" in json.dumps(body), (status, body))
        status, body = api("POST", f"/api/gst-tally/import-batches/{batch}/company/", {"company_gstin": GSTIN}, token)
        check("offline: company resolution", status == 200, (status, body))
        status, body = api("POST", f"/api/gst-tally/import-batches/{batch}/fetch-parties/", {}, token)
        check("offline: GSTIN lookup reports no internet, import stays possible", status == 200 and "Internet connection" in json.dumps(body), (status, body))
        status, body = api("POST", f"/api/gst-tally/import-batches/{batch}/license/pre-import-check/", {}, token)
        check("offline: licence, device, company and serial check passes", status == 200 and body.get("ready"), (status, body))
        status, body = api("GET", f"/api/gst-tally/import-batches/{batch}/tally-vouchers/preview/", token=token)
        check("offline: voucher preview answers", status == 200, (status, body))
    status, body = api("GET", "/api/nexus/session/", token=token)
    check("offline: session valid and marked offline", status == 200 and body.get("offline"), (status, body))

    # Crash, restart without internet: data and session persist.
    process.kill()
    process.wait()
    process = backend()
    check("restart after a crash, still offline", ready())
    status, body = api("GET", "/api/gst-tally/batches/", token=token)
    check("offline restart: session and import history are kept", status == 200 and any(b.get("id") == batch for b in body), (status, body))
    again = wait(lambda: api("GET", "/api/gst-tally/local-agent/status/", token=token)[1].get("verified"), 40)
    check("Connector reconnects by itself with the same pairing", again)

    hosted["up"] = True
    hosted["revoked"] = True
    ended = wait(lambda: api("GET", "/api/nexus/session/", token=token)[0] == 401, 60)
    check("a revoked device is signed out as soon as internet is back", ended)
    check("revoked: import routes are closed", api("GET", "/api/gst-tally/batches/", token=token)[0] == 401)
    check("no duplicate registration", hosted["registered"] == 1)
finally:
    agent.kill()
    process.kill()
print(f"{passed} passed, {failed} failed")
sys.exit(bool(failed))
