import { test, expect } from 'vitest'
import http from 'node:http'

// Real HTTP request on the wire (not a mocked fetch body): what a browser Network tab would show.
const store = new Map()
globalThis.localStorage = { getItem: k => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)), removeItem: k => store.delete(k) }
globalThis.sessionStorage = globalThis.localStorage

test('wire payload: omitted on first login, true on OK, false on Cancel', async () => {
  const raw = []
  const server = http.createServer((req, res) => { let b = ''; req.on('data', c => { b += c }); req.on('end', () => { raw.push(b); res.setHeader('Content-Type', 'application/json'); res.end('{"access":"a","refresh":"r","user":{}}') }) })
  await new Promise(r => server.listen(0, '127.0.0.1', r))
  const port = server.address().port
  const realFetch = globalThis.fetch
  globalThis.fetch = (url, init) => realFetch(`http://127.0.0.1:${port}${url}`, init)
  try {
    const { nexusLogin } = await import('./nexusApi.js')
    await nexusLogin('900000001', 'p'); await nexusLogin('900000001', 'p', true); await nexusLogin('900000001', 'p', false)
  } finally { globalThis.fetch = realFetch; server.close() }
  expect(raw[0]).not.toContain('confirm_transfer')
  expect(raw[1]).toContain('"confirm_transfer":true')
  expect(raw[2]).toContain('"confirm_transfer":false')
})
