import { test, expect } from 'vitest'
import { apiRootFor } from './apiRoot.js'

test('API prefix follows the Vite base: production, local dev and Desktop EXE', () => {
  expect(apiRootFor('/gstr2tally/')).toBe('/gstr2tally')   // -> /gstr2tally/api/...
  expect(apiRootFor('/')).toBe('')                          // local dev (Vite proxy /api)
  expect(apiRootFor('./')).toBe('')                         // Windows Desktop (local UI server maps /api/)
  expect(apiRootFor(undefined)).toBe('')
})
