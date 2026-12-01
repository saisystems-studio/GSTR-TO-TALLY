// One line for what TallyPrime reports now. A period is shown only when Tally reported it.
export function liveTallyText(tally) {
  if (tally?.financial_year) return `Tally: ${tally.company_name || 'company not identified'} \u2022 Open period: ${tally.financial_year}`
  return `Tally period not available: ${tally?.financial_year_error || tally?.message || 'TallyPrime is not connected.'}`
}
