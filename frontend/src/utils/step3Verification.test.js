import test from 'node:test'
import assert from 'node:assert/strict'
import { step3Ready, step3Rows } from './step3Verification.js'

const good = () => ({ ready: true, tally_connected: true, company: { gstin_match: true }, tally_license: { match: true, registered_serial: 'ABC', detected_serial: 'ABC' }, product: { allowed: true, limit: 1, used: 1 }, device: { authorized: true, limit_allowed: true, limit: 2, used: 1 }, errors: [] })
test('confirmation requires all six independent checks', () => {
  assert.equal(step3Ready(good()), true)
  for (const [section, field] of [['company', 'gstin_match'], ['tally_license', 'match'], ['product', 'allowed'], ['device', 'authorized'], ['device', 'limit_allowed']]) {
    const result = good()
    result[section][field] = false
    assert.equal(step3Ready(result), false)
  }
  assert.equal(step3Ready({ ...good(), tally_connected: false }), false)
  assert.equal(step3Ready({ ...good(), errors: [{ code: 'BLOCKED' }] }), false)
  assert.equal(step3Ready({ license_verified: true }), false)
})
test('table exposes both serials and the real product usage count; device limit gates step3Ready, not a table row', () => {
  const rows = step3Rows(good())
  assert.deepEqual(rows[2].slice(1, 3), ['ABC', 'ABC'])
  assert.equal(rows[3][2], '1/1 Used')
  // The device limit is no longer a table row (HEAD already renders 4 rows); it is still enforced by step3Ready (see test above).
  assert.equal(rows.some(row => row[2] === '1/2 Used'), false)
  assert.equal(step3Ready({ ...good(), device: { ...good().device, limit_allowed: false } }), false)
})

import { pairingState, step3Complete } from './step3Verification.js'

test('server-verified agent wins over a stale loopback paired:false; without it, unpaired blocks completion', () => {
  assert.equal(step3Complete(good(), { paired: false, tally: { reachable: true } }), true)
  const unverified = { ...good(), tally_connected: false }
  assert.equal(step3Complete(unverified, { paired: false }), false)
  assert.equal(step3Rows(unverified, { paired: false }).find(r => r[0] === 'Connector Pairing')[3], false)
})

test('complete when server-verified and Connector paired; every row then passes', () => {
  const local = { paired: true }
  assert.equal(step3Complete(good(), local), true)
  const result = { ...good(), company: { gstin_match: true }, tally_license: { match: true, registered_serial: 'A', detected_serial: 'A' }, product: { allowed: true, limit: 1, used: 1 } }
  assert.equal(step3Rows(result, local).every(r => r[3] === true), true)
})

test('Connector unreachable from the browser: only a live server-verified agent counts, never an assumption', () => {
  assert.equal(pairingState(good(), null).ok, true)
  assert.equal(pairingState({ ...good(), tally_connected: false }, null).ok, false)
  assert.equal(step3Complete({ ...good(), tally_connected: false }, null), false)
})

test('a failed mandatory server check can never be turned green by a paired Connector', () => {
  for (const [section, field] of [['company', 'gstin_match'], ['tally_license', 'match'], ['product', 'allowed'], ['device', 'authorized'], ['device', 'limit_allowed']]) {
    const r = good(); r[section][field] = false
    assert.equal(step3Complete(r, { paired: true }), false)
  }
})

test('mismatching GSTIN or disconnected Tally is never step3Complete; matching connected result is', async () => {
  const { step3Complete } = await import('./step3Verification.js')
  const ok = { ready: true, tally_connected: true, company: { gstin_match: true }, tally_license: { match: true }, product: { allowed: true },
               device: { authorized: true, limit_allowed: true }, errors: [] }
  assert.equal(step3Complete(ok, null), true)
  assert.equal(step3Complete({ ...ok, company: { gstin_match: false }, ready: false, errors: [{ code: 'COMPANY_GSTIN_MISMATCH' }] }, null), false)
  assert.equal(step3Complete({ ...ok, tally_connected: false, ready: false, errors: [{ code: 'TALLY_NOT_CONNECTED' }] }, null), false)
})
