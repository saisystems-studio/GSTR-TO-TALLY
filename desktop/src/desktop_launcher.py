"""GSTR2Tally Desktop window. Starts (or reuses) the local backend service and the Desktop Connector, then shows the local UI.

No business logic, no secrets, no administrator rights. The window uses the WebView2 runtime of Windows, as the existing desktop
shell does; when it is absent, Edge/Chrome in application mode (or the default browser) shows the same local page."""
import ctypes
import html
import logging
import os
import subprocess
import sys
import threading
import time
import winreg
from ctypes import wintypes
from logging.handlers import RotatingFileHandler
from pathlib import Path

if sys.stdout is None or getattr(sys, "frozen", False):
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

import desktop_common as common

log = logging.getLogger("launcher")
TITLE = common.APP_NAME
URL = common.ORIGIN + "/"
START_TIMEOUT = 150
WINDOW_READY_TIMEOUT = 30     # WebView2 initialisation
PAGE_LOAD_TIMEOUT = 20
OPEN_ATTEMPTS = 3

PAGE = """<!doctype html><meta charset="utf-8"><style>body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;background:#f3f8fd;
font-family:Segoe UI,sans-serif;color:#0d3177}.c{text-align:center;max-width:540px;padding:32px}h1{margin:0 0 8px;font-size:26px}p{color:#46607f;line-height:1.5}
.s{width:42px;height:42px;margin:18px auto;border:4px solid #cfe3f6;border-top-color:#0868d1;border-radius:50%;animation:s 1s linear infinite}
@keyframes s{to{transform:rotate(360deg)}}button{padding:10px 22px;border:0;border-radius:9px;background:#0d3177;color:#fff;font-weight:700;cursor:pointer}</style>
<div class="c"><h1>__T__</h1>__S__<p>__P__</p>__B__</div>"""


def screen(title, text, spinner=False, retry=False):
    return (PAGE.replace("__T__", html.escape(title)).replace("__P__", html.escape(text)).replace("__S__", '<div class="s"></div>' if spinner else "")
            .replace("__B__", '<button onclick="pywebview.api.retry()">Retry</button>' if retry else ""))


# --- single instance ----------------------------------------------------------------------------------------------------------
def acquire_single_instance():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes, kernel.CreateMutexW.restype = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR], wintypes.HANDLE
    handle = kernel.CreateMutexW(None, False, "Local\\GSTR2TallyDesktopLauncher")
    return handle if handle and ctypes.get_last_error() != 183 else None


def focus_existing():
    user = ctypes.windll.user32
    user.FindWindowW.restype = wintypes.HWND
    window = user.FindWindowW(None, TITLE)
    if window:
        user.ShowWindow(window, 9)
        user.SetForegroundWindow(window)


def other_launchers():
    """True when another Windows user's launcher uses the same service (fast user switching)."""
    try:
        output = subprocess.run(["tasklist.exe", "/FI", f"IMAGENAME eq {Path(sys.executable).name}", "/FO", "CSV", "/NH"], capture_output=True,
                                creationflags=common.NO_WINDOW, timeout=15).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return True
    return sum(f'"{os.getpid()}"' not in line and line.startswith('"') for line in output.splitlines()) > 0


# --- backend service -------------------------------------------------------------------------------------------------------------
def backend_health():
    body = common.get_json(common.ORIGIN + "/__desktop/health", timeout=0.4)   # Windows needs 2 s to refuse a closed loopback port
    return body if body and body.get("app") == "GSTR2TallyDesktopBackend" else None


def open_service(access):
    import win32service
    scm = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
    return win32service.OpenService(scm, common.SERVICE_NAME, access)


def start_backend():
    """'' or an understandable problem. The signed-in user may start this one service (set by Setup); no administrator prompt."""
    import pywintypes
    import win32service
    try:
        handle = open_service(win32service.SERVICE_START | win32service.SERVICE_QUERY_STATUS)
    except pywintypes.error as exc:
        log.error("Service cannot be opened (%s).", exc.winerror)
        return "GSTR2Tally is not completely installed. Run GSTR2Tally Setup again."
    try:
        for _ in range(60):   # a stop that is still in progress finishes first
            state = win32service.QueryServiceStatus(handle)[1]
            if state != win32service.SERVICE_STOP_PENDING:
                break
            time.sleep(1)
        if state == win32service.SERVICE_STOPPED:
            win32service.StartService(handle, None)
    except pywintypes.error as exc:
        if exc.winerror != 1056:   # already running
            log.error("Service could not be started (%s).", exc.winerror)
            return "The GSTR2Tally service could not be started. Restart Windows, or run GSTR2Tally Setup again."
    finally:
        win32service.CloseServiceHandle(handle)
    return ""


def start_early():
    try:
        start_backend()
    except Exception:   # noqa: BLE001 - the window reports the problem
        log.exception("Early start failed.")


def wait_backend(show):
    deadline, shown = time.monotonic() + START_TIMEOUT, ""
    while time.monotonic() < deadline:
        health = backend_health()
        if health and health["ready"]:
            return ""
        message = (health or {}).get("error") or "Starting the local service."
        if message != shown:
            shown = message
            show(message)
        if "Setup again" in message:
            return message
        time.sleep(0.1)
    return f"GSTR2Tally did not start in time. {shown}"


def stop_backend():
    import pywintypes
    import win32service
    try:
        handle = open_service(win32service.SERVICE_STOP | win32service.SERVICE_QUERY_STATUS)
        if win32service.QueryServiceStatus(handle)[1] == win32service.SERVICE_RUNNING:
            win32service.ControlService(handle, win32service.SERVICE_CONTROL_STOP)
        deadline = time.monotonic() + 115
        while time.monotonic() < deadline and win32service.QueryServiceStatus(handle)[1] != win32service.SERVICE_STOPPED:
            time.sleep(0.5)
    except pywintypes.error as exc:
        log.warning("Service could not be stopped (%s).", exc.winerror)


def active_jobs():
    return int((common.get_json(common.ORIGIN + "/__desktop/activity", timeout=3) or {}).get("active_jobs") or 0)


# --- Connector --------------------------------------------------------------------------------------------------------------------
def connector_health():
    body = common.get_json(common.CONNECTOR_HEALTH, timeout=1)
    return body if body and body.get("app") == "GSTR2TallyConnector" and ((body.get("server") or {}).get("origin") == common.ORIGIN) else None


class ConnectorSupervisor(threading.Thread):
    """Reuses a running Desktop Connector; otherwise starts the bundled one and restarts it if it ends. Never touches the web Connector."""

    def __init__(self):
        super().__init__(daemon=True, name="connector")
        self.exe = common.install_dir() / "Connector" / "GSTR2TallyDesktopConnector.exe"
        self.process, self.stopped, self.job = None, threading.Event(), self._job()

    @staticmethod
    def _job():
        """Windows ends the Connector with this launcher, even after a crash."""
        import win32job
        job = win32job.CreateJobObject(None, "")
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] = win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
        return job

    def start_process(self):
        import pywintypes
        import win32job
        self.process = subprocess.Popen([str(self.exe)], cwd=str(self.exe.parent), creationflags=common.NO_WINDOW, close_fds=True,
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            win32job.AssignProcessToJobObject(self.job, int(self.process._handle))
        except pywintypes.error as exc:
            log.warning("Connector is not bound to the window (%s).", exc.winerror)

    def run(self):
        misses = 0
        while not self.stopped.is_set():
            try:
                if connector_health():
                    misses = 0
                elif self.process is None or self.process.poll() is not None:
                    if not self.exe.is_file():
                        log.error("Connector is missing.")
                        return
                    self.start_process()
                    log.info("Connector started.")
                    misses = 0
                else:
                    misses += 1
                    if misses == 12:   # alive but silent for a minute
                        log.warning("Connector does not answer; restarting it.")
                        self.process.kill()
            except OSError as exc:
                log.warning("Connector could not be started (%s).", exc)
            self.stopped.wait(5)

    def stop(self):
        self.stopped.set()
        if self.process and self.process.poll() is None:
            self.process.terminate()


# --- window -----------------------------------------------------------------------------------------------------------------------
def webview2_present():
    key = r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    for root, view in ((winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY), (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY), (winreg.HKEY_CURRENT_USER, 0)):
        try:
            with winreg.OpenKey(root, key, 0, winreg.KEY_READ | view) as handle:
                if winreg.QueryValueEx(handle, "pv")[0] not in ("", "0.0.0.0"):
                    return True
        except OSError:
            continue
    return False


def browser_exe():
    for name in ("msedge.exe", "chrome.exe"):
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                path = winreg.QueryValue(root, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}")
            except OSError:
                continue
            if path and Path(path).is_file():
                return path
    return ""


def message(text, style=0x40):
    return ctypes.windll.user32.MessageBoxW(None, text, TITLE, style)


def run_browser(supervisor):
    """Without WebView2: the same local page in the installed browser."""
    problem = start_backend() or wait_backend(lambda _m: None)
    if problem:
        message(problem, 0x10)
        return
    if not supervisor.is_alive():
        supervisor.start()
    exe = browser_exe()
    if exe:
        subprocess.Popen([exe, f"--app={URL}", f"--user-data-dir={common.user_dir() / 'browser'}", "--no-first-run", "--no-default-browser-check"]).wait()
    else:
        import webbrowser
        webbrowser.open(URL)
        message("GSTR2Tally is open in your browser.\n\nKeep this message open while you work. Click OK to close GSTR2Tally.")
    while active_jobs() and message("An import to Tally is still running. Close GSTR2Tally now?\n\nThe import pauses safely and can be resumed.", 0x34) == 7:
        time.sleep(5)


class Api:
    def __init__(self, window_shell):
        self._shell = window_shell

    def retry(self):
        threading.Thread(target=self._shell.boot, daemon=True).start()


class Shell:
    def __init__(self, supervisor):
        self.supervisor, self.window = supervisor, None

    def boot(self):
        # The window library calls this once the window is shown, which can be before WebView2 has finished initialising.
        # When WebView2 becomes ready it loads the window's initial page again; a navigation made before that point is lost
        # and the window stays on "Starting GSTR2Tally" forever (seen when the service is already running: start is instant).
        if not self.window.events.loaded.wait(WINDOW_READY_TIMEOUT):
            log.warning("The window did not report its first page within %d s; continuing.", WINDOW_READY_TIMEOUT)
        self.window.load_html(screen("Starting GSTR2Tally", "Please wait.", spinner=True))
        try:
            problem = start_backend() or wait_backend(lambda text: self.window.load_html(screen("Starting GSTR2Tally", text, spinner=True)))
        except Exception as exc:   # noqa: BLE001
            log.exception("Start failed.")
            problem = f"GSTR2Tally could not start ({type(exc).__name__})."
        if problem:
            self.window.load_html(screen("GSTR2Tally could not start", problem, retry=True))
            return
        if not self.supervisor.is_alive():
            self.supervisor.start()
        self.open_app()

    def open_app(self):
        """Opens the application page and confirms the window really shows it; never leaves the start screen up silently."""
        for attempt in range(1, OPEN_ATTEMPTS + 1):
            self.window.events.loaded.clear()
            self.window.load_url(URL)
            if self.window.events.loaded.wait(PAGE_LOAD_TIMEOUT) and str(self.window.get_current_url() or "").startswith(common.ORIGIN):
                log.info("Application opened.")
                return
            log.warning("The application page did not open (attempt %d of %d).", attempt, OPEN_ATTEMPTS)
        self.window.load_html(screen("GSTR2Tally could not open", "The application page did not open. Click Retry; if it happens again, "
                                     "restart Windows.", retry=True))

    def closing(self):
        jobs = active_jobs()
        # A native box on the window thread (the window library's own dialog would wait for this same thread).
        if jobs and message("An import to Tally is still running. Close GSTR2Tally now?\n\n"
                            "The import pauses safely after the vouchers being sent, and can be resumed.", 0x34) == 7:
            return False
        return True


def run_window(supervisor):
    import webview
    webview.settings["ALLOW_DOWNLOADS"] = True
    webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
    shell = Shell(supervisor)
    shell.window = webview.create_window(TITLE, html=screen("Starting GSTR2Tally", "Please wait.", spinner=True), js_api=Api(shell),
                                         width=1366, height=820, min_size=(1024, 640), resizable=True, text_select=True)
    shell.window.events.closing += shell.closing
    webview.start(shell.boot, private_mode=False, storage_path=str(common.user_dir() / "webview"), gui="edgechromium", debug=False)


def main():
    common.user_dir().mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(common.user_dir() / "launcher.log", maxBytes=512 * 1024, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    if acquire_single_instance() is None:   # also the page's "Start Connector" link: the running window supervises the Connector
        focus_existing()
        return 0
    supervisor = ConnectorSupervisor()
    threading.Thread(target=start_early, daemon=True).start()   # the service starts while the window is being created
    try:
        if webview2_present() and "--browser" not in sys.argv:
            try:
                run_window(supervisor)
            except Exception:   # noqa: BLE001
                log.exception("The window could not be created; using the browser.")
                run_browser(supervisor)
        else:
            run_browser(supervisor)
    finally:
        try:
            if not other_launchers():
                stop_backend()   # the Connector still answers while the voucher batch in flight is completed
        finally:
            supervisor.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
