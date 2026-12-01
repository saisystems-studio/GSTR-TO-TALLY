// @vitest-environment jsdom
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'
import { test, expect, vi, beforeEach, afterEach } from 'vitest'

globalThis.IS_REACT_ACT_ENVIRONMENT = true
const getNexusConfig = vi.fn()
vi.mock('../services/nexusApi.js', () => ({
  getNexusConfig: (...a) => getNexusConfig(...a), detectTallySerial: vi.fn(() => Promise.resolve({ detected: false, message: 'x' })),
  pairConnector: vi.fn(), nexusLogin: vi.fn(), nexusForgot: vi.fn(), nexusReset: vi.fn(), nexusChangePassword: vi.fn(),
  registerNexus: vi.fn(), detectVerifiedSerial: vi.fn(() => Promise.resolve({ detected: false, message: 'x' })), CONFIG_TIMEOUT_MS: 8000,
}))
vi.mock('../services/authApi.js', () => ({ clearSession: vi.fn(), loginAccount: vi.fn(), registerAccount: vi.fn(), requestPasswordResetCode: vi.fn(), resetPasswordWithCode: vi.fn(), detectVerifiedSerial: vi.fn(() => Promise.resolve({ detected: false, message: 'x' })) }))
import Login from './Login.jsx'

let container, root
beforeEach(() => {
  getNexusConfig.mockReset()
  globalThis.fetch = vi.fn(() => Promise.reject(new Error('offline')))
  document.body.innerHTML = ''; container = document.createElement('div'); document.body.appendChild(container); root = createRoot(container)
})
afterEach(async () => { await act(async () => root.unmount()) })

const text = () => document.body.textContent
const mount = async () => { await act(async () => { root.render(<Login onLogin={() => {}} />) }) }

test('loading: shows an indicator and NO legacy/any form while config is pending', async () => {
  getNexusConfig.mockReturnValue(new Promise(() => {}))
  await mount()
  expect(document.querySelector('[data-testid="auth-config-loading"]')).not.toBeNull()
  expect(document.querySelector('input[name="identifier"]')).toBeNull()
  expect(document.querySelector('input[name="password"]')).toBeNull()
  expect(document.querySelector('form')).toBeNull()                       // nothing can be submitted before config is confirmed
})

test('successful Universal config: login shows User ID + Password', async () => {
  getNexusConfig.mockResolvedValue({ enabled: true, mode: 'UNIVERSAL' })
  await mount()
  expect(text()).toContain('User ID (Tally Serial Number)')
  expect(text()).not.toContain('Email / Phone Number')
  expect(document.querySelector('input[name="password"]')).not.toBeNull()
  expect(document.querySelector('[data-testid="auth-config-loading"]')).toBeNull()
})

test('Universal registration: Name, Email, Contact, detected serial; never Password / Confirm Password', async () => {
  getNexusConfig.mockResolvedValue({ enabled: true, mode: 'UNIVERSAL' })
  await mount()
  const toRegister = [...document.querySelectorAll('button')].find(b => /create account|register|sign up/i.test(b.textContent))
  await act(async () => { toRegister?.click() })
  expect(text()).toContain('Tally Serial Number (User ID)')
  const download = document.querySelector('[data-testid="download-connector"]')
  expect(download.textContent).toBe('Download Connector')
  expect(download.getAttribute('href')).toBe('/gstr2tally/downloads/GSTR2TallyConnectorSetup.exe')
  expect(text()).not.toMatch(/Confirm Password/)
  expect(document.querySelector('input[name="confirm_password"]')).toBeNull()
  expect(document.querySelector('input[name="password"]')).toBeNull()
})

test('API failure: "Unable to connect to licensing server" + Retry, no forms, no legacy fallback; Retry recovers', async () => {
  getNexusConfig.mockRejectedValueOnce(new Error('HTTP 500'))
  await mount()
  expect(text()).toContain('Unable to connect to licensing server')
  expect(document.querySelector('form')).toBeNull()
  expect(text()).not.toContain('Email / Phone Number')
  getNexusConfig.mockResolvedValue({ enabled: true, mode: 'UNIVERSAL' })
  await act(async () => { [...document.querySelectorAll('button')].find(b => b.textContent === 'Retry').click() })
  expect(text()).toContain('User ID (Tally Serial Number)')
  expect(text()).not.toContain('Unable to connect to licensing server')
})

test('timeout: a rejected (timed-out) config shows the same error state', async () => {
  getNexusConfig.mockRejectedValue(new Error('Unable to connect to licensing server (timed out).'))
  await mount()
  expect(document.querySelector('[data-testid="auth-config-error"]')).not.toBeNull()
  expect(document.querySelector('form')).toBeNull()
})
