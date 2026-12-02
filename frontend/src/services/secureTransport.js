// AES-256-GCM encryption of every same-origin API request and response (backend: gst_tally/payload_encryption.py).
// The key comes from an ephemeral ECDH exchange, is non-extractable and lives only in this page's memory.
// Connector (loopback) and third-party requests are passed through untouched.
const INFO = 'gstr2tally-api-v1'
const encoder = new TextEncoder()
const toBase64 = bytes => btoa(String.fromCharCode(...new Uint8Array(bytes)))
const fromBase64 = text => Uint8Array.from(atob(text), c => c.charCodeAt(0))
const aad = (...parts) => encoder.encode(parts.join('|'))

export function createSecureFetch({ fetcher, origin, apiRoot = '', crypto = globalThis.crypto, now = () => Date.now() }) {
  const prefix = `${apiRoot}/api/`
  let session = null

  async function handshake() {
    const subtle = crypto.subtle
    const pair = await subtle.generateKey({ name: 'ECDH', namedCurve: 'P-256' }, false, ['deriveBits'])
    const mine = new Uint8Array(await subtle.exportKey('raw', pair.publicKey))
    const response = await fetcher(`${origin}${prefix}secure/handshake/`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ publicKey: toBase64(mine) }), cache: 'no-store' })
    // Fail closed: sensitive data is never sent in clear because the secure channel could not be set up.
    if (!response.ok) throw new Error(`Secure connection to the server could not be established (HTTP ${response.status}). Retry, or contact support.`)
    const data = await response.json()
    const theirs = fromBase64(data.publicKey)
    const peer = await subtle.importKey('raw', theirs, { name: 'ECDH', namedCurve: 'P-256' }, false, [])
    const shared = await subtle.deriveBits({ name: 'ECDH', public: peer }, pair.privateKey, 256)
    const material = await subtle.importKey('raw', shared, 'HKDF', false, ['deriveKey'])
    const key = await subtle.deriveKey({ name: 'HKDF', hash: 'SHA-256', salt: new Uint8Array([...mine, ...theirs]), info: encoder.encode(INFO) },
      material, { name: 'AES-GCM', length: 256 }, false, ['encrypt', 'decrypt'])
    return { key, ticket: data.ticket, expires: now() + (data.expiresIn - 60) * 1000 }
  }
  async function currentSession() {
    if (session) { const value = await session; if (value.expires > now()) return value; session = null }
    if (!session) session = handshake().catch(error => { session = null; throw error })
    return session
  }

  async function send(url, options, retry) {
    const { key, ticket } = await currentSession()
    const method = (options.method || 'GET').toUpperCase()
    const path = decodeURIComponent(url.pathname.slice(apiRoot.length))
    const headers = new Headers(options.headers || {})
    const iv = crypto.getRandomValues(new Uint8Array(12))   // fresh for every request
    const requestIv = toBase64(iv)
    headers.set('X-Enc-Ticket', ticket)
    headers.set('X-Enc-IV', requestIv)
    let body = options.body
    if (body !== undefined && body !== null) {
      const wrapped = new Response(body)   // serialises strings, Blobs and FormData (file uploads) alike
      const contentType = headers.get('Content-Type') || wrapped.headers.get('Content-Type') || 'application/octet-stream'
      body = await crypto.subtle.encrypt({ name: 'AES-GCM', iv, additionalData: aad('req', method, path, contentType) }, key, await wrapped.arrayBuffer())
      headers.set('X-Enc-Body', '1')
      headers.set('X-Enc-Content-Type', contentType)
      headers.set('Content-Type', 'application/octet-stream')
    }
    const response = await fetcher(url.href, { ...options, method, headers, body })
    // The server rejected the ticket before doing anything, so sending once more with a new key is safe.
    if (response.headers.get('X-Enc-Error') === 'session' && retry) { session = null; return send(url, options, false) }
    const responseIv = response.headers.get('X-Enc-IV')
    if (!responseIv) {
      const empty = method === 'HEAD' || [204, 205, 304].includes(response.status) || response.headers.get('Content-Length') === '0'
      if (response.ok && !empty) throw new Error('The server sent an unprotected reply. It was rejected.')
      return response   // error pages from a proxy, or an encryption error
    }
    const contentType = response.headers.get('X-Enc-Content-Type')
    const plain = await crypto.subtle.decrypt({ name: 'AES-GCM', iv: fromBase64(responseIv), additionalData: aad('res', method, path, response.status, contentType, requestIv) }, key, await response.arrayBuffer())
    const clean = new Headers(response.headers)
    clean.set('Content-Type', contentType)
    clean.delete('Content-Length')
    return new Response(plain, { status: response.status, statusText: response.statusText, headers: clean })
  }

  return function secureFetch(input, options = {}) {
    if (typeof input !== 'string' && !(input instanceof URL)) return fetcher(input, options)
    const url = new URL(input, origin)
    if (url.origin !== new URL(origin).origin || !url.pathname.startsWith(prefix)) return fetcher(input, options)
    return send(url, options, true)
  }
}

// Wraps window.fetch once, so every existing API client (customer app and Super Admin) is covered without changing any of them.
export function installSecureTransport({ apiRoot, enabled = true, scope = globalThis } = {}) {
  if (!enabled) return false
  if (!scope.crypto?.subtle) { console.warn('GSTR2Tally: payload encryption needs HTTPS (or 127.0.0.1). This page is not a secure context.'); return false }
  scope.fetch = createSecureFetch({ fetcher: scope.fetch.bind(scope), origin: scope.location.origin, apiRoot, crypto: scope.crypto })
  return true
}
