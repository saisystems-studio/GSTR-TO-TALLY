export function step3Ready(result) {
  return result?.ready === true && result.tally_connected === true
    && result.company?.gstin_match === true && result.tally_license?.match === true
    && result.product?.allowed === true && result.device?.authorized === true
    && result.device?.limit_allowed === true && result.errors?.length === 0
}

// Connector pairing is judged from the Connector's own report when the browser can reach it. If the Connector says it is NOT
// paired, verification cannot be complete (the server snapshot may come from a stale/other agent). If the Connector cannot be
// reached from the browser, the server-verified live agent (tally_connected) is the only evidence; nothing is assumed.
export function pairingState(result, local) {
  // The server's verified live agent is bound to THIS user + browser + licensed device (find_agent), so it is the authoritative
  // proof of persisted pairing. A stale/lagging loopback `paired:false` must not contradict it.
  if (result?.tally_connected === true && result?.device?.authorized === true) return { ok: true, detail: 'Paired (server-verified)' }
  if (local && local.paired === false) return { ok: false, detail: 'Not paired — click Pair Connector' }
  if (local && local.paired === true) return { ok: true, detail: 'Paired' }
  return result?.tally_connected === true ? { ok: true, detail: 'Paired (server-verified)' } : { ok: false, detail: 'Connector not responding' }
}

// One result model for the dialog, the headline and Confirm & Continue: every mandatory row must pass.
export function step3Complete(result, local) {
  return step3Ready(result) && pairingState(result, local).ok
}

// The ten verification statuses: [label, expected, detected, passed, meaning].
export function step3Rows(result, local) {
  const value = input => input === null || input === undefined || input === '' ? 'Not detected' : input
  // `local` = what the Connector itself read from TallyPrime. It only EXPLAINS a server-side miss; it never turns a failed check
  // into a pass. A live, server-verified Connector proves the process is installed and running even when this browser may not
  // call loopback; `connector` is null when the server reads Tally without one.
  const server = result.connector
  const viaServer = Boolean(server?.running || result.tally_connected)
  const running = Boolean(local || viaServer)
  const installed = running || Boolean(server?.paired)
  const pairing = pairingState(result, local)
  const reachable = Boolean(server ? server.tally_reachable : result.tally_connected)
  const companyOpen = Boolean(server ? server.company_open : result.tally_connected)
  const waiting = local?.paired === false ? ' (read locally, pairing pending)' : ' (read locally)'
  const tally = local?.tally
  const localGstin = /^[0-9A-Z]{15}$/.test(tally?.gstin || '') ? tally.gstin : ''
  const gstin = result.company?.tally_gstin || ''
  const name = result.company?.name || ''
  const serial = result.tally_license?.detected_serial || ''
  const edition = result.edition || (tally?.license?.edition ? `TallyPrime ${tally.license.edition}` : '')
  const tallyText = reachable ? 'Connected' : tally?.reachable ? `Connected${waiting}` : running && (tally || server) ? 'TallyPrime Not Running' : 'Not detected'
  const companyText = companyOpen ? name || 'Open' : tally?.company ? `${tally.company}${waiting}`
    : tally?.companies_open > 1 ? 'Several companies open' : reachable || tally?.reachable ? 'Open a Tally Company' : 'Not detected'
  const gstinText = gstin ? gstin + (name ? ` (${name})` : '') : localGstin ? localGstin + waiting : 'Not detected'
  const serialText = (serial || (tally?.serial ? tally.serial + waiting : 'Not detected')) + ((serial || tally?.serial) && edition ? ` - ${edition}` : '')
  const limit = result.product?.limit
  const usage = limit == null ? 'Not configured' : `${result.product.used}/${limit} Used`
  const device = Boolean(result.device?.authorized && result.device?.limit_allowed !== false)
  const ready = step3Complete(result, local)
  return [
    ['Connector Installed', 'Installed', installed ? 'Installed' : 'Not detected', installed],
    ['Connector Running', 'Running', running ? 'Running' + (local?.version ? ` (${local.version})` : '') : 'Connector Not Running', running],
    ['Connector Paired', 'Paired', pairing.detail, pairing.ok],
    ['TallyPrime Reachable', 'Connected', tallyText, reachable],
    ['Company Open', 'One company open', companyText, companyOpen],
    ['Company GSTIN Detected', value(result.company?.source_gstin), gstinText, Boolean(result.company?.gstin_match)],
    ['Actual Tally Serial Detected', result.tally_license?.registered_serial || 'Any (read from TallyPrime)', serialText, Boolean(result.tally_license?.match)],
    [result.license_source === 'nexus' ? 'Nexus License Valid' : 'Product License Valid', 'Active', result.license_source === 'nexus'
      ? (result.product?.allowed ? 'Active' + (result.expiry_date ? ` until ${String(result.expiry_date).slice(0, 10)}` : '') : value(result.status)) : usage, Boolean(result.product?.allowed)],
    ['Device Authorized', 'Authorized', device ? 'Authorized' : 'Not authorized', device],
    ['Ready for Import', 'Ready', ready ? 'Ready' : 'Not ready', ready],
  ]
}

// The GST portal's GSTR-2A/2B CSV/Excel exports often carry no company GSTIN at all (only supplier GSTINs), so Company
// Verification ends with SOURCE_COMPANY_GSTIN_MISSING. The backend never borrows the open Tally company's GSTIN on its own;
// this offers it to the user as an explicit choice instead. Returns null unless that exact situation applies.
export function missingSourceGstinChoice(companyResult) {
  if (!companyResult || companyResult.company_verified) return null
  if ((companyResult.company_error || companyResult.verification_result) !== 'SOURCE_COMPANY_GSTIN_MISSING') return null
  const gstin = String(companyResult.current_tally_company_gstin || '').trim().toUpperCase()
  if (!/^[0-9]{2}[A-Z0-9]{13}$/.test(gstin)) return null
  return { gstin, companyName: String(companyResult.current_tally_company_name || '').trim() }
}
