"""End to end: the real browser transport (run by Node) against a live Django server."""
import shutil
import subprocess
from pathlib import Path
from unittest import skipUnless

from django.test import LiveServerTestCase, override_settings
from django.urls import path
from django.http import FileResponse
from io import BytesIO
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.response import Response

TRANSPORT = Path(__file__).resolve().parents[3] / "frontend" / "src" / "services" / "secureTransport.js"


@api_view(["GET", "POST"])
@authentication_classes([])
@permission_classes([])
def echo(request):
    upload = request.FILES.get("file")
    return Response({"gstin": "33ABCDE1234F1Z5", "data": request.data.get("value"),
                     "file": upload.read().decode() if upload else None, "q": request.query_params.get("q")})


@api_view(["GET"])
@authentication_classes([])
@permission_classes([])
def download(request):
    return FileResponse(BytesIO(b"%PDF-secret"), content_type="application/pdf")


urlpatterns = [path("api/echo/", echo), path("api/download/", download)]

SCRIPT = r"""
import assert from 'node:assert/strict'
const { createSecureFetch } = await import(process.argv[1])
const origin = process.argv[2], wire = []
const fetcher = async (url, init) => { const r = await fetch(url, init); wire.push({ url: String(url), sent: init.body, got: Buffer.from(await r.clone().arrayBuffer()).toString('latin1'), headers: init.headers }); return r }
const secure = createSecureFetch({ fetcher, origin })
const json = await (await secure('/api/echo/?q=1', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ value: 'TOPSECRET' }) })).json()
assert.deepEqual(json, { gstin: '33ABCDE1234F1Z5', data: 'TOPSECRET', file: null, q: '1' })
const form = new FormData(); form.append('value', 'v'); form.append('file', new Blob(['INVOICE-ROWS']), 'a.csv')
assert.equal((await (await secure('/api/echo/', { method: 'POST', body: form })).json()).file, 'INVOICE-ROWS')
assert.equal((await (await secure('/api/echo/')).json()).gstin, '33ABCDE1234F1Z5')
const pdf = await secure('/api/download/')
assert.equal(pdf.headers.get('content-type'), 'application/pdf')
assert.equal(await pdf.text(), '%PDF-secret')
for (const m of wire.filter(m => !m.url.includes('handshake'))) {
  assert.ok(!/33ABCDE|TOPSECRET|PDF-secret|INVOICE/.test(m.got + Buffer.from(m.sent || '').toString('latin1')), 'plaintext on the wire')
}
const ivs = wire.map(m => m.headers?.get?.('X-Enc-IV')).filter(Boolean)
assert.equal(new Set(ivs).size, ivs.length)
// Tampering is refused, and a client that does not opt in (the Connector) is served as before.
const tampered = createSecureFetch({ origin, fetcher: (url, init) => { if (init.headers?.get?.('X-Enc-Body')) { const b = new Uint8Array(init.body.slice(0)); b[0] ^= 1; init = { ...init, body: b } } return fetch(url, init) } })
assert.equal((await tampered('/api/echo/', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })).status, 400)
let first = true
const expired = createSecureFetch({ origin, fetcher: (url, init) => { if (first && init.headers?.get?.('X-Enc-Ticket')) { first = false; init.headers.set('X-Enc-Ticket', 'stale') } return fetch(url, init) } })
assert.equal((await expired('/api/echo/')).status, 200)
assert.equal((await (await fetch(origin + '/api/echo/')).json()).gstin, '33ABCDE1234F1Z5')
"""


@skipUnless(shutil.which("node"), "Node.js is required")
@override_settings(ROOT_URLCONF=__name__, ALLOWED_HOSTS=["localhost", "127.0.0.1"])
class PayloadEncryptionTests(LiveServerTestCase):
    def test_browser_transport_round_trip(self):
        done = subprocess.run(["node", "--input-type=module", "-e", SCRIPT, TRANSPORT.as_uri(), self.live_server_url],
                              capture_output=True, text=True, timeout=90)
        self.assertEqual(done.returncode, 0, done.stderr)
