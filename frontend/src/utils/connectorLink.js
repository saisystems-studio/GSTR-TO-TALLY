import { connectorServesOtherBackend } from './connectorHealth.js'

// Re-links an already paired Connector on this PC to the browser the user is signed in with. The Connector proves itself over
// loopback by answering a server challenge; nothing secret passes through the page.
// Connectors from 1.3.1 answer the re-link challenge; only older ones need the installer run over them.
export const LINK_MIN_VERSION = '1.3.1'
const versionBelow = (value, min) => {
  const a = String(value || '0').split('.').map(Number), b = min.split('.').map(Number)
  for (let i = 0; i < b.length; i += 1) if ((a[i] || 0) !== b[i]) return (a[i] || 0) < b[i]
  return false
}
const pageEnv = () => ({ origin: globalThis.location?.origin || '', backendOrigin: import.meta.env?.VITE_BACKEND_ORIGIN || '' })
const fail = (code, message, extra = {}) => Object.assign(new Error(message), { code, ...extra })

// Why the Connector on this PC gave no re-link proof. Only a Connector too old to give one is asked to be reinstalled:
// an installed, current Connector is always reused.
export function relinkRefusal(health, env = pageEnv()) {
  if (!health) return fail('CONNECTOR_OFFLINE', 'The Connector on this PC did not answer. Start the GSTR2Tally Connector, then Retry.')
  if (connectorServesOtherBackend(health, env)) {
    const local = /^https?:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/.test(health.server.origin)
    return fail('CONNECTOR_OTHER_BACKEND', `The Connector installed on this PC is working, but it is paired with ${health.server.origin}, not with the GSTR2Tally server this page uses. `
      + (local || env.backendOrigin ? 'Open GSTR2Tally from that address; there is no need to reinstall the Connector.'
        : `Open GSTR2Tally at ${health.server.origin.replace(/\/+$/, '')}/gstr2tally/ to use it; there is no need to reinstall the Connector.`), { serverOrigin: health.server.origin })
  }
  if (health.paired === false) return fail('CONNECTOR_PAIRING', 'The Connector on this PC is starting a new pairing. It connects by itself in a few seconds.')
  if (versionBelow(health.version, LINK_MIN_VERSION)) {
    return fail('CONNECTOR_UPDATE_REQUIRED', `This PC's Connector (version ${health.version || 'unknown'}) is too old to reconnect to a new browser. Install the latest Connector over it once; it keeps its pairing.`)
  }
  return fail('CONNECTOR_LINK_PENDING', 'The Connector is installed and paired but has not answered the reconnect check yet. It retries by itself; you can also click Retry.')
}

export async function relinkConnector(api, healthUrl, fetcher = fetch, env = pageEnv()) {
  const { challenge } = await api({})
  let health = null
  try {
    const response = await fetcher(`${healthUrl}?challenge=${encodeURIComponent(challenge)}`, { cache: 'no-store' })
    health = response.ok ? await response.json() : null
  } catch { health = null }
  if (!health?.link) throw relinkRefusal(health, env)
  return api({ challenge, ...health.link })
}

export async function switchConnectorAccount({ challenge, switch_ticket: ticket }, healthUrl, fetcher = fetch) {
  const response = await fetcher(healthUrl.replace(/\/health$/, '/switch'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ challenge, ticket }) })
  if (response.status !== 202) throw new Error('The Connector did not accept the account switch. Retry.')
}
