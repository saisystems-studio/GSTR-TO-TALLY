// @vitest-environment jsdom
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'
import { test, expect, vi, beforeEach, afterEach } from 'vitest'

globalThis.IS_REACT_ACT_ENVIRONMENT = true
vi.mock('../components/gst-tally/ImportTransfer3D', () => ({ default: () => null }))
vi.mock('../components/gst-tally/DataTransferAnimation', () => ({ default: () => null }))
vi.mock('../components/processing/TallyEngineOrbit', () => ({ default: () => null }))
vi.mock('../components/common/AppShell', () => ({ default: ({ children }) => children }))
import { Step6ImportScreen } from './GstTallyImport.jsx'

let container, root
beforeEach(() => { document.body.innerHTML = ''; container = document.createElement('div'); document.body.appendChild(container); root = createRoot(container) })
afterEach(async () => { await act(async () => root.unmount()) })
const text = () => document.body.textContent
const buttons = () => [...document.querySelectorAll('button')]

// Batch #11: 619 previewed vouchers
const voucherResult = { summary: { total: 619, eligible: 619 } }
const base = { batch: { id: 11, file_name: 'gstr2a.json' }, jobStatus: null, pauseAction: '', voucherResult, loading: false, stalledMessage: '',
  onImport: () => {}, onPause: () => {}, onResume: () => {}, onViewError: () => {}, onBackToVouchers: () => {}, onFinish: () => {} }
const render = async props => { await act(async () => { root.render(<Step6ImportScreen {...base} {...props} />) }) }

test('failed job with no summary (relay timeout) is NOT "No Valid Invoice Records": 619 remaining, reason shown, Retry offered', async () => {
  await render({ result: { import_status: 'Import Failed', message: 'Tally acknowledgement is pending; reconciliation is required before retrying.',
                           error_code: 'TALLY_AGENT_RESULT_UNKNOWN', summary: { imported: undefined, failed: undefined, skipped: undefined } } })
  expect(text()).not.toContain('No Valid Invoice Records')
  expect(text()).toContain('Import Did Not Complete')
  expect(text()).toContain('TALLY_AGENT_RESULT_UNKNOWN')
  expect(text()).toContain('619')                                   // total and remaining both reflect the real batch
  const retry = buttons().find(b => b.textContent.includes('Retry Import'))
  expect(retry).toBeTruthy(); expect(retry.disabled).toBe(false)
  expect(buttons().find(b => b.textContent === 'Finish')).toBeTruthy()
})

test('interrupted job shows "Import Interrupted" with Retry, never "No Valid Invoice Records"', async () => {
  await render({ result: { __interrupted: true } })
  expect(text()).toContain('Import Interrupted')
  expect(text()).not.toContain('No Valid Invoice Records')
  expect(buttons().some(b => b.textContent.includes('Retry Import'))).toBe(true)
})

test('a genuinely empty source still says "No Valid Invoice Records"', async () => {
  await render({ voucherResult: { summary: { total: 0 } }, result: { import_status: 'Import Successful', summary: { total: 0, imported: 0 } } })
  expect(text()).toContain('No Valid Invoice Records')
})

test('partial result: Imported / Not Imported / Remaining counters and Retry reflect the real batch', async () => {
  await render({ result: { import_status: 'Partial Import', summary: { total: 619, imported: 400, already_imported: 5, failed: 14, skipped: 0 }, results: [] } })
  expect(text()).toContain('Import Incomplete')                      // 200 vouchers still unprocessed -> never "Completed"
  expect(text()).toContain('400'); expect(text()).toContain('200')
  expect(buttons().some(b => b.textContent.includes('Retry Import'))).toBe(true)
})

test('a re-upload of 213 already imported records shows 213, not zero', async () => {
  await render({ batch: { id: 12, file_name: 'a.json', duplicate_rows: 213, imported_rows: 0 }, voucherResult: { summary: { total: 0, eligible: 0 } },
    result: { import_status: 'Import Failed', summary: { total: 0 } } })
  expect(text()).not.toContain('No Valid Invoice Records')
  expect(text()).not.toContain('Import Did Not Complete')
  expect(text()).toContain('All 213 records in this file were imported earlier')
  expect(text()).toContain('213 of 213 processed')
  expect(buttons().find(b => b.textContent.includes('Retry Import'))).toBeFalsy()
})

test('a genuinely empty file still says there are no records', async () => {
  await render({ batch: { id: 13, file_name: 'a.json', duplicate_rows: 0, imported_rows: 0 }, voucherResult: { summary: { total: 0 } } })
  expect(text()).toContain('No Valid Invoice Records')
})

test('a running import shows its actual stage and the counts confirmed so far', async () => {
  await render({ jobStatus: { status: 'RUNNING', stage: 'Sending vouchers 101-200 of 594 to Tally', total: 619, processed: 100, imported: 100, started_at: new Date().toISOString() } })
  expect(text()).toContain('Sending vouchers 101-200 of 594 to Tally')
  expect(text()).toContain('100 of 619 processed')
})
