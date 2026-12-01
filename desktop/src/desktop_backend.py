"""GSTR2TallyBackend.exe: local API host (Windows service) and Setup helper.

  service                        run by Windows (service account)
  serve --data-dir DIR [--ui DIR] run in the foreground (development and tests)
  provision --prereq DIR --result FILE    Setup (administrator)
  deprovision                    uninstall (administrator)
  backup | restore --file F      database backup / recovery (administrator)
  migrate --data-dir DIR         development only
  version"""
import argparse
import logging
import os
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

# Windowed executable: there is no console. Shared code prints diagnostics (possibly non-ASCII); they must not fail or be stored.
if sys.stdout is None or getattr(sys, "frozen", False):
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

import desktop_common as common  # noqa: E402

log = logging.getLogger("desktop")


def file_log(data_dir):
    (Path(data_dir) / "logs").mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(Path(data_dir) / "logs" / "service.log", maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    for logger in (log, logging.getLogger("provision")):
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False


def daily_backup(data_dir, stop):
    """One rolling backup per weekday, in the SQL Server instance's own backup folder."""
    import desktop_provision
    stop.wait(300)
    while not stop.is_set():
        stamp = Path(data_dir) / "cache" / "last-backup.txt"
        try:
            today = time.strftime("%Y-%m-%d")
            if not stamp.is_file() or stamp.read_text() != today:
                config = common.load_config(data_dir)
                desktop_provision.backup_database(config["server"], config["driver"], config["database"], time.strftime("day%w"))
                stamp.write_text(today)
                log.info("Daily database backup completed.")
        except Exception as exc:   # noqa: BLE001
            log.warning("Daily database backup failed (%s: %s).", type(exc).__name__, str(exc)[:200])
        stop.wait(3600)


def run_server(data_dir, stop, ui_dir=None):
    import desktop_wsgi
    threading.Thread(target=daily_backup, args=(data_dir, stop), daemon=True, name="backup").start()
    desktop_wsgi.serve(data_dir, stop, log, ui_dir)


def run_service():
    import servicemanager
    import win32service
    import win32serviceutil

    data_dir = common.default_data_dir()
    file_log(data_dir)

    class Service(win32serviceutil.ServiceFramework):
        _svc_name_ = common.SERVICE_NAME
        _svc_display_name_ = "GSTR2Tally Desktop Backend"

        def __init__(self, args):
            super().__init__(args)
            self.stop = threading.Event()

        def SvcStop(self):
            self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING, waitHint=120000)
            self.stop.set()

        SvcShutdown = SvcStop

        def SvcDoRun(self):
            self.ReportServiceStatus(win32service.SERVICE_RUNNING)
            log.info("Service started (version %s).", common.VERSION)
            try:
                run_server(data_dir, self.stop)
            except Exception:   # noqa: BLE001
                log.exception("Service failed.")
                os._exit(1)   # lets the service manager apply the restart policy

    servicemanager.Initialize()
    servicemanager.PrepareToHostSingle(Service)
    servicemanager.StartServiceCtrlDispatcher()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="GSTR2TallyBackend")
    parser.add_argument("command", choices=["service", "serve", "provision", "deprovision", "backup", "restore", "migrate", "version"])
    parser.add_argument("--data-dir")
    parser.add_argument("--ui")
    parser.add_argument("--prereq", default="")
    parser.add_argument("--result", default="")
    parser.add_argument("--file", default="")
    args = parser.parse_args(argv)
    if args.command == "version":
        sys.__stdout__ and print(common.VERSION, file=sys.__stdout__)
        return 0
    if args.command == "service":
        run_service()
        return 0
    if args.command == "provision":
        import desktop_provision
        return desktop_provision.main(args.prereq, args.result)
    if args.command == "deprovision":
        import desktop_provision
        desktop_provision.deprovision()
        return 0
    data_dir = Path(args.data_dir) if args.data_dir else common.default_data_dir()
    file_log(data_dir)
    if args.command == "serve":
        stop = threading.Event()
        try:
            run_server(data_dir, stop, args.ui)
        except OSError as exc:
            log.error("Port %d is in use (%s).", common.PORT, exc)
            return 3
        except KeyboardInterrupt:
            stop.set()
        return 0
    import desktop_provision
    config = common.load_config(data_dir)
    if args.command == "migrate":
        common.apply_environment(data_dir)
        desktop_provision.migrate()
        return 0
    if args.command == "backup":
        target = desktop_provision.backup_database(config["server"], config["driver"], config["database"], time.strftime("manual-%Y%m%d-%H%M%S"))
        log.info("Backup: %s", target)
        if args.result:
            Path(args.result).write_text(target, encoding="utf-8")
        return 0
    desktop_provision.stop_own_service()
    before = desktop_provision.restore_database(config["server"], config["driver"], config["database"], args.file)
    desktop_provision.grant_access(config["server"], config["driver"], config["database"], common.SERVICE_ACCOUNT)
    common.apply_environment(data_dir)
    desktop_provision.migrate()
    log.info("Restored %s; the previous state is %s.", args.file, before)
    return 0


if __name__ == "__main__":
    sys.exit(main())
