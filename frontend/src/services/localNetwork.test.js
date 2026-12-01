import { expect, test } from 'vitest'
import { LOCAL_NETWORK_HELP, localNetworkPermission } from '../utils/localNetwork'

test('a blocked or pending browser permission is told apart from a missing Connector', async () => {
  const known = (name, state) => ({ query: async q => { if (q.name !== name) throw new TypeError('unknown'); return { state } } })
  expect(await localNetworkPermission(known('local-network-access', 'denied'))).toBe('denied')
  expect(await localNetworkPermission(known('loopback-network', 'prompt'))).toBe('prompt')
  expect(await localNetworkPermission(known('other', 'denied'))).toBe('unsupported')
  expect(await localNetworkPermission(undefined)).toBe('unsupported')
  expect(LOCAL_NETWORK_HELP.granted).toBeUndefined()
})
