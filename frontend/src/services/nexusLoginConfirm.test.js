import { test, expect } from 'vitest'

// Three-state confirm_transfer: omitted on the first request, true on OK, false only on an explicit Cancel.
const store = new Map()
globalThis.localStorage = { getItem: k => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)), removeItem: k => store.delete(k) }
globalThis.sessionStorage = globalThis.localStorage
globalThis.crypto ??= { randomUUID: () => 'x' }

async function sentBody(...args) {
  let body
  globalThis.fetch = async (_url, init) => { body = JSON.parse(init.body); return { ok: true, status: 200, json: async () => ({ access: 'a', refresh: 'r', user: {} }) } }
  const { nexusLogin } = await import('./nexusApi.js')
  await nexusLogin(...args)
  return body
}

test('first login request omits confirm_transfer entirely', async () => {
  expect('confirm_transfer' in await sentBody('900000001', 'p')).toBe(false)
})
test('OK sends confirm_transfer=true', async () => {
  expect((await sentBody('900000001', 'p', true)).confirm_transfer).toBe(true)
})
test('Cancel sends confirm_transfer=false', async () => {
  expect((await sentBody('900000001', 'p', false)).confirm_transfer).toBe(false)
})
