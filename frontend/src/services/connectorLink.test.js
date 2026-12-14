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

const prodConnector = { paired: true, version: '1.3.2', server: { origin: 'https://saiinfosysmdu.in', last_status: 'ok' } }

test('an installed Connector paired with another server is never sent to reinstall', async () => {
  const env = { origin: 'http://127.0.0.1:5173', backendOrigin: '' }
  const error = await relinkConnector(async () => ({ challenge: 'c' }), H, reply(prodConnector), env).catch(e => e)
  expect(error.code).toBe('CONNECTOR_OTHER_BACKEND')
  expect(error.message).toContain('https://saiinfosysmdu.in')
  expect(error.message).not.toMatch(/download/i)
})

test('a current Connector without a proof yet is a short wait, not an update', async () => {
  const env = { origin: 'https://saiinfosysmdu.in', backendOrigin: '' }
  await expect(relinkConnector(async () => ({ challenge: 'c' }), H, reply(prodConnector), env)).rejects.toMatchObject({ code: 'CONNECTOR_LINK_PENDING' })
  await expect(relinkConnector(async () => ({ challenge: 'c' }), H, reply({ ...prodConnector, version: '1.2.9' }), env)).rejects.toMatchObject({ code: 'CONNECTOR_UPDATE_REQUIRED' })
})

test('a Connector that stopped answering is reported as offline', async () => {
  const down = vi.fn(async () => { throw new TypeError('Failed to fetch') })
  await expect(relinkConnector(async () => ({ challenge: 'c' }), H, down, { origin: 'https://saiinfosysmdu.in' })).rejects.toMatchObject({ code: 'CONNECTOR_OFFLINE' })
})
