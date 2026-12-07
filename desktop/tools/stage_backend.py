"""Copies the backend sources that are packaged. Left out: .env files, tests, logs, caches, Git data and the development SECRET_KEY
fallback of config/settings.py (Desktop mode has no fallback key). The sources themselves are not modified."""
import re
import shutil
import sys
from pathlib import Path

source, target = Path(sys.argv[1]), Path(sys.argv[2])
APPS = ("config", "gst_tally", "subscriptions", "superadmin", "nexus_auth", "nexus_universal", "desktop_app")
shutil.rmtree(target, ignore_errors=True)
for app in APPS:
    shutil.copytree(source / app, target / app, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "tests", "test_settings.py", "desktop_test_settings.py", ".env*", "*.log"))
settings = target / "config" / "settings.py"
text, n = re.subn(r'(SECRET_KEY = env\("DJANGO_SECRET_KEY"), "[^"\n]+"\)', r'\1)', settings.read_text(encoding="utf-8"))
if n != 1:
    sys.exit("The SECRET_KEY line of config/settings.py was not recognised.")
settings.write_text(text, encoding="utf-8")

SECRET = re.compile(r"nxk_[A-Za-z0-9_-]{20,}|BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY|(?:key|secret)_live_[A-Za-z0-9]{8,}|"
                    r"(?:PASSWORD|SECRET|API_KEY)\s*=\s*[\"'][A-Za-z0-9+/_=!@#$%-]{12,}[\"']")
bad = [str(p) for p in target.rglob("*.py") if SECRET.search(p.read_text(encoding="utf-8"))]
if bad:
    sys.exit("Possible secret in: " + ", ".join(bad))
print(f"Backend staged: {sum(1 for _ in target.rglob('*.py'))} files.")
