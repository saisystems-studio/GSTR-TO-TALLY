"""Development only: prepares a data folder and an isolated test database for `GSTR2TallyBackend.exe serve` without administrator rights.
Usage: make_test_install.py <data dir> <server> <database>   (the database is created and marked like Setup does)"""
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import desktop_provision as p  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(message)s")
data_dir, server, database = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
if not database.startswith("GSTR2TallyDesktop_TEST"):
    sys.exit("Test databases must be named GSTR2TallyDesktop_TEST...")
driver = p.installed_driver()
print("driver:", driver)
print("instances:", p.instances())
print("picked:", p.pick_instance(driver))
print("database:", p.ensure_database(server, driver, database))
print("again:", p.ensure_database(server, driver, database))
print("config:", {k: v for k, v in p.write_base_config(data_dir, server, driver, database).items()})
