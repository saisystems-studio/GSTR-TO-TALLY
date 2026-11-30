import test from 'node:test'
import assert from 'node:assert/strict'
import { classifyLocalHealth } from './connectorHealth.js'

// Exact health reported by the installed Desktop Connector (diagnostic serial only; the code never hardcodes it).
const health = { app: 'GSTR2TallyConnector', running: true, protocol: 2, paired: false,
  tally: { reachable: true, serial: '735149529' }, server: { origin: 'https://saiinfosysmdu.in', last_status: 'ok' } }
const desktop = { origin: 'http://127.0.0.1:47832', backendOrigin: 'https://saiinfosysmdu.in' }

test('reachable Tally with serial is shown as locally detected, never "Not Connected", never verified', () => {
  const r = classifyLocalHealth(health, desktop)
  assert.equal(r.code, 'awaiting_server'); assert.equal(r.detected, false); assert.equal(r.tally_serial, '735149529')
  assert.doesNotMatch(r.message, /Not Connected/)
})
test('random Desktop UI port gives the same result', () => {
  assert.equal(classifyLocalHealth(health, { ...desktop, origin: 'http://127.0.0.1:51234' }).code, 'awaiting_server')
})
test('works offline: classification needs no server response', () => {
  assert.equal(classifyLocalHealth({ ...health, server: { origin: 'https://saiinfosysmdu.in', last_status: 'unreachable' } }, desktop).code, 'awaiting_server')
})
test('serial present with reachable:false still never says Not Connected', () => {
  assert.equal(classifyLocalHealth({ ...health, tally: { reachable: false, serial: '735149529' } }, desktop).code, 'awaiting_server')
})
test('Tally truly unreachable and no serial -> Not Connected', () => {
  assert.equal(classifyLocalHealth({ ...health, tally: { reachable: false, serial: '' } }, desktop).code, 'tally_not_running')
})
test('reachable without serial -> license unavailable', () => {
  assert.equal(classifyLocalHealth({ ...health, tally: { reachable: true, serial: '' } }, desktop).code, 'tally_license_unavailable')
})
test('no tally block yet -> no verdict (keep waiting)', () => {
  assert.equal(classifyLocalHealth({ ...health, tally: undefined }, desktop), null)
})
test('wrong backend is a mismatch against the PRODUCTION origin, not the UI origin', () => {
  assert.equal(classifyLocalHealth({ ...health, server: { origin: 'http://127.0.0.1:8000' } }, desktop).code, 'backend_mismatch')
})
test('web mode (no configured backend) keeps the old UI-origin comparison', () => {
  assert.equal(classifyLocalHealth(health, { origin: 'https://saiinfosysmdu.in', backendOrigin: '' }).code, 'awaiting_server')
  assert.equal(classifyLocalHealth(health, { origin: 'http://127.0.0.1:5173', backendOrigin: '' }).code, 'backend_mismatch')
})
test('server HTTP error from the Connector is reported, not hidden', () => {
  assert.equal(classifyLocalHealth({ ...health, server: { origin: 'https://saiinfosysmdu.in', last_status: 404 } }, desktop).code, 'connector_server_error')
})
