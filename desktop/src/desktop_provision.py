"""Setup work that needs administrator rights: ODBC driver, SQL Server Express, service, database, migrations, verification.

Runs hidden from the installer. Every step is repeatable, so an interrupted installation continues when Setup is run again. An
existing database is never overwritten: it is backed up before its schema is updated."""
import ctypes
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
import uuid
import winreg
from pathlib import Path

import desktop_common as common

log = logging.getLogger("provision")
REBOOT_CODES = (3010, 1641)
DRIVERS = ("ODBC Driver 18 for SQL Server", "ODBC Driver 17 for SQL Server")
MIN_SQL_MAJOR = 13   # SQL Server 2016
SQL_KEY = r"SOFTWARE\Microsoft\Microsoft SQL Server"


class ProvisionError(Exception):
    """`message` is shown to the customer; details are in the installation log."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class PrerequisitesNeeded(Exception):
    """A Microsoft component is missing and its installer is not unpacked yet; Setup unpacks them and runs this again."""


def run(args, timeout=3600):
    log.info("Running: %s", subprocess.list2cmdline(args))
    result = subprocess.run(args, capture_output=True, timeout=timeout, creationflags=common.NO_WINDOW, stdin=subprocess.DEVNULL)
    text = (result.stdout + result.stderr).decode("utf-8", "replace").strip()
    log.info("Exit code %d %s", result.returncode, text[-1500:])
    return result.returncode, text


def is_admin():
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def reg_values(path):
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
            return {name: value for name, value, _ in (winreg.EnumValue(key, i) for i in range(winreg.QueryInfoKey(key)[1]))}
    except OSError:
        return {}


# --- ODBC driver -----------------------------------------------------------------------------------------------------------------
def installed_driver():
    present = reg_values(r"SOFTWARE\ODBC\ODBCINST.INI\ODBC Drivers")
    return next((d for d in DRIVERS if present.get(d) == "Installed"), "")


def ensure_driver(prereq):
    driver = installed_driver()
    if driver:
        log.info("Reusing %s.", driver)
        return driver, False
    reboot = False
    redist, msi = prereq / "vc_redist.x64.exe", prereq / "msodbcsql.msi"
    if not msi.is_file():
        raise PrerequisitesNeeded("ODBC driver")
    if redist.is_file():
        code, _ = run([str(redist), "/install", "/quiet", "/norestart"])
        reboot |= code in REBOOT_CODES
        if code not in (0, 1638, *REBOOT_CODES):
            raise ProvisionError("vc_redist", f"A Microsoft component could not be installed (code {code}).")
    msi_log = common.default_data_dir() / "logs" / "odbc-install.log"
    code, _ = run(["msiexec.exe", "/i", str(msi), "/qn", "/norestart", "/L*v", str(msi_log), "IACCEPTMSODBCSQLLICENSETERMS=YES"])
    reboot |= code in REBOOT_CODES
    driver = installed_driver()
    if not driver:
        raise ProvisionError("odbc_failed", f"The Microsoft database driver could not be installed (code {code}).")
    return driver, reboot


# --- SQL Server -------------------------------------------------------------------------------------------------------------------
def instances():
    """{instance: (service, server name)} of the SQL Server instances on this PC."""
    found = {}
    for name in reg_values(SQL_KEY + r"\Instance Names\SQL"):
        default = name.upper() == "MSSQLSERVER"
        found[name.upper()] = ("MSSQLSERVER" if default else f"MSSQL${name}", "." if default else rf".\{name}")
    return found


def service_info(name):
    """(state, start type) or (None, None)."""
    import pywintypes
    import win32service
    try:
        scm = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
        handle = win32service.OpenService(scm, name, win32service.SERVICE_QUERY_STATUS | win32service.SERVICE_QUERY_CONFIG)
    except pywintypes.error:
        return None, None
    try:
        return win32service.QueryServiceStatus(handle)[1], win32service.QueryServiceConfig(handle)[1]
    finally:
        win32service.CloseServiceHandle(handle)


def start_service(name, timeout=120):
    import win32service
    state, start_type = service_info(name)
    if state is None or start_type == win32service.SERVICE_DISABLED:
        return False
    if state != win32service.SERVICE_RUNNING:
        run(["sc.exe", "start", name])
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if service_info(name)[0] == win32service.SERVICE_RUNNING:
            return True
        time.sleep(1)
    return False


def connect(server, driver, database="master", timeout=10):
    import pyodbc
    connection = pyodbc.connect(f"DRIVER={{{driver}}};SERVER={server};DATABASE={database};Trusted_Connection=yes;TrustServerCertificate=yes",
                                timeout=timeout, autocommit=True)
    return connection


def usable(name, driver, dedicated):
    """An instance is reused only when it is a running Express engine of a supported version and this administrator manages it."""
    import pyodbc
    service, server = instances()[name]
    if service_info(service)[0] is None or not start_service(service, 60 if dedicated else 20):
        log.info("Instance %s is not running.", name)
        return ""
    for attempt in range(20 if dedicated else 3):
        try:
            with connect(server, driver) as db:
                version, engine, sysadmin = db.cursor().execute(
                    "SELECT CAST(SERVERPROPERTY('ProductVersion') AS nvarchar(40)), CAST(SERVERPROPERTY('EngineEdition') AS int), "
                    "IS_SRVROLEMEMBER('sysadmin')").fetchone()
            break
        except pyodbc.Error as exc:
            log.info("Instance %s did not accept the connection (%s).", name, exc.args[0] if exc.args else "")
            if not dedicated and attempt == 2:
                return ""
            time.sleep(3)
    else:
        return ""
    log.info("Instance %s: version %s, engine edition %s, sysadmin %s.", name, version, engine, sysadmin)
    if int(version.split(".")[0]) < MIN_SQL_MAJOR or engine != 4 or sysadmin != 1:
        return ""
    return server


def pick_instance(driver, configured=""):
    """The instance configured earlier, else the dedicated one, else another usable Express instance. '' when there is none."""
    found = instances()
    if configured:
        name = configured.rsplit("\\", 1)[-1].upper() if "\\" in configured else "MSSQLSERVER"
        if name not in found:
            raise ProvisionError("sql_instance_gone", "The SQL Server instance that holds your GSTR2Tally data is no longer installed.")
        if not usable(name, driver, True):
            raise ProvisionError("sql_instance_unavailable", "The SQL Server instance that holds your GSTR2Tally data cannot be opened by this administrator.")
        return name
    for name in sorted(found, key=lambda n: (n != common.DEDICATED_INSTANCE, n != "SQLEXPRESS", n)):
        if usable(name, driver, name == common.DEDICATED_INSTANCE):
            return name
    return ""


def summary_reason():
    logs = sorted(Path(os.environ["ProgramFiles"]).glob(r"Microsoft SQL Server\*\Setup Bootstrap\Log\Summary.txt"), key=lambda p: p.stat().st_mtime)
    if not logs:
        return ""
    shutil.copy2(logs[-1], common.default_data_dir() / "logs" / "sql-setup-summary.txt")
    text = logs[-1].read_text(encoding="utf-16" if logs[-1].read_bytes()[:2] == b"\xff\xfe" else "utf-8", errors="replace")
    return " | ".join(line.strip() for line in text.splitlines() if re.search(r"Exit message|Exit code \(Decimal\)|Error description", line))[:600]


def install_sql(prereq, work):
    media_exe = prereq / "SQLEXPR_x64_ENU.exe"
    if not media_exe.is_file():
        raise PrerequisitesNeeded("SQL Server Express")
    if shutil.disk_usage(os.environ["SystemDrive"] + "\\").free < 6 * 1024 ** 3:
        raise ProvisionError("disk_space", "SQL Server Express needs 6 GB of free space on the Windows drive. Free some space and run Setup again.")
    media = work / "sqlmedia"
    shutil.rmtree(media, ignore_errors=True)
    code, _ = run([str(media_exe), "/q", f"/x:{media}"])
    setup = media / "setup.exe"
    if code or not setup.is_file():
        raise ProvisionError("sql_unpack", f"SQL Server Express could not be unpacked (code {code}). Check the free disk space and the antivirus program.")
    try:
        # Windows authentication only, no TCP listener, engine only, automatic start. The SID form works on every Windows language.
        import win32security
        admins = win32security.LookupAccountSid(None, win32security.ConvertStringSidToSid("S-1-5-32-544"))
        code, _ = run([str(setup), "/Q", "/IACCEPTSQLSERVERLICENSETERMS", "/ACTION=Install", "/FEATURES=SQLENGINE",
                       f"/INSTANCENAME={common.DEDICATED_INSTANCE}", f"/SQLSYSADMINACCOUNTS={admins[1]}\\{admins[0]}", "/SQLSVCSTARTUPTYPE=Automatic",
                       "/TCPENABLED=0", "/UPDATEENABLED=0", "/SQMREPORTING=0", "/ERRORREPORTING=0"])
    finally:
        shutil.rmtree(media, ignore_errors=True)
    if code in REBOOT_CODES:
        return True
    if code:
        reason = summary_reason()
        log.error("SQL Server Setup: %s", reason)
        if "reboot" in reason.lower() or "restart" in reason.lower():
            raise ProvisionError("sql_restart", "Windows must be restarted before SQL Server Express can be installed. Restart the PC and run Setup again.")
        raise ProvisionError("sql_failed", f"SQL Server Express could not be installed (code {code & 0xFFFFFFFF:#x}).")
    return False


def ensure_sql(prereq, work, driver, configured):
    name, reboot = pick_instance(driver, configured), False
    if not name:
        log.info("No usable SQL Server instance; installing Express as %s.", common.DEDICATED_INSTANCE)
        reboot = install_sql(prereq, work)
        name = common.DEDICATED_INSTANCE
        if name not in instances() or not usable(name, driver, True):
            raise ProvisionError("sql_restart" if reboot else "sql_unavailable", "Restart Windows and run GSTR2Tally Setup again to finish the installation."
                                 if reboot else "SQL Server Express was installed but does not answer.")
    service, server = instances()[name]
    if name == common.DEDICATED_INSTANCE:
        run(["sc.exe", "config", service, "start=", "auto"])
    return server, service, reboot


# --- service ------------------------------------------------------------------------------------------------------------------------
def set_acl(path, grants):
    """Replaces inherited permissions: SYSTEM and Administrators full control, plus the given SID/account grants."""
    args = ["icacls.exe", str(path), "/inheritance:r", "/grant:r", "*S-1-5-18:(OI)(CI)F", "/grant:r", "*S-1-5-32-544:(OI)(CI)F"]
    for who, rights in grants:
        args += ["/grant:r", f"{who}:(OI)(CI){rights}"]
    code, text = run(args)
    if code:
        raise ProvisionError("acl", "The data folder could not be protected.")


def service_sddl():
    """Default permissions plus start/stop/status for the signed-in user, so the desktop shortcut never asks for administrator rights."""
    return ("D:(A;;CCLCSWRPWPDTLOCRRC;;;SY)(A;;CCDCLCSWRPWPDTLOCRSDRCWDWO;;;BA)(A;;CCLCSWLOCRRC;;;SU)(A;;CCLCSWRPWPLOCRRC;;;IU)")


def ensure_service(exe, sql_service):
    import pywintypes
    import win32service
    path = f'"{exe}" service'
    scm = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_ALL_ACCESS)
    try:
        values = (win32service.SERVICE_WIN32_OWN_PROCESS, win32service.SERVICE_DEMAND_START, win32service.SERVICE_ERROR_NORMAL, path, None, 0, None,
                  common.SERVICE_ACCOUNT, None)
        try:
            handle = win32service.OpenService(scm, common.SERVICE_NAME, win32service.SERVICE_ALL_ACCESS)
            win32service.ChangeServiceConfig(handle, *values, "GSTR2Tally Desktop Backend")
        except pywintypes.error as exc:
            if exc.winerror != 1060:
                raise
            handle = win32service.CreateService(scm, common.SERVICE_NAME, "GSTR2Tally Desktop Backend", win32service.SERVICE_ALL_ACCESS, *values)
        win32service.ChangeServiceConfig2(handle, win32service.SERVICE_CONFIG_DESCRIPTION, "Local API and data access of GSTR2Tally Desktop (this computer only).")
        win32service.ChangeServiceConfig2(handle, win32service.SERVICE_CONFIG_FAILURE_ACTIONS, {
            "ResetPeriod": 3600, "RebootMsg": "", "Command": "", "Actions": [(win32service.SC_ACTION_RESTART, 3000)] * 3})
        win32service.CloseServiceHandle(handle)
    finally:
        win32service.CloseServiceHandle(scm)
    code, _ = run(["sc.exe", "sdset", common.SERVICE_NAME, service_sddl()])
    if code:
        raise ProvisionError("service_acl", "The GSTR2Tally service could not be configured.")


def stop_own_service(timeout=130):
    import win32service
    state, _ = service_info(common.SERVICE_NAME)
    if state is None or state == win32service.SERVICE_STOPPED:
        return
    run(["sc.exe", "stop", common.SERVICE_NAME])
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and service_info(common.SERVICE_NAME)[0] != win32service.SERVICE_STOPPED:
        time.sleep(1)


# --- database -----------------------------------------------------------------------------------------------------------------------
def quote(name):
    return "[" + name.replace("]", "]]") + "]"


def backup_database(server, driver, database, label):
    """Full copy-only backup into the instance's own backup folder; returns the file name on the server."""
    with connect(server, driver, timeout=30) as db:
        cursor = db.cursor()
        folder = cursor.execute("SELECT CAST(SERVERPROPERTY('InstanceDefaultBackupPath') AS nvarchar(260))").fetchone()[0]
        target = str(Path(folder) / f"{database}_{label}.bak")
        cursor.execute(f"BACKUP DATABASE {quote(database)} TO DISK = ? WITH COPY_ONLY, INIT, CHECKSUM", target)
        while cursor.nextset():
            pass
    log.info("Database backup: %s", target)
    return target


def restore_database(server, driver, database, path):
    """Explicit administrator action (recovery). The present database is backed up first, then replaced."""
    before = backup_database(server, driver, database, "before-restore-" + time.strftime("%Y%m%d-%H%M%S"))
    with connect(server, driver, timeout=30) as db:
        cursor = db.cursor()
        cursor.execute("RESTORE VERIFYONLY FROM DISK = ? WITH CHECKSUM", path)
        while cursor.nextset():
            pass
        cursor.execute(f"ALTER DATABASE {quote(database)} SET SINGLE_USER WITH ROLLBACK IMMEDIATE")
        try:
            cursor.execute(f"RESTORE DATABASE {quote(database)} FROM DISK = ? WITH REPLACE", path)
            while cursor.nextset():
                pass
        finally:
            cursor.execute(f"ALTER DATABASE {quote(database)} SET MULTI_USER")
    return before


OWNER_MARK = "GSTR2TallyDesktop"


def ensure_database(server, driver, database):
    """Creates the database only when it does not exist. A database not created by this Setup is refused, never touched."""
    with connect(server, driver, timeout=30) as db:
        cursor = db.cursor()
        created = cursor.execute("SELECT DB_ID(?)", database).fetchone()[0] is None
        if created:
            cursor.execute(f"CREATE DATABASE {quote(database)}")
            log.info("Database %s created.", database)
    with connect(server, driver, database, timeout=30) as db:
        cursor = db.cursor()
        marked = cursor.execute("SELECT COUNT(*) FROM sys.extended_properties WHERE class = 0 AND name = ?", OWNER_MARK).fetchone()[0]
        tables = cursor.execute("SELECT COUNT(*) FROM sys.tables").fetchone()[0]
        if not marked:
            if tables:
                raise ProvisionError("foreign_database", f"A different database named {database} already exists. It was not changed.")
            cursor.execute("EXEC sys.sp_addextendedproperty @name = ?, @value = N'1'", OWNER_MARK)
    return "created" if created else "existing" if tables else "empty"


def grant_access(server, driver, database, account):
    with connect(server, driver, timeout=30) as db:
        cursor = db.cursor()
        literal = account.replace("'", "''")
        cursor.execute(f"IF SUSER_ID(N'{literal}') IS NULL CREATE LOGIN {quote(account)} FROM WINDOWS")
        cursor.execute(f"USE {quote(database)}")
        cursor.execute(f"IF USER_ID(N'{literal}') IS NULL CREATE USER {quote(account)} FOR LOGIN {quote(account)} ELSE ALTER USER {quote(account)} WITH LOGIN = {quote(account)}")
        # Data only: the running application cannot change the schema or see other databases.
        for role in ("db_datareader", "db_datawriter", "db_backupoperator"):
            cursor.execute(f"ALTER ROLE {role} ADD MEMBER {quote(account)}")


def migrate():
    import django
    django.setup()
    from django.core.management import call_command
    import io
    output = io.StringIO()
    call_command("migrate", interactive=False, verbosity=1, stdout=output, stderr=output)
    log.info("Migrations:\n%s", output.getvalue())
    from django.db import connection
    from django.db.migrations.loader import MigrationLoader
    loader = MigrationLoader(connection)
    missing = [app for app in ("gst_tally", "subscriptions", "superadmin", "nexus_auth", "nexus_universal", "desktop_app")
               if app not in loader.migrated_apps or not any(node[0] == app for node in loader.applied_migrations)]
    if missing:   # an incomplete package must never pass as an up-to-date database
        raise ProvisionError("package_incomplete", "The installation package is incomplete. Download GSTR2Tally Setup again.")


# --- orchestration -----------------------------------------------------------------------------------------------------------------
def write_base_config(data_dir, server, driver, database):
    try:
        config = common.load_config(data_dir)
    except (OSError, ValueError):
        config = {}
    config.update(server=server, driver=driver, database=database, version=common.VERSION)
    config.setdefault("install_id", str(uuid.uuid4()))
    common.save_config(data_dir, config)
    if not common.secrets_path(data_dir).is_file():
        common.save_secrets(data_dir, {"django_secret_key": secrets.token_urlsafe(64)})
    else:
        common.load_secrets(data_dir)   # an unreadable key is an error, never silently replaced (it protects stored sessions)
    return config


def wait_ready(timeout=120):
    deadline, last = time.monotonic() + timeout, None
    while time.monotonic() < deadline:
        last = common.get_json(common.ORIGIN + "/__desktop/health") or last
        if last and last.get("app") == "GSTR2TallyDesktopBackend" and last.get("ready"):
            return ""
        time.sleep(1)
    return (last or {}).get("error") or "no answer"


def provision(prereq, data_dir, work):
    if not is_admin():
        raise ProvisionError("not_admin", "Setup needs administrator permission.")
    if sys.getwindowsversion().build < 17763:
        raise ProvisionError("windows_version", "GSTR2Tally Desktop needs Windows 10 (1809) or later.")
    try:
        existing = common.load_config(data_dir)
    except (OSError, ValueError):
        existing = {}
    stop_own_service()
    driver, reboot_a = ensure_driver(prereq)
    server, sql_service, reboot_b = ensure_sql(prereq, work, driver, existing.get("server", ""))
    ensure_service(Path(sys.executable), sql_service)
    for folder in ("config", "logs", "cache"):
        (data_dir / folder).mkdir(parents=True, exist_ok=True)
    set_acl(data_dir, [(common.SERVICE_ACCOUNT, "M")])
    set_acl(data_dir / "config", [(common.SERVICE_ACCOUNT, "RX")])
    database = existing.get("database") or common.DB_NAME
    state = ensure_database(server, driver, database)
    if state == "existing":
        backup_database(server, driver, database, "before-upgrade-" + time.strftime("%Y%m%d-%H%M%S"))
    write_base_config(data_dir, server, driver, database)
    common.apply_environment(data_dir)
    migrate()
    grant_access(server, driver, database, common.SERVICE_ACCOUNT)
    if not start_service(common.SERVICE_NAME, 60):
        raise ProvisionError("service_start", "The GSTR2Tally service could not be started.")
    problem = wait_ready()
    stop_own_service()
    if problem:
        raise ProvisionError("not_ready", f"The installation could not be verified: {problem}")
    return bool(reboot_a or reboot_b)


def deprovision():
    """Uninstall: removes only the service. Database, data folder and SQL Server stay."""
    stop_own_service()
    if service_info(common.SERVICE_NAME)[0] is None:
        return 0
    code, _ = run(["sc.exe", "delete", common.SERVICE_NAME])
    return 0 if code in (0, 1060, 1072) else 1   # 1072: already marked for deletion


def main(prereq, result_file):
    data_dir = common.default_data_dir()
    (data_dir / "logs").mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(data_dir / "logs" / "install.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    log.info("--- GSTR2Tally Desktop %s setup ---", common.VERSION)
    try:
        reboot = provision(Path(prereq), data_dir, Path(os.environ.get("TEMP", str(data_dir))) / "gstr2tally-setup")
        result, code = {"ok": True, "reboot": reboot, "message": ""}, 3010 if reboot else 0
    except PrerequisitesNeeded as exc:
        log.info("Needed on this PC: %s.", exc)
        result, code = {"ok": False, "code": "prerequisites", "message": "A required component is missing from the installation package."}, 30
    except ProvisionError as exc:
        log.error("%s: %s", exc.code, exc)
        result, code = {"ok": False, "code": exc.code, "message": str(exc)}, 20
    except Exception as exc:   # noqa: BLE001
        log.exception("Setup failed.")
        result, code = {"ok": False, "code": "unexpected", "message": f"An unexpected problem occurred ({type(exc).__name__})."}, 21
    log.info("Result: %s", json.dumps(result))
    if result_file:
        Path(result_file).write_text(result["message"], encoding="utf-8")
    return code
