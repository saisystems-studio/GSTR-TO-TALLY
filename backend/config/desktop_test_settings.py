"""Desktop-mode tests: desktop settings on SQLite, no network, no SQL Server. Web tests keep using config.test_settings."""
import os
import tempfile

os.environ.update({
    "DJANGO_SECRET_KEY": "desktop-tests-only-" + "x" * 50, "GSTR_DESKTOP_DATA_DIR": tempfile.mkdtemp(prefix="gstr-desktop-test-"),
    "GSTR_DESKTOP_INSTALL_ID": "00000000-0000-4000-8000-000000000001", "GSTR_DESKTOP_HOSTED_BASE": "https://hosted.invalid/gstr2tally",
    "GSTR_DESKTOP_DB_NAME": "unused", "GSTR_DESKTOP_DB_SERVER": "unused", "GSTR_DESKTOP_DB_DRIVER": "ODBC Driver 17 for SQL Server",
})
from .desktop_settings import *  # noqa: E402,F401,F403

DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "desktop-tests"}}
