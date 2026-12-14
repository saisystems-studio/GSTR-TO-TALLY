// @vitest-environment jsdom
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'
import { test, expect, vi, beforeEach } from 'vitest'

vi.mock('../../services/gstTallyApi', () => ({ pairConnectorEnrollment: vi.fn() }))
vi.mock('./DeviceTransferDialog', () => ({ default: () => null }))
globalThis.IS_REACT_ACT_ENVIRONMENT = true

import Step3Verification from './Step3Verification'

const good = () => ({ ready: true, tally_connected: true, company: { gstin_match: true, source_gstin: 'G', tally_gstin: 'G' },
  tally_license: { match: true, registered_serial: 'S', detected_serial: 'S' }, product: { allowed: true, limit: 1, used: 1 },
  device: { authorized: true, limit_allowed: true, limit: 1, used: 1 }, errors: [] })
const company = { company_verified: true, company_details_saved: true }

let container, root
beforeEach(() => {
  globalThis.fetch = vi.fn(() => Promise.reject(new Error('no connector')))   // loopback health unreachable
  container = document.createElement('div'); document.body.innerHTML = ''; document.body.appendChild(container)
  root = createRoot(container)
})

const render = async props => { await act(async () => { root.render(<Step3Verification {...props} />) }) }

test('a re-created verification result never fires another prepare request', async () => {
  const onConfirmMasters = vi.fn()
  const base = { companyInfo: null, confirmLoading: false, confirmDone: false, confirmError: '', onSelectGstin: () => {}, onConfirmMasters, onRetryLicense: () => {} }
  await render({ ...base, licenseResult: good(), companyResult: company })
  await render({ ...base, licenseResult: good(), companyResult: company })          // new object identity, same outcome
  await render({ ...base, licenseResult: good(), companyResult: { ...company } })
  expect(onConfirmMasters).toHaveBeenCalledTimes(1)
})

test('preparation progress and then the exact error are shown', async () => {
  const base = { companyInfo: null, confirmDone: false, onSelectGstin: () => {}, onConfirmMasters: () => {}, onRetryLicense: () => {}, licenseResult: good(), companyResult: company }
  await render({ ...base, confirmLoading: true, confirmProgress: 'Creating missing masters (25 of 134)', confirmError: '' })
  expect(document.body.textContent).toContain('Creating missing masters (25 of 134)')
  await render({ ...base, confirmLoading: false, confirmProgress: '', confirmError: 'Tally read failed: no answer' })
  expect(document.body.textContent).toContain('Tally read failed: no answer')
  expect(document.body.textContent).not.toContain('Preparing Tally masters')
})

test('hook order is stable across loading -> failure -> success -> auto-navigation (no React #310)', async () => {
  const errors = []
  const spy = vi.spyOn(console, 'error').mockImplementation((...a) => errors.push(String(a[0])))
  const onConfirmMasters = vi.fn()
  const base = { companyInfo: null, confirmLoading: false, confirmDone: false, confirmError: '', onSelectGstin: () => {}, onConfirmMasters, onRetryLicense: () => {} }

  await render({ ...base, licenseResult: null, companyResult: null })                 // loading: component returns null
  expect(container.textContent).toBe('')
  await render({ ...base, licenseResult: { ...good(), ready: false, company: { gstin_match: false }, errors: [{ code: 'COMPANY_GSTIN_MISMATCH', message: 'Open the right company' }] }, companyResult: { company_verified: false, company_details_saved: false } })
  expect(document.body.textContent).toContain('Verification Failed')                  // failure
  expect(onConfirmMasters).not.toHaveBeenCalled()                                     // genuine failure never auto-advances
  await render({ ...base, licenseResult: null, companyResult: null })                 // back to loading (null) after content: the #310 case
  await render({ ...base, licenseResult: good(), companyResult: company })            // success
  expect(document.body.textContent).toContain('Verification Complete')
  expect(onConfirmMasters).toHaveBeenCalledTimes(1)                                   // automatic Step 4 navigation, once
  await render({ ...base, licenseResult: good(), companyResult: company, confirmDone: true })
  expect(onConfirmMasters).toHaveBeenCalledTimes(1)

  spy.mockRestore()
  expect(errors.filter(m => /310|Rendered (more|fewer) hooks|change in the order of Hooks/i.test(m))).toEqual([])
})

test('success with a mismatching GSTIN or disconnected Tally does not navigate', async () => {
  const onConfirmMasters = vi.fn()
  const base = { companyInfo: null, confirmLoading: false, confirmDone: false, confirmError: '', onSelectGstin: () => {}, onConfirmMasters, onRetryLicense: () => {} }
  await render({ ...base, licenseResult: { ...good(), tally_connected: false, ready: false, errors: [{ code: 'TALLY_NOT_CONNECTED', message: 'x' }] }, companyResult: company })
  await render({ ...base, licenseResult: { ...good(), company: { gstin_match: false }, ready: false, errors: [{ code: 'COMPANY_GSTIN_MISMATCH', message: 'x' }] }, companyResult: company })
  expect(onConfirmMasters).not.toHaveBeenCalled()
})

test('a return without a company GSTIN offers the open Tally company GSTIN, and only on an explicit click', async () => {
  const onSelectGstin = vi.fn(() => Promise.resolve())
  const missing = { company_verified: false, company_details_saved: false, company_error: 'SOURCE_COMPANY_GSTIN_MISSING',
    current_tally_company_gstin: '33ABCFM7979B1Z7', current_tally_company_name: 'D', message: 'Unable to identify the company GSTIN from the uploaded return.' }
  const license = { ...good(), ready: false, errors: [{ code: 'SOURCE_COMPANY_GSTIN_MISSING', message: 'Identify the company GSTIN from the uploaded return.' }] }
  await render({ companyInfo: null, companyResult: missing, licenseResult: license, confirmLoading: false, confirmDone: false, confirmError: '',
    onSelectGstin, onConfirmMasters: () => {}, onRetryLicense: () => {} })
  expect(onSelectGstin).not.toHaveBeenCalled()
  const button = [...document.querySelectorAll('button')].find(b => b.textContent.includes('Use GSTIN 33ABCFM7979B1Z7'))
  expect(button).toBeTruthy()
  await act(async () => { button.click() })
  expect(onSelectGstin).toHaveBeenCalledWith('33ABCFM7979B1Z7')
})

test('a genuine GSTIN mismatch never offers the Tally GSTIN', async () => {
  const mismatch = { company_verified: false, company_details_saved: false, company_error: 'COMPANY_GSTIN_MISMATCH', current_tally_company_gstin: '33ABCFM7979B1Z7' }
  await render({ companyInfo: null, companyResult: mismatch, licenseResult: good(), confirmLoading: false, confirmDone: false, confirmError: '',
    onSelectGstin: vi.fn(), onConfirmMasters: () => {}, onRetryLicense: () => {} })
  expect(document.body.textContent).not.toContain('Use GSTIN')
})
