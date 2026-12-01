# PyInstaller: GSTR2TallyDesktop.exe (window)
from pathlib import Path
ROOT = Path(SPECPATH).parent
a = Analysis([str(ROOT / "src" / "desktop_launcher.py")], pathex=[str(ROOT / "src")],
             hiddenimports=["win32service", "win32job", "pywintypes", "clr", "webview.platforms.winforms", "webview.platforms.edgechromium"],
             excludes=["tkinter", "django", "pyodbc", "cryptography", "numpy"])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="GSTR2TallyDesktop", console=False, icon=str(ROOT / "assets" / "app.ico"), upx=False,
          version=str(ROOT / "build" / "version_desktop.txt"))
coll = COLLECT(exe, a.binaries, a.datas, name="Desktop", upx=False)
