import { useEffect, useRef, useState } from 'react'
import Toast from '../components/common/Toast.jsx'
import LoadingButton from '../components/common/LoadingButton.jsx'
import { clearSession, loginAccount, registerAccount, requestPasswordResetCode, resetPasswordWithCode } from '../services/authApi.js'
import { normalizeContactNumber, normalizeLoginIdentifier, validateLogin, validatePasswordReset, validateRegistration } from '../utils/authForms.js'
import * as nexus from '../services/nexusApi.js'
import { registrationOutcome } from '../utils/registrationOutcome.js'
import ConfirmDialog from '../components/common/ConfirmDialog.jsx'
import ConnectorDownload from '../components/common/ConnectorDownload.jsx'
import { classifyLocalHealth, connectorServesOtherBackend } from '../utils/connectorHealth.js'
import { relinkConnector } from '../utils/connectorLink.js'
import { LOCAL_NETWORK_HELP, localNetworkPermission, probeTimeout } from '../utils/localNetwork.js'
import '../styles/gst-tally.css'
import '../styles/auth-premium.css'

// The Desktop edition bundles its Connector; the web page offers it as a download instead.
const DESKTOP = Boolean(import.meta.env.VITE_BACKEND_ORIGIN)
// The Connector answers on loopback only to the configured web origin (local dev origins or the HTTPS site).
const CONNECTOR_HEALTH_URL = import.meta.env.VITE_CONNECTOR_HEALTH_URL || 'http://127.0.0.1:47831/health'
async function probeConnector() {
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), await probeTimeout())
  try {
    const response = await fetch(CONNECTOR_HEALTH_URL, { signal: controller.signal, cache: 'no-store' })
    const data = response.ok ? await response.json() : null
    return data?.app === 'GSTR2TallyConnector' ? data : null
  } catch { return null } finally { clearTimeout(timer) }
}
// When the normal (CORS) probe fails, an opaque no-cors request tells "something is listening but this origin is not
// allowed" (it succeeds, unreadable) apart from "nothing is listening" (it fails: connection refused).
async function connectorListening() {
  if (DESKTOP) return false   // the Desktop's own local server answers (503) even when its Connector is down
  if (LOCAL_NETWORK_HELP[await localNetworkPermission()]) return false   // not decided or refused by the user: nothing to learn
  const controller = new AbortController()
  const timer = setTimeout(() => controller.abort(), 1500)
  try { await fetch(CONNECTOR_HEALTH_URL, { mode: 'no-cors', signal: controller.signal, cache: 'no-store' }); return true } catch { return false } finally { clearTimeout(timer) }
}
// Connector Offline / TallyPrime Offline / Serial Failed are told apart by the Connector itself plus the server's
// verified read. The serial is only ever taken from the server (which got it from the Connector's Tally read).
let detectInFlight = null
// Pairing is attempted ONCE per enrollment per page load (success or failure): a 400 is never retried, and React
// StrictMode's double effects / poll ticks cannot re-send it. A 429 starts a cooldown during which NO request is sent.
const pairAttempted = new Set()
// The server keeps a presence link for a limited time (and may drop it sooner), so the re-link is repeated whenever the
// server no longer confirms the serial: at most once per PRESENCE_RETRY_MS, never after a permanent refusal (Retry clears it).
const PRESENCE_RETRY_MS = 15000
let presenceAt = 0
let presenceBlocked = false
let presenceFailure = ''
const pairRejected = new Map()   // enrollment -> server's reason: never re-sent automatically, only by a Retry click or for a new enrollment
const permanentRejection = error => error?.status >= 400 && error.status < 500 && ![408, 429].includes(error.status)
let throttledUntil = 0
const throttledResult = () => {
  const seconds = Math.max(1, Math.ceil((throttledUntil - Date.now()) / 1000))
  return { detected: false, code: 'throttled', retry_after: seconds, message: `Backend API throttled (HTTP 429). The server asked us to wait; you can retry in ${seconds} seconds.` }
}
const noteThrottle = error => { if (error?.status === 429) { throttledUntil = Date.now() + (error.retryAfter || 60) * 1000; return true } return false }
// One detection at a time: a Retry click or poll tick that overlaps a running one shares its result (no request pile-up).
function detectVerifiedSerial() {
  if (Date.now() < throttledUntil) return Promise.resolve(throttledResult())   // cooling down: send nothing
  if (!detectInFlight) detectInFlight = runDetection().finally(() => { detectInFlight = null })
  return detectInFlight
}
async function runDetection() {
  const health = await probeConnector()
  const blocked = !health && await connectorListening()
  let result = await detectWithHealth(health, blocked)
  if (result.detected && !health && !blocked) {
    // The server still holds a recent report, but nothing is listening any more: that serial is stale, never show it as verified.
    result = { detected: false, code: 'connector_offline', message: 'Connector Offline: nothing is listening on this PC. Start the GSTR2Tally Connector and retry.' }
  }
  // A server answer other than 'connector_offline' means a Connector is known to it even if this browser's origin cannot call loopback.
  const knownToServer = Boolean(result.detected || (result.code && !['connector_offline', 'api_error'].includes(result.code)))
  // Registration unlocks only on proof: the Connector's own health answer, or a serial the server verified.
  const connectorVerified = Boolean(health && health.running !== false) || Boolean(result.detected)
  return { ...result, connector_running: Boolean(health?.running) || blocked || knownToServer, connector_verified: connectorVerified }
}
async function detectWithHealth(health, blocked = false) {
  let pairFailure = ''
  if (health?.enrollment?.enrollment_id && health.enrollment.proof) {
    // Running but not yet linked to this browser: link it (same pairing call as the #connector= link) so the server
    // can attribute the Connector's verified Tally serial to this registration page.
    const id = health.enrollment.enrollment_id
    if (!pairAttempted.has(id)) {
      pairAttempted.add(id)
      try { await nexus.pairConnector(id, health.enrollment.proof) } catch (error) {
        if (noteThrottle(error)) return throttledResult()
        if (permanentRejection(error)) pairRejected.set(id, error.message)
        else pairAttempted.delete(id)   // network or server fault: the next check may try again
        pairFailure = error.message || 'Connector pairing failed.'
      }
    }
    pairFailure = pairFailure || pairRejected.get(id) || ''
  }
  let result
  try { result = await nexus.detectTallySerial() } catch (error) {
    if (noteThrottle(error)) return throttledResult()
    return { detected: false, code: 'api_error', message: `Cannot reach the GSTR2Tally server: ${error.message || 'network error'}. Retry.` }
  }
  if (result.detected) return result
  // Already paired on this PC (earlier account, reinstall, other browser): it proves it is here so its Tally serial can be shown.
  // A Connector paired with another GSTR2Tally server cannot prove itself to this one; that is reported below, never as "reinstall".
  const env = { origin: window.location.origin, backendOrigin: import.meta.env.VITE_BACKEND_ORIGIN || '' }
  if (health?.paired && !presenceBlocked && Date.now() - presenceAt >= PRESENCE_RETRY_MS && !connectorServesOtherBackend(health, env)) {
    presenceAt = Date.now()
    try {
      await relinkConnector(nexus.connectorPresence, CONNECTOR_HEALTH_URL, fetch, env)
      presenceFailure = ''
      result = await nexus.detectTallySerial()
      if (result.detected) return result
    } catch (error) {
      if (noteThrottle(error)) return throttledResult()
      if (['CONNECTOR_PROOF_INVALID', 'CHALLENGE_EXPIRED'].includes(error?.code)) { /* clears by itself: retried after PRESENCE_RETRY_MS */ }
      else if (permanentRejection(error) || error?.code === 'CONNECTOR_UPDATE_REQUIRED') presenceBlocked = true
      else presenceAt = 0   // network fault or Connector still starting: the next check may try again at once
      presenceFailure = error?.message || ''
    }
  }
  if (health?.paired && presenceFailure) return { ...result, code: 'connector_paired', message: presenceFailure }
  if (!health && blocked) {
    return { ...result, code: 'browser_blocked', message: `Browser Connection Blocked: the Connector is running on this PC but does not allow this website address (${window.location.origin}). Open GSTR2Tally from its authorized address and retry.` }
  }
  if (!health) {
    const help = DESKTOP ? '' : LOCAL_NETWORK_HELP[await localNetworkPermission()]
    if (help) return { ...result, code: 'browser_permission', message: help }
    return { ...result, code: 'connector_offline', message: 'Connector Offline: nothing is listening on this PC. Start the GSTR2Tally Connector (or install it) and retry.' }
  }
  // Health succeeded: never report the Connector as not running. Use what it actually read from TallyPrime.
  const classified = classifyLocalHealth(health, env)
  if (classified) return classified
  if (pairFailure) return { ...result, code: 'pairing_failed', message: `Connector Pairing: ${pairFailure} Click Retry, or restart the Connector.` }
  return { ...result, code: 'connector_waiting', message: 'The Connector is running. Waiting for it to read TallyPrime…' }
}

const initialRegister = {
  full_name: '',
  email: '',
  contact_number: '',
  password: '',
  confirm_password: '',
}

// The Username field was removed from the UI (spec: register only asks for
// name/email/phone/password) but the backend still requires a unique
// username -- derive one invisibly from the email so the user never sees or
// types it. The short random suffix keeps collisions with an existing
// account effectively impossible without needing a visible retry flow.
function deriveUsername(email) {
  const local = String(email || '').split('@')[0].replace(/[^a-zA-Z0-9_.]/g, '').slice(0, 20) || 'user'
  return `${local}_${Math.random().toString(36).slice(2, 6)}`
}

const HEADINGS = {
  forgot: { title: 'Reset Your Password', subtitle: 'Enter your User ID and registered email to receive a 6-digit verification code.' },
}

export default function Login({ onLogin, notice }) {
  // Only 'login' and 'register' render directly from the top level -- there
  // is no tab bar. 'forgot' is reached only via "Forgot Password?". There is
  // no product-activation step in this flow at all: registration goes
  // straight to Login, and Login only ever needs email/phone + password --
  // Tally/product activation happens later, from within the GST import
  // workflow (see services/product_license.py), never here.
  const [mode, setMode] = useState('login')
  const [register, setRegister] = useState(initialRegister)
  const [login, setLogin] = useState({ identifier: '', password: '', remember: true })
  const [showPassword, setShowPassword] = useState(false)
  const [showConfirm, setShowConfirm] = useState(false)
  const [errors, setErrors] = useState({})
  const [toast, setToast] = useState(null)
  const [busy, setBusy] = useState(false)
  const [transferAsk, setTransferAsk] = useState(null)   // { message, resolve } while the device-transfer dialog is open
  const askTransfer = message => new Promise(resolve => setTransferAsk({ message, resolve }))
  const [forgotStep, setForgotStep] = useState('email')
  const [forgotEmail, setForgotEmail] = useState('')
  const [forgotUserId, setForgotUserId] = useState('')   // UNIVERSAL: User ID (Tally Serial Number), separate from the registered email
  const [resetForm, setResetForm] = useState({ code: '', new_password: '', confirm_password: '' })
  const [showResetPassword, setShowResetPassword] = useState(false)

  // Nexus mode (central licensing). When disabled every handler below keeps
  // the original local behaviour untouched.
  // Authentication configuration is confirmed by the server BEFORE any form is shown. Never a silent fallback to local/legacy auth:
  // loading -> indicator, failure/timeout -> "Unable to connect to licensing server" + Retry, ready -> the mode the server reports.
  const [authConfig, setAuthConfig] = useState({ status: 'loading' })
  const formsReady = authConfig.status === 'ready'
  const nexusOn = formsReady && authConfig.enabled === true
  const [tally, setTally] = useState({ detected: false, checking: true, message: 'Checking TallyPrime…' })
  const [installStarted, setInstallStarted] = useState(false)
  const [pwChange, setPwChange] = useState({ ticket: '', current_password: '', new_password: '' })
  const loadAuthConfig = () => {
    setAuthConfig({ status: 'loading' })
    nexus.getNexusConfig().then(config => setAuthConfig({ status: 'ready', enabled: Boolean(config?.enabled) }))
      .catch(error => setAuthConfig({ status: 'error', message: error?.message || '' }))
  }
  useEffect(() => { loadAuthConfig() }, [])
  // The connector opens the app with #connector=<enrollment>.<proof>; bind this browser to it so the
  // verified Tally serial can be shown at registration (before any account exists).
  useEffect(() => {
    if (!nexusOn) return
    const match = /connector=([0-9a-f-]{36})\.([A-Za-z0-9_-]+)/i.exec(window.location.hash || '')
    if (match && !pairAttempted.has(match[1])) { pairAttempted.add(match[1]); nexus.pairConnector(match[1], match[2]).then(() => detectSerial()).catch(error => setTally({ detected: false, message: error.message || 'Connector pairing failed. Restart the connector and retry.' })) }
  }, [nexusOn])
  const [cooldown, setCooldown] = useState(0)
  useEffect(() => {
    if (tally.code !== 'throttled') { setCooldown(0); return undefined }
    setCooldown(tally.retry_after || 60)
    const timer = window.setInterval(() => setCooldown(value => Math.max(0, value - 1)), 1000)
    return () => window.clearInterval(timer)
  }, [tally])
  const detectSerial = () => {
    if (Date.now() < throttledUntil) { setTally(throttledResult()); return }
    setTally({ detected: false, checking: true, message: 'Checking TallyPrime…' }); detectVerifiedSerial().then(setTally).catch(error => setTally({ detected: false, message: error.message || 'Unable to reach the server.' })) }
  useEffect(() => { if (nexusOn && mode === 'register') detectSerial() }, [nexusOn, mode])
  // While the registration page is open and Tally/the connector is not detected yet, quietly re-check every
  // 5 seconds so the serial fills in by itself as soon as TallyPrime/the connector comes online.
  useEffect(() => {
    if (!(nexusOn && mode === 'register') || !tally.detected) return undefined
    let stopped = false, misses = 0, beats = 0, timer = 0, running = false
    // Fallback heartbeat only (30 s, then 60 s). A missed answer is confirmed after 5 s; returning to the window checks at once.
    const check = async () => {
      if (stopped || running) return
      running = true
      window.clearTimeout(timer)
      if (!document.hidden) {
        const health = await probeConnector()
        if (health || (await connectorListening())) { misses = 0; beats += 1 }
        else if (++misses >= 2 && !stopped) detectVerifiedSerial().then(result => { if (!stopped) setTally(result) }).catch(() => {})
      }
      running = false
      if (!stopped) timer = window.setTimeout(check, misses ? 5000 : beats > 1 ? 60000 : 30000)
    }
    const onFocus = () => { beats = 0; check() }
    timer = window.setTimeout(check, 30000)
    window.addEventListener('focus', onFocus)
    return () => { stopped = true; window.clearTimeout(timer); window.removeEventListener('focus', onFocus) }
  }, [nexusOn, mode, tally.detected])
  useEffect(() => {
    if (!(nexusOn && mode === 'register') || tally.detected) return undefined
    let stopped = false, timer = 0, attempt = 0, seen = null, running = false
    // Auto-recovery without hammering: a cheap loopback health check each tick (5s for the first minute, then 30s, and
    // paused while the tab is hidden). The server is only asked when the Connector answered with a serial, or when what it
    // reads from TallyPrime changed (TallyPrime opened or closed), so the status never stays on an outdated message.
    const tick = async () => {
      if (stopped || running) return
      running = true
      window.clearTimeout(timer)
      if (!document.hidden) {
        const health = await probeConnector()
        if (stopped) return
        const state = health ? `${Boolean(health.tally?.reachable)}|${health.tally?.serial || ''}` : 'none'
        const changed = seen !== null && state !== seen
        seen = state
        if (health?.tally?.serial || (changed && health)) detectVerifiedSerial().then(result => { if (!stopped) setTally(result) }).catch(() => {})
      }
      running = false
      if (stopped) return
      attempt += 1
      timer = window.setTimeout(tick, [10000, 20000][attempt - 1] || 30000)
    }
    const onFocus = () => { attempt = 0; tick() }
    timer = window.setTimeout(tick, 5000)
    window.addEventListener('focus', onFocus)
    return () => { stopped = true; window.clearTimeout(timer); window.removeEventListener('focus', onFocus) }
  }, [nexusOn, mode, tally.detected])
  // Legacy activation links (?activate=1) are retired: they open Sign In with the User ID prefilled.
  useEffect(() => {
    const q = new URLSearchParams(window.location.search)
    if (q.get('user_id') && q.get('activate') === '1') { setLogin(l => ({ ...l, identifier: q.get('user_id') })); setMode('login') }
  }, [])

  const notify = (message, kind = 'success') => setToast({ message, kind })
  const connector = !nexusOn ? 'ready' : tally.checking ? 'checking' : tally.connector_verified ? 'ready' : 'offline'
  const connectorSeen = useRef('')
  useEffect(() => {
    if (mode !== 'register' || !nexusOn || connector === 'checking') return
    if (connectorSeen.current && connectorSeen.current !== connector) {
      notify(connector === 'ready' ? 'Connector verified. Registration is unlocked.' : 'Connector disconnected. Registration is locked.', connector === 'ready' ? 'success' : 'error')
    }
    connectorSeen.current = connector
  }, [connector, mode, nexusOn])
  // Desktop only: tells "files missing" (repair) apart from "installed but not answering" (retry).
  const [connectorMissing, setConnectorMissing] = useState(false)
  useEffect(() => {
    if (!DESKTOP || connector !== 'offline') return undefined
    let stopped = false
    fetch('/__desktop/health', { cache: 'no-store' }).then(r => r.json()).then(body => { if (!stopped) setConnectorMissing(body?.connector_installed === false) }).catch(() => {})
    return () => { stopped = true }
  }, [connector])
  const retryDetection = () => { pairAttempted.clear(); pairRejected.clear(); presenceAt = 0; presenceBlocked = false; presenceFailure = ''; detectSerial() }
  useEffect(() => { if (notice) notify(notice, 'error') }, [notice])

  const switchMode = next => {
    setMode(next === 'activate' ? 'login' : next)  // legacy activation navigation lands on Sign In
    setErrors({})
  }
  const updateRegister = event => {
    const { name, value } = event.target
    setRegister(current => ({ ...current, [name]: name === 'contact_number' ? normalizeContactNumber(value) : value }))
  }
  const updateLogin = event => {
    const { name, value, checked, type } = event.target
    setLogin(current => ({ ...current, [name]: type === 'checkbox' ? checked : value }))
  }
  const submitRegister = async event => {
    event.preventDefault()
    const nextErrors = nexusOn ? validateRegistration({ ...register, password: 'x'.repeat(8), confirm_password: 'x'.repeat(8) }) : validateRegistration(register)
    if (nexusOn && !tally.detected) return   // the inline status under the serial field already explains why
    setErrors(nextErrors)
    if (Object.keys(nextErrors).length) return
    setBusy(true)
    try {
      if (nexusOn) {
        const result = await nexus.nexusRegister({ name: register.full_name.trim(), email: register.email.trim(), contact_number: register.contact_number })
        const outcome = registrationOutcome(result)
        if (outcome.prefillLogin) setLogin(current => ({ ...current, identifier: result.user_id || tally.tally_serial, password: '' }))
        setRegister(initialRegister)
        if (outcome.kind !== 'registered') { notify(outcome.message, outcome.type); switchMode('login'); return }
        const mailFailed = outcome.mailFailed
        const sentTo = result.email_sent_to ? ` (${result.email_sent_to})` : ''
        notify(mailFailed ? `Account created, but the credentials email${sentTo} could not be sent. Use Forgot Password on the sign-in page, or contact support.` : (result.message || `Registered. Check your email${sentTo} for your temporary password.`), mailFailed ? 'error' : 'success')
        switchMode('login')
        return
      }
      await registerAccount({
        username: deriveUsername(register.email),
        email: register.email.trim(),
        phone_number: register.contact_number,
        full_name: register.full_name.trim(),
        password: register.password,
      })
      // Registration never signs the user in by itself -- account creation
      // and authentication are separate; an explicit login always follows.
      clearSession()
      setRegister(initialRegister)
      notify('Account created successfully. Please login to continue.')
      switchMode('login')
    } catch (error) {
      if (['connector_offline', 'tally_not_running', 'tally_license_unavailable'].includes(error.code)) {
        setTally({ detected: false, code: error.code, message: error.message })   // shown inline under the serial field
        detectSerial()
      } else {
        setErrors(error.errors || {})
        notify(error.message || 'Registration failed.', 'error')
      }
    } finally {
      setBusy(false)
    }
  }
  const submitLogin = async event => {
    event.preventDefault()
    const nextErrors = nexusOn ? ({ ...(login.identifier.trim() ? {} : { identifier: 'Enter your User ID.' }), ...(login.password ? {} : { password: 'Password is required.' }) }) : validateLogin(login)
    setErrors(nextErrors)
    if (Object.keys(nextErrors).length) return
    setBusy(true)
    try {
      let session
      if (nexusOn) { 
        try { session = await nexus.nexusLogin(login.identifier.trim(), login.password) } catch (error) {
          if (error.code !== 'device_conflict') throw error
          // OK revokes the previous device through Nexus; Cancel leaves it active.
          const agreed = await askTransfer(error.message)
          if (!agreed) {
            if (error.mode === 'universal') await nexus.nexusLogin(login.identifier.trim(), login.password, false).catch(() => {})  // tell Nexus: confirm_transfer=false
            notify('Sign-in cancelled. Your other device remains active.', 'info'); return
          }
          session = await nexus.nexusLogin(login.identifier.trim(), login.password, true)
        }
      } else session = await loginAccount(normalizeLoginIdentifier(login.identifier), login.password)
      onLogin(session?.user || null)
    } catch (error) {
      if (error.code === 'password_change_required') { setPwChange({ ticket: error.ticket, current_password: login.password, new_password: '' }); switchMode('change') }
      else if (error.code === 'activation_required' || error.code === 'device_mismatch') notify('This device could not be verified. Open TallyPrime with the Connector running, make sure it is the Tally Serial Number you are signing in with, then retry.', 'error')
      else notify(error.message || 'Login failed.', 'error')
    } finally {
      setBusy(false)
    }
  }
  const openForgotPassword = () => {
    setForgotStep('email')
    setForgotEmail(login.identifier.includes('@') ? login.identifier : '')
    setForgotUserId(/^\d+$/.test(login.identifier.trim()) ? login.identifier.trim() : '')
    setResetForm({ code: '', new_password: '', confirm_password: '' })
    switchMode('forgot')
  }
  const updateResetForm = event => {
    const { name, value } = event.target
    setResetForm(current => ({ ...current, [name]: value }))
  }
  const [resendIn, setResendIn] = useState(0)
  useEffect(() => {
    if (resendIn <= 0) return undefined
    const timer = setTimeout(() => setResendIn(value => value - 1), 1000)
    return () => clearTimeout(timer)
  }, [resendIn])
  // Success is announced only after the server confirms the request was accepted; any upstream/mail failure is
  // shown as an error and the user stays where they are. The wording is the same whether or not the account exists.
  const sendResetCode = async ({ resend = false } = {}) => {
    if (nexusOn) {
      const found = {}
      if (!forgotUserId.trim()) found.forgot_user_id = 'Enter your User ID (your Tally Serial Number).'
      else if (!/^\d+$/.test(forgotUserId.trim())) found.forgot_user_id = 'The User ID is your numeric Tally Serial Number.'
      if (!forgotEmail.trim()) found.forgot_email = 'Enter the registered email address.'
      else if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(forgotEmail.trim())) found.forgot_email = 'Enter a valid email address.'
      if (Object.keys(found).length) { setErrors(found); return }
    } else if (!forgotEmail.trim() || !forgotEmail.includes('@')) {
      setErrors({ forgot_email: 'Enter a valid email address.' })
      return
    }
    setErrors({})
    setBusy(true)
    try {
      let result = {}
      if (nexusOn) result = await nexus.nexusForgot(forgotUserId.trim(), forgotEmail.trim()); else await requestPasswordResetCode(forgotEmail.trim().toLowerCase())
      notify(resend ? 'If the account exists, a new code has been emailed. Previous codes no longer work.' : 'If the account exists, a verification code has been emailed to the registered address. It is valid for 10 minutes.')
      setResendIn(Number(result.retry_after) || 60)
      setForgotStep('code')
    } catch (error) {
      if (error.errors) setErrors({ forgot_user_id: error.errors.user_id, forgot_email: error.errors.email })
      if (error.code === 'resend_too_soon') { setResendIn(Number(error.retry_after) || 60); setForgotStep('code') }
      notify(error.message || 'Unable to send verification code. Please try again.', 'error')
    } finally {
      setBusy(false)
    }
  }
  const submitForgotEmail = event => { event.preventDefault(); return sendResetCode() }
  const submitResetPassword = async event => {
    event.preventDefault()
    const nextErrors = validatePasswordReset(resetForm)
    if (!/^\d{6}$/.test(String(resetForm.code || '').trim())) nextErrors.code = 'Enter the 6-digit code sent to your email.'
    setErrors(nextErrors)
    if (Object.keys(nextErrors).length) return
    setBusy(true)
    try {
      if (nexusOn) await nexus.nexusReset(resetForm.code.trim(), resetForm.new_password, forgotUserId.trim(), forgotEmail.trim()); else await resetPasswordWithCode(forgotEmail.trim().toLowerCase(), resetForm.code.trim(), resetForm.new_password)
      notify('Password updated. You can now log in with your new password.')
      setLogin({ identifier: nexusOn ? forgotUserId.trim() : forgotEmail, password: '', remember: true })
      switchMode('login')
    } catch (error) {
      notify(error.message || 'Unable to reset password.', 'error')
    } finally {
      setBusy(false)
    }
  }
  const run = fn => async event => {
    event.preventDefault(); setBusy(true)
    try { await fn() } catch (error) { notify(error.message || 'Request failed.', 'error') } finally { setBusy(false) }
  }
  const submitChangePw = run(async () => {
    if (pwChange.new_password.length < 8) throw new Error('New password must be at least 8 characters.')
    if (pwChange.new_password !== (pwChange.confirm_password || '')) throw new Error('Passwords do not match.')
    await nexus.nexusChangePassword(pwChange.ticket, pwChange.current_password, pwChange.new_password)
    notify('Password changed. Please sign in with your new password.'); setLogin(l => ({ ...l, password: '' })); switchMode('login')
  })
  const registering = formsReady && mode === 'register'
  return <main className="gx-auth">
    <ConfirmDialog open={Boolean(transferAsk)} title="Signed in on another device" message={transferAsk?.message}
      note="Continuing signs out the other device. Unsaved work there may be lost." okLabel="Continue here" cancelLabel="Cancel" onOk={() => { transferAsk.resolve(true); setTransferAsk(null) }} onCancel={() => { transferAsk.resolve(false); setTransferAsk(null) }} />
    <div className={`gx-shell ${registering ? 'gx-shell-register' : ''}`}>
      <BrandPanel registering={registering} />
      <section className="gx-panel">
        <div className="gx-card">
          {authConfig.status === 'loading' && <div className="gx-state" role="status" aria-live="polite" data-testid="auth-config-loading"><span className="gx-spinner" aria-hidden="true" /><p>Connecting to the licensing server…</p></div>}
          {authConfig.status === 'error' && <div className="gx-state" role="alert" data-testid="auth-config-error"><h2>Unable to connect to licensing server</h2><p>Sign-in is unavailable until the connection is restored.</p><button type="button" className="wide-button gx-primary" onClick={loadAuthConfig}>Retry</button></div>}

          {formsReady && mode === 'login' && <form className="gx-form" key="login" onSubmit={submitLogin} noValidate>
            <header className="gx-heading"><h2>Welcome back</h2><p>Sign in to continue your GST import.</p></header>
            <Field label={nexusOn ? 'User ID (Tally Serial Number)' : 'Email / Phone Number'} error={errors.identifier} icon={<UserIcon />}>
              <input name="identifier" placeholder={nexusOn ? 'Enter User ID' : 'Enter email address or phone number'} value={login.identifier} onChange={updateLogin} autoComplete="username" />
            </Field>
            <PasswordField label="Password" name="password" value={login.password} visible={showPassword} onVisible={() => setShowPassword(value => !value)} onChange={updateLogin} error={errors.password} autoComplete="current-password" icon={<LockIcon />} />
            <div className="gx-row">
              <label className="gx-check"><input name="remember" type="checkbox" checked={login.remember} onChange={updateLogin} /> Remember Me</label>
              <button type="button" className="gx-link" onClick={openForgotPassword}>Forgot Password?</button>
            </div>
            <LoadingButton className="wide-button gx-primary" loading={busy} type="submit">
              {busy ? <span>Signing in…</span> : <span className="gx-button-label">Login<ArrowRightIcon /></span>}
            </LoadingButton>
            <p className="gx-switch">Don't have an account? <button type="button" onClick={() => switchMode('register')}>Register here</button></p>
          </form>}

          {registering && <form className="gx-form" key="register" onSubmit={submitRegister} noValidate>
            <header className="gx-heading"><h2>Create your account</h2><p>The Connector is verified first, then your details.</p></header>
            {nexusOn && <div className="gx-status-list" aria-live="polite">
              <StatusRow testId="connector-status" tone={connector === 'ready' ? 'ok' : connector === 'checking' ? 'wait' : 'bad'}
                title={connector === 'ready' ? 'Connector connected' : connector === 'checking' ? 'Checking the Connector…' : connectorMissing ? 'Connector files are missing' : 'Connector not running'}
                detail={connector !== 'offline' ? '' : connectorMissing ? 'Run GSTR2Tally Setup again to repair the installation.'
                  : DESKTOP ? 'GSTR2Tally Desktop starts its own Connector. Wait a few seconds, then Retry. If it stays unavailable, run GSTR2Tally Setup again.'
                    : 'Install and start the GSTR2Tally Connector, then Retry.'} />
              <StatusRow testId="tally-status" {...tallyView(tally, connector)} />
              <div className="gx-actions">
                {!tally.detected && <button type="button" className="gx-secondary" onClick={retryDetection} disabled={cooldown > 0 || tally.checking}>{cooldown > 0 ? `Retry in ${cooldown}s` : 'Retry'}</button>}
                {/* Web only: the desktop build already contains the Connector and renders nothing here. Offered only while no
                    Connector answers on this PC: an installed one is reused, never reinstalled. */}
                {!tally.connector_running && <ConnectorDownload onClick={() => setInstallStarted(true)} />}
              </div>
              {!tally.detected && !tally.connector_verified && installStarted && <p className="serial-install-hint">Run the installer, then keep this page open — it will detect TallyPrime automatically.</p>}
            </div>}
            <fieldset className="gx-fields" disabled={connector !== 'ready'} data-testid="register-fields">
              <Field label="Full Name" error={errors.full_name} icon={<UserIcon />}><input name="full_name" placeholder="Enter full name" value={register.full_name} onChange={updateRegister} autoComplete="name" /></Field>
              {nexusOn && <Field label="Tally Serial Number (User ID)" error={!tally.detected ? tally.message : ''} icon={<KeyIcon />}>
                <input value={tally.detected || tally.code === 'awaiting_server' ? (tally.tally_serial || '') : ''} readOnly placeholder="Detected automatically from TallyPrime" />
              </Field>}
              {nexusOn && tally.detected && <p className="serial-verified" role="status"><span aria-hidden="true">✓</span> Tally Serial Verified</p>}
              {nexusOn && !tally.detected && tally.code === 'awaiting_server' && <p className="serial-local" role="status">Detected locally. Not yet verified by the server.</p>}
              <div className="gx-columns">
                <Field label="Email" error={errors.email} icon={<MailIcon />}><input name="email" type="email" placeholder="Email address" value={register.email} onChange={updateRegister} autoComplete="email" /></Field>
                <Field label="Contact Number" error={errors.contact_number || errors.phone_number} icon={<PhoneIcon />}><input name="contact_number" inputMode="numeric" placeholder="10 digit mobile" maxLength={10} value={register.contact_number} onChange={updateRegister} autoComplete="tel" /></Field>
              </div>
              {nexusOn && <p className="gx-note">The licensing server emails your temporary password to this address.</p>}
              {!nexusOn && <PasswordField label="Password" name="password" value={register.password} visible={showPassword} onVisible={() => setShowPassword(value => !value)} onChange={updateRegister} error={errors.password} autoComplete="new-password" icon={<LockIcon />} />}
              {!nexusOn && <PasswordField label="Confirm Password" name="confirm_password" value={register.confirm_password} visible={showConfirm} onVisible={() => setShowConfirm(value => !value)} onChange={updateRegister} error={errors.confirm_password} autoComplete="new-password" icon={<LockIcon />} />}
              <LoadingButton className="wide-button gx-primary" loading={busy} disabled={nexusOn && (!tally.detected || connector !== 'ready')} type="submit">
                {busy ? <span>Creating account…</span> : <span className="gx-button-label">Create Account<ArrowRightIcon /></span>}
              </LoadingButton>
            </fieldset>
            {nexusOn && !tally.detected && <p className="gx-note" role="alert" data-testid="create-disabled-reason">Create Account is unavailable: {tally.message || 'waiting for the Connector to verify your Tally serial.'}</p>}
            <p className="gx-switch">Already have an account? <button type="button" onClick={() => switchMode('login')}>Login here</button></p>
          </form>}

          {formsReady && mode === 'change' && <form className="gx-form" onSubmit={submitChangePw} noValidate>
            <header className="gx-heading"><h2>Set a new password</h2><p>Replace your temporary password to continue.</p></header>
            <Field label="New Password" icon={<LockIcon />}><input type="password" value={pwChange.new_password} onChange={e => setPwChange({ ...pwChange, new_password: e.target.value })} autoComplete="new-password" /></Field>
            <Field label="Confirm New Password" icon={<LockIcon />} error={pwChange.confirm_password && pwChange.confirm_password !== pwChange.new_password ? 'Passwords do not match.' : ''}><input type="password" value={pwChange.confirm_password || ''} onChange={e => setPwChange({ ...pwChange, confirm_password: e.target.value })} autoComplete="new-password" /></Field>
            <LoadingButton className="wide-button gx-primary" loading={busy} type="submit">Change Password</LoadingButton>
          </form>}

          {formsReady && mode === 'forgot' && <>
            <header className="gx-heading"><h2>{HEADINGS.forgot.title}</h2><p>{forgotStep === 'email' ? HEADINGS.forgot.subtitle : 'Enter the code we emailed you and choose a new password.'}</p></header>
            {forgotStep === 'email' ? <form className="gx-form" key="forgot-email" onSubmit={submitForgotEmail} noValidate>
              {nexusOn && <Field label="User ID (Tally Serial Number)" error={errors.forgot_user_id} icon={<UserIcon />}><input type="text" inputMode="numeric" value={forgotUserId} onChange={event => setForgotUserId(event.target.value)} autoComplete="username" /></Field>}
              <Field label="Registered Email" error={errors.forgot_email} icon={<MailIcon />}><input type="email" value={forgotEmail} onChange={event => setForgotEmail(event.target.value)} autoComplete="email" /></Field>
              <LoadingButton className="wide-button gx-primary" loading={busy} type="submit">Send Verification Code</LoadingButton>
              <p className="gx-switch"><button type="button" onClick={() => switchMode('login')}>Back to Login</button></p>
            </form> : <form className="gx-form" key="forgot-code" onSubmit={submitResetPassword} noValidate>
              <Field label="6-Digit Code" error={errors.code} icon={<KeyIcon />}><input name="code" inputMode="numeric" maxLength={6} value={resetForm.code} onChange={updateResetForm} autoComplete="one-time-code" /></Field>
              <PasswordField label="New Password" name="new_password" value={resetForm.new_password} visible={showResetPassword} onVisible={() => setShowResetPassword(value => !value)} onChange={updateResetForm} error={errors.new_password} autoComplete="new-password" icon={<LockIcon />} />
              <PasswordField label="Confirm New Password" name="confirm_password" value={resetForm.confirm_password} visible={showResetPassword} onVisible={() => setShowResetPassword(value => !value)} onChange={updateResetForm} error={errors.confirm_password} autoComplete="new-password" icon={<LockIcon />} />
              <LoadingButton className="wide-button gx-primary" loading={busy} type="submit">Reset Password</LoadingButton>
              <p className="gx-switch">
                <button type="button" disabled={busy || resendIn > 0} onClick={() => sendResetCode({ resend: true })}>{resendIn > 0 ? `Resend Code (${resendIn}s)` : 'Resend Code'}</button> · <button type="button" onClick={() => switchMode('login')}>Back to Login</button>
              </p>
            </form>}
          </>}
        </div>
      </section>
    </div>
    <Toast toast={toast} onDismiss={() => setToast(null)} />
  </main>
}

function tallyView(tally, connector) {
  if (tally.checking) return { tone: 'wait', title: 'Checking TallyPrime…' }
  if (tally.detected) return { tone: 'ok', title: 'TallyPrime connected' }
  if (connector !== 'ready') return { tone: 'bad', title: 'TallyPrime not verified' }
  if (tally.code === 'tally_not_running') return { tone: 'bad', title: 'TallyPrime disconnected' }
  if (tally.code === 'awaiting_server') return { tone: 'wait', title: 'TallyPrime detected, verifying…' }
  return { tone: 'bad', title: 'TallyPrime serial not verified' }
}

function StatusRow({ tone, title, detail, testId }) {
  return <div className={`gx-status gx-status-${tone}`} data-testid={testId}>
    <span className="gx-dot" aria-hidden="true" />
    <div><strong>{title}</strong>{detail && <small>{detail}</small>}</div>
  </div>
}

const FEATURES = [
  { icon: <ShieldIcon />, title: 'Secure', desc: 'Your books stay on your PC' },
  { icon: <BoltIcon />, title: 'Accurate', desc: 'Every voucher is checked before it is sent' },
  { icon: <ChartIcon />, title: 'Tally integrated', desc: 'GSTR-1, 2A and 2B into TallyPrime' },
]

function BrandPanel({ registering }) {
  return <aside className="gx-brand">
    <div className="gx-logo"><span>GT</span><strong>GSTR 2 Tally</strong></div>
    <h1>{registering ? 'Set up your account' : 'GST import, in step with Tally'}</h1>
    <p>{registering ? 'Verify the Connector, read your Tally serial, and register.' : 'Bring your GST returns into TallyPrime with confidence.'}</p>
    <ul>{FEATURES.map(feature => <li key={feature.title}><span aria-hidden="true">{feature.icon}</span><div><strong>{feature.title}</strong><small>{feature.desc}</small></div></li>)}</ul>
    <footer>Sai Infosys</footer>
  </aside>
}

function UserIcon({ filled }) {
  if (filled) {
    return <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><circle cx="12" cy="8.5" r="3.6" fill="currentColor" /><path d="M4.5 19.5c1.4-3.4 4.4-5.2 7.5-5.2s6.1 1.8 7.5 5.2" fill="currentColor" /></svg>
  }
  return <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><circle cx="12" cy="8.5" r="3.6" stroke="currentColor" strokeWidth="1.6" /><path d="M4.5 19.5c1.4-3.4 4.4-5.2 7.5-5.2s6.1 1.8 7.5 5.2" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" /></svg>
}

function MailIcon() {
  return <svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><rect x="2.5" y="4.5" width="15" height="11" rx="2" stroke="currentColor" strokeWidth="1.4" /><path d="M3 5.5l7 5.5 7-5.5" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" /></svg>
}

function LockIcon() {
  return <svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><rect x="4" y="9" width="12" height="8.5" rx="2" stroke="currentColor" strokeWidth="1.4" /><path d="M6.5 9V6.5a3.5 3.5 0 0 1 7 0V9" stroke="currentColor" strokeWidth="1.4" /></svg>
}

function PhoneIcon() {
  return <svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="M6 2.5h2l1 3-1.5 1.5a9 9 0 0 0 4.5 4.5L13.5 10l3 1v2c0 1.1-.9 2-2 2A11.5 11.5 0 0 1 4 4.5c0-1.1.9-2 2-2Z" stroke="currentColor" strokeWidth="1.3" strokeLinejoin="round" /></svg>
}

function ArrowRightIcon() {
  return <svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="M4 10h12M11 5l5 5-5 5" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" /></svg>
}

function KeyIcon() {
  return <svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><circle cx="7" cy="12" r="3.6" stroke="currentColor" strokeWidth="1.4" /><path d="M9.8 9.4 17 3m-3.4 3 2.4 2.4" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" /></svg>
}

function ShieldIcon() {
  return <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M12 3l7 3v5c0 5-3 8.5-7 10-4-1.5-7-5-7-10V6l7-3Z" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" /></svg>
}

function BoltIcon() {
  return <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M13 2 4 14h6l-1 8 9-12h-6l1-8Z" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" /></svg>
}

function ChartIcon() {
  return <svg viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M4 20V10M11 20V4M18 20v-7" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" /></svg>
}

function Field({ label, error, children, icon }) {
  return <label className="form-field">
    <span>{label}</span>
    {icon ? <div className="input-icon-field"><span className="input-icon" aria-hidden="true">{icon}</span>{children}</div> : children}
    {error && <small role="alert">{error}</small>}
  </label>
}

const EyeIcon = ({ open }) => open
  ? <svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="M2 10s3-6 8-6 8 6 8 6-3 6-8 6-8-6-8-6Z" stroke="currentColor" strokeWidth="1.4" /><circle cx="10" cy="10" r="2.4" stroke="currentColor" strokeWidth="1.4" /></svg>
  : <svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="M2 10s3-6 8-6 8 6 8 6-3 6-8 6-8-6-8-6Z" stroke="currentColor" strokeWidth="1.4" /><circle cx="10" cy="10" r="2.4" stroke="currentColor" strokeWidth="1.4" /><path d="M3 3l14 14" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" /></svg>

function PasswordField({ label, name, value, visible, onVisible, onChange, error, autoComplete, icon }) {
  return <Field label={label} error={error}>
    <div className="password-wrap">
      {icon && <span className="input-icon" aria-hidden="true">{icon}</span>}
      <input name={name} type={visible ? 'text' : 'password'} value={value} onChange={onChange} autoComplete={autoComplete} />
      <button type="button" aria-label={visible ? 'Hide password' : 'Show password'} onClick={onVisible}><EyeIcon open={visible} /></button>
    </div>
  </Field>
}
