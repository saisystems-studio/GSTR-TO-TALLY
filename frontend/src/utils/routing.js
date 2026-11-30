// App-route helpers so the SPA works under a sub-path (web: /gstr2tally/) and at the root (dev, desktop EXE).
// API calls stay absolute (/api/...) because Nginx proxies /api/ to Django; only browser-history paths get the prefix.
export function makeRouting(baseUrl = '/') {
  const base = String(baseUrl).startsWith('/') ? String(baseUrl).replace(/\/+$/, '') : ''   // '/', './' (desktop) => no prefix
  const appPath = path => base + path
  const stripBase = pathname => (base && (pathname === base || pathname.startsWith(base + '/')) ? (pathname.slice(base.length) || '/') : pathname)
  return { base, appPath, stripBase }
}

const routing = makeRouting(import.meta.env?.BASE_URL || '/')
export const appPath = routing.appPath
export const currentPath = () => routing.stripBase(window.location.pathname)
