import test from 'node:test'
import assert from 'node:assert/strict'
import { derivePairing, PAIRING_TIMEOUT_MS } from './pairingState.js'

const health = { running: true, paired: false, tally: { reachable: true, serial: '776776311' } }
test('unpaired Connector is never reported as paired, even if the server lists a pending pairing', () => {
  assert.equal(derivePairing({ health, status: { pairing_persisted: true, connected: false } }).stage, 'pairing')
})
test('paired only when the Connector holds credentials and the server confirms', () => {
  assert.equal(derivePairing({ health: { ...health, paired: true }, status: { pairing_persisted: true } }).stage, 'paired')
  assert.equal(derivePairing({ health: { ...health, paired: true }, status: {} }).stage, 'verifying')
})
test('each backend reason code gives an actionable stage, not a spinner', () => {
  for (const code of ['SIGN_IN_REQUIRED', 'COMPANY_GSTIN_NOT_DETECTED', 'MULTIPLE_COMPANIES_OPEN', 'NEXUS_NOT_AUTHORIZED', 'LICENSE_NOT_FOUND', 'ENROLLMENT_EXPIRED']) {
    const r = derivePairing({ health, status: { claim_reason_code: code } })
    assert.equal(r.stage, 'action_required'); assert.ok(r.title && r.message && r.action)
  }
  assert.equal(derivePairing({ health, status: { claim_reason_code: 'NEXUS_NOT_AUTHORIZED' } }).action, 'signin')
})
test('older backend (message only) is still shown', () => {
  assert.equal(derivePairing({ health, status: { claim_reason: 'No GST-registered company is selected' } }).stage, 'action_required')
})
test('pair request error, offline and timeout are distinct and bounded', () => {
  assert.equal(derivePairing({ health, pairError: 'bad proof' }).stage, 'failed')
  assert.equal(derivePairing({ health, offline: true }).title, 'Unable to Reach Server')
  assert.equal(derivePairing({ health, elapsedMs: PAIRING_TIMEOUT_MS }).stage, 'timeout')
})
test('local Tally state is separate from pairing', () => {
  assert.equal(derivePairing({ health }).localLabel, 'Local TallyPrime Connected')
  assert.equal(derivePairing({ health: { running: true, paired: false } }).localLabel, 'Connecting to TallyPrime...')
  assert.equal(derivePairing({ health: null }).stage, 'connector_missing')
})

import { awaitPairingConfirmed } from './pairingState.js'

test('awaitPairingConfirmed waits for the Connector paired:true and never assumes success', async () => {
  const seq = [{ paired: false }, { paired: false, claim: { reason_code: 'SIGN_IN_REQUIRED' } }, { paired: true }]
  let i = 0
  const r = await awaitPairingConfirmed(async () => seq[Math.min(i++, seq.length - 1)], { sleep: async () => {} })
  assert.equal(r.paired, true)
  assert.equal(i, 3)
})

test('awaitPairingConfirmed stops with the real claim reason instead of retrying forever', async () => {
  const r = await awaitPairingConfirmed(async () => ({ paired: false, claim: { reason_code: 'COMPANY_GSTIN_NOT_DETECTED' } }), { sleep: async () => {} })
  assert.deepEqual([r.paired, r.reason], [false, 'COMPANY_GSTIN_NOT_DETECTED'])
})

test('awaitPairingConfirmed times out when the Connector never confirms (no fabricated success)', async () => {
  let t = 0
  const r = await awaitPairingConfirmed(async () => null, { timeoutMs: 3000, intervalMs: 1000, sleep: async () => { t += 1000 } })
  assert.equal(r.paired, false)
  assert.equal(r.reason, 'PAIRING_TIMEOUT')
})

test('connector claiming against another backend is reported, not an endless spinner', async () => {
  const { derivePairing } = await import('./pairingState.js')
  const health = { running: true, paired: false, tally: { reachable: true, serial: '1' }, server: { origin: 'https://saiinfosysmdu.in' } }
  const r = derivePairing({ health, status: { pairing_pending: true }, env: { origin: 'http://127.0.0.1:5173', backendOrigin: '' } })
  assert.equal(r.stage, 'backend_mismatch'); assert.equal(r.action, 'retry')
  assert.notEqual(derivePairing({ health, status: {}, env: { origin: 'https://saiinfosysmdu.in', backendOrigin: '' } }).stage, 'backend_mismatch')
})
