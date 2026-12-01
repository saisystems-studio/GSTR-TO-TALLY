// @vitest-environment jsdom
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'
import { test, expect, vi, beforeEach, afterEach } from 'vitest'

globalThis.IS_REACT_ACT_ENVIRONMENT = true
const pairConnector = vi.fn()
vi.mock('../services/nexusApi.js', () => ({
  getNexusConfig: vi.fn(() => Promise.resolve({ enabled: true, mode: 'UNIVERSAL' })),
  detectTallySerial: vi.fn(() => Promise.resolve({ detected: false, code: 'connector_waiting', message: 'x' })),
  pairConnector: (...a) => pairConnector(...a), nexusLogin: vi.fn(), CONFIG_TIMEOUT_MS: 8000,
}))
vi.mock('../services/authApi.js', () => ({ clearSession: vi.fn(), loginAccount: vi.fn(), registerAccount: vi.fn(), requestPasswordResetCode: vi.fn(), resetPasswordWithCode: vi.fn() }))
import Login from './Login.jsx'

let root, container, health
const button = match => [...document.querySelectorAll('button')].find(b => match.test(b.textContent))
const pass = ms => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
beforeEach(() => {
  vi.useFakeTimers()
  pairConnector.mockReset()
  health = { app: 'GSTR2TallyConnector', running: true, paired: false, tally: { reachable: true, serial: '735149529' }, enrollment: { enrollment_id: crypto.randomUUID(), proof: 'p' } }
  globalThis.fetch = vi.fn(() => Promise.resolve({ ok: true, json: () => Promise.resolve(health) }))
  document.body.innerHTML = ''; container = document.createElement('div'); document.body.appendChild(container); root = createRoot(container)
})
afterEach(async () => { await act(async () => root.unmount()); vi.useRealTimers() })
const open = async () => {
  await act(async () => { root.render(<Login onLogin={() => {}} />) })
  await pass(10)
  await act(async () => { button(/register here/i).click() })
  await pass(50)
}

test('a permanent rejection is sent once, then only by Retry or for a new enrollment', async () => {
  pairConnector.mockRejectedValue(Object.assign(new Error('linked elsewhere'), { status: 400 }))
  await open()
  expect(pairConnector).toHaveBeenCalledTimes(1)
  await pass(90000)
  expect(pairConnector).toHaveBeenCalledTimes(1)
  await act(async () => { button(/^Retry$/).click() })
  await pass(50)
  expect(pairConnector).toHaveBeenCalledTimes(2)
  health = { ...health, enrollment: { enrollment_id: crypto.randomUUID(), proof: 'q' } }
  await pass(40000)
  expect(pairConnector).toHaveBeenCalledTimes(3)
})

test('a server fault is still retried automatically', async () => {
  pairConnector.mockRejectedValue(Object.assign(new Error('down'), { status: 502 }))
  await open()
  await pass(20000)
  expect(pairConnector.mock.calls.length).toBeGreaterThan(1)
})
