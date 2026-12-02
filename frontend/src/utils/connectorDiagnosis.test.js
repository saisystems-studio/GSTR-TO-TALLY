import test from 'node:test'
import assert from 'node:assert/strict'
import { diagnoseConnector } from './connectorDiagnosis.js'

const url = 'http://127.0.0.1:47831/health'
const run = (fetcher, state = 'granted') => diagnoseConnector(url, { fetcher, permission: async () => state, pageOrigin: 'https://example.test' })
const refused = async () => { throw new TypeError('Failed to fetch') }

test('each reason for an unreachable Connector is told apart', async () => {
  assert.equal((await run(async () => ({ ok: true, json: async () => ({ app: 'GSTR2TallyConnector' }) }))).code, 'ok')
  assert.equal((await run(async () => ({ ok: false, status: 503 }))).error, 'HTTP 503')
  assert.equal((await run(async () => ({ ok: true, json: async () => ({}) }))).code, 'wrong_program')
  assert.equal((await run(refused, 'denied')).code, 'permission')
  assert.equal((await run(async (u, init) => { if (init.mode === 'no-cors') return {}; throw new TypeError('Failed to fetch') })).code, 'origin_blocked')
  const none = await run(refused)
  assert.deepEqual([none.code, none.url, none.error], ['not_listening', url, 'Failed to fetch'])
})
