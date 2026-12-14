// @vitest-environment jsdom
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'
import { test, expect, vi, beforeEach, afterEach } from 'vitest'

globalThis.IS_REACT_ACT_ENVIRONMENT = true
const connectorPresence = vi.fn()
const detectTallySerial = vi.fn()
vi.mock('../services/nexusApi.js', () => ({
  getNexusConfig: vi.fn(() => Promise.resolve({ enabled: true, mode: 'UNIVERSAL' })),
  detectTallySerial: (...a) => detectTallySerial(...a),
  connectorPresence: (...a) => connectorPresence(...a),
  pairConnector: vi.fn(), nexusLogin: vi.fn(), CONFIG_TIMEOUT_MS: 8000,
}))
vi.mock('../services/authApi.js', () => ({ clearSession: vi.fn(), loginAccount: vi.fn(), registerAccount: vi.fn(), requestPasswordResetCode: vi.fn(), resetPasswordWithCode: vi.fn() }))
import Login from './Login.jsx'

let root, container
const health = { app: 'GSTR2TallyConnector', running: true, paired: true, version: '1.3.2', tally: { reachable: true, serial: '776776311' } }
const pass = ms => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
const button = match => [...document.querySelectorAll('button')].find(b => match.test(b.textContent))
beforeEach(() => {
  vi.useFakeTimers()
  globalThis.fetch = vi.fn(url => Promise.resolve({ ok: true, json: () => Promise.resolve(String(url).includes('challenge=') ? { ...health, link: { agent_id: 1, signature: 's' } } : health) }))
  connectorPresence.mockImplementation(body => Promise.resolve(body.challenge ? { present: true } : { challenge: 'c' }))
  document.body.innerHTML = ''; container = document.createElement('div'); document.body.appendChild(container); root = createRoot(container)
})
afterEach(async () => { await act(async () => root.unmount()); vi.useRealTimers() })

test('a paired Connector is re-linked again while the server does not confirm the serial', async () => {
  // First link succeeds but the server does not confirm yet (Connector report late, link dropped from its cache):
  // the page must keep re-linking by itself instead of showing "verifying" forever.
  let links = 0
  connectorPresence.mockImplementation(body => { if (body.challenge) { links += 1; return Promise.resolve({ present: true }) } return Promise.resolve({ challenge: 'c' }) })
  detectTallySerial.mockImplementation(() => Promise.resolve(links >= 2 ? { detected: true, tally_serial: '776776311' } : { detected: false, code: 'connector_offline', message: 'x' }))
  await act(async () => { root.render(<Login onLogin={() => {}} />) })
  await pass(10)
  await act(async () => { button(/register here/i).click() })
  await pass(50)
  expect(links).toBe(1)
  await pass(60000)
  expect(links).toBeGreaterThanOrEqual(2)
  expect(container.textContent).not.toMatch(/verifying/i)
  const calls = links
  await pass(120000)
  expect(links).toBe(calls)   // verified: no further re-links
})
