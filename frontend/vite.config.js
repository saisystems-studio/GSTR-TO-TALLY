import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import { createReadStream, existsSync, openSync, readFileSync, statSync } from 'node:fs'
import { connect } from 'node:net'
import { resolve } from 'node:path'
import { spawn } from 'node:child_process'

// Dev only: serve the connector installer. Without this, Vite's SPA fallback answers
// /gstr2tally/downloads/*.exe with index.html (HTTP 200, ~1 KB), which the browser saves as a
// "corrupted" .exe. The dev server serves the locally built DEV installer (loopback origin) when one exists; otherwise it
// redirects to the released installer on the production site, so "Download Connector" never ends in a 404
// ("File wasn't available on site").
const releaseDir = resolve(__dirname, '../local-tally-agent/release')
function releaseOrigin() {
  try {
    const { origin } = JSON.parse(readFileSync(resolve(__dirname, '../local-tally-agent/release.json'), 'utf8').replace(/^\uFEFF/, ''))
    if (/^https:\/\/[A-Za-z0-9.-]+$/.test(String(origin || '').replace(/\/+$/, ''))) return origin.replace(/\/+$/, '')
  } catch { /* fall through */ }
  return 'https://saiinfosysmdu.in'
}
function connectorDownloads() {
  const handler = (req, res, next) => {
    const match = /^\/gstr2tally\/downloads\/([A-Za-z0-9._-]+\.exe)(?:\?.*)?$/.exec(req.url || '')
    if (!match) return next()
    const dev = resolve(releaseDir, match[1].replace(/\.exe$/i, '-DEV.exe'))
    if (!existsSync(dev) || statSync(dev).size < 1024 * 1024) {
      res.statusCode = 302
      res.setHeader('Location', `${releaseOrigin()}/gstr2tally/downloads/${match[1]}`)
      res.setHeader('Cache-Control', 'no-store')
      res.end()
      return
    }
    res.setHeader('Content-Type', 'application/octet-stream')
    res.setHeader('Content-Length', statSync(dev).size)
    res.setHeader('Content-Disposition', `attachment; filename="${match[1]}"`)
    createReadStream(dev).pipe(res)
  }
  // Do not return the connect app: Vite treats a returned function as a post-middleware hook.
  return {
    name: 'connector-downloads',
    configureServer(server) { server.middlewares.use(handler) },
    configurePreviewServer(server) { server.middlewares.use(handler) },
  }
}

// Dev only: the local backend gets its own Connector, like the Desktop edition (desktop/src/desktop_connector.py). The installed
// Connector keeps reporting to the live server on port 47831; local-tally-agent/dev_connector.py runs the same program for the
// local backend on port 47835, with its own data folder and pairing. It is started here (once; a running one is reused) so
// opening the local app connects to TallyPrime with no manual step. Set GSTR_DEV_CONNECTOR=0 to start it yourself.
export const DEV_CONNECTOR_PORT = 47835
function localConnector() {
  return {
    name: 'local-connector',
    configureServer() {
      if (process.env.VITEST || process.env.GSTR_DEV_CONNECTOR === '0') return
      const scripts = resolve(__dirname, '../backend/.venv/Scripts')
      const python = [resolve(scripts, 'pythonw.exe'), resolve(scripts, 'python.exe')].find(existsSync)
      const script = resolve(__dirname, '../local-tally-agent/dev_connector.py')
      if (!python || !existsSync(script)) { console.warn('[local-connector] backend/.venv or dev_connector.py missing; local Connector not started.'); return }
      // Detached: it keeps TallyPrime connected across dev-server restarts; a second start exits at once (single instance).
      spawn(python, [script], { detached: true, stdio: 'ignore', windowsHide: true,
        env: { ...process.env, GSTR_DEV_CONNECTOR_PORT: String(DEV_CONNECTOR_PORT) } }).unref()
      console.log(`[local-connector] local-backend Connector on http://127.0.0.1:${DEV_CONNECTOR_PORT}/health`)
    },
  }
}

// Dev only: the page's /api proxy and the local Connector both need the Django backend on 127.0.0.1:8000. Without it the
// Connector cannot pair, the serial is never verified (stuck on "TallyPrime detected, verifying…") and Nexus registration
// never runs. Started here when nothing answers on that port (a running backend is reused). Set GSTR_DEV_BACKEND=0 to start
// it yourself. Logs: backend/runserver.out.log and backend/runserver.err.log.
export const DEV_BACKEND_PORT = 8000
function portOpen(port) {
  return new Promise(done => {
    const socket = connect({ host: '127.0.0.1', port })
    socket.setTimeout(1000)
    socket.once('connect', () => { socket.destroy(); done(true) })
    socket.once('timeout', () => { socket.destroy(); done(false) })
    socket.once('error', () => done(false))
  })
}
function localBackend() {
  return {
    name: 'local-backend',
    async configureServer() {
      if (process.env.VITEST || process.env.GSTR_DEV_BACKEND === '0') return
      if (await portOpen(DEV_BACKEND_PORT)) { console.log(`[local-backend] reusing backend on http://127.0.0.1:${DEV_BACKEND_PORT}`); return }
      const backend = resolve(__dirname, '../backend')
      // python.exe, not pythonw.exe: runserver writes to stdout, which pythonw does not have.
      const python = resolve(backend, '.venv/Scripts/python.exe')
      if (!existsSync(python)) { console.warn('[local-backend] backend/.venv missing; start the backend yourself (manage.py runserver 127.0.0.1:8000).'); return }
      const out = openSync(resolve(backend, 'runserver.out.log'), 'a'), err = openSync(resolve(backend, 'runserver.err.log'), 'a')
      // Detached: it keeps running across dev-server restarts; the port check above prevents a second copy.
      spawn(python, ['manage.py', 'runserver', `127.0.0.1:${DEV_BACKEND_PORT}`, '--noreload'], { cwd: backend, detached: true, stdio: ['ignore', out, err], windowsHide: true }).unref()
      console.log(`[local-backend] started backend on http://127.0.0.1:${DEV_BACKEND_PORT}`)
    },
  }
}

export default defineConfig(({ command, mode }) => {
  // The local app (npm run dev) talks to the local Connector; builds and other modes keep their own settings.
  // A value you set yourself is kept; the one set here is refreshed when the dev server restarts in the same process.
  // (47832 belongs to the Desktop UI server, never to a Connector: a value pointing there is stale and replaced.)
  const own = !process.env.VITE_CONNECTOR_HEALTH_URL || process.env.GSTR_DEV_HEALTH_AUTO === '1'
    || process.env.VITE_CONNECTOR_HEALTH_URL === 'http://127.0.0.1:47832/health'
  if (command === 'serve' && mode === 'development' && !process.env.VITEST && own) {
    process.env.VITE_CONNECTOR_HEALTH_URL = `http://127.0.0.1:${DEV_CONNECTOR_PORT}/health`
    process.env.GSTR_DEV_HEALTH_AUTO = '1'
  }
  return {
    plugins: [react(), connectorDownloads(), localBackend(), localConnector()],
    server: { host: '127.0.0.1', port: 5173, strictPort: false, proxy: { '/api': 'http://127.0.0.1:8000' } },
  }
})
