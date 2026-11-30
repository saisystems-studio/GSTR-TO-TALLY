import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'

const read = p => readFileSync(new URL(p, import.meta.url), 'utf8')
test('Vite dev proxy forwards /api to the LOCAL Django backend only', () => {
  assert.match(read('../../vite.config.js'), /proxy:\s*\{\s*'\/api':\s*'http:\/\/127\.0\.0\.1:8000'/)
})
test('pair API path used by the UI is declared by Django (and claim is the Connector-side route)', () => {
  assert.match(read('../services/gstTallyApi.js'), /request\('\/local-agent\/pair\/'/)
  const urls = read('../../../backend/gst_tally/urls.py')
  assert.match(urls, /path\("local-agent\/pair\/", connector\.PairView/)
  assert.match(urls, /path\("local-agent\/enroll\/claim\/", connector\.ClaimEnrollmentView/)
})
test('Desktop env: health bridge + production backend origin, no dev URL', () => {
  const env = read('../../.env.desktop')
  assert.match(env, /VITE_CONNECTOR_HEALTH_URL=\/__connector\/health/)
  assert.match(env, /VITE_BACKEND_ORIGIN=https:\/\/saiinfosysmdu\.in/)
  assert.doesNotMatch(env, /127\.0\.0\.1:8000/)
})
test('authenticated calls carry Bearer + device id headers (forwarded verbatim by the Desktop /api bridge, no cookies or CSRF needed)', () => {
  const api = read('../services/authApi.js')
  assert.match(api, /Authorization.*Bearer/); assert.match(api, /X-Device-ID/)
})
