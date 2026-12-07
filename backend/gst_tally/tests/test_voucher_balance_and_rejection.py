"""Regression: Sales Round Off was posted reversed in the XML, Tally rejected 15 of 16 vouchers, and every rejected voucher
was left "pending" under the one created voucher's MasterID, which also blocked its retry."""
from datetime import date
from decimal import Decimal
from unittest.mock import patch
from xml.etree import ElementTree as ET

from django.test import SimpleTestCase, TestCase, override_settings

from gst_tally.models import GSTImportBatch, GSTInvoice, GSTParty, TallyVoucherMapping
from gst_tally.tally import service
from gst_tally.tally.client import TallyClient, TallyConnectionError, UNBALANCED_VOUCHER_CODE
from gst_tally.tally.json_voucher_builder import build_json_voucher
from gst_tally.tally.local_agent_transport import LocalAgentTallyClient
from gst_tally.tally.response_parser import TallyResponse, parse_response
from gst_tally.tally.validators import round_off_ledger_amount, unbalanced_vouchers
from gst_tally.tally.voucher_builder import build_voucher, build_voucher_batch
from gst_tally.tally.voucher_verification import _verification_details

from . import test_step6_hybrid_batch as hybrid   # module import: importing its TestCase would rerun it here
from .test_step6_result_handling import COMPANY, COMPANY_GSTIN, GSTIN, ScriptedClient

# (invoice total, taxable, each of CGST/SGST, rounding_adjustment = total - components)
ROUNDING_CASES = (("1181.00", "1000.00", "90.35", "0.30"), ("1180.00", "1000.00", "90.35", "-0.70"),
                  ("1180.00", "1000.00", "90.00", "0.00"), ("1180.01", "1000.00", "90.00", "0.01"),
                  ("1180.00", "1000.01", "90.00", "-0.01"), ("1.00", "0.33", "0.33", "0.01"))


def sample(voucher_type, total, taxable, tax, adjustment):
    direction = "Output" if voucher_type == "Sales" else "Input"
    return {"voucher_type": voucher_type, "invoice_number": "A-1", "invoice_date": "2026-07-11",
            "party": {"name": "Party", "gstin": GSTIN}, "invoice_total": total,
            "rate_allocations": [{"gst_rate": "18", "sales_ledger": f"GST {voucher_type} 18%", "taxable_value": taxable}],
            "tax_allocations": [{"ledger": f"{direction} CGST 9%", "amount": tax}, {"ledger": f"{direction} SGST 9%", "amount": tax}],
            "cgst": tax, "sgst": tax, "igst": "0", "rounding_adjustment": adjustment}


def xml_entries(voucher):
    return [{"ledger": e.findtext("LEDGERNAME"), "amount": e.findtext("AMOUNT"),
             "is_deemed_positive": e.findtext("ISDEEMEDPOSITIVE")}
            for e in ET.fromstring(build_voucher(voucher, "Co")).iter("LEDGERENTRIES.LIST")]


class RoundOffAndBalanceTests(SimpleTestCase):
    def test_generated_xml_and_json_balance_for_sales_and_purchase(self):
        for voucher_type in ("Sales", "Purchase"):
            for case in ROUNDING_CASES:
                with self.subTest(voucher_type=voucher_type, case=case):
                    voucher = sample(voucher_type, *case)
                    self.assertTrue(service._voucher_balance(voucher)["balanced"])
                    self.assertEqual(unbalanced_vouchers(build_voucher(voucher, "Co")), [])
                    entries = build_json_voucher(voucher, "Co")["tallymessage"][0]["ledgerentries"]
                    self.assertEqual(sum(Decimal(e["amount"]) for e in entries), Decimal("0"))
                    xml = {e["ledger"]: Decimal(e["amount"]) for e in xml_entries(voucher)}
                    self.assertEqual(xml, {e["ledgername"]: Decimal(e["amount"]) for e in entries})

    def test_round_off_sign_depends_on_voucher_type(self):
        self.assertEqual(round_off_ledger_amount(sample("Sales", *ROUNDING_CASES[0])), Decimal("0.30"))
        self.assertEqual(round_off_ledger_amount(sample("Purchase", *ROUNDING_CASES[0])), Decimal("-0.30"))
        self.assertEqual(round_off_ledger_amount(sample("Sales", *ROUNDING_CASES[1])), Decimal("-0.70"))
        self.assertEqual(round_off_ledger_amount(sample("Purchase", *ROUNDING_CASES[1])), Decimal("0.70"))

    def test_rejected_invoice_from_the_real_run_now_balances(self):
        voucher = sample("Sales", "25020.00", "23828.70", "0", "-0.14")
        voucher.update(igst="1191.44", tax_allocations=[{"ledger": "Output IGST 5%", "amount": "1191.44"}])
        amounts = {e["ledger"]: e["amount"] for e in xml_entries(voucher)}
        self.assertEqual(amounts["Round Off"], "-0.14")
        self.assertEqual(unbalanced_vouchers(build_voucher(voucher, "Co")), [])

    def test_read_back_expects_the_same_sign_that_is_written(self):
        for voucher_type in ("Sales", "Purchase"):
            voucher = sample(voucher_type, *ROUNDING_CASES[0])
            entries = xml_entries(voucher)
            self.assertIsNone(_verification_details(voucher, {"ledger_entries": entries})["verification_difference"]["round_off_mismatch"])
            reversed_entries = [{**e, "amount": str(-Decimal(e["amount"]))} if e["ledger"] == "Round Off" else e for e in entries]
            self.assertIsNotNone(_verification_details(voucher, {"ledger_entries": reversed_entries})["verification_difference"]["round_off_mismatch"])

    def _unbalanced_payload(self, voucher_type):
        good = sample(voucher_type, *ROUNDING_CASES[0])
        return build_voucher_batch([good, {**good, "invoice_number": "BAD-1", "invoice_total": "1999.00"}], "Co")

    def test_unbalanced_xml_is_reported_with_its_voucher_number(self):
        for voucher_type, difference in (("Sales", Decimal("-818.00")), ("Purchase", Decimal("818.00"))):
            self.assertEqual(unbalanced_vouchers(self._unbalanced_payload(voucher_type)), [("BAD-1", difference)])

    def test_no_client_transmits_an_unbalanced_voucher(self):
        for client in (TallyClient(), LocalAgentTallyClient(object(), object())):
            for method in (client.import_data, client.import_data_batch):
                with patch.object(client, "post") as post:
                    with self.assertRaises(TallyConnectionError) as caught:
                        method(self._unbalanced_payload("Sales"))
                    self.assertEqual(caught.exception.code, UNBALANCED_VOUCHER_CODE)
                    post.assert_not_called()

    def test_a_blocked_chunk_is_a_failure_not_an_unknown_write(self):
        client = LocalAgentTallyClient(object(), object())
        with self.assertRaises(TallyConnectionError):
            service._send_voucher_chunk(client, self._unbalanced_payload("Sales"))

    def test_which_earlier_writes_block_a_resend(self):
        pending = service.WRITE_ACCEPTED_PENDING_DB_STATUS
        blocks = service._blocks_resend
        self.assertTrue(blocks({"import_status": pending, "tally_voucher_identifier": "640", "raw_response": ""}))  # existing rows
        self.assertTrue(blocks({"import_status": pending, "tally_voucher_identifier": "", "raw_response": "<RESPONSE/>"}))
        self.assertFalse(blocks({"import_status": pending, "tally_voucher_identifier": "", "raw_response": ""}))  # lost answer
        self.assertFalse(blocks({"import_status": "Failed", "tally_voucher_identifier": "", "raw_response": "<RESPONSE/>"}))
        self.assertFalse(blocks({"import_status": "Unknown", "tally_voucher_identifier": "", "raw_response": "x"}))

    def test_text_only_rejection_is_not_counted_twice(self):
        response = parse_response("<RESPONSE><CREATED>1</CREATED><ERRORS>0</ERRORS><EXCEPTIONS>2</EXCEPTIONS>"
                                  "<LINEERROR>Voucher totals do not match!</LINEERROR></RESPONSE>")
        self.assertEqual(service._reported_rejections(response), 2)


class OneCreatedRestRejectedClient(hybrid.TimedClient):
    """The real 4 December reply: only the first voucher is created; Tally counts the others as exceptions."""
    def import_data_batch(self, payload):
        vouchers = ET.fromstring(payload).findall(".//VOUCHER")
        self.batch_sizes.append(len(vouchers))
        number = vouchers[0].findtext("VOUCHERNUMBER")
        self.written.append({"number": number, "type": vouchers[0].get("VCHTYPE"), "reference": number,
                             "party": vouchers[0].findtext("PARTYLEDGERNAME"), "master_id": "640", "alter_id": "1",
                             "guid": "g-640", "taxable_allocations": [
                                 {"ledger": e.findtext("LEDGERNAME"), "amount": e.findtext("AMOUNT")}
                                 for e in vouchers[0].findall("LEDGERENTRIES.LIST")]})
        return parse_response(f"<RESPONSE><CREATED>1</CREATED><ALTERED>0</ALTERED><LASTVCHID>640</LASTVCHID>"
                              f"<ERRORS>0</ERRORS><EXCEPTIONS>{len(vouchers) - 1}</EXCEPTIONS></RESPONSE>")


@override_settings(TALLY_DRY_RUN=False, TALLY_ENABLED=True, TALLY_WRITE_FORMAT="XML",
                   GST_LOOKUP_PROVIDER="", TALLY_ODBC_ENABLED=True)
class PartlyRejectedBatchTests(TestCase):
    COUNT = 16
    make_batch, run_import = hybrid.HybridBatchTests.make_batch, hybrid.HybridBatchTests.run_import
    setUp = hybrid.HybridBatchTests.setUp

    def rows(self, result):
        return {r["invoice_no"]: r for r in result["results"] if r["invoice_no"] != "2"}   # "2" is the ineligible fixture row

    def test_rejected_vouchers_fail_without_borrowing_the_created_id_and_can_be_retried(self):
        first = OneCreatedRestRejectedClient()
        result, _ = self.run_import(first)
        rows = self.rows(result)
        created = [n for n, r in rows.items() if r["status"] == "Imported"]
        self.assertEqual(len(created), 1)
        rejected = set(rows) - set(created)
        self.assertEqual({rows[n]["status"] for n in rejected}, {"Tally Failed"})
        self.assertEqual({rows[n]["voucher_identifier"] for n in rejected}, {""})
        self.assertEqual(result["summary"]["tally_failed"], len(rejected))
        self.assertEqual(result["summary"]["verification_pending"], 0)
        self.assertEqual(list(TallyVoucherMapping.objects.filter(tally_voucher_identifier="640")
                              .values_list("source_invoice_number", flat=True)), created)
        failed = TallyVoucherMapping.objects.filter(import_status="Failed")
        self.assertEqual(failed.count(), len(rejected))
        self.assertTrue(all("<EXCEPTIONS>" in m.raw_response and not m.tally_voucher_identifier for m in failed))

        retry = hybrid.TimedClient(live_vouchers=first.written)
        again = self.rows(self.run_import(retry)[0])
        self.assertEqual(again[created[0]]["status"], "Already Imported")
        self.assertEqual({again[n]["status"] for n in rejected}, {"Imported"})
        self.assertEqual(sorted(w["number"] for w in retry.written if w not in first.written), sorted(rejected))   # each once

    def test_counts_that_do_not_add_up_stay_pending_and_are_never_resent(self):
        class Unclear(OneCreatedRestRejectedClient):
            def import_data_batch(self, payload):
                response = super().import_data_batch(payload)
                return TallyResponse(created=3, exceptions=response.exceptions, last_vch_id="640", raw="<RESPONSE/>")
        first = Unclear()
        rows = self.rows(self.run_import(first)[0])
        pending = {n for n, r in rows.items() if r["status"] == service.WRITE_ACCEPTED_PENDING_STATUS}
        self.assertEqual(len(pending), len(rows) - 1)
        self.assertEqual({rows[n]["voucher_identifier"] for n in pending}, {""})

        retry = hybrid.TimedClient(live_vouchers=first.written)
        again = self.rows(self.run_import(retry)[0])
        self.assertEqual([w for w in retry.written if w not in first.written], [])
        self.assertEqual({again[n]["status"] for n in pending}, {service.WRITE_ACCEPTED_PENDING_STATUS})

    def test_wrong_round_off_sign_would_be_blocked_before_sending(self):
        GSTInvoice.objects.filter(import_batch=self.batch).update(invoice_value=Decimal("1180.30"))
        client = hybrid.TimedClient()
        with patch("gst_tally.tally.voucher_builder.round_off_ledger_amount", lambda v: -round_off_ledger_amount(v)):
            rows = self.rows(self.run_import(client)[0])
        self.assertEqual({r["status"] for r in rows.values()}, {"Preflight Failed"})
        self.assertIn("does not balance", next(iter(rows.values()))["reason"])
        self.assertEqual((client.batch_sizes, client.written), ([], []))


@override_settings(TALLY_DRY_RUN=False, TALLY_ENABLED=True, TALLY_WRITE_FORMAT="XML",
                   GST_LOOKUP_PROVIDER="", TALLY_ODBC_ENABLED=True)
class SalesRoundOffImportTests(TestCase):
    run_import = hybrid.HybridBatchTests.run_import

    def setUp(self):
        hybrid.HybridBatchTests.setUp(self)

    def make_batch(self):
        batch = GSTImportBatch.objects.create(
            file_name="gstr1.xlsx", file_type="EXCEL", gst_return_type="GSTR1", company_gstin=COMPANY_GSTIN,
            company_details={"company_name": COMPANY, "gstin": COMPANY_GSTIN, "state": "Tamil Nadu",
                             "selected_tally_company": COMPANY},
            source_parties={GSTIN: {"party_name": "Source Buyer"}})
        GSTParty.objects.create(gstin=GSTIN, trade_name="Source Buyer", state_name="Tamil Nadu")
        for number, total in (("S-1", "1180.30"), ("S-2", "1179.60")):
            GSTInvoice.objects.create(
                import_batch=batch, invoice_no=number, invoice_date=date(2025, 4, 1), customer_gstin=GSTIN,
                taxable_value=Decimal("1000"), tax_percent=Decimal("18"), cgst=Decimal("90"), sgst=Decimal("90"),
                igst=Decimal("0"), cess=Decimal("0"), invoice_value=Decimal(total), place_of_supply="33",
                source_line={"source_row_number": 2})
        return batch

    def test_sales_vouchers_with_round_off_are_written_balanced_and_verified(self):
        client = ScriptedClient()
        result, _ = self.run_import(client)
        self.assertEqual({r["status"] for r in result["results"]}, {"Imported"}, result["results"])
        writes = [p for p in client.payloads if b"<REPORTNAME>Vouchers</REPORTNAME>" in p]
        self.assertEqual(len(writes), 2)   # the per-voucher path, so each read-back compares every ledger amount
        self.assertEqual([unbalanced_vouchers(p) for p in writes], [[], []])
        self.assertEqual({w["type"] for w in client.written}, {"Sales"})
