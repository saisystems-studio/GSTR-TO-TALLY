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

export function step3Rows(result, local) {
  const value = input => input === null || input === undefined || input === '' ? 'Not detected' : input
  const usage = item => item?.limit == null ? 'Not configured' : `${item.used}/${item.limit} Used`
  // `local` = what the Connector itself read from TallyPrime. It only EXPLAINS a server-side miss; it never turns a failed check into a pass.
  const localOn = Boolean(local?.tally?.reachable)
  const localGstin = /^[0-9A-Z]{15}$/.test(local?.tally?.gstin || '') ? local.tally.gstin : ''
  const connected = result.tally_connected ? 'Connected' : localOn ? 'Connected locally (Connector pairing pending)' : 'Disconnected'
  return [
    ['Tally Connection', 'Connected', connected, result.tally_connected, 'Tally Connected'],
    ['Company GSTIN', value(result.company?.source_gstin), result.company?.tally_gstin ? result.company.tally_gstin : localGstin ? `${localGstin} (read locally${local.tally.company ? ': ' + local.tally.company : ''})` : value(''), result.company?.gstin_match, 'Correct Company Opened — Company GSTIN Verified'],
    ['Tally License', result.tally_license?.registered_serial || 'Not Configured', result.tally_license?.detected_serial ? result.tally_license.detected_serial : local?.tally?.serial ? `${local.tally.serial} (read locally)` : value(''), result.tally_license?.match, 'Registered Tally License In Use'],
    ['Product Limit', result.product?.limit ?? 'Not Configured', usage(result.product), result.product?.allowed, 'Product Allowed'],
    ['Connector Pairing', 'Paired', pairingState(result, local).detail, pairingState(result, local).ok, 'Connector Paired'],
  ]
}
