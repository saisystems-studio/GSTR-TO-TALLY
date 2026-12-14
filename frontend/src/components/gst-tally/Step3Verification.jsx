import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import LoadingButton from '../common/LoadingButton'
import DeviceTransferDialog from './DeviceTransferDialog'
import { pairConnectorEnrollment } from '../../services/gstTallyApi'
import { REASONS } from '../../utils/pairingState'
import { CODE_MESSAGES, deriveConnectorState, PAIR_TIMEOUT_MESSAGE, runPairing } from '../../utils/connectorState'
import { checkConnectorNow, serverStatusMonitor } from '../../utils/serverStatus'
import { startConnector, useConnectorHealth } from '../../utils/connectorMonitor'
import { missingSourceGstinChoice, pairingState, step3Complete, step3Rows } from '../../utils/step3Verification'

export default function Step3Verification({ companyInfo, companyResult, licenseResult, confirmLoading, confirmProgress = '', confirmDone, confirmError, onSelectGstin, onConfirmMasters, onRetryLicense }) {
  const [visible, setVisible] = useState(true)
  const [transferDismissed, setTransferDismissed] = useState(false)
  const [local, refreshLocal] = useConnectorHealth(Boolean(licenseResult))
  const [pairBusy, setPairBusy] = useState(false)
  const [pairError, setPairError] = useState('')
  const pairing = useRef(false)
  // One in-flight pairing request at a time. Uses the enrollment the Connector itself offers over loopback (never invented);
  // the backend binds it to the CURRENT authenticated user and rejects a wrong proof/user. Then re-read health and re-verify.
  const pairConnector = async () => {
    const offer = local?.enrollment
    if (pairing.current || !offer) return
    pairing.current = true; setPairBusy(true); setPairError('')
    try {
      const outcome = await runPairing({                          // bounded: every 2 s, at most 45 s
        pair: () => pairConnectorEnrollment({ enrollmentId: offer.enrollment_id, proof: offer.proof }),
        readStatus: () => serverStatusMonitor.refresh(), readLocal: refreshLocal,
      })
      if (outcome.paired) onRetryLicense?.()                      // re-verify ONLY after pairing is genuinely confirmed
      else setPairError(REASONS[outcome.reason]?.[1] || (outcome.reason === 'PAIRING_TIMEOUT' ? PAIR_TIMEOUT_MESSAGE : outcome.detail || 'Pairing was not completed.'))
    } catch (error) {
      setPairError(error?.message || 'Pairing failed. Retry.')
    } finally { pairing.current = false; setPairBusy(false) }
  }
  useEffect(() => { setVisible(true); setTransferDismissed(false) }, [licenseResult, companyResult])
  const needsPick = companyInfo?.error === 'MULTIPLE_COMPANY_GSTINS' && !companyResult
  const gstinChoice = missingSourceGstinChoice(companyResult)
  const [gstinChoiceBusy, setGstinChoiceBusy] = useState(false)
  const complete = step3Complete(licenseResult, local) && companyResult?.company_details_saved === true && companyResult?.company_verified === true
  // Fresh verification passed on every mandatory row (Tally connected, correct company/GSTIN, licence, product limit, paired): go to
  // Step 4 once per verification result. Genuine failures never reach this branch; a failed Step 4 start is not auto-retried in a loop.
  // ALL hooks stay above the early return below (Rules of Hooks): returning first changed the hook count between renders (React #310).
  const autoAdvanced = useRef(null)
  useEffect(() => {
    if (!complete || confirmDone || confirmLoading || confirmError || !onConfirmMasters) return
    // Exactly one automatic start per mounted verification: a re-created licenseResult (re-verification, re-render) must not
    // fire another prepare POST. After a failure the user retries explicitly with the Retry button.
    if (autoAdvanced.current) return
    autoAdvanced.current = true
    onConfirmMasters()
  }, [complete, confirmDone, confirmLoading, confirmError, licenseResult, onConfirmMasters])
  if (!licenseResult && !needsPick) return null
  const rows = licenseResult ? step3Rows(licenseResult, local) : []
  const view = deriveConnectorState(licenseResult, local)
  const offline = ['NOT_INSTALLED', 'NOT_RUNNING', 'STALE'].includes(view.key)
  const showBanner = !['CHECKING', 'READY', 'ATTENTION'].includes(view.key)
  // Connector codes get our own wording; other codes keep the server's detail (GSTINs, limits...).
  const issueText = error => offline && error.code.startsWith('CONNECTOR_') ? [view.title, view.message]
    : [errorTitles[error.code] || 'Verification requires attention', CODE_MESSAGES[error.code]?.[1] || error.message]
  const retry = () => { checkConnectorNow(); onRetryLicense?.() }
  const errors = [...(licenseResult?.errors || [])]
  if (licenseResult && !pairingState(licenseResult, local).ok && !errors.some(error => error.code.startsWith('CONNECTOR_'))) errors.push({ code: 'CONNECTOR_NOT_PAIRED', message: pairingState(licenseResult, local).detail + '. Keep the Connector running, sign in, then Retry Verification.' })
  if (companyResult && !companyResult.company_details_saved) {
    errors.push({ code: 'COMPANY_DETAILS_NOT_SAVED', message: companyResult.message || 'Verify and save company details before continuing.' })
  }
  const title = needsPick ? 'Select Company GSTIN' : !companyResult ? 'Verifying company details...' : complete ? 'Verification Complete' : 'Verification Failed'
  const showConnectionHelp = errors.some(error => ['TALLY_NOT_CONNECTED', 'TALLY_NOT_RUNNING', 'TALLY_LICENSE_DATA_UNAVAILABLE'].includes(error.code))
  const transferOffer = licenseResult?.device_transfer?.transfer_available && !transferDismissed ? licenseResult.device_transfer : null
  return <>
    {transferOffer && <DeviceTransferDialog offer={transferOffer} onDone={() => { setTransferDismissed(true); onRetryLicense?.() }} onCancel={() => setTransferDismissed(true)} />}
    {visible && createPortal(<div className="step3-verification-overlay">
      <section className="step3-verification" role="dialog" aria-modal="true" aria-label={title}>
        <header className="step3-header">
          <div><h2>{title}</h2><p>{complete ? 'All mandatory verification checks have passed.' : needsPick ? 'Select the source company GSTIN to continue.' : !companyResult ? 'Please wait while company details are verified.' : 'Some verification checks need attention before you can continue.'}</p></div>
          <button className="step3-close" aria-label="Close verification details" onClick={() => setVisible(false)}><VerificationIcon /></button>
        </header>
        {needsPick && <select className="step3-gstin-select" defaultValue="" onChange={event => event.target.value && onSelectGstin(event.target.value)}>
          <option value="">Select source GSTIN</option>
          {(companyInfo.company_gstin_candidates || []).map(value => <option key={value}>{value}</option>)}
        </select>}
        {gstinChoice && <aside className="step3-help" role="status">
          <strong>This return file does not include your company GSTIN</strong>
          <span>GST portal CSV/Excel downloads often list only supplier GSTINs. The company open in TallyPrime is {gstinChoice.companyName ? `${gstinChoice.companyName} ` : ''}({gstinChoice.gstin}). Use it only if this return belongs to that company.</span>
          <LoadingButton className="step3-primary" loading={gstinChoiceBusy} disabled={gstinChoiceBusy}
            onClick={async () => { setGstinChoiceBusy(true); try { await onSelectGstin?.(gstinChoice.gstin) } finally { setGstinChoiceBusy(false) } }}>
            Use GSTIN {gstinChoice.gstin}
          </LoadingButton>
        </aside>}
        {licenseResult && <>
          {showBanner && <aside className="step3-help" role="status"><strong>{view.title}</strong><span>{view.message}</span></aside>}
          <div className="step3-table-wrap"><table className="step3-table">
            <thead><tr><th>Verification</th><th>Expected</th><th>Detected</th><th>Status</th></tr></thead>
            <tbody>{rows.map(([label, expected, detected, passed]) => <tr key={label}>
              <th scope="row">{label}</th><td>{expected}</td><td>{detected}</td><td><span className={`step3-status ${passed ? 'step3-status-pass' : 'step3-status-fail'}`}><VerificationIcon passed={passed} />{passed ? 'Correct' : 'Action Required'}</span></td>
            </tr>)}</tbody>
          </table></div>
          {errors.length > 0 && <section className="step3-issues">
            <h3>Issues Found <span>({errors.length})</span></h3>
            <div className="step3-issue-list" tabIndex={0} role="region" aria-label="Verification issues">
              {errors.map(error => <div className="step3-issue" key={error.code}>
                <span className="step3-issue-icon" aria-hidden="true">!</span>
                <div className="step3-issue-content"><div className="step3-issue-heading"><strong>{issueText(error)[0]}</strong><span className="step3-error-code">{error.code}</span></div><p>{issueText(error)[1]}</p></div>
              </div>)}
            </div>
          </section>}
          {confirmLoading && <aside className="step3-help" role="status" aria-live="polite"><strong>Preparing Tally masters</strong><span>{confirmProgress}</span></aside>}
          {confirmError && <section className="step3-issues" role="alert"><div className="step3-issue"><span className="step3-issue-icon" aria-hidden="true">!</span><div className="step3-issue-content"><div className="step3-issue-heading"><strong>Could not continue</strong></div><p>{confirmError}</p></div></div></section>}
          {pairError && <section className="step3-issues" role="alert"><div className="step3-issue"><span className="step3-issue-icon" aria-hidden="true">!</span><div className="step3-issue-content"><p>{pairError}</p></div></div></section>}
          {local && local.paired === false && !local.enrollment && <aside className="step3-help"><strong>No pairing offer from the Connector</strong><span>It only offers pairing to its configured web origin. Restart the Connector for this site, then Retry.</span></aside>}
          {showConnectionHelp && <aside className="step3-help"><strong>What to do</strong><span>1. Start TallyPrime</span><span>2. Enable HTTP/ODBC</span><span>3. Open correct company</span><span>4. Retry</span></aside>}
        </>}
        <footer className="step3-footer">
          {licenseResult && local && (view.key === 'NOT_PAIRED' || local.paired === false) && <LoadingButton className="step3-primary" loading={pairBusy} disabled={!local.enrollment} onClick={pairConnector}>Pair Connector</LoadingButton>}
          {!local && offline && <button className="step3-secondary" onClick={startConnector}>Start Connector</button>}
          {!import.meta.env.VITE_BACKEND_ORIGIN && view.key === 'NOT_INSTALLED' && <a className="step3-secondary" href={view.downloadUrl || '/gstr2tally/downloads/GSTR2TallyConnectorSetup.exe'} download>Download Connector</a>}
          <button className="step3-secondary" onClick={() => setVisible(false)}>Close</button>
          {!needsPick && !complete && <LoadingButton className="step3-primary" onClick={retry}>Retry Verification</LoadingButton>}
          {complete && <LoadingButton className="step3-primary" loading={confirmLoading} disabled={!complete || confirmDone || confirmLoading} onClick={onConfirmMasters}>{confirmDone ? 'Confirmed' : confirmError ? 'Retry' : 'Confirm & Continue'}</LoadingButton>}
        </footer>
      </section>
    </div>, document.body)}
    {!visible && <button className="step3-primary step3-reopen" onClick={() => setVisible(true)}>{title} - View Details</button>}
  </>
}

function VerificationIcon({ passed = false }) {
  return <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
    <path d={passed ? 'M5 12l4 4L19 6' : 'M6 6l12 12M18 6L6 18'} />
  </svg>
}

const errorTitles = {
  COMPANY_GSTIN_MISMATCH: 'Incorrect Company Opened',
  TALLY_SERIAL_MISMATCH: 'Incorrect Tally License In Use',
  PRODUCT_LICENSE_NOT_CONFIGURED: 'Tally License Not Configured',
  LICENSE_ASSIGNED_TO_ANOTHER_ACCOUNT: 'License Assigned to Another Account',
  PRODUCT_LIMIT_REACHED: 'Product Limit Reached',
  DEVICE_LIMIT_REACHED: 'Device Limit Reached',
  DEVICE_NOT_AUTHORIZED: 'Device Not Authorized',
  TALLY_NOT_CONNECTED: 'Tally Not Connected',
  TALLY_NOT_RUNNING: 'TallyPrime Not Running',
  NO_COMPANY_OPEN: 'Open a Tally Company',
  MULTIPLE_COMPANIES_OPEN: 'Several Companies Open',
  COMPANY_GSTIN_NOT_DETECTED: 'Company GSTIN Not Detected',
  CONNECTOR_NOT_RUNNING: 'Connector Not Running',
  TALLY_LICENSE_DATA_UNAVAILABLE: 'Tally License Could Not Be Read',
  CONNECTOR_NOT_PAIRED: 'Connector Not Paired',
  NEXUS_LICENSE_NOT_AUTHORIZED: 'License Not Authorized',
}
