# PyInstaller: GSTR2TallyDesktopConnector.exe (the existing Connector, unmodified, with the Desktop instance settings)
from pathlib import Path
ROOT = Path(SPECPATH).parent
REPO = ROOT.parent
a = Analysis([str(ROOT / "src" / "desktop_connector.py")], pathex=[str(ROOT / "src"), str(REPO / "local-tally-agent"), str(REPO / "backend")],
             excludes=["tkinter", "django", "pyodbc", "webview"])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="GSTR2TallyDesktopConnector", console=False, icon=str(ROOT / "assets" / "app.ico"), upx=False,
          version=str(ROOT / "build" / "version_connector.txt"))
coll = COLLECT(exe, a.binaries, a.datas, name="Connector", upx=False)
