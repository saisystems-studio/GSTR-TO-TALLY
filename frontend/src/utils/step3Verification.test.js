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
const row = (rows, label) => rows.find(r => r[0] === label)
test('table shows the ten statuses, the actual serial and the real product usage count; device limit gates step3Ready, not a table row', () => {
  const rows = step3Rows(good())
  assert.deepEqual(rows.map(r => r[0]), ['Connector Installed', 'Connector Running', 'Connector Paired', 'TallyPrime Reachable', 'Company Open',
    'Company GSTIN Detected', 'Actual Tally Serial Detected', 'Product License Valid', 'Device Authorized', 'Ready for Import'])
  assert.equal(row(rows, 'Actual Tally Serial Detected')[2], 'ABC')
  assert.equal(row(rows, 'Product License Valid')[2], '1/1 Used')
  // The device limit is no longer a table row (HEAD already renders 4 rows); it is still enforced by step3Ready (see test above).
  assert.equal(rows.some(r => r[2] === '1/2 Used'), false)
  assert.equal(step3Ready({ ...good(), device: { ...good().device, limit_allowed: false } }), false)
})

import { pairingState, step3Complete } from './step3Verification.js'

test('server-verified agent wins over a stale loopback paired:false; without it, unpaired blocks completion', () => {
  assert.equal(step3Complete(good(), { paired: false, tally: { reachable: true } }), true)
  const unverified = { ...good(), tally_connected: false }
  assert.equal(step3Complete(unverified, { paired: false }), false)
  assert.equal(step3Rows(unverified, { paired: false }).find(r => r[0] === 'Connector Paired')[3], false)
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

test('any detected serial is accepted for a Nexus account; stages of a failure are told apart', () => {
  const nexus = { ...good(), license_source: 'nexus', tally_license: { match: true, registered_serial: '', detected_serial: '999' } }
  assert.equal(step3Complete(nexus, { paired: true }), true)
  assert.deepEqual(row(step3Rows(nexus, null), 'Actual Tally Serial Detected').slice(1, 4), ['Any (read from TallyPrime)', '999', true])
  const down = { ...good(), ready: false, tally_connected: false, connector: { paired: true, running: true, tally_reachable: false, company_open: false }, errors: [{ code: 'TALLY_NOT_RUNNING' }] }
  assert.equal(row(step3Rows(down, { paired: true, tally: { reachable: false } }), 'TallyPrime Reachable')[2], 'TallyPrime Not Running')
  const empty = { ...down, connector: { ...down.connector, tally_reachable: true } }
  assert.equal(row(step3Rows(empty, { paired: true, tally: { reachable: true, companies_open: 0 } }), 'Company Open')[2], 'Open a Tally Company')
  const off = { ...down, connector: { paired: false, running: false, tally_reachable: false, company_open: false } }
  assert.equal(row(step3Rows(off, null), 'Connector Running')[2], 'Connector Not Running')
  assert.equal(step3Rows(off, null).some(r => r[0] === 'Ready for Import' && r[3]), false)
})
test('a GSTIN mismatch shows both the uploaded and the detected GSTIN', () => {
  const r = { ...good(), company: { gstin_match: false, source_gstin: '33AAAAA0000A1Z5', tally_gstin: '29BBBBB0000B1Z5', name: 'Co' } }
  assert.deepEqual(row(step3Rows(r, null), 'Company GSTIN Detected').slice(1, 4), ['33AAAAA0000A1Z5', '29BBBBB0000B1Z5 (Co)', false])
})

test('a return without its own company GSTIN offers the open Tally company GSTIN as an explicit choice', async () => {
  const { missingSourceGstinChoice } = await import('./step3Verification.js')
  const missing = { company_verified: false, company_error: 'SOURCE_COMPANY_GSTIN_MISSING', current_tally_company_gstin: '33abcfm7979b1z7', current_tally_company_name: 'D' }
  assert.deepEqual(missingSourceGstinChoice(missing), { gstin: '33ABCFM7979B1Z7', companyName: 'D' })
  assert.equal(missingSourceGstinChoice({ ...missing, company_error: 'COMPANY_GSTIN_MISMATCH' }), null)   // a real mismatch is never offered
  assert.equal(missingSourceGstinChoice({ ...missing, current_tally_company_gstin: '' }), null)
  assert.equal(missingSourceGstinChoice({ ...missing, company_verified: true }), null)
  assert.equal(missingSourceGstinChoice(null), null)
})
