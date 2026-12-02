import { LOCAL_NETWORK_HELP, localNetworkPermission } from './localNetwork.js'

const DEFAULT_TIMEOUT_MS = 4000
// Says why the Connector on THIS PC cannot be reached: which URL was tried, from which page, and what came back.
// Run only when the Connector already looks missing; returns { ok, code, url, pageOrigin, error, hint }.
export async function diagnoseConnector(url, { fetcher = (...a) => fetch(...a), permission = localNetworkPermission, pageOrigin = globalThis.location?.origin || '', timeoutMs = DEFAULT_TIMEOUT_MS } = {}) {
  const target = new URL(url, pageOrigin || 'http://127.0.0.1').href
  const result = (code, error, hint) => ({ ok: code === 'ok', code, url: target, pageOrigin, error, hint })
  const attempt = async init => {
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), timeoutMs)
    try { return await fetcher(url, { cache: 'no-store', signal: controller.signal, ...init }) } finally { clearTimeout(timer) }
  }
  let failure
  try {
    const response = await attempt()
    if (!response.ok) return result('http_error', `HTTP ${response.status}`, 'Nothing healthy is answering. Start or repair the Connector on this computer.')
    const data = await response.json().catch(() => null)
    if (data?.app === 'GSTR2TallyConnector') return result('ok', '', '')
    return result('wrong_program', 'The answer did not come from the GSTR2Tally Connector.', 'Another program is using the Connector port. Close it, then restart the Connector.')
  } catch (error) { failure = error }
  const state = await permission()
  if (LOCAL_NETWORK_HELP[state]) return result('permission', `Browser local network permission: ${state}`, LOCAL_NETWORK_HELP[state])
  if (failure?.name === 'AbortError') return result('timeout', `No answer within ${timeoutMs / 1000} s`, 'Security software may be holding the request, or the Connector is stuck. Allow it, restart the Connector, and retry.')
  // An opaque request succeeds when something is listening but refuses this website address, and fails when nothing is.
  try {
    await attempt({ mode: 'no-cors' })
    return result('origin_blocked', failure?.message || 'Blocked by CORS', `A program is listening but does not allow ${pageOrigin}. Open GSTR2Tally at its official address (check www / http / https), or update the Connector.`)
  } catch {
    return result('not_listening', failure?.message || 'Connection failed', 'Nothing is listening on this computer. Install the Connector here, then start it. Each computer needs its own installation.')
  }
}
