// Centered OK/Cancel dialog with an X close button (X behaves like Cancel). Used for device-transfer confirmation.
const overlay = { position: 'fixed', inset: 0, background: 'rgba(15,23,42,.45)', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 1000 }
const box = { background: '#fff', borderRadius: 12, padding: '22px 24px', width: 'min(420px, 92vw)', boxShadow: '0 20px 50px rgba(0,0,0,.25)', position: 'relative' }
const closeBtn = { position: 'absolute', top: 8, right: 12, border: 0, background: 'transparent', fontSize: 22, cursor: 'pointer', lineHeight: 1 }

export default function ConfirmDialog({ open, title, message, okLabel = 'OK', cancelLabel = 'Cancel', onOk, onCancel }) {
  if (!open) return null
  return <div style={overlay} role="dialog" aria-modal="true" aria-label={title} data-testid="confirm-dialog">
    <div style={box}>
      <button type="button" style={closeBtn} aria-label="Close" onClick={onCancel}>×</button>
      <h3 style={{ margin: '0 0 8px' }}>{title}</h3>
      <p style={{ margin: '0 0 18px' }}>{message}</p>
      <div style={{ display: 'flex', gap: 10, justifyContent: 'flex-end' }}>
        <button type="button" className="secondary-button" onClick={onCancel}>{cancelLabel}</button>
        <button type="button" className="wide-button" onClick={onOk}>{okLabel}</button>
      </div>
    </div>
  </div>
}
