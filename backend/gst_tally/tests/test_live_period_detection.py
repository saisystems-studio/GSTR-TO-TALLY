"""Open-period detection must be read live from Tally, per company/year, with no hard-coded dates."""
from datetime import date
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from gst_tally.tally import odbc
from gst_tally.tally.service import _period_payload


class FakeTally:
    def __init__(self, current_from, current_to):
        self.current_from, self.current_to = current_from, current_to

    def post(self, payload):
        return (f"<ENVELOPE><BODY><DATA><COLLECTION><COMPANY NAME='A'><ENDINGAT TYPE='Date'>20250430</ENDINGAT>"
                f"<CURFROM TYPE='Date'>{self.current_from}</CURFROM><CURTO TYPE='Date'>{self.current_to}</CURTO>"
                f"</COMPANY></COLLECTION></DATA></BODY></ENVELOPE>").encode()


class LivePeriodTests(SimpleTestCase):
    def test_live_period_is_read_from_tally_each_time_and_follows_changes(self):
        for current_from, current_to, expected in [
            ("20260401", "20270331", (date(2026, 4, 1), date(2027, 3, 31))),
            ("20240401", "20250331", (date(2024, 4, 1), date(2025, 3, 31))),   # operator changes period mid-session
            ("20300401", "20310331", (date(2030, 4, 1), date(2031, 3, 31))),   # any future year, nothing hard-coded
        ]:
            with patch("gst_tally.tally.client.TallyClient", lambda f=current_from, t=current_to: FakeTally(f, t)):
                self.assertEqual(odbc.live_tally_period(), expected)

    def test_unreadable_tally_yields_no_bound_not_a_guess(self):
        class Down:
            def post(self, payload):
                raise OSError("down")
        with patch("gst_tally.tally.client.TallyClient", Down):
            self.assertEqual(odbc.live_tally_period(), (None, None))

    @override_settings(TALLY_LOCAL_AGENT_REQUIRED=False)
    def test_ending_at_from_company_data_is_never_used_as_the_period_end(self):
        stale = {"company": "A", "financial_year_from": date(2025, 4, 1), "books_from": date(2025, 4, 1),
                 "ending_at": date(2025, 4, 30)}   # last-data date, as ODBC reports it
        with patch.object(odbc, "_read_company_period", return_value=stale), \
             patch.object(odbc, "live_tally_period", return_value=(date(2026, 4, 1), date(2027, 3, 31))):
            period = odbc.odbc_company_period(requested_company="A")
        self.assertEqual(period["ending_at"], date(2027, 3, 31))
        self.assertEqual(period["period_from"], date(2026, 4, 1))

    @override_settings(TALLY_LOCAL_AGENT_REQUIRED=False)
    def test_no_live_period_means_no_bound_rather_than_the_stale_ending_at(self):
        stale = {"company": "A", "books_from": date(2025, 4, 1), "ending_at": date(2025, 4, 30)}
        with patch.object(odbc, "_read_company_period", return_value=stale), \
             patch.object(odbc, "live_tally_period", return_value=(None, None)):
            self.assertIsNone(odbc.odbc_company_period(requested_company="A")["ending_at"])

    @override_settings(TALLY_LOCAL_AGENT_REQUIRED=True)
    def test_connector_period_strings_are_parsed_for_vps(self):
        snapshot = {"company": "A", "financial_year_from": "1-Apr-2026", "financial_year_to": "31-Mar-2027", "books_from": "20250401"}
        with patch.object(odbc, "_read_company_period", return_value=snapshot):
            period = odbc.odbc_company_period(requested_company="A")
        self.assertEqual((period["period_from"], period["ending_at"]), (date(2026, 4, 1), date(2027, 3, 31)))

    def test_financial_year_label_follows_the_open_period_not_the_books_start(self):
        vouchers = [{"invoice_date": "2026-07-11", "invoice_number": "1"}]
        payload = _period_payload(vouchers, {"books_from": date(2025, 4, 1), "period_from": date(2026, 4, 1),
                                             "ending_at": date(2027, 3, 31)})
        self.assertEqual(payload["tally_current_period_to"], date(2027, 3, 31))
        self.assertIn("2026", payload["tally_financial_year"])

    def test_no_live_period_does_not_invent_a_period_end_from_books_from(self):
        payload = _period_payload([{"invoice_date": "2026-07-11", "invoice_number": "1"}],
                                  {"books_from": date(2025, 4, 1), "period_from": None, "ending_at": None})
        self.assertIsNone(payload["tally_current_period_to"])
