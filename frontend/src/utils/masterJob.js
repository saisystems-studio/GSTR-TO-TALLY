// Follows one master-preparation job with read-only GETs; never POSTs. A failed poll is tolerated for a while: the job keeps
// running on the server, so losing a few polls must not start another one.
export async function waitForMasterJob(started, getStatus, onProgress = () => {}, { intervalMs = 2000, maxPollFailures = 15 } = {}) {
  let job = started
  let failures = 0
  while (job?.in_progress) {
    onProgress(job)
    await new Promise(resolve => setTimeout(resolve, intervalMs))
    let next
    try {
      next = await getStatus()
      failures = 0
    } catch (error) {
      if (++failures >= maxPollFailures) throw error
      continue
    }
    if (next?.job_id !== started.job_id) throw new Error('Another preparation replaced this one. Retry.')
    job = next
  }
  if (job?.status === 'COMPLETED') return job
  // Failed masters still have rows to show; a lost connection or an interruption does not.
  if (job?.status === 'FAILED' && job.error_code === 'MASTER_PREPARATION_FAILED' && job.result?.masters?.length && job.result.company_verified) return job
  throw new Error(job?.error_message || 'Master preparation did not complete. Retry.')
}
