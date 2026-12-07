import test from 'node:test'
import assert from 'node:assert/strict'
import { deriveConnectorState, runPairing } from './connectorState.js'
import { createMonitor } from './connectorMonitor.js'

const sample = { connector: { paired: false, running: false, tally_reachable: false, company_open: false }, connector_known: false, last_seen_at: null,
  download_url: '/d.exe', errors: [{ code: 'CONNECTOR_NOT_PAIRED' }], ready: false, verification_result: 'CONNECTOR_NOT_PAIRED' }
const at = (connector, extra = {}) => deriveConnectorState({ ...sample, connector_known: true, ...extra, connector: { ...sample.connector, ...connector } }).key
const up = { running: true, paired: true, tally_reachable: true, company_open: true }

test('each payload maps to one state', () => {
  assert.equal(deriveConnectorState(sample).key, 'NOT_INSTALLED')
  assert.equal(deriveConnectorState(sample, { paired: false }).key, 'NOT_PAIRED')   // installed and answering on this PC
  assert.equal(at({}), 'NOT_RUNNING')
  assert.equal(at({}, { last_seen_at: new Date(Date.now() - 600000).toISOString() }), 'STALE')
  assert.equal(at({ running: true }), 'NOT_PAIRED')
  assert.equal(at({ running: true, paired: true }), 'TALLY_UNREACHABLE')
  assert.equal(at({ ...up, company_open: false }), 'NO_COMPANY')
  assert.equal(at(up, { ready: true, errors: [], verification_result: 'LICENSE_VERIFIED' }), 'READY')
  assert.equal(at(up), 'ATTENTION')
  assert.equal(deriveConnectorState(null).key, 'CHECKING')
})
test('pairing polls until paired, and gives up at the limit', async () => {
  let clock = 0, reads = 0
  const options = answer => ({ pair: async () => {}, readStatus: async () => answer(++reads), now: () => clock, sleep: async ms => { clock += ms } })
  assert.deepEqual(await runPairing(options(n => ({ connector_known: n > 2, connected: n > 2 }))), { paired: true })
  assert.equal(reads, 3)
  clock = 0; reads = 0
  assert.equal((await runPairing(options(() => sample))).reason, 'PAIRING_TIMEOUT')
  assert.equal(reads, 23)
})
test('events-only monitors schedule a timer only while healthy', async () => {
  for (const [ok, expected] of [[false, 0], [true, 1]]) {
    const timers = []
    const monitor = createMonitor({ probe: async () => ({}), healthy: () => ok, eventsOnly: true, setTimer: (f, ms) => timers.push(ms), clearTimer: () => {} })
    monitor.subscribe(() => {}); await monitor.refresh()
    assert.equal(timers.length, expected)
  }
})
