"""Constants and Windows helpers shared by the Desktop backend, launcher and Connector host. No Django import, no secrets."""
import ctypes
import json
import os
import sys
from ctypes import wintypes
from pathlib import Path

APP_NAME = "GSTR2Tally Desktop"
VERSION = "1.0.10"
PORT = 47840                  # local API + UI, 127.0.0.1 only
CONNECTOR_PORT = 47841        # Desktop Connector health (the web Connector keeps its own 47831)
ORIGIN = f"http://127.0.0.1:{PORT}"
CONNECTOR_HEALTH = f"http://127.0.0.1:{CONNECTOR_PORT}/health"
HOSTED_BASE = "https://saiinfosysmdu.in/gstr2tally"   # existing hosted API; public address, not a secret
SERVICE_NAME = "GSTR2TallyDesktopBackend"
SERVICE_ACCOUNT = rf"NT SERVICE\{SERVICE_NAME}"
DB_NAME = "GSTR2TallyDesktop"
DEDICATED_INSTANCE = "GSTR2TALLY"
NO_WINDOW = 0x08000000


def install_dir():
    """Folder of the installed application (parent of Backend, Desktop, Connector and ui)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent.parent
    return Path(__file__).resolve().parent.parent / "stage"


def default_data_dir():
    return Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "GSTR2TallyDesktop"


def user_dir():
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "GSTR2TallyDesktop"


# --- DPAPI -----------------------------------------------------------------------------------------------------------------------
class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def _crypt(data, decrypt):
    crypt32, kernel32 = ctypes.WinDLL("crypt32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)
    buffer = ctypes.create_string_buffer(data, len(data))
    source, output = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))), _Blob()
    method = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
    method.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    method.restype = wintypes.BOOL
    # UI_FORBIDDEN | LOCAL_MACHINE: written by Setup (administrator), read by the service account; the file ACL limits who can read it.
    if not method(ctypes.byref(source), None, None, None, None, 0x1 | 0x4, ctypes.byref(output)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree(ctypes.cast(output.data, ctypes.c_void_p))


def protect(data):
    return _crypt(data, False)


def unprotect(data):
    return _crypt(data, True)


# --- configuration -------------------------------------------------------------------------------------------------------------
def config_path(data_dir):
    return Path(data_dir) / "config" / "desktop.json"


def secrets_path(data_dir):
    return Path(data_dir) / "config" / "secrets.dat"


def write_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open("wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temp, path)


def load_config(data_dir):
    return json.loads(config_path(data_dir).read_text(encoding="utf-8"))


def save_config(data_dir, config):
    write_atomic(config_path(data_dir), json.dumps(config, indent=2).encode("utf-8"))


def load_secrets(data_dir):
    return json.loads(unprotect(secrets_path(data_dir).read_bytes()))


def save_secrets(data_dir, values):
    write_atomic(secrets_path(data_dir), protect(json.dumps(values).encode("utf-8")))


def apply_environment(data_dir):
    """Environment read by config.desktop_settings. Raises when the installation is incomplete; there is no default key."""
    config, secret = load_config(data_dir), load_secrets(data_dir)
    for folder in ("cache", "logs"):
        (Path(data_dir) / folder).mkdir(parents=True, exist_ok=True)
    os.environ.update({
        "DJANGO_SETTINGS_MODULE": "config.desktop_settings", "DJANGO_SECRET_KEY": secret["django_secret_key"],
        "GSTR_DESKTOP_DATA_DIR": str(data_dir), "GSTR_DESKTOP_INSTALL_ID": config["install_id"], "GSTR_DESKTOP_PORT": str(PORT),
        "GSTR_DESKTOP_VERSION": VERSION, "GSTR_DESKTOP_HOSTED_BASE": HOSTED_BASE, "GSTR_DESKTOP_DB_NAME": config["database"],
        "GSTR_DESKTOP_DB_SERVER": config["server"], "GSTR_DESKTOP_DB_DRIVER": config["driver"],
    })
    return config


def local_opener():
    """urllib opener that never sends loopback traffic to a configured proxy."""
    import urllib.request
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def get_json(url, timeout=2, headers=None):
    import urllib.error
    import urllib.request
    try:
        with local_opener().open(urllib.request.Request(url, headers=headers or {}), timeout=timeout) as response:
            return json.loads(response.read(65536).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read(65536).decode("utf-8"))
        except ValueError:
            return None
    except (OSError, ValueError):
        return None
