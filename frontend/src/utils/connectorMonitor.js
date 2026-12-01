import { useCallback, useSyncExternalStore } from 'react'
import { probeTimeout } from './localNetwork.js'

export const CONNECTOR_HEALTH_URL = import.meta.env?.VITE_CONNECTOR_HEALTH_URL || 'http://127.0.0.1:47831/health'
// Starts an installed but stopped Connector (link registered by its installer from 1.3.3).
export const CONNECTOR_START_URL = 'gstr2tally-connector:start'
export const POLL_MS = 5000
// A refused loopback request is always logged by the browser, so an absent Connector is asked for less and less often.
export const retryDelay = misses => misses === 0 ? POLL_MS : Math.min(POLL_MS * 2 ** (misses - 1), 60000)

// One monitor for the whole page: every component shares one request, and nothing is sent while the tab is hidden.
export function createConnectorMonitor({ probe, setTimer = (f, ms) => setTimeout(f, ms), clearTimer = id => clearTimeout(id), hidden = () => globalThis.document?.hidden === true } = {}) {
  let health = null, misses = 0, timer = null, inFlight = null
  const listeners = new Set()
  const schedule = () => {
    clearTimer(timer); timer = null
    if (listeners.size && !hidden()) timer = setTimer(() => refresh(), retryDelay(misses))
  }
  const refresh = () => {
    if (inFlight) return inFlight
    clearTimer(timer); timer = null
    inFlight = Promise.resolve().then(probe).catch(() => null).then(next => {
      const lost = !next && misses === 0 && health !== null
      misses = next ? 0 : misses + 1
      // One missed answer (Connector restarting, PC waking up) is confirmed by a second before it counts as stopped.
      if (!lost) { health = next; listeners.forEach(listener => listener()) }
      return next
    }).finally(() => { inFlight = null; schedule() })
    return inFlight
  }
  return {
    get: () => health,
    // `fast`: the user just acted (retry, start, came back to the tab), so the next checks are quick again.
    refresh: ({ fast = false } = {}) => { if (fast) misses = Math.min(misses, 1); return refresh() },
    subscribe: listener => {
      listeners.add(listener)
      if (listeners.size === 1) refresh()
      return () => { listeners.delete(listener); if (!listeners.size) { clearTimer(timer); timer = null } }
    },
    visibility: () => { if (hidden()) { clearTimer(timer); timer = null } else if (listeners.size) { misses = Math.min(misses, 1); refresh() } },
  }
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

export const connectorMonitor = createConnectorMonitor({ probe: probeHealth })
globalThis.document?.addEventListener?.('visibilitychange', connectorMonitor.visibility)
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
