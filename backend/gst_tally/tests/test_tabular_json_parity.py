"""The same return downloaded as JSON, CSV or Excel must produce the same vouchers.

Fixtures mirror the GST portal layouts of the sample files: the GSTR-2A "MyReport" CSV (tab separated, a "-" rate
invoice-total row after the detail rows, a blank line, leading-space dates, no company GSTIN anywhere), the GSTR-2B
Excel (two-row header, "Regular"/"No", dd/mm/yyyy, no rate column) and the GSTR-1 offline-tool Excel.
"""
import json
from decimal import Decimal
from io import BytesIO

from django.test import TestCase
from openpyxl import Workbook

from gst_tally.models import GSTImportBatch, GSTTallyVoucherRegistry
from gst_tally.services.canonical_invoice import parse_source
from gst_tally.services.import_service import import_file
from gst_tally.tally.mappings import normalized_vouchers
from gst_tally.tally.voucher_builder import build_voucher

COMPANY = "33ABCFM7979B1Z7"
SUP_A, SUP_B = "33AAHPV5613R1Z2", "29AACCF1132H2ZX"
FIELDS = ("invoice_no", "invoice_date", "customer_gstin", "invoice_value", "taxable_value", "tax_percent",
          "cgst", "sgst", "igst", "cess")

# (supplier, number, dd-mm-yyyy, invoice value, pos code, [(rate, taxable, igst, cgst, sgst)])
INVOICES = [
    (SUP_A, "3215", "08-07-2026", 252500, "33", [(5, 240476.0, 0, 6011.9, 6011.9)]),
    (SUP_A, "3301", "12-07-2026", 32860, "33", [(5, 20000.0, 0, 500.0, 500.0), (18, 10050.0, 0, 904.5, 904.5)]),
    (SUP_B, "DR262722030006", "01-07-2026", 1180, "29", [(18, 1000.0, 180.0, 0, 0)]),
]
STATES = {"33": "Tamil Nadu", "29": "Karnataka"}


def named(data, name):
    stream = BytesIO(data)
    stream.name = name
    return stream


def r2a_json():
    parties = {}
    for gstin, number, date, value, pos, lines in INVOICES:
        parties.setdefault(gstin, []).append({
            "inum": number, "idt": date, "val": value, "pos": pos, "rchrg": "N", "inv_typ": "R",
            "itms": [{"num": i + 1, "itm_det": {"rt": rt, "txval": tx, "iamt": ig, "camt": cg, "samt": sg, "csamt": 0}}
                     for i, (rt, tx, ig, cg, sg) in enumerate(lines)]})
    payload = {"gstin": COMPANY, "fp": "072026", "b2b": [{"ctin": g, "cfs": "Y", "inv": inv} for g, inv in parties.items()]}
    return named(json.dumps(payload).encode(), f"returns_R2A_{COMPANY}_072026.json")


def r2a_portal_csv():
    header = ["GSTIN of supplier", "Invoice number", "Invoice type", "Invoice Date", "Invoice Value (₹)", "Place of supply",
              "Supply Attract Reverse Charge", "Rate (%)", "Taxable Value", "Integrated Tax", "Central Tax", "State/UT tax", "Cess",
              "GSTR-1/IFF/GSTR-1A/GSTR-5 Filing Status", "GSTR-3B Filing Status", "Amendment made if any",
              "Tax Period in which Amended", "Effective date of cancellation", "Source", "IRN", "IRN Date"]
    out = ["Goods and Services Tax - GSTR-2A" + "\t" * 20, "Taxable inward supplies received from registered persons" + "\t" * 20,
           "\t".join(header)]
    tail = ["Y", "Y", "-", "-", "-", "-", "-", " -"]
    for gstin, number, date, value, pos, lines in INVOICES:
        common = [gstin, number, "R", " " + date, str(value), STATES[pos], "N"]
        for rt, tx, ig, cg, sg in lines:
            out.append("\t".join(common + [str(rt), str(tx), str(ig), str(cg), str(sg), "0"] + tail))
        totals = [round(sum(line[i] for line in lines), 2) for i in range(1, 5)]
        out.append("\t".join(common + ["-"] + [str(t) for t in totals] + ["0"] + tail))
        out.append("\t" * 20)
    # The portal file names carry no GSTIN, and neither does the content.
    return named(("\r\n".join(out) + "\r\n").encode("utf-8"), "MyReport_Taxable_inward_supplies_received_from_registered_persons.csv")


def r2b_json():
    docs = {}
    for gstin, number, date, value, pos, lines in INVOICES:
        docs.setdefault(gstin, []).append({
            "inum": number, "dt": date, "val": value, "pos": pos, "rev": "N", "typ": "R", "itcavl": "Y",
            "txval": sum(l[1] for l in lines), "igst": sum(l[2] for l in lines), "cgst": sum(l[3] for l in lines),
            "sgst": sum(l[4] for l in lines), "cess": 0})
    payload = {"data": {"gstin": COMPANY, "rtnprd": "072026",
                        "docdata": {"b2b": [{"ctin": g, "trdnm": f"TRADER {g[-4:]}", "inv": inv} for g, inv in docs.items()]}}}
    return named(json.dumps(payload).encode(), f"returns_R2B_{COMPANY}_072026.json")


def r2b_portal_excel():
    wb = Workbook()
    ws = wb.active
    ws.title = "B2B"
    ws.append(["Goods and Services Tax  - GSTR-2B"]); ws.append([]); ws.append([])
    ws.append(["Taxable inward supplies received from registered persons"])
    ws.append(["GSTIN of supplier", "Trade/Legal name", "Invoice Details", None, None, None, "Place of supply",
               "Supply Attract Reverse Charge", "Taxable Value (₹)", "Tax Amount", None, None, None, "GSTR-1/1A/IFF/GSTR-5 Period",
               "GSTR-1/1A/IFF/GSTR-5 Filing Date", "ITC Availability", "Reason", "Applicable % of Tax Rate", "Source", "IRN", "IRN Date"])
    ws.append([None, None, "Invoice number", "Invoice type", "Invoice Date", "Invoice Value(₹)", None, None, None,
               "Integrated Tax(₹)", "Central Tax(₹)", "State/UT Tax(₹)", "Cess(₹)"] + [None] * 8)
    for gstin, number, date, value, pos, lines in INVOICES:
        ws.append([gstin, f"TRADER {gstin[-4:]}", number, "Regular", date.replace("-", "/"), value, STATES[pos], "No",
                   sum(l[1] for l in lines), sum(l[2] for l in lines), sum(l[3] for l in lines), sum(l[4] for l in lines), 0,
                   "Jul'26", "11/08/2026", "Yes", "", "100%", "", "", ""])
    data = BytesIO()
    wb.save(data)
    return named(data.getvalue(), f"072026_{COMPANY}_GSTR2B.xlsx")


def canonical(stream, return_type):
    rows, _ = parse_source(stream, return_type)
    return sorted(tuple(str(row.get(field)) for field in FIELDS) for row in rows)


class CanonicalParityTests(TestCase):
    def test_gstr2a_portal_csv_parses_to_the_json_lines(self):
        self.assertEqual(canonical(r2a_portal_csv(), "GSTR2A"), canonical(r2a_json(), "GSTR2A"))

    def test_gstr2b_portal_excel_parses_to_the_json_invoices(self):
        self.assertEqual(canonical(r2b_portal_excel(), "GSTR2B"), canonical(r2b_json(), "GSTR2B"))

    def test_gstr2a_portal_csv_has_no_company_gstin(self):
        # Documents why Step 3 offers the open Tally company's GSTIN for this file (never silently).
        _, metadata = parse_source(r2a_portal_csv(), "GSTR2A")
        self.assertEqual(metadata.get("company_gstin") or "", "")


class VoucherParityTests(TestCase):
    """Upload -> stored invoice lines -> Tally voucher XML is byte-identical across formats."""
    company = {"company": "D", "state": "Tamil Nadu", "gstin": COMPANY}

    def vouchers(self, stream, return_type):
        batch = import_file(stream, return_type, "072026")
        built = {}
        for voucher in normalized_vouchers(batch, self.company):
            xml = build_voucher(voucher, "D").decode("utf-8")
            built[(voucher["party"]["gstin"], voucher["invoice_number"])] = (
                voucher["invoice_total"], voucher["taxable_total"], voucher["cgst"], voucher["sgst"], voucher["igst"],
                [(a["account_ledger"], a["taxable_value"]) for a in voucher["rate_allocations"]],
                [(t["ledger"], t["amount"]) for t in voucher["tax_allocations"]], xml)
        return batch, built

    def test_gstr2a_csv_and_json_build_identical_vouchers(self):
        _, from_json = self.vouchers(r2a_json(), "GSTR2A")
        GSTImportBatch.objects.all().delete()
        csv_batch, from_csv = self.vouchers(r2a_portal_csv(), "GSTR2A")
        self.assertEqual(csv_batch.total_rows, 4)   # the three "-" invoice-total rows are not imported
        self.assertEqual(from_csv, from_json)
        mixed = from_json[(SUP_A, "3301")]
        self.assertEqual(mixed[0], "32860.00")
        self.assertEqual([ledger for ledger, _ in mixed[5]], ["GST Purchase 5%", "GST Purchase 18%"])

    def test_gstr2b_excel_and_json_build_identical_vouchers(self):
        _, from_json = self.vouchers(r2b_json(), "GSTR2B")
        GSTImportBatch.objects.all().delete()
        _, from_excel = self.vouchers(r2b_portal_excel(), "GSTR2B")
        self.assertEqual(from_excel, from_json)
        self.assertEqual(from_excel[(SUP_B, "DR262722030006")][4], "180.00")   # inter-state stays IGST


class BulkUploadTests(TestCase):
    def test_bulk_upload_stores_every_line_and_one_registry_row_per_invoice(self):
        batch = import_file(r2a_json(), "GSTR2A", "072026")
        self.assertEqual(batch.imported_rows, 4)
        self.assertEqual(batch.invoices.count(), 4)
        self.assertEqual(set(batch.invoices.values_list("processing_state", flat=True)), {"PENDING"})
        registry = GSTTallyVoucherRegistry.objects.filter(batch=batch)
        self.assertEqual(registry.count(), 3)
        multi = registry.get(invoice_number="3301")
        last_line = batch.invoices.filter(invoice_no="3301").order_by("-id").first()
        self.assertEqual(multi.latest_invoice_id, last_line.id)   # same outcome as one update_or_create per line
        self.assertEqual(sum((line.taxable_value for line in batch.invoices.all()), Decimal("0")), Decimal("271526.00"))

    def test_reupload_into_the_open_session_adds_no_lines(self):
        first = import_file(r2a_json(), "GSTR2A", "072026")
        again = import_file(r2a_json(), "GSTR2A", "072026")
        self.assertEqual(again.pk, first.pk)
        self.assertEqual(again.imported_rows, 0)
        self.assertEqual(first.invoices.count(), 4)
