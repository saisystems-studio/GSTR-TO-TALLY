import { classifyLocalHealth } from './connectorHealth.js'
// Pairing stages shown in the Tally Connection popup. Local Tally detection, server pairing and company verification stay separate.
export const PAIRING_TIMEOUT_MS = 90000
export const REASONS = {
  SIGN_IN_REQUIRED: ['Pairing Not Completed', 'This Connector is not linked to your account yet. Click Pair Connector to link it (no new sign-in needed while you are logged in).', 'retry'],
  TALLY_SERIAL_UNAVAILABLE: ['Tally Serial Not Available', 'TallyPrime did not report a license serial number. Activate TallyPrime and retry.', 'retry'],
  COMPANY_GSTIN_NOT_DETECTED: ['Connector Could Not Read GSTIN', 'The Connector could not read exactly one GSTIN from the company open in TallyPrime. Open the GST-registered company and retry. This is the Connector reading, separate from server verification.', 'retry'],
  MULTIPLE_COMPANIES_OPEN: ['Select GST-Registered Company', 'Several companies are open in TallyPrime. Keep only the GST-registered company open and retry.', 'retry'],
  TALLY_UNREACHABLE: ['Tally Not Reachable', 'TallyPrime is not reachable on this PC. Open TallyPrime and retry.', 'retry'],
  NO_COMPANY_OPEN: ['No Company Open', 'TallyPrime is running but no company is open. Open the GST-registered company and retry.', 'retry'],
  PAIRING_FAILED: ['Pairing Failed', 'The Connector could not complete pairing. Retry, or restart the Connector.', 'retry'],
  MULTIPLE_GST_REGISTRATIONS: ['Select GST Registration', 'This company has several GST registrations. Select the registration to use in TallyPrime and retry.', 'retry'],
  NEXUS_NOT_AUTHORIZED: ['Nexus Authorization Required', 'This account is not authorised for the Tally serial read from TallyPrime. Sign in with the account registered for this serial.', 'signin'],
  LICENSE_NOT_FOUND: ['License Not Found', 'No active license matches this account, Tally serial and company GSTIN.', 'retry'],
  ENROLLMENT_EXPIRED: ['Connector Enrollment Expired', 'The Connector is creating a fresh enrollment. Retry in a few seconds.', 'retry'],
  DEVICE_TRANSFER_REQUIRED: ['Device Transfer Required', 'This license is active on another device. Transfer it to continue.', 'retry'],
}

export function derivePairing({ health, status, pairError = '', elapsedMs = 0, offline = false, env = null } = {}) {
  const localTally = health?.tally?.reachable === true   // a stale serial never implies Tally is connected
  const base = { localTally, localLabel: localTally ? 'Local TallyPrime Connected' : 'Connecting to TallyPrime...' }
  if (!health?.running) return { ...base, stage: 'connector_missing', title: 'Connector Not Running', message: 'Start the GSTR2Tally Connector, then retry.', action: 'retry' }
  // The browser pairs with ONE backend; a Connector claiming against another one answers 202 forever. Say so instead of spinning.
  if (env && health.paired !== true) {
    const c = classifyLocalHealth(health, env)
    if (c?.code === 'backend_mismatch') return { ...base, stage: 'backend_mismatch', code: 'BACKEND_MISMATCH', title: 'Connector Uses a Different Server', message: c.message, action: 'retry' }
  }
  // Success only when the Connector holds credentials (health.paired) AND the server confirms the pairing.
  if (health.paired === true && (status?.connected || status?.pairing_persisted)) return { ...base, stage: 'paired', title: 'Connector Paired Successfully', message: '', action: null }
  if (health.paired === true) return { ...base, stage: 'verifying', title: 'Verifying Connector with your account...', message: '', action: null }
  if (pairError) return { ...base, stage: 'failed', title: 'Pairing Failed', message: pairError, action: 'retry' }
  const code = status?.claim_reason_code || health?.claim?.reason_code
  if (code && REASONS[code]) return { ...base, stage: 'action_required', code, title: REASONS[code][0], message: REASONS[code][1], action: REASONS[code][2] }
  if (status?.claim_reason) return { ...base, stage: 'action_required', code: 'COMPANY_VERIFICATION', title: 'Company Verification Required', message: status.claim_reason, action: 'retry' }
  if (offline) return { ...base, stage: 'failed', title: 'Unable to Reach Server', message: 'Internet Connection Required to pair the Connector.', action: 'retry' }
  if (elapsedMs >= PAIRING_TIMEOUT_MS) return { ...base, stage: 'timeout', title: 'Pairing Is Taking Longer Than Expected', message: 'The server has not answered yet. Check your internet connection and retry.', action: 'retry' }
  return { ...base, stage: 'pairing', title: 'Verifying Connector with your account...', message: '', action: null }
}

// After the backend accepts the pairing request the Connector still has to CLAIM credentials on its next loop (2-4 s).
// Poll the Connector's fresh local health (bounded) until it reports paired, or reports why it cannot (claim.reason_code).
// Verification is retried only when `paired` is genuinely confirmed. `readHealth` must return a fresh health object or null.
export async function awaitPairingConfirmed(readHealth, { intervalMs = 1500, timeoutMs = 20000, sleep = ms => new Promise(r => setTimeout(r, ms)) } = {}) {
  const started = Date.now()
  let last = null
  while (Date.now() - started < timeoutMs) {
    last = await readHealth()
    if (last?.paired === true) return { paired: true, health: last }
    const code = last?.claim?.reason_code
    if (code && code !== 'SIGN_IN_REQUIRED') return { paired: false, reason: code, health: last }
    await sleep(intervalMs)
  }
  return { paired: false, reason: 'PAIRING_TIMEOUT', health: last }
}
