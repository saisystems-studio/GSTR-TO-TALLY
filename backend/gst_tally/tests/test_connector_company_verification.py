from django.test import SimpleTestCase, override_settings

from gst_tally.tally.odbc import verify_tally_company

# Shape of gst_tally.connector.snapshot(): `company_open`, not the direct-read `company_detected`.
SNAPSHOT = {"tally_connected": True, "read_connected": True, "odbc_connected": True, "company_open": True,
            "company_name": "ACME TRADERS", "company_gstin": "33ABCDE1234F1Z5", "gstin": "33ABCDE1234F1Z5",
            "message": "Ready to Import", "financial_year_from": "20250401", "financial_year_to": "20260331"}
SOURCE = {"selected_tally_company": "ACME TRADERS"}


class ConnectorCompanyVerificationTests(SimpleTestCase):
    def test_open_gstin_matched_company_from_connector_is_verified(self):
        v = verify_tally_company("33ABCDE1234F1Z5", dict(SNAPSHOT), SOURCE)
        self.assertTrue(v["company_verified"])
        self.assertTrue(v["ready_for_master_check"])
        self.assertEqual(v["verification_code"], "MATCHED")

    def test_gstin_mismatch_still_fails(self):
        v = verify_tally_company("27AAAAA0000A1Z5", dict(SNAPSHOT), SOURCE)
        self.assertFalse(v["company_verified"])
        self.assertEqual(v["verification_code"], "GSTIN_MISMATCH")

    def test_no_company_open_still_fails(self):
        v = verify_tally_company("33ABCDE1234F1Z5", {**SNAPSHOT, "company_open": False, "company_name": "", "company_gstin": "", "gstin": ""}, SOURCE)
        self.assertFalse(v["company_verified"])

    def test_failed_verification_message_is_not_ready_to_import(self):
        v = verify_tally_company("27AAAAA0000A1Z5", dict(SNAPSHOT), SOURCE)
        self.assertNotEqual(v["message"], "Ready to Import")
        self.assertIn("does not match", v["message"])
