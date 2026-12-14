import test from 'node:test'
import assert from 'node:assert/strict'
import { createConnectorMonitor, createMonitor, retryDelay, steadyDelay, TALLY_WAIT_MS, waitingForTally } from './connectorMonitor.js'

const up = { app: 'GSTR2TallyConnector', running: true }
function harness(answers) {
  const timers = []
  let calls = 0, hide = false
  const monitor = createConnectorMonitor({ probe: async () => answers[Math.min(calls++, answers.length - 1)],
    setTimer: (f, ms) => timers.push({ f, ms }), clearTimer: () => {}, hidden: () => hide })
  return { monitor, timers, calls: () => calls, hide: value => { hide = value } }
}

test('an absent Connector is polled less and less often', async () => {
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
test('a connected Connector gets only a slow heartbeat; a lifecycle event speeds it up again', async () => {
  assert.deepEqual([1, 2, 3, 8].map(steadyDelay), [30000, 60000, 60000, 60000])
  const h = harness([up])
  h.monitor.subscribe(() => {})
  await h.monitor.refresh(); await h.monitor.refresh()
  assert.deepEqual(h.timers.map(t => t.ms), [30000, 60000])
  await h.monitor.refresh({ fast: true })
  assert.equal(h.timers.at(-1).ms, 30000)
})
test('focus checks at most once per gap; keepLast survives failures; resetOnIdle forgets', async () => {
  let clock = 0, calls = 0, fail = false
  const monitor = createMonitor({ probe: async () => { calls++; if (fail) throw new Error('x'); return { connected: true } },
    healthy: s => s.connected, keepLast: true, resetOnIdle: true, setTimer: () => 1, clearTimer: () => {}, hidden: () => false, now: () => clock })
  const stop = monitor.subscribe(() => {})
  await monitor.refresh()
  monitor.focus(); assert.equal(calls, 1)
  clock = 6000; fail = true; monitor.focus(); await monitor.refresh(); await monitor.refresh()
  assert.deepEqual(monitor.get(), { connected: true })
  stop(); assert.equal(monitor.get(), null)
})
test('while TallyPrime is closed the running Connector is asked every second; once Tally answers, the normal heartbeat resumes', async () => {
  const closed = { ...up, paired: true, tally: { reachable: false, serial: '' } }
  const open = { ...up, paired: true, tally: { reachable: true, serial: '1' } }
  const answers = [closed, closed, open]
  const timers = []
  let calls = 0
  const monitor = createMonitor({ probe: async () => answers[Math.min(calls++, answers.length - 1)], eventsOnly: true, quick: waitingForTally,
    setTimer: (f, ms) => timers.push({ f, ms }), clearTimer: () => {}, hidden: () => false })
  monitor.subscribe(() => {})
  await monitor.refresh(); await monitor.refresh(); await monitor.refresh()
  assert.deepEqual(timers.map(t => t.ms), [TALLY_WAIT_MS, TALLY_WAIT_MS, steadyDelay(1)])
  assert.equal(TALLY_WAIT_MS, 1000)
  assert.equal(waitingForTally({ running: true, paired: false, tally: { reachable: false } }), null)   // not paired: nothing to wait for
})
