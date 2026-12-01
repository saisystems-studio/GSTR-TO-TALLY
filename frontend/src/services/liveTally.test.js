import { expect, test } from 'vitest'
import { liveTallyText } from '../utils/liveTally'

test('shows the reported period for any year and never a default', () => {
  expect(liveTallyText({ company_name: 'T', financial_year: '01 Apr 2025 - 31 Mar 2026' })).toContain('01 Apr 2025 - 31 Mar 2026')
  expect(liveTallyText({ company_name: 'C', financial_year: '01 Jan 2031 - 31 Dec 2031' })).toContain('01 Jan 2031')
  expect(liveTallyText({ company_name: 'T', financial_year_error: 'TallyPrime did not report its open period.' })).toContain('did not report')
  expect(liveTallyText(null)).not.toMatch(/\d{4}/)
})
