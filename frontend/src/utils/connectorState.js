// The one owner of the Connector UI state. Pure functions: a status payload (plus, when the browser can reach it, what the
// Connector on this PC says over loopback) goes in; one state with its message and action comes out.
export const STALE_AFTER_MS = 2 * 60 * 1000
export const PAIR_POLL_MS = 2000
export const PAIR_TIMEOUT_MS = 45000
export const PAIR_TIMEOUT_MESSAGE = 'Pairing didn’t complete. Make sure the Connector app is running, then try again.'

// errors[].code / verification_result -> [title, what the user should do]
export const CODE_MESSAGES = {
  CONNECTOR_NOT_PAIRED: ['Connector Not Paired', 'The Connector on this PC is not paired with this browser. Click Pair Connector.'],
  CONNECTOR_NOT_FOUND: ['Connector Not Paired', 'No Connector is paired with this browser. Start the Connector, then click Pair Connector.'],
  CONNECTOR_NOT_RUNNING: ['Connector Not Running', 'Open the GSTR2Tally Connector on this PC, then click Retry.'],
  CONNECTOR_OFFLINE: ['Connector Not Running', 'Open the GSTR2Tally Connector on this PC, then click Retry.'],
  TALLY_NOT_CONNECTED: ['Tally Not Connected', 'Open TallyPrime with the required company, then click Retry.'],
  TALLY_NOT_RUNNING: ['TallyPrime Not Running', 'Open TallyPrime with the correct company, then click Retry.'],
  NO_COMPANY_OPEN: ['Open a Tally Company', 'TallyPrime is running but no company is loaded. Open the correct company, then click Retry.'],
  MULTIPLE_COMPANIES_OPEN: ['Several Companies Open', 'Keep only the required company open in TallyPrime, then click Retry.'],
  COMPANY_GSTIN_NOT_DETECTED: ['Company GSTIN Not Detected', 'Check the GST registration of the open company in TallyPrime, then click Retry.'],
  TALLY_LICENSE_DATA_UNAVAILABLE: ['Tally License Could Not Be Read', 'The TallyPrime serial could not be read. Check that TallyPrime is open and its license is active.'],
}

const VIEWS = {
  CHECKING: ['Checking the Connector…', 'Waiting for the Connector status.', null],
  NOT_INSTALLED: ['Connector Not Installed on This Device', 'Download and install the GSTR2Tally Connector, then click Retry.', 'download'],
  NOT_RUNNING: ['Connector Installed but Not Running', 'Open the GSTR2Tally Connector app on this PC, then click Retry.', 'start'],
  STALE: ['Connector May Have Stopped', '', 'start'],
  NOT_PAIRED: [...CODE_MESSAGES.CONNECTOR_NOT_PAIRED, 'pair'],
  TALLY_UNREACHABLE: ['Paired, but Tally Is Not Reachable', CODE_MESSAGES.TALLY_NOT_RUNNING[1], 'retry'],
  NO_COMPANY: [...CODE_MESSAGES.NO_COMPANY_OPEN, 'retry'],
  ATTENTION: ['Verification Required', 'Resolve the issue shown, then click Retry.', 'retry'],
  READY: ['Connector Ready', 'The Connector is paired and TallyPrime is ready.', null],
}

export function timeAgo(ms) {
  const minutes = Math.floor(ms / 60000)
  if (minutes < 60) return `${minutes} minute${minutes === 1 ? '' : 's'}`
  const hours = Math.floor(minutes / 60)
  if (hours < 48) return `${hours} hour${hours === 1 ? '' : 's'}`
  return `${Math.floor(hours / 24)} days`
}

// Accepts both server shapes: the verification result (nested `connector`) and /local-agent/status/ (flat fields).
function readFields(status, local) {
  const nested = status?.connector
  if (!status || (!nested && typeof status.connector_known !== 'boolean')) return null
  const fields = {
    known: status.connector_known ?? Boolean(nested?.paired),
    running: Boolean(nested ? nested.running : status.connected),
    paired: Boolean(nested ? nested.paired : status.pairing_persisted ?? status.connector_known),
    reachable: Boolean(nested ? nested.tally_reachable : status.tally_reachable),
    open: Boolean(nested ? nested.company_open : status.company_open),
    lastSeen: status.last_seen_at || null,
    ready: (status.ready ?? status.verified) === true,
  }
  // A Connector answering on this PC is installed and running even if the server has never heard from it; if it says it is
  // unpaired, that wins unless the server is receiving from a paired Connector right now (loopback answer lagging).
  if (local) {
    if (local.paired === false && !(fields.running && fields.paired)) fields.paired = false
    if (!fields.running) { fields.running = true; if (local.paired !== true) fields.paired = false }
  }
  return fields
}

export function deriveConnectorState(status, local = null, now = Date.now()) {
  const fields = readFields(status, local)
  const codes = [status?.verification_result, ...(status?.errors || []).map(error => error.code)].filter(Boolean)
  const view = (key, extra = {}) => {
    const [title, message, action] = VIEWS[key]
    return {
      key, title, message, action, paired: Boolean(fields?.paired), downloadUrl: status?.download_url || '',
      issues: (status?.errors || []).map(error => ({ code: error.code, title: CODE_MESSAGES[error.code]?.[0] || 'Verification Issue', message: CODE_MESSAGES[error.code]?.[1] || error.message })),
      ...extra,
    }
  }
  if (!fields) return view('CHECKING')
  if (!fields.running) {
    if (!fields.known && !fields.lastSeen) return view('NOT_INSTALLED')
    const age = fields.lastSeen ? now - Date.parse(fields.lastSeen) : NaN
    if (age > STALE_AFTER_MS) return view('STALE', { message: `The Connector was last seen ${timeAgo(age)} ago and may have stopped. Open it on this PC, then click Retry.` })
    return view('NOT_RUNNING')
  }
  if (!fields.paired) return view('NOT_PAIRED')
  if (!fields.reachable) return view('TALLY_UNREACHABLE')
  const primary = codes.find(code => CODE_MESSAGES[code])
  if (!fields.open) {
    return primary === 'MULTIPLE_COMPANIES_OPEN'
      ? view('NO_COMPANY', { title: CODE_MESSAGES[primary][0], message: CODE_MESSAGES[primary][1] }) : view('NO_COMPANY')
  }
  if (fields.ready) return view('READY')
  // Connection is fine but something else blocks the import: the reported code decides the banner.
  const code = codes[0]
  const known = CODE_MESSAGES[code]
  const detail = (status.errors || []).find(error => error.code === code)?.message || status.errors?.[0]?.message || status.message
  return view('ATTENTION', { title: known?.[0] || VIEWS.ATTENTION[0], message: known?.[1] || detail || VIEWS.ATTENTION[1] })
}

// One pairing request, then status checks every 2 s until the Connector is paired, reports why it cannot be, or 45 s pass.
// This is the only place that polls on a short timer. Errors from `pair` are thrown to the caller.
export async function runPairing({ pair, readStatus, readLocal = async () => null, intervalMs = PAIR_POLL_MS, timeoutMs = PAIR_TIMEOUT_MS,
  sleep = ms => new Promise(resolve => setTimeout(resolve, ms)), now = () => Date.now() }) {
  await pair()
  const deadline = now() + timeoutMs
  let status = null
  while (now() < deadline) {
    let timer
    const answer = await Promise.race([
      Promise.all([readStatus(), readLocal()]).catch(() => [null, null]),
      new Promise(resolve => { timer = setTimeout(resolve, deadline - now(), null) }),   // a hung check cannot outlast the limit
    ])
    clearTimeout(timer)
    if (!answer) break
    const [next, local] = answer
    status = next || status
    if (next && deriveConnectorState(next, local).paired) return { paired: true }
    const reason = next?.claim_reason_code || local?.claim?.reason_code
    if (reason && reason !== 'SIGN_IN_REQUIRED') return { paired: false, reason, detail: next?.claim_reason || '' }
    await sleep(intervalMs)
  }
  return { paired: false, reason: 'PAIRING_TIMEOUT' }
}
