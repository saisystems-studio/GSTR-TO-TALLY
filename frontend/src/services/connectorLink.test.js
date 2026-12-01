import { expect, test, vi } from 'vitest'
import { relinkConnector, switchConnectorAccount } from '../utils/connectorLink'

const H = 'http://127.0.0.1:47831/health'
const reply = (body, status = 200) => vi.fn(async () => ({ ok: status === 200, status, json: async () => body }))

test('answers the server challenge with the local Connector proof', async () => {
  const api = vi.fn().mockResolvedValueOnce({ challenge: 'c1' }).mockResolvedValueOnce({ linked: true })
  const fetcher = reply({ link: { agent_id: 7, signature: 's' } })
  expect((await relinkConnector(api, H, fetcher)).linked).toBe(true)
  expect(fetcher.mock.calls[0][0]).toBe(`${H}?challenge=c1`)
  expect(api.mock.calls[1][0]).toEqual({ challenge: 'c1', agent_id: 7, signature: 's' })
})

test('an older Connector is reported, not retried blindly', async () => {
  await expect(relinkConnector(async () => ({ challenge: 'c' }), H, reply({ paired: true }))).rejects.toMatchObject({ code: 'CONNECTOR_UPDATE_REQUIRED' })
})

test('a refused switch is an error', async () => {
  await expect(switchConnectorAccount({ challenge: 'c', switch_ticket: 't' }, H, reply({}, 403))).rejects.toThrow('did not accept')
})
