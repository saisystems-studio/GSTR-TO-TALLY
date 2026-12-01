"""Checks that the hosted backend, frontend and Connector installer belong together. Read-only.
Usage: python3 deploy/verify_live.py [https://host/gstr2tally] [sha256-of-installer]"""
import hashlib
import re
import sys
import urllib.error
import urllib.request

BASE = (sys.argv[1] if len(sys.argv) > 1 else "https://saiinfosysmdu.in/gstr2tally").rstrip("/")


def get(path, method="GET"):
    request = urllib.request.Request(BASE + path, method=method, data=b"{}" if method == "POST" else None, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=60) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as exc:
        return exc.code, b""


page = get("/")[1].decode()
script = re.search(r"assets/index[^\"]+\.js", page)
js = get("/" + script.group(0))[1].decode("utf-8", "replace") if script else ""
installer = hashlib.sha256(get("/downloads/GSTR2TallyConnectorSetup.exe")[1]).hexdigest()
checks = {
    "backend: account relink": get("/api/gst-tally/local-agent/relink/", "POST")[0] == 401,
    "backend: registration presence": get("/api/nexus/connector/presence/", "POST")[0] == 400,
    "frontend: relink": "local-agent/relink" in js,
    "frontend: registration presence": "connector/presence" in js,
    "frontend: browser permission help": "local-network-access" in js,
    "installer: " + installer: len(sys.argv) < 3 or installer == sys.argv[2].lower(),
}
for name, ok in checks.items():
    print("OK  " if ok else "FAIL", name)
sys.exit(0 if all(checks.values()) else 1)
