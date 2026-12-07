# PyInstaller: GSTR2TallyBackend.exe (local API host and Setup helper)
import os
from pathlib import Path
from PyInstaller.utils.hooks import collect_data_files

ROOT = Path(SPECPATH).parent
STAGE = ROOT / "build" / "backend-src"
APPS = ["config", "gst_tally", "subscriptions", "superadmin", "nexus_auth", "nexus_universal", "desktop_app"]
import sys
sys.path.insert(0, str(STAGE))



def modules(package, base=None, skip=("tests", "test_settings", "desktop_test_settings")):
    """Every module of a package, listed from its files: importing Django modules at build time would need a configured project."""
    import importlib.util
    folder = Path(base) / package if base else Path(importlib.util.find_spec(package.split(".")[0]).submodule_search_locations[0]).joinpath(*package.split(".")[1:])
    names = []
    for file in folder.rglob("*.py"):
        parts = [*package.split("."), *file.relative_to(folder).with_suffix("").parts]
        if parts[-1] == "__init__":
            parts.pop()
        if not set(parts) & set(skip) and all(p.replace("_", "a").isalnum() for p in parts) and "__pycache__" not in parts:
            names.append(".".join(parts))
    return names


hidden = []
for app in APPS:
    hidden += modules(app, STAGE)
for package in ("rest_framework", "rest_framework_simplejwt", "corsheaders", "mssql"):
    hidden += modules(package)
OTHER_DB = ("mysql", "oracle", "postgresql", "gis", "postgres")
hidden += modules("django", skip=("tests", "test", *OTHER_DB))
hidden += ["pyodbc", "waitress", "certifi", "tzdata", "openpyxl", "xlrd", "dotenv", "cryptography", "win32timezone", "win32service", "win32serviceutil",
           "servicemanager", "win32security", "pywintypes"]
datas = collect_data_files("rest_framework") + collect_data_files("certifi") + collect_data_files("tzdata")
datas += [(s, d) for s, d in collect_data_files("django") if "locale" not in s.replace("\\", "/").split("/") or "/en" in s.replace("\\", "/")]
datas += collect_data_files("django.contrib.admin", includes=["templates/**"])
for app in APPS:   # templates or other package data, when an app has them
    datas += [(str(p), str(p.parent.relative_to(STAGE))) for p in (STAGE / app).rglob("*") if p.is_file() and p.suffix not in (".py", ".pyc")]

a = Analysis([str(ROOT / "src" / "desktop_backend.py")], pathex=[str(STAGE), str(ROOT / "src")], datas=datas, hiddenimports=sorted(set(hidden)),
             excludes=["tkinter", "pytest", "IPython", "psycopg2", "MySQLdb", "oracledb", "cx_Oracle", "webview", "pythonnet", "clr"], noarchive=False)

# Translation files and browsable admin pages are never used here (API only, English); thousands of small files slow the installation.
import re as _re
_drop = _re.compile(r"(^|/)locale/(?!en/|__init__)[^/]+/|^django/contrib/(admin|admindocs|gis)/(static|templates)/|^rest_framework/static/")
a.datas = [d for d in a.datas if not _drop.search(d[0].replace("\\", "/"))]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="GSTR2TallyBackend", console=False, icon=str(ROOT / "assets" / "app.ico"), upx=False,
          version=str(ROOT / "build" / "version_backend.txt"))
coll = COLLECT(exe, a.binaries, a.datas, name="Backend", upx=False)
