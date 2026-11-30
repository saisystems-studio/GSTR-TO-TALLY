import { test, expect } from 'vitest'
const assert = { equal: (a, b) => expect(a).toBe(b), notEqual: (a, b) => expect(a).not.toBe(b) }

// deviceId() must survive refresh (new module load), logout (clearSession) and login; only cleared site data changes it.
const store = new Map()
globalThis.localStorage = { getItem: k => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)), removeItem: k => store.delete(k) }
globalThis.crypto ??= { randomUUID: () => 'x' }

test('device id is stable across refresh, logout and login', async () => {
  const first = await import('./authApi.js?a')
  const id = first.deviceId()
  assert.equal(first.deviceId(), id)
  first.saveSession({ access: 'a', refresh: 'r' })
  first.clearSession()                                   // logout
  assert.equal(first.deviceId(), id)
  const reloaded = await import('./authApi.js?b')         // page refresh / browser restart (same persisted storage)
  assert.equal(reloaded.deviceId(), id)
  store.clear()                                           // only cleared site data issues a new identity
  assert.notEqual(reloaded.deviceId(), id)
})
