"""The open period always comes from Tally: any year, any length, never a default."""
from datetime import date

from django.test import SimpleTestCase

from gst_tally.tally import service
from gst_tally.tally.client import TallyConnectionError
from gst_tally.services.carry_forward import posting_date_for
from gst_tally.tally.master_builder import _applicable_from
from gst_tally.tally.odbc import period_fields, read_books_from, read_open_period


class Client:
    def __init__(self, start, end, name="Co"):
        self.raw = (f'<ENVELOPE><HEADER><VERSION>1</VERSION><STATUS>1</STATUS></HEADER><BODY><DATA><COLLECTION><COMPANY NAME="{name}">'
                    f"<FINANCIALYEARFROM>{start}</FINANCIALYEARFROM><FINANCIALYEARTO>{end}</FINANCIALYEARTO>"
                    "</COMPANY></COLLECTION></DATA></BODY></ENVELOPE>").encode()

    def post(self, _body, headers=None):
        return self.raw


class OpenPeriodTests(SimpleTestCase):
    def test_any_period_is_read_as_tally_reports_it(self):
        for start, end, expected in (("1-Apr-25", "31-Mar-26", (date(2025, 4, 1), date(2026, 3, 31))),
                                     ("1-Apr-26", "31-Mar-27", (date(2026, 4, 1), date(2027, 3, 31))),
                                     ("1-Jan-31", "31-Dec-31", (date(2031, 1, 1), date(2031, 12, 31))),
                                     ("1-Jul-26", "31-Jul-26", (date(2026, 7, 1), date(2026, 7, 31)))):
            self.assertEqual(read_open_period(Client(start, end), "Co"), expected)

    def test_missing_reversed_or_other_company_is_an_error_not_a_default(self):
        for client in (Client("", ""), Client("1-Apr-26", ""), Client("31-Mar-27", "1-Apr-26"), Client("1-Apr-26", "31-Mar-27", "Other")):
            with self.assertRaises(TallyConnectionError) as ctx:
                read_open_period(client, "Co")
            self.assertEqual(ctx.exception.code, "TALLY_PERIOD_UNAVAILABLE")
        self.assertFalse(period_fields("", "")["financial_year_available"])
        self.assertTrue(period_fields("", "")["financial_year_error"])

    def test_an_unreported_period_end_is_not_assumed(self):
        payload = service._period_payload([], {"period_from": date(2026, 4, 1), "ending_at": None})
        self.assertIsNone(payload["tally_books_to"])

    def test_invoices_of_a_year_the_duplicate_check_cannot_see_are_stopped(self):
        check = service._require_duplicate_check_coverage
        two_years = (date(2025, 4, 1), date(2027, 3, 31))
        check([{"invoice_date": "2026-07-10"}], *two_years)
        check([{"invoice_date": "2025-07-10"}], date(2025, 4, 1), date(2026, 3, 31))
        with self.assertRaises(TallyConnectionError) as ctx:
            check([{"invoice_date": "2026-07-10"}, {"invoice_date": "2025-07-10"}], *two_years)
        self.assertEqual(ctx.exception.code, "TALLY_DUPLICATE_CHECK_UNAVAILABLE")

    def test_label_follows_the_reported_period(self):
        label = lambda a, b: service._period_payload([], {"period_from": a, "ending_at": b})["tally_financial_year"]
        self.assertEqual(label(date(2025, 4, 1), date(2026, 3, 31)), "2025-26")
        self.assertEqual(label(date(2031, 1, 1), date(2031, 12, 31)), "2031")
        self.assertEqual(label(date(2025, 4, 1), date(2027, 3, 31)), "2025-27")


class EffectiveDateTests(SimpleTestCase):
    def test_new_ledger_uses_the_books_date_tally_reports(self):
        self.assertEqual(_applicable_from({"company_books_from": date(2031, 1, 1), "applicable_from": "2031-07-05"}), "20310101")

    def test_repair_keeps_the_existing_date_unless_it_is_before_the_books(self):
        self.assertEqual(_applicable_from({"existing_applicable_from": "2026-06-01", "company_books_from": "2025-04-01"}), "20260601")
        self.assertEqual(_applicable_from({"existing_applicable_from": "2017-07-01", "company_books_from": "2025-04-01"}), "20250401")

    def test_no_verified_date_is_an_error_not_a_default(self):
        with self.assertRaises(ValueError):
            _applicable_from({"name": "X"})

    def test_books_date_read(self):
        class Company:
            def __init__(self, text):
                self.text = text

            def post(self, _body, headers=None):
                return f"<ENVELOPE><BODY><COMPANY>{self.text}</COMPANY></BODY></ENVELOPE>".encode()
        self.assertEqual(read_books_from(Company("<BOOKSFROM>20310101</BOOKSFROM>"), "Co"), date(2031, 1, 1))
        with self.assertRaises(TallyConnectionError):
            read_books_from(Company(""), "Co")


class OriginalDateTests(SimpleTestCase):
    def test_an_older_invoice_is_never_moved_into_a_later_period(self):
        self.assertEqual(posting_date_for(date(2026, 8, 17), "082026", "092026"), (date(2026, 8, 17), False))
