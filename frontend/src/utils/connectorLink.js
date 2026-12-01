// Re-links an already paired Connector on this PC to the browser the user is signed in with. The Connector proves itself over
// loopback by answering a server challenge; nothing secret passes through the page.
export async function relinkConnector(api, healthUrl, fetcher = fetch) {
  const { challenge } = await api({})
  const response = await fetcher(`${healthUrl}?challenge=${encodeURIComponent(challenge)}`, { cache: 'no-store' })
  const health = response.ok ? await response.json() : null
  if (!health?.link) throw Object.assign(new Error('This PC\'s Connector is paired, but not with this browser. Download and install the latest Connector over the present one to reconnect automatically.'), { code: 'CONNECTOR_UPDATE_REQUIRED' })
  return api({ challenge, ...health.link })
}

export async function switchConnectorAccount({ challenge, switch_ticket: ticket }, healthUrl, fetcher = fetch) {
  const response = await fetcher(healthUrl.replace(/\/health$/, '/switch'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ challenge, ticket }) })
  if (response.status !== 202) throw new Error('The Connector did not accept the account switch. Retry.')
}
