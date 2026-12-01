import { CONNECTOR_FILE_NAME, CONNECTOR_URL, CONNECTOR_VERSION } from '../../utils/connectorRelease.js'

// The only Connector download in the application. The Desktop edition contains its own Connector, so it offers none.
export default function ConnectorDownload({ className = 'connector-download-button', onClick }) {
  if (import.meta.env.VITE_BACKEND_ORIGIN) return null
  return <div className="connector-download">
    <a className={className} data-testid="download-connector" href={CONNECTOR_URL} download={CONNECTOR_FILE_NAME} onClick={onClick}>Download Connector</a>
    <small className="connector-download-version">Version {CONNECTOR_VERSION} · Windows</small>
  </div>
}
