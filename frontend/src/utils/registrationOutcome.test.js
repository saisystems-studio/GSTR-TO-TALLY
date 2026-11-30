import test from 'node:test'
import assert from 'node:assert/strict'

import { registrationOutcome } from './registrationOutcome.js'

test('pending review shows waiting message and does not prefill login', () => {
  const r = registrationOutcome({ code: 'pending_admin_approval', registration_status: 'PENDING_REVIEW', message: 'Waiting for Admin Approval. x' })
  assert.equal(r.kind, 'pending')
  assert.match(r.message, /Waiting for Admin Approval/)
  assert.equal(r.prefillLogin, false)
})

test('queued registration is a separate awaiting-synchronization state', () => {
  const r = registrationOutcome({ code: 'registration_queued' })
  assert.equal(r.kind, 'queued')
  assert.match(r.message, /awaiting synchronization/i)
  assert.equal(r.prefillLogin, false)
})

test('legacy and registered responses keep existing behaviour', () => {
  const legacy = registrationOutcome({ user_id: '123', welcome_email: 'submitted', message: 'Registered.' })
  assert.deepEqual([legacy.kind, legacy.type, legacy.prefillLogin], ['registered', 'success', true])
  const mailFail = registrationOutcome({ welcome_email: 'failed' })
  assert.equal(mailFail.type, 'error')
})
