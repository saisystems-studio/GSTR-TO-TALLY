// Maps a backend registration response to what the existing register screen shows.
// Pending-review and queued registrations are NOT activated accounts: no credentials, no sign-in prefill.
export function registrationOutcome(result = {}) {
  const code = result.code || ''
  const status = result.registration_status || ''
  if (code === 'tally_verification_pending') return { kind: 'tally', type: 'error', message: result.detail || 'Tally verification is incomplete.', prefillLogin: false }
  if (code === 'pending_admin_approval' || status === 'PENDING_REVIEW') {
    return { kind: 'pending', type: 'info', message: result.message || 'Waiting for Admin Approval.', prefillLogin: false }
  }
  if (code === 'registration_queued' || status === 'FAILED') {
    return { kind: 'queued', type: 'info', message: result.message || 'Registration is awaiting synchronization.', prefillLogin: false }
  }
  if (code === 'account_exists') return { kind: 'exists', type: 'info', message: result.message || 'Customer Already Registered.', prefillLogin: false }
  const mailFailed = Boolean(result.welcome_email) && result.welcome_email !== 'submitted'
  return { kind: 'registered', type: mailFailed ? 'error' : 'success', message: result.message || '', prefillLogin: true, mailFailed }
}
