"""Desktop instance of the existing Connector (local-tally-agent/tally_local_agent.py, unmodified).

The web Connector of the same PC reports to the hosted server and may hold a pairing there. A Connector reports to exactly one
backend, so the Desktop edition runs the same program with its own data folder, loopback port and single-instance name, and its
own release.json (http://127.0.0.1:47840). Neither can take over the other's pairing."""
import os
import sys
from functools import partial
from pathlib import Path

os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost"   # loopback only; never through a proxy
os.environ.pop("GSTR_CONNECTOR_DEV_ORIGIN", None)

import desktop_common as common  # noqa: E402
import tally_local_agent as agent  # noqa: E402

agent.APP_DIR = Path(os.environ.get("GSTR_DESKTOP_CONNECTOR_DIR") or Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "GSTR2TallyDesktopConnector")
agent.CONFIG_PATH = agent.APP_DIR / "credentials.dat"
agent.HEALTH_PORT = common.CONNECTOR_PORT
agent.LOCAL_DEV_ORIGINS = frozenset()
agent.single_instance = partial(agent.single_instance, "Local\\GSTR2TallyDesktopConnector")

_api = agent.api


def _local_api(origin, path, payload=None, token=""):
    if origin != common.ORIGIN:
        raise ValueError("The Desktop Connector reports only to the local GSTR2Tally backend.")
    return _api(origin, path, payload, token)


agent.api = _local_api


if __name__ == "__main__":
    sys.exit(agent.main())
