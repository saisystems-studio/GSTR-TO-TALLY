// Centered confirm dialog with an X close button (X, Esc and the backdrop behave like Cancel). Used for device-transfer confirmation.
// Self-styled (confirm-dialog.css) so it looks the same on every screen, in the web app and in the Desktop window.
import { useEffect, useRef } from 'react'
import '../../styles/confirm-dialog.css'

const DeviceIcon = () => (
  <svg viewBox="0 0 24 24" width="26" height="26" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <rect x="2" y="4" width="14" height="10" rx="1.5" /><path d="M6 18h6M9 14v4" /><rect x="17" y="8" width="5" height="10" rx="1" /><path d="M19.5 15.5h0" />
  </svg>
)

export default function ConfirmDialog({ open, title, message, note, okLabel = 'OK', cancelLabel = 'Cancel', onOk, onCancel }) {
  const okRef = useRef(null)
  useEffect(() => {
    if (!open) return undefined
    okRef.current?.focus()
    const onKey = event => { if (event.key === 'Escape') onCancel?.() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, onCancel])
  if (!open) return null
  return <div className="cd-overlay" data-testid="confirm-dialog" onMouseDown={event => { if (event.target === event.currentTarget) onCancel?.() }}>
    <div className="cd-box" role="alertdialog" aria-modal="true" aria-labelledby="cd-title" aria-describedby="cd-message">
      <button type="button" className="cd-close" aria-label="Close" onClick={onCancel}>×</button>
      <div className="cd-icon"><DeviceIcon /></div>
      <h3 id="cd-title" className="cd-title">{title}</h3>
      <p id="cd-message" className="cd-message">{message}</p>
      {note ? <p className="cd-note">{note}</p> : null}
      <div className="cd-actions">
        <button type="button" className="cd-btn cd-btn-secondary" onClick={onCancel}>{cancelLabel}</button>
        <button type="button" ref={okRef} className="cd-btn cd-btn-primary" onClick={onOk}>{okLabel}</button>
      </div>
    </div>
  </div>
}
