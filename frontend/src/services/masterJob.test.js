import { expect, test, vi } from 'vitest'
import { waitForMasterJob } from '../utils/masterJob'

const fast = { intervalMs: 1, maxPollFailures: 3 }
const running = { job_id: 'a', in_progress: true, status: 'RUNNING' }
const noop = () => {}

test('polls until completed and survives a transient poll failure', async () => {
  const get = vi.fn().mockRejectedValueOnce(new Error('504')).mockResolvedValueOnce(running)
    .mockResolvedValue({ job_id: 'a', status: 'COMPLETED', result: { ready: true } })
  expect((await waitForMasterJob(running, get, noop, fast)).result.ready).toBe(true)
})

test('a lost connection and an interruption surface their reason', async () => {
  const lost = { job_id: 'a', status: 'FAILED', error_code: 'TALLY_CONNECTION_LOST', error_message: 'lost', result: { masters: [1], company_verified: true } }
  await expect(waitForMasterJob(running, async () => lost, noop, fast)).rejects.toThrow('lost')
  await expect(waitForMasterJob(running, async () => ({ job_id: 'a', status: 'INTERRUPTED', error_message: 'cut' }), noop, fast)).rejects.toThrow('cut')
})

test('never follows a different job', async () => {
  await expect(waitForMasterJob(running, async () => ({ job_id: 'b', status: 'COMPLETED' }), noop, fast)).rejects.toThrow('replaced')
})

test('a status request that never answers ends with an error, not endless loading', async () => {
  await expect(waitForMasterJob(running, () => new Promise(noop), noop, { ...fast, pollTimeoutMs: 5 })).rejects.toThrow('not reporting')
})
