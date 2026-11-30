"""Before-start vs after-end are told apart, from live dates only (nothing hard-coded)."""
from datetime import date

from django.test import SimpleTestCase

from gst_tally.tally.service import _file_period_summary, _financial_year_mismatch_result, _invoice_date_position as pos


class PeriodMessageTests(SimpleTestCase):
    def check(self, day, books, start, end, expected):
        hit = pos(day, books, start, end)
        self.assertEqual(hit[0] if hit else None, expected)
        return hit

    def test_each_side_is_identified_for_any_year(self):
        for y in (2019, 2026, 2031):   # arbitrary years: no year is special
            b, s, e = date(y - 1, 4, 1), date(y, 4, 1), date(y + 1, 3, 31)
            self.check(date(y, 7, 1), b, s, e, None)
            self.check(date(y, 4, 1), b, s, e, None)          # boundaries are inside
            self.check(e, b, s, e, None)
            self.check(date(y, 3, 31), b, s, e, "BEFORE_PERIOD_START")
            self.check(date(y + 1, 4, 1), b, s, e, "AFTER_PERIOD_END")
            self.check(date(y - 2, 12, 1), b, s, e, "BEFORE_BOOKS_START")

    def test_message_names_the_real_dates_and_the_right_direction(self):
        before = self.check("2026-03-31", None, date(2026, 4, 1), date(2027, 3, 31), "BEFORE_PERIOD_START")[1]
        after = self.check("2027-04-02", None, date(2026, 4, 1), date(2027, 3, 31), "AFTER_PERIOD_END")[1]
        self.assertIn("31-03-2026", before); self.assertIn("before", before); self.assertIn("01-04-2026", before)
        self.assertIn("02-04-2027", after); self.assertIn("after", after); self.assertIn("31-03-2027", after)

    def test_missing_live_bounds_never_block(self):
        self.assertIsNone(pos("2020-01-01", None, None, None))
        self.assertIsNone(pos("", date(2026, 4, 1), date(2026, 4, 1), date(2027, 3, 31)))
        self.assertIsNone(pos("2027-01-01", "20260401", "1-Apr-2026", "31-Mar-2027"))   # connector string formats

    def test_file_summary_counts_both_sides(self):
        vs = [{"invoice_date": d} for d in ("2026-03-30", "2026-05-01", "2027-04-05", "2027-04-06")]
        text = _file_period_summary(vs, None, date(2026, 4, 1), date(2027, 3, 31), date(2026, 3, 30), date(2027, 4, 6))
        self.assertIn("1 before the open period start", text)
        self.assertIn("2 after the open period end", text)
        self.assertIn("30-03-2026 to 06-04-2027", text)

    def test_financial_year_mismatch_says_earlier_or_later(self):
        v = {"invoice_number": "1", "invoice_date": "2025-05-01", "party": {"name": "P", "gstin": "G"}}
        self.assertIn("earlier", _financial_year_mismatch_result(v, "2025-26", "2026-27")["reason"])
        self.assertIn("later", _financial_year_mismatch_result(v, "2027-28", "2026-27")["reason"])
