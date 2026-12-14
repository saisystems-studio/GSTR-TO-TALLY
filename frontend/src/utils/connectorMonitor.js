import { useCallback, useSyncExternalStore } from 'react'
import { probeTimeout } from './localNetwork.js'

export const CONNECTOR_HEALTH_URL = import.meta.env?.VITE_CONNECTOR_HEALTH_URL || 'http://127.0.0.1:47831/health'
// Starts an installed but stopped Connector (link registered by its installer from 1.3.3).
export const CONNECTOR_START_URL = 'gstr2tally-connector:start'
export const POLL_MS = 5000
// While something is wrong or still connecting: 5, 5, 10, 20, 40, then every 60 s. A refused loopback request is always
// logged by the browser, so an absent Connector is asked for less and less often.
export const retryDelay = misses => misses === 0 ? POLL_MS : Math.min(POLL_MS * 2 ** (misses - 1), 60000)
// Once connected this is only a fallback heartbeat: 30 s, then every 60 s.
export const steadyDelay = hits => Math.min(30000 * 2 ** (hits - 1), 60000)
export const FOCUS_GAP_MS = 5000
const connectorHealthy = health => health.paired !== false && health.tally?.reachable !== false

// One monitor per source for the whole page: every component shares one request, and nothing is sent while the tab is hidden.
// Checks happen on events (first subscriber, refresh() before an action or retry, window focus, tab visible again);
// the timer is the fallback. `keepLast` keeps the previous answer when a check fails instead of reporting "gone".
// `eventsOnly`: no timer while something is wrong; only the healthy heartbeat (30 s, then 60 s) runs by itself.
// `quick(value)`: a delay (ms) to re-check sooner than usual while that answer is expected to change soon, else null.
export function createMonitor({ probe, healthy = connectorHealthy, keepLast = false, resetOnIdle = false, eventsOnly = false, quick = () => null, setTimer = (f, ms) => setTimeout(f, ms),
  clearTimer = id => clearTimeout(id), hidden = () => globalThis.document?.hidden === true, now = () => Date.now() } = {}) {
  let value = null, misses = 0, tries = 0, hits = 0, timer = null, inFlight = null, checkedAt = -Infinity
  const listeners = new Set()
  const schedule = () => {
    clearTimer(timer); timer = null
    const confirming = !keepLast && misses === 1 && value !== null   // a single missed heartbeat is still checked once more
    const soon = value ? quick(value) : null
    if (soon && listeners.size && !hidden()) { timer = setTimer(() => refresh(), soon); return }
    if (eventsOnly && !hits && !confirming) return
    if (listeners.size && !hidden()) timer = setTimer(() => refresh(), hits ? steadyDelay(hits) : retryDelay(tries))
  }
  const refresh = () => {
    if (inFlight) return inFlight   // in-flight guard: slow or failing checks never pile up
    clearTimer(timer); timer = null
    inFlight = Promise.resolve().then(probe).catch(() => null).then(next => {
      const lost = !next && misses === 0 && value !== null
      misses = next ? 0 : misses + 1
      const good = Boolean(next) && healthy(next)
      hits = good ? hits + 1 : 0
      tries = good ? 0 : tries + 1
      // One missed answer (Connector restarting, PC waking up) is confirmed by a second before it counts as stopped.
      if (!lost && (next || !keepLast) && !(resetOnIdle && !listeners.size)) { value = next; listeners.forEach(listener => listener()) }
      return next
    }).finally(() => { inFlight = null; checkedAt = now(); schedule() })
    return inFlight
  }
  // `fast`: something just happened (retry, start, an upload, came back to the tab), so the next checks are quick again.
  const wake = () => { hits = 0; tries = Math.min(tries, 1); return refresh() }
  return {
    get: () => value,
    refresh: ({ fast = false } = {}) => fast ? wake() : refresh(),
    subscribe: listener => {
      listeners.add(listener)
      if (listeners.size === 1) refresh()
      return () => {
        listeners.delete(listener)
        if (listeners.size) return
        clearTimer(timer); timer = null
        if (resetOnIdle) { value = null; misses = tries = hits = 0 }   // never show one account's status to the next
      }
    },
    visibility: () => { if (hidden()) { clearTimer(timer); timer = null } else if (listeners.size) wake() },
    focus: () => { if (listeners.size && !hidden() && now() - checkedAt >= FOCUS_GAP_MS) wake() },
  }
}
export const createConnectorMonitor = createMonitor

// Re-checks on window focus and when the tab becomes visible again.
export function watchPage(monitor) {
  globalThis.document?.addEventListener?.('visibilitychange', monitor.visibility)
  globalThis.window?.addEventListener?.('focus', monitor.focus)
  return monitor
}

async function probeHealth() {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), await probeTimeout())
  try {
    const response = await fetch(CONNECTOR_HEALTH_URL, { signal: controller.signal, cache: 'no-store' })
    const data = response.ok ? await response.json() : null
    return data?.app === 'GSTR2TallyConnector' ? data : null
  } catch { return null } finally { clearTimeout(timer) }
}

// The Connector is running and paired but TallyPrime is closed: ask it every second (loopback, answered by the Connector,
// so nothing is logged as refused) so that opening TallyPrime shows as connected within about a second.
export const TALLY_WAIT_MS = 1000
export const waitingForTally = health => health?.running !== false && health?.paired === true && health?.tally?.reachable === false ? TALLY_WAIT_MS : null
export const connectorMonitor = watchPage(createMonitor({ probe: probeHealth, eventsOnly: true, quick: waitingForTally }))
const refreshNow = () => connectorMonitor.refresh({ fast: true })
const noSubscription = () => () => {}

// [health, refresh]: what the Connector process on this PC itself reports, or null when nothing answers.
export function useConnectorHealth(active = true) {
  const health = useSyncExternalStore(active ? connectorMonitor.subscribe : noSubscription, connectorMonitor.get, () => null)
  const refresh = useCallback(refreshNow, [])
  return [health, refresh]
}

export function startConnector() {
  globalThis.location.href = CONNECTOR_START_URL
  for (const wait of [2000, 5000, 9000]) setTimeout(refreshNow, wait)
}
