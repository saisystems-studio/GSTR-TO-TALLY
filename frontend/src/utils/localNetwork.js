// Chrome and Edge ask the user before a website may reach programs on the same PC. A refused permission looks exactly like
// "nothing is listening", so it is asked for by name. 'denied' | 'prompt' | 'granted' | 'unsupported'
export async function localNetworkPermission(permissions = globalThis.navigator?.permissions) {
  for (const name of ['loopback-network', 'local-network-access']) {
    try { return (await permissions.query({ name })).state } catch { /* this browser does not know the name */ }
  }
  return 'unsupported'
}

// While the browser is asking the user, giving up would withdraw the question: wait for the answer.
export const probeTimeout = async () => (await localNetworkPermission()) === 'prompt' ? 60000 : 1500

export const LOCAL_NETWORK_HELP = {
  denied: 'This browser is blocking GSTR2Tally from reaching the Connector on this PC. Click the icon left of the web address, allow "Local network access" (apps on this device), then reload.',
  prompt: 'Your browser is asking permission to reach apps on this device. Choose Allow so GSTR2Tally can find the Connector, then click Retry.',
}
