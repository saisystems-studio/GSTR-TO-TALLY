"""Local-backend instance of the existing Connector (tally_local_agent.py, unmodified), for the web app run from source.

The same approach as the Desktop edition (desktop/src/desktop_connector.py): a Connector reports to exactly one backend, so the
installed Connector keeps reporting to the live server (https://saiinfosysmdu.in) and this second instance of the same program
reports only to the local backend (http://127.0.0.1:8000). It has its own data folder, loopback port and single-instance name,
so neither can read or take over the other's pairing. Both read the same TallyPrime on this PC.

Started automatically by the Vite dev server (frontend/vite.config.js); can also be run by hand:
    backend\\.venv\\Scripts\\python.exe local-tally-agent\\dev_connector.py
"""
import os
import sys
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

BACKEND = os.environ.get("GSTR_DEV_BACKEND", "http://127.0.0.1:8000").rstrip("/")
WEB = os.environ.get("GSTR_DEV_WEB_URL", "http://127.0.0.1:5173/")
PORT = int(os.environ.get("GSTR_DEV_CONNECTOR_PORT", "47835"))
if urlsplit(BACKEND).hostname not in ("127.0.0.1", "localhost") or urlsplit(BACKEND).scheme != "http":
    sys.exit("The local Connector reports only to a loopback backend (http://127.0.0.1:...).")

os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"   # loopback only; never through a proxy
os.environ["GSTR_CONNECTOR_DEV_ORIGIN"] = BACKEND
os.environ["GSTR_CONNECTOR_DEV_WEB_URL"] = WEB
sys.path.insert(0, str(Path(__file__).resolve().parent))

import tally_local_agent as agent  # noqa: E402

agent.APP_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "GSTR2TallyDevConnector"
agent.CONFIG_PATH = agent.APP_DIR / "credentials.dat"
agent.HEALTH_PORT = PORT
agent.single_instance = partial(agent.single_instance, "Local\\GSTR2TallyDevConnector")

_api = agent.api


def _local_api(origin, path, payload=None, token=""):
    if origin.rstrip("/") != BACKEND:
        raise ValueError("The local Connector reports only to the local GSTR2Tally backend.")
    return _api(origin, path, payload, token)


agent.api = _local_api


if __name__ == "__main__":
    sys.exit(agent.main())
