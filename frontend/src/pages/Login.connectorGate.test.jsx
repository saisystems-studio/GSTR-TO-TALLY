// @vitest-environment jsdom
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'
import { test, expect, vi, beforeEach, afterEach } from 'vitest'

globalThis.IS_REACT_ACT_ENVIRONMENT = true
const detectTallySerial = vi.fn()
vi.mock('../services/nexusApi.js', () => ({
  getNexusConfig: () => Promise.resolve({ enabled: true, mode: 'UNIVERSAL' }), detectTallySerial: (...a) => detectTallySerial(...a),
  pairConnector: vi.fn(() => Promise.resolve({})), connectorPresence: vi.fn(), nexusRegister: vi.fn(), nexusLogin: vi.fn(),
  nexusForgot: vi.fn(), nexusReset: vi.fn(), nexusChangePassword: vi.fn(),
}))
vi.mock('../services/authApi.js', () => ({ clearSession: vi.fn(), loginAccount: vi.fn(), registerAccount: vi.fn(), requestPasswordResetCode: vi.fn(), resetPasswordWithCode: vi.fn() }))
import Login from './Login.jsx'

let container, root, health
beforeEach(() => {
  health = null
  detectTallySerial.mockReset()
  globalThis.fetch = vi.fn((url) => String(url).includes('health') && health
    ? Promise.resolve({ ok: true, json: () => Promise.resolve(health) }) : Promise.reject(new Error('refused')))
  document.body.innerHTML = ''; container = document.createElement('div'); document.body.appendChild(container); root = createRoot(container)
})
afterEach(async () => { await act(async () => root.unmount()) })

const settle = () => act(async () => { await new Promise(resolve => setTimeout(resolve, 50)) })
const button = match => [...document.querySelectorAll('button')].find(b => match.test(b.textContent))
const byTestId = id => document.querySelector(`[data-testid="${id}"]`)
async function openRegistration() {
  await act(async () => { root.render(<Login onLogin={() => {}} />) })
  await settle()
  await act(async () => { button(/register here/i).click() })
  await settle()
}

test('no Connector: registration stays locked and says so', async () => {
  detectTallySerial.mockResolvedValue({ detected: false, code: 'connector_offline', message: 'Connector Offline' })
  await openRegistration()
  expect(byTestId('connector-status').textContent).toContain('Connector not running')
  expect(byTestId('register-fields').disabled).toBe(true)
  expect(button(/create account$/i).closest('fieldset').disabled).toBe(true)
  expect(button(/^Retry$/)).toBeTruthy()
})

test('Retry after the Connector starts unlocks registration', async () => {
  detectTallySerial.mockResolvedValue({ detected: false, code: 'connector_offline', message: 'Connector Offline' })
  await openRegistration()
  health = { app: 'GSTR2TallyConnector', running: true, tally: { reachable: true, serial: '7001' } }
  detectTallySerial.mockResolvedValue({ detected: true, tally_serial: '7001' })
  await act(async () => { button(/^Retry$/).click() })
  await settle()
  expect(byTestId('connector-status').textContent).toContain('Connector connected')
  expect(byTestId('tally-status').textContent).toContain('TallyPrime connected')
  expect(byTestId('register-fields').disabled).toBe(false)
  expect(button(/create account$/i).disabled).toBe(false)
})

test('Connector running but TallyPrime closed: fields open, account creation still blocked', async () => {
  health = { app: 'GSTR2TallyConnector', running: true, tally: { reachable: false } }
  detectTallySerial.mockResolvedValue({ detected: false, code: 'tally_not_running', message: 'TallyPrime Not Connected.' })
  await openRegistration()
  expect(byTestId('register-fields').disabled).toBe(false)
  expect(byTestId('tally-status').textContent).toContain('TallyPrime disconnected')
  expect(button(/create account$/i).disabled).toBe(true)
})

test('something answering without a Connector health reply never counts as verified', async () => {
  globalThis.fetch = vi.fn((url, options) => Promise.resolve(options?.mode === 'no-cors' ? { ok: false, type: 'opaque' } : { ok: false, status: 503, json: () => Promise.resolve({ running: false }) }))
  detectTallySerial.mockResolvedValue({ detected: false, code: 'tally_not_running', message: 'x' })
  await openRegistration()
  expect(byTestId('connector-status').textContent).toContain('Connector not running')
  expect(byTestId('register-fields').disabled).toBe(true)
})
