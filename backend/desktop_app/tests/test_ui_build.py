"""The Desktop never shows screens from another release or an incomplete build."""
import io
import json
import sys
import tempfile
from pathlib import Path

from django.test import SimpleTestCase

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "desktop" / "src"))
import desktop_common as common  # noqa: E402
import desktop_wsgi  # noqa: E402


class UiBuildTests(SimpleTestCase):
    def page(self, stamp, present=("assets/a.js",)):
        ui = Path(tempfile.mkdtemp())
        (ui / "assets").mkdir()
        (ui / "index.html").write_text("<head></head><body></body>", encoding="utf-8")
        for name in present:
            (ui / name).write_text("x", encoding="utf-8")
        if stamp is not None:
            (ui / "build.json").write_text(json.dumps(stamp), encoding="utf-8")
        seen = {}
        app = desktop_wsgi.DesktopApp(ui, desktop_wsgi.State(), "id")
        body = b"".join(app({"REQUEST_METHOD": "GET", "PATH_INFO": "/", "HTTP_HOST": f"127.0.0.1:{common.PORT}",
                             "REMOTE_ADDR": "127.0.0.1", "wsgi.input": io.BytesIO()},
                            lambda status, headers: seen.update(status=status, headers=dict(headers))))
        return seen, body

    def test_matching_build_is_served_and_never_cached(self):
        seen, body = self.page({"version": common.VERSION, "build": "abc", "files": ["assets/a.js"]})
        self.assertTrue(seen["status"].startswith("200"))
        self.assertEqual(seen["headers"]["Cache-Control"], "no-store")

    def test_old_unstamped_or_incomplete_screens_are_refused(self):
        for stamp, present in ((None, ()), ({"version": "1.0.3", "build": "old", "files": []}, ()),
                               ({"version": common.VERSION, "build": "abc", "files": ["assets/gone.js"]}, ())):
            seen, body = self.page(stamp, present)
            self.assertTrue(seen["status"].startswith("503"), stamp)
            self.assertIn(b"latest GSTR2Tally Setup", body)
