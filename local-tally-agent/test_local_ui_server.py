import json, tempfile, unittest, urllib.error, urllib.request
from pathlib import Path
import local_ui_server as u


class LocalUi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        root = Path(cls.tmp.name) / 'ui'; (root / 'assets').mkdir(parents=True)
        (root / 'index.html').write_text('<html><body>APP</body></html>')
        (root / 'assets' / 'a.js').write_text('1')
        (Path(cls.tmp.name) / 'secret.txt').write_text('SECRET')
        cls.server, cls.port = u.start(root, 'https://localhost:1')   # unreachable upstream -> offline path
        cls.base = f'http://127.0.0.1:{cls.port}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.tmp.cleanup()

    def get(self, path, method='GET'):
        try:
            r = urllib.request.urlopen(urllib.request.Request(self.base + path, method=method), timeout=5); return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_bound_to_loopback(self): self.assertEqual(self.server.server_address[0], '127.0.0.1')
    def test_index_and_banner(self):
        s, b = self.get('/'); self.assertEqual(s, 200); self.assertIn(b'APP', b); self.assertIn(b'Offline Mode', b)
    def test_asset(self): self.assertEqual(self.get('/assets/a.js'), (200, b'1'))
    def test_spa_fallback_and_missing_asset(self):
        self.assertEqual(self.get('/dashboard')[0], 200)
        self.assertEqual(self.get('/assets/missing.js')[0], 404)
    def test_no_traversal_or_listing(self):
        for p in ('/../secret.txt', '/%2e%2e/secret.txt', '/assets/../../secret.txt', '/assets/'):
            s, b = self.get(p); self.assertNotIn(b'SECRET', b)
        self.assertNotEqual(self.get('/assets/')[1], b'')
    def test_proxy_only_api_paths(self):
        self.assertEqual(self.get('/other')[0], 200)  # SPA, not proxied
        req = urllib.request.Request(self.base + '/not-api', data=b'{}', method='POST')
        with self.assertRaises(urllib.error.HTTPError) as c: urllib.request.urlopen(req, timeout=5)
        self.assertEqual(c.exception.code, 404)
    def test_api_offline_is_clear_502(self):
        s, b = self.get('/api/nexus/config/'); self.assertEqual(s, 502); self.assertEqual(json.loads(b)['code'], 'offline')
    def test_connector_health_bridge_never_500(self):
        self.assertIn(self.get('/__connector/health')[0], (200, 503))
    def test_cookie_rewrite(self):
        self.assertEqual(u.rewrite_cookie('sid=1; Domain=x.in; Secure; HttpOnly; SameSite=None; Path=/gstr2tally'),
                         'sid=1; HttpOnly; SameSite=Lax; Path=/')


if __name__ == '__main__': unittest.main()


class ProxyHeaders(unittest.TestCase):
    """The Desktop bridge must forward auth + device headers and the body to the production API (fixed origin), unchanged."""
    def test_headers_body_and_path_forwarded(self):
        import http.server, threading
        seen = {}

        class Up(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                seen.update(path=self.path, auth=self.headers.get('Authorization'), dev=self.headers.get('X-Device-ID'),
                            body=self.rfile.read(int(self.headers.get('Content-Length') or 0)))
                self.send_response(200); self.send_header('Content-Length', '2'); self.end_headers(); self.wfile.write(b'{}')
            def log_message(self, *a): pass
        up = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Up); threading.Thread(target=up.serve_forever, daemon=True).start()
        try:
            # Route the fixed 'production' origin at the stub by overriding the opener target for this test only.
            tmp = tempfile.TemporaryDirectory(); root = Path(tmp.name); (root / 'index.html').write_text('x')
            handler = u.make_handler(root, 'https://saiinfosysmdu.in')
            srv = u.ThreadingHTTPServer(('127.0.0.1', 0), handler); threading.Thread(target=srv.serve_forever, daemon=True).start()
            import urllib.request as ur
            orig = ur.build_opener
            # The handler builds its opener at creation; patch api_base by rebuilding with the stub origin path instead.
            handler2 = u.make_handler(root, f'http://127.0.0.1:{up.server_address[1]}')
            srv2 = u.ThreadingHTTPServer(('127.0.0.1', 0), handler2); threading.Thread(target=srv2.serve_forever, daemon=True).start()
            req = ur.Request(f'http://127.0.0.1:{srv2.server_address[1]}/api/gst-tally/local-agent/pair/', data=b'{"enrollment_id":"x"}', method='POST',
                             headers={'Authorization': 'Bearer t', 'X-Device-ID': 'dev1', 'Content-Type': 'application/json'})
            self.assertEqual(ur.urlopen(req, timeout=5).status, 200)
            self.assertEqual(seen['path'], '/gstr2tally/api/gst-tally/local-agent/pair/')
            self.assertEqual((seen['auth'], seen['dev'], seen['body']), ('Bearer t', 'dev1', b'{"enrollment_id":"x"}'))
            srv.shutdown(); srv2.shutdown()
        finally:
            up.shutdown()
