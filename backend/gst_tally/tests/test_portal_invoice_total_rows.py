import io

from django.test import SimpleTestCase

from gst_tally.services.canonical_invoice import parse_source

HEADER = ("GSTIN of supplier,Invoice number,Invoice type,Invoice Date,Invoice Value (₹),Place of supply,"
          "Supply Attract Reverse Charge,Rate (%),Taxable Value,Integrated Tax,Central Tax,State/UT tax,Cess\n")


def _upload(text, name="MyReport.csv"):
    handle = io.BytesIO(("﻿Goods and Services Tax - GSTR-2A\nTaxable inward supplies\n" + HEADER + text).encode("utf-8"))
    handle.name = name
    return handle


class PortalInvoiceTotalRowTests(SimpleTestCase):
    def test_gstr2a_csv_total_row_is_not_imported_twice(self):
        rows, metadata = parse_source(_upload(
            '"33AABFV9344B1ZE","157/24","R"," 01-07-2026","181450","Tamil Nadu","N","5","172809.52","0","4320.24","4320.24","0"\n'
            '"33AABFV9344B1ZE","157/24","R"," 01-07-2026","181450","Tamil Nadu","N",""-,"172809.52","0","4320.24","4320.24","0",\n'
            '\n'), "GSTR2A")
        self.assertEqual(len(rows), 1)
        self.assertEqual(str(rows[0]["taxable_value"]), "172809.52")
        self.assertEqual(metadata["diagnostics"]["invoice_total_rows_skipped"], 1)

    def test_multi_rate_invoice_keeps_rate_rows_and_drops_total(self):
        rows, _ = parse_source(_upload(
            '"33AABFV9344B1ZE","9","R","01-07-2026","7232.30","Tamil Nadu","N","5","190","0","4.75","4.75","0"\n'
            '"33AABFV9344B1ZE","9","R","01-07-2026","7232.30","Tamil Nadu","N","18","5960","0","536.40","536.40","0"\n'
            '"33AABFV9344B1ZE","9","R","01-07-2026","7232.30","Tamil Nadu","N","-","6150","0","541.15","541.15","0"\n'), "GSTR2B")
        self.assertEqual(sorted(str(row["tax_percent"]) for row in rows), ["18.00", "5.00"])

    def test_total_row_without_detail_rows_is_kept(self):
        rows, _ = parse_source(_upload(
            '"33AABFV9344B1ZE","10","R","01-07-2026","1050","Tamil Nadu","N","-","1000","0","25","25","0"\n'), "GSTR2A")
        self.assertEqual(len(rows), 1)
