// Single source of the API prefix, derived from the Vite base so no service hard-codes the deployment path.
//   production web  (--base /gstr2tally/) -> '/gstr2tally'  => /gstr2tally/api/...
//   local dev       (base '/')            -> ''            => /api/...   (Vite proxy)
//   Windows Desktop (base './')           -> ''            => /api/...   (local UI server maps /api/ to the release origin)
export const apiRootFor = base => (typeof base === 'string' && base.startsWith('/') && base !== '/' ? base.replace(/\/+$/, '') : '')
export const API_ROOT = apiRootFor(import.meta.env?.BASE_URL)
