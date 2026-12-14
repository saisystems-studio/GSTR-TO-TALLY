// Pure classification of what the local Connector itself reports. Local detection never implies server verification.
export function classifyLocalHealth(health, env = {}) {
  const local = health.tally
  // A serial read proves TallyPrime answered, so 'not connected' only applies when no serial was read.
  if (local && !local.reachable && !local.serial) return { detected: false, code: 'tally_not_running', message: 'TallyPrime Not Connected. Open TallyPrime with a company and retry.' }
  if (local && local.reachable && !local.serial) return { detected: false, code: 'tally_license_unavailable', message: 'TallyPrime is connected but does not expose a license serial number (Educational Mode or not activated). Activate it and retry.' }
  const srv = health.server
  if (local?.serial && srv?.origin) {
    const { expected, isLoop } = backendTarget(env)
    if (connectorServesOtherBackend(health, env)) return { detected: false, code: 'backend_mismatch', tally_serial: local.serial, message: expected
      ? `Connector Needs Repair: the Connector reports to ${srv.origin}, but GSTR2Tally uses ${expected}. Close that Connector (Task Manager > GSTR2TallyConnector) and reopen GSTR2Tally, or run GSTR2Tally Setup to repair.`
      : `Backend Mismatch: the installed Connector reports to ${srv.origin}, but this page uses ${isLoop(env.origin) ? 'the local' : 'the production'} backend. Run the Connector in ${isLoop(env.origin) ? 'developer mode (GSTR_CONNECTOR_DEV_ORIGIN=http://127.0.0.1:8000)' : 'production mode'} and retry.` }
    if (typeof srv.last_status === 'number') return { detected: false, code: 'connector_server_error', tally_serial: local.serial, message: `The Connector cannot register with ${srv.origin} (HTTP ${srv.last_status}). Update the Connector to the latest version or check the server configuration.` }
  }
  if (local?.serial) return { detected: false, code: 'awaiting_server', tally_serial: local.serial, message: 'Detected locally from TallyPrime. Not verified yet: waiting for the server (Nexus authorization / Connector pairing).' }
  return null
}

const isLoopOrigin = value => /^https?:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/.test(value || '')
function backendTarget(env = {}) {
  return { expected: (env.backendOrigin || '').replace(/\/+$/, ''), isLoop: isLoopOrigin }
}
// True when the Connector on this PC reports to a different GSTR2Tally backend than the one this page uses (for example
// the installed production Connector seen from a local development page). Such a Connector is installed and working; this
// page simply cannot use it, and reinstalling it changes nothing.
// UI origin, API backend and Connector backend are three different things. A Desktop build is served from a loopback UI
// origin but talks to the PRODUCTION backend, so it compares the Connector against that configured backend, never the UI origin.
export function connectorServesOtherBackend(health, env = {}) {
  const origin = health?.server?.origin
  if (!origin) return false
  const { expected } = backendTarget(env)
  return expected ? origin.replace(/\/+$/, '') !== expected : isLoopOrigin(env.origin) !== isLoopOrigin(origin)
}
