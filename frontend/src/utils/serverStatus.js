import { useSyncExternalStore } from 'react'
import { getConnectorStatus } from '../services/gstTallyApi'
import { connectorMonitor, createMonitor, watchPage } from './connectorMonitor.js'
import { deriveConnectorState } from './connectorState.js'

// The server's view of this account's Connector (/api/gst-tally/local-agent/status/), shared by the whole page.
export const serverStatusMonitor = watchPage(createMonitor({
  probe: () => getConnectorStatus({ signal: AbortSignal.timeout(15000) }),   // a hung request must not block later checks
  healthy: status => deriveConnectorState(status, connectorMonitor.get()).key === 'READY', keepLast: true, resetOnIdle: true, eventsOnly: true,
}))
// A change in what the local Connector reports (started, stopped, paired, Tally opened) is when the server answer can change.
const localState = () => { const h = connectorMonitor.get(); return h ? `${h.paired}|${h.tally?.reachable}|${h.tally?.serial}` : 'none' }
function subscribe(listener) {
  const stop = serverStatusMonitor.subscribe(listener)
  let seen = localState()
  const stopLocal = connectorMonitor.subscribe(() => {
    const next = localState()
    if (next !== seen) {
      seen = next
      serverStatusMonitor.refresh({ fast: true })
      // The Connector tells the server within about a second of the change; ask again shortly after so the page follows.
      for (const wait of [1200, 3000]) setTimeout(() => serverStatusMonitor.refresh(), wait)
    }
  })
  return () => { stopLocal(); stop() }
}
export const useServerStatus = () => useSyncExternalStore(subscribe, serverStatusMonitor.get, () => null)
// Call before an upload or other Connector-dependent action. Never blocks or fails the action itself.
export function checkConnectorNow() {
  connectorMonitor.refresh({ fast: true })
  serverStatusMonitor.refresh({ fast: true })
}
