import test from 'node:test'
import assert from 'node:assert/strict'
import { createConnectorMonitor, retryDelay } from './connectorMonitor.js'

const up = { app: 'GSTR2TallyConnector', running: true }
function harness(answers) {
  const timers = []
  let calls = 0, hide = false
  const monitor = createConnectorMonitor({ probe: async () => answers[Math.min(calls++, answers.length - 1)],
    setTimer: (f, ms) => timers.push({ f, ms }), clearTimer: () => {}, hidden: () => hide })
  return { monitor, timers, calls: () => calls, hide: value => { hide = value } }
}

test('an absent Connector is polled less and less often, a present one every 5 s', async () => {
  assert.deepEqual([0, 1, 2, 3, 4, 5, 9].map(retryDelay), [5000, 5000, 10000, 20000, 40000, 60000, 60000])
  const h = harness([null])
  h.monitor.subscribe(() => {})
  for (let i = 0; i < 4; i++) await h.monitor.refresh()
  assert.deepEqual(h.timers.slice(0, 3).map(t => t.ms), [5000, 10000, 20000])
})
test('several components share one request', async () => {
  const h = harness([up])
  h.monitor.subscribe(() => {}); h.monitor.subscribe(() => {})
  await Promise.all([h.monitor.refresh(), h.monitor.refresh()])
  assert.equal(h.calls(), 1)
  assert.equal(h.monitor.get(), up)
})
test('one missed answer does not flip a running Connector to stopped; two do; it recovers by itself', async () => {
  const h = harness([up, null, null, up])
  h.monitor.subscribe(() => {})
  await h.monitor.refresh(); await h.monitor.refresh()
  assert.equal(h.monitor.get(), up)
  await h.monitor.refresh()
  assert.equal(h.monitor.get(), null)
  await h.monitor.refresh()
  assert.equal(h.monitor.get(), up)
})
test('nothing is scheduled while the tab is hidden; returning checks at once', async () => {
  const h = harness([null])
  h.monitor.subscribe(() => {})
  h.hide(true)
  await h.monitor.refresh()
  assert.equal(h.timers.length, 0)
  h.hide(false); h.monitor.visibility()
  await h.monitor.refresh()
  assert.equal(h.calls(), 2)
})
