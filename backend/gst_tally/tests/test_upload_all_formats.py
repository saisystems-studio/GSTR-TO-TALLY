"""All nine return-type x file-format uploads through the real /import/ endpoint, plus rejection paths."""
import json
from io import BytesIO

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from openpyxl import Workbook
from rest_framework.test import APIClient

from gst_tally.models import GSTImportBatch
from gst_tally.services import canonical_invoice as ci

ROWS = {  # (party GSTIN column header, party name header) per return type; values are placeholders
    "GSTR1": ("Recipient GSTIN", "Customer Name"),
    "GSTR2A": ("Supplier GSTIN", "Supplier Name"),
    "GSTR2B": ("Supplier GSTIN", "Supplier Name"),
}
JSON_SECTION = {"GSTR1": ("b2b", "ctin"), "GSTR2A": ("b2b", "ctin"), "GSTR2B": ("b2b", "ctin")}


def tabular(rt):
    gh, nh = ROWS[rt]
    header = [gh, nh, "Invoice No", "Invoice Date", "Taxable Value", "Rate", "Integrated Tax", "Invoice Value"]
    row = ["29AAAAA0000A1Z5", "Acme", "INV-1", "10/05/2025", 1000, 18, 180, 1180]
    return header, row


def make(rt, fmt):
    if fmt == "JSON":
        payload = {"gstin": "33ZZZZZ9999Z1Z5", "fp": "052025", "b2b": [{"ctin": "29AAAAA0000A1Z5", "inv": [{
            "inum": "INV-1", "idt": "10-05-2025", "val": 1180, "pos": "29",
            "itms": [{"itm_det": {"txval": 1000, "rt": 18, "camt": 0, "samt": 0, "iamt": 180}}]}]}]}
        return SimpleUploadedFile(f"{rt}.json", json.dumps(payload).encode(), "application/json")
    header, row = tabular(rt)
    if fmt == "CSV":
        return SimpleUploadedFile(f"{rt}.csv", (",".join(header) + "\n" + ",".join(map(str, row)) + "\n").encode(), "text/csv")
    wb = Workbook(); wb.active.append(header); wb.active.append(row)
    buf = BytesIO(); wb.save(buf)
    return SimpleUploadedFile(f"{rt}.xlsx", buf.getvalue(), "application/vnd.ms-excel")


class UploadAllFormatsTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="u", password="x")
        self.api = APIClient(); self.api.force_authenticate(self.user)

    def upload(self, rt, f):
        return self.api.post("/api/gst-tally/import/", {"return_type": rt, "return_period": "052025", "file": f}, format="multipart")

    def test_every_return_type_accepts_every_format(self):
        for rt in ("GSTR1", "GSTR2A", "GSTR2B"):
            for fmt in ("JSON", "CSV", "Excel"):
                with self.subTest(rt=rt, fmt=fmt):
                    r = self.upload(rt, make(rt, fmt))
                    self.assertLess(r.status_code, 300, getattr(r, "data", r.content))
                    batch = GSTImportBatch.objects.latest("id")
                    self.assertEqual(batch.gst_return_type, rt)
                    self.assertEqual(batch.total_rows, 1)

    def test_malformed_and_mismatched_files_are_rejected_with_a_message(self):
        bad = {
            "malformed json": SimpleUploadedFile("a.json", b"{not json", "application/json"),
            "xlsx extension, text content": SimpleUploadedFile("a.xlsx", b"a,b\n1,2\n", "application/octet-stream"),
            "csv extension, excel content": SimpleUploadedFile("a.csv", make("GSTR1", "Excel").read(), "text/csv"),
            "unsupported extension": SimpleUploadedFile("a.txt", b"hello", "text/plain"),
            "unsupported layout": SimpleUploadedFile("a.csv", b"foo,bar,baz\n1,2,3\n4,5,6\n7,8,9\n", "text/csv"),
        }
        for name, f in bad.items():
            with self.subTest(name):
                r = self.upload("GSTR1", f)
                self.assertGreaterEqual(r.status_code, 400)
                self.assertTrue(str(getattr(r, "data", "")).strip(), name)
        self.assertEqual(GSTImportBatch.objects.count(), 0)


class OfficialGstr2bJsonEnvelopeTests(TestCase):
    """The portal's GSTR-2B JSON nests invoices under data.docdata.b2b (no item arrays, invoice-level tax, `dt` date)."""
    def payload(self, **extra):
        inv = {"inum": "270", "dt": "04-09-2026", "val": 16020.0, "txval": 15257.2, "cgst": 381.44, "sgst": 381.44, "igst": 0, "cess": 0, "typ": "R", "pos": "33"}
        return {"data": {"gstin": "33ABCFM7979B1Z7", "rtnprd": "092026", "docdata": {"b2b": [{"ctin": "33FOBPS8395G1ZF", "trdnm": "X", "inv": [inv]}], **extra}}, "chksum": "x"}

    def parse(self, payload, return_type="GSTR2B"):
        import io, json
        from gst_tally.services import canonical_invoice as ci
        bio = io.BytesIO(json.dumps(payload).encode()); bio.name = "r2b.json"
        return ci.parse_source(bio, return_type)

    def test_docdata_b2b_is_parsed_with_date_amounts_and_period(self):
        rows, meta = self.parse(self.payload())
        self.assertEqual(len(rows), 1)
        r = rows[0]
        self.assertEqual((r["supplier_gstin"], r["invoice_no"], str(r["invoice_date"])), ("33FOBPS8395G1ZF", "270", "2026-09-04"))
        self.assertEqual((str(r["taxable_value"]), str(r["cgst"]), str(r["invoice_value"])), ("15257.20", "381.44", "16020.00"))
        self.assertEqual(meta.get("return_period"), "092026")

    def test_top_level_layout_still_works_and_empty_docdata_is_empty(self):
        rows, _ = self.parse({"gstin": "33ABCFM7979B1Z7", "fp": "082026", "b2b": [{"ctin": "33FOBPS8395G1ZF", "inv": [{"inum": "1", "idt": "01-08-2026", "val": 118, "itms": [{"itm_det": {"txval": 100, "camt": 9, "samt": 9}}]}]}]})
        self.assertEqual(len(rows), 1)
        rows, _ = self.parse({"data": {"gstin": "33ABCFM7979B1Z7", "docdata": {}}})
        self.assertEqual(rows, [])


class OfficialGstr2bExcelLayoutTests(TestCase):
    """Sanitized copy of the portal's GSTR-2B workbook: intro/instruction sheets, then a 'B2B' sheet whose header sits below
    summary rows and has NO rate column. Every invoice row must be extracted."""
    HEADERS = ["GSTIN of supplier", "Trade/Legal name", "Invoice number", "Invoice type", "Invoice Date", "Invoice Value(₹)", "Place of supply",
               "Supply Attract Reverse Charge", "Taxable Value (₹)", "Integrated Tax(₹)", "Central Tax(₹)", "State/UT Tax(₹)", "Cess(₹)",
               "GSTR-1/1A/IFF/GSTR-5 Period", "GSTR-1/1A/IFF/GSTR-5 Filing Date", "ITC Availability", "Reason", "Applicable % of Tax Rate", "Source", "IRN", "IRN Date"]

    def workbook(self, rows):
        wb = Workbook()
        wb.active.title = "Read me"
        wb.active.append(["Goods and Services Tax - GSTR-2B"])
        sheet = wb.create_sheet("B2B")
        for line in (["Goods and Services Tax - GSTR-2B"], ["GSTIN", "33ABCDE1234F1Z5"], ["Taxpayer type", "Regular"], [], ["Taxable inward supplies received from registered persons"]):
            sheet.append(line)
        sheet.append(self.HEADERS)
        for r in rows:
            sheet.append(r)
        out = BytesIO(); wb.save(out); out.seek(0); out.name = "MAR 2026 B2B_032026_33ABCDE1234F1Z5_GSTR2B.xlsx"
        return out

    def row(self, no, gstin="33KCHPS3884M1ZO", date="11/03/2026"):
        return [gstin, "SUPPLIER", no, "Regular", date, 3995, "Tamil Nadu", "No", 3589.23, 0, 202.86, 202.86, 0, "Mar'26", "10/04/2026", "Yes", "", "100%", "", "", ""]

    def test_header_below_intro_rows_and_missing_rate_column(self):
        rows, meta = ci.parse_source(self.workbook([self.row("A-1"), self.row("A-2", date="25/02/2026")]), "GSTR2B")
        self.assertEqual([r["invoice_no"] for r in rows], ["A-1", "A-2"])
        self.assertEqual(str(rows[0]["taxable_value"]), "3589.23")
        self.assertEqual(str(rows[0]["cgst"]), "202.86")
        self.assertEqual(str(rows[1]["invoice_date"]), "2026-02-25")
        self.assertEqual(meta["company_gstin"], "33ABCDE1234F1Z5")

    def test_sheet_with_headers_but_no_invoices_is_empty_not_an_error_in_the_parser(self):
        rows, _ = ci.parse_source(self.workbook([]), "GSTR2B")
        self.assertEqual(rows, [])
