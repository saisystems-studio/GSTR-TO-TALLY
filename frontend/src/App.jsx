import { useEffect, useState } from 'react'
import GstTallyImport from './pages/GstTallyImport.jsx'
import Login from './pages/Login.jsx'
import { startNexusSession } from './services/nexusApi.js'
import SubscriptionExpired from './pages/SubscriptionExpired.jsx'
import SuperAdminApp from './superadmin/SuperAdminApp.jsx'
import { authenticatedFetch, clearSession, signOut, validateSession } from './services/authApi.js'
import { getMySubscription } from './services/subscriptionApi.js'
import { pairConnectorEnrollment } from './services/gstTallyApi.js'
import { appPath, currentPath } from './utils/routing.js'

export default function App() {
  return currentPath().startsWith('/superadmin') ? <SuperAdminApp /> : <CustomerApp />
}

function CustomerApp() {
  const [authState, setAuthState] = useState({ status: 'loading', user: null })
  const [loginNotice, setLoginNotice] = useState('')
  // Fetched once per session (spec section 19) -- null just means "not
  // known yet"/"couldn't be read", which never blocks anything on its own;
  // only an actual EXPIRED response (here, or from the subscription-blocked
  // event below) switches the app to the expired screen. This keeps a
  // hiccup in this brand-new endpoint from taking down the existing
  // Login -> Upload -> ... flow for every other status.
  const [subscription, setSubscription] = useState(null)

  useEffect(() => {
    let cancelled = false
    const isProtectedRoute = /^\/gst-tally(?:\/.*)?$/.test(currentPath())
    const sessionExpired = event => {
      if (cancelled) return
      const message = event?.detail?.message
      if (message) setLoginNotice(message)
      setAuthState({ status: 'anonymous', user: null })
      if (isProtectedRoute) window.history.replaceState({}, '', appPath('/login'))
    }

    const fallbackTimer = window.setTimeout(() => {
      if (cancelled) return
      setAuthState({ status: 'anonymous', user: null })
      if (isProtectedRoute) window.history.replaceState({}, '', appPath('/login'))
    }, 8000)

    window.addEventListener('gst-session-expired', sessionExpired)
    validateSession().then(session => {
      if (cancelled) return
      const user = session?.user || null
      const nextState = user ? { status: 'authenticated', user } : { status: 'anonymous', user: null }
      setAuthState(nextState)
      if (user) {
        // Keep the #connector=<id>.<proof> pairing hash: the connector's link must survive this redirect so the
        // browser can pair (previously it was dropped here, so registration always said "Connector not running").
        if (!/^\/gst-tally(?:\/.*)?$/.test(currentPath())) {
          window.history.replaceState({}, '', appPath('/gst-tally') + window.location.hash)
        }
      } else {
        window.history.replaceState({}, '', appPath('/login') + window.location.hash)
      }
    }).catch(() => {
      if (cancelled) return
      clearSession()
      setAuthState({ status: 'anonymous', user: null })
      if (isProtectedRoute) window.history.replaceState({}, '', appPath('/login'))
    }).finally(() => {
      if (!cancelled) window.clearTimeout(fallbackTimer)
    })

    return () => {
      cancelled = true
      window.clearTimeout(fallbackTimer)
      window.removeEventListener('gst-session-expired', sessionExpired)
    }
  }, [])

  // Read once as soon as the session is confirmed (covers both a fresh
  // login and a page reload that resumes an existing session) -- never
  // polled, since the enforcement middleware itself is the real-time check
  // on every protected request; this is only for the banner/expired screen.
  useEffect(() => {
    if (authState.status !== 'authenticated') return
    let cancelled = false
    getMySubscription().then(result => { if (!cancelled) setSubscription(result) }).catch(() => {})
    return () => { cancelled = true }
  }, [authState.status])

  useEffect(() => {
    if (authState.status !== 'authenticated') return
    const value = String(window.location.hash || '').match(/^#connector=([^\.]+)\.(.+)$/)
    if (!value) return
    pairConnectorEnrollment({ enrollmentId: value[1], proof: value[2] })
      .catch(() => {})   // shown by the Connect Tally panel; the link is used once, never re-sent on reload
      .finally(() => { window.history.replaceState({}, '', window.location.pathname + window.location.search) })
  }, [authState.status])

  // Mirrors the existing 'gst-session-expired' listener above -- any
  // protected GSTR 2 Tally call the middleware blocks (see
  // gstTallyApi.js's request()) fires this immediately, so the app switches
  // to the expired screen the instant it happens, not only after the next
  // manual subscription-status fetch.
  useEffect(() => {
    const onBlocked = event => {
      setSubscription(previous => ({
        ...(previous || {}),
        subscription_status: event?.detail?.code === 'SUBSCRIPTION_SUSPENDED' ? 'SUSPENDED' : 'EXPIRED',
        is_expired: event?.detail?.code === 'SUBSCRIPTION_EXPIRED',
        expiry_date: event?.detail?.expiry_date || previous?.expiry_date,
      }))
    }
    window.addEventListener('gst-subscription-blocked', onBlocked)
    return () => window.removeEventListener('gst-subscription-blocked', onBlocked)
  }, [])

  useEffect(() => {
    if (authState.status !== 'authenticated' || !authState.user?.tally_serial) return undefined
    return startNexusSession(authenticatedFetch, code => {
      clearSession()
      setLoginNotice(code === 'device_replaced'
        ? 'You were signed out because your account was opened on another device.'
        : 'This session has ended. Please sign in again.')
      setAuthState({ status: 'anonymous', user: null })
    })
  }, [authState.status, authState.user?.tally_serial])

  const login = user => {
    setLoginNotice('')
    setSubscription(null)
    setAuthState({ status: 'authenticated', user: user || null })
    if (currentPath() !== '/gst-tally') {
      window.history.pushState({}, '', appPath('/gst-tally'))
    }
  }
  const logout = async () => {
    await signOut()
    setAuthState({ status: 'anonymous', user: null })
    setSubscription(null)
    window.history.pushState({}, '', appPath('/login'))
  }

  if (authState.status === 'loading') {
    return <main className="auth-loading" aria-label="Validating session"><span>Loading secure session...</span></main>
  }

  if (authState.status !== 'authenticated') {
    return <Login onLogin={login} notice={loginNotice} />
  }
  // Suspended reads the same as expired here (spec section 7: neither goes
  // to the normal dashboard) -- the screen's own copy always shows the real
  // expiry_date regardless of which of the two blocked it.
  if (subscription?.subscription_status === 'EXPIRED' || subscription?.subscription_status === 'SUSPENDED') {
    return <SubscriptionExpired user={authState.user} subscription={subscription} onLogout={logout} />
  }
  return <GstTallyImport user={authState.user} onLogout={logout} subscription={subscription} />
}
