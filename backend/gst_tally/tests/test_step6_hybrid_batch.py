"""Hybrid batch pre-pass: one skipped/duplicate voucher must not push the whole
batch onto the slow one-write-plus-one-query-back-per-voucher loop.

Also records a timing comparison (simulated per-request Tally latency) so the
speedup is measured, not assumed. Safety assertions: a voucher already present
in Tally is never resent, an unconfirmed batch is never marked Imported, and a
skipped voucher still gets its own result row.
"""
import time
from datetime import date
from decimal import Decimal
from unittest.mock import patch
from xml.etree import ElementTree as ET

from django.test import TestCase, override_settings

from gst_tally.models import GSTImportBatch, GSTInvoice, GSTParty
from gst_tally.tally.response_parser import TallyResponse
from gst_tally.tally.service import import_batch

from .test_step6_result_handling import COMPANY, COMPANY_GSTIN, GSTIN, ScriptedClient

LATENCY = 0.02  # seconds per Tally HTTP request in the simulation


class TimedClient(ScriptedClient):
    def __init__(self, *args, batch_enabled=True, batch_response=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.requests = 0
        self.batch_enabled = batch_enabled
        self.batch_response = batch_response
        self.batch_sizes = []

    def post(self, payload):
        self.requests += 1
        time.sleep(LATENCY)
        return super().post(payload)

    def __getattribute__(self, name):
        if name == "import_data_batch" and not object.__getattribute__(self, "batch_enabled"):
            raise AttributeError(name)
        return object.__getattribute__(self, name)

    def import_data_batch(self, payload):
        self.requests += 1
        time.sleep(LATENCY * 2)
        root = ET.fromstring(payload)
        vouchers = root.findall(".//VOUCHER")
        self.batch_sizes.append(len(vouchers))
        if self.batch_response is not None:
            return self.batch_response
        for voucher in vouchers:
            number = voucher.findtext("VOUCHERNUMBER") or ""
            self.written.append({"number": number, "type": voucher.get("VCHTYPE"),
                                 "reference": voucher.findtext("REFERENCE") or "",
                                 "party": voucher.findtext("PARTYLEDGERNAME") or "",
                                 "master_id": f"m-{number}", "alter_id": "1", "guid": f"g-{number}",
                                 "taxable_allocations": []})
        return TallyResponse(created=len(vouchers), last_vch_id="m-batch")


@override_settings(TALLY_DRY_RUN=False, TALLY_ENABLED=True, TALLY_WRITE_FORMAT="XML",
                   GST_LOOKUP_PROVIDER="", TALLY_ODBC_ENABLED=True)
class HybridBatchTests(TestCase):
    COUNT = 60

    def make_batch(self):
        batch = GSTImportBatch.objects.create(
            file_name="gstr2b.xlsx", file_type="EXCEL", gst_return_type="GSTR2B",
            company_gstin=COMPANY_GSTIN,
            company_details={"company_name": COMPANY, "gstin": COMPANY_GSTIN, "state": "Tamil Nadu",
                             "selected_tally_company": COMPANY},
            source_parties={GSTIN: {"party_name": "Source Supplier"}})
        GSTParty.objects.get_or_create(gstin=GSTIN, defaults={"trade_name": "Source Supplier", "state_name": "Tamil Nadu"})
        for number in range(1, self.COUNT + 1):
            GSTInvoice.objects.create(
                import_batch=batch, invoice_no=str(number), invoice_date=date(2025, 4, 1),
                # Voucher 2 has an invalid GSTIN -> ineligible; it used to disable batching for everyone.
                customer_gstin="BADGSTIN" if number == 2 else GSTIN,
                taxable_value=Decimal("1000"), tax_percent=Decimal("18"),
                cgst=Decimal("90"), sgst=Decimal("90"), igst=Decimal("0"), cess=Decimal("0"),
                invoice_value=Decimal("1180"), place_of_supply="33",
                source_line={"source_row_number": number + 1})
        return batch

    def setUp(self):
        self.batch = self.make_batch()
        self.status = {"odbc_connected": True, "read_connected": True, "company_detected": True,
                       "company_open": True, "company_name": COMPANY, "company": COMPANY,
                       "company_gstin": COMPANY_GSTIN, "gstin": COMPANY_GSTIN,
                       "company_state": "Tamil Nadu", "state": "Tamil Nadu", "failure_type": "",
                       "can_import": True, "message": "ok"}

    def run_rolled_back(self, client):
        """Runs an import, then undoes its database changes so the same batch can be imported again."""
        from django.db import transaction
        savepoint = transaction.savepoint()
        try:
            return self.run_import(client)
        finally:
            transaction.savepoint_rollback(savepoint)

    def run_import(self, client):
        with patch("gst_tally.tally.service.odbc_company_status", return_value=self.status), \
             patch("gst_tally.tally.service.odbc_company_period",
                   return_value={"company": COMPANY, "financial_year_from": date(2025, 4, 1),
                                 "books_from": date(2025, 4, 1), "ending_at": date(2026, 3, 31)}), \
             patch("gst_tally.tally.service.odbc_existing_masters", return_value=({}, {})):
            started = time.perf_counter()
            result = import_batch(self.batch, client)
            return result, time.perf_counter() - started

    def test_one_ineligible_voucher_no_longer_disables_batching_and_is_faster(self):
        slow_client = TimedClient(batch_enabled=False)
        slow, slow_seconds = self.run_rolled_back(slow_client)
        slow_imported = sum(r["status"] == "Imported" for r in slow["results"])

        fast_client = TimedClient()
        fast, fast_seconds = self.run_import(fast_client)
        print("FAST RESULT", {k: fast.get(k) for k in ("import_status", "message", "summary")}, [r["status"] for r in fast["results"][:3]])
        statuses = {r["invoice_no"]: r["status"] for r in fast["results"]}

        print(f"\nHYBRID BENCHMARK vouchers={self.COUNT} per-voucher: {slow_seconds:.2f}s "
              f"requests={slow_client.requests} | hybrid: {fast_seconds:.2f}s requests={fast_client.requests} "
              f"batch_sizes={fast_client.batch_sizes}")
        self.assertGreaterEqual(slow_imported, self.COUNT - 1)
        self.assertEqual(sum(1 for s in statuses.values() if s == "Imported"), self.COUNT - 1)
        self.assertNotEqual(statuses["2"], "Imported")            # ineligible voucher keeps its own row
        self.assertEqual(len(statuses), self.COUNT)               # no row dropped
        self.assertEqual(fast_client.batch_sizes, [self.COUNT - 1])
        self.assertLess(fast_client.requests, slow_client.requests / 5)
        self.assertLess(fast_seconds, slow_seconds)
        # every confirmed voucher was written exactly once
        numbers = [w["number"] for w in fast_client.written]
        self.assertEqual(len(numbers), len(set(numbers)))

    def test_voucher_already_in_tally_is_never_resent(self):
        existing = TimedClient(batch_enabled=False)
        self.run_rolled_back(existing)  # writes 59 vouchers into the double's "Tally"
        live = [w for w in existing.written if w["number"] in ("1", "3")]
        client = TimedClient(live_vouchers=live)
        result, _ = self.run_import(client)
        statuses = {r["invoice_no"]: r["status"] for r in result["results"]}
        self.assertEqual(statuses["1"], "Already Imported")
        self.assertEqual(statuses["3"], "Already Imported")
        self.assertNotIn("1", [w["number"] for w in client.written if w not in live])
        self.assertNotIn("3", [w["number"] for w in client.written if w not in live])

    def test_ambiguous_batch_response_is_never_marked_imported_or_resent(self):
        client = TimedClient(batch_response=TallyResponse(created=3, errors=1))
        result, _ = self.run_import(client)
        statuses = {r["invoice_no"]: r["status"] for r in result["results"]}
        self.assertEqual(client.batch_sizes, [self.COUNT - 1])
        self.assertEqual(client.written, [])
        self.assertFalse(any(s == "Imported" for s in statuses.values()))
        self.assertEqual(statuses["5"], "Write Accepted - Verification Pending")


class FalseSuccessTests(HybridBatchTests):
    """Regression: a clean CREATED count with nothing in Tally must never show Imported."""
    def test_clean_response_but_vouchers_absent_is_pending_not_imported(self):
        class SilentClient(TimedClient):
            def import_data_batch(self, payload):
                vouchers = ET.fromstring(payload).findall(".//VOUCHER")
                self.batch_sizes.append(len(vouchers))
                return TallyResponse(created=len(vouchers), last_vch_id="m-x")   # claims success, writes nothing
        client = SilentClient()
        result, _ = self.run_import(client)
        statuses = [r["status"] for r in result["results"]]
        self.assertEqual(statuses.count("Imported"), 0)
        self.assertEqual(statuses.count("Write Accepted - Verification Pending"), self.COUNT - 1)
        from gst_tally.models import TallyVoucherMapping
        self.assertFalse(TallyVoucherMapping.objects.filter(import_status="Imported").exists())


class IncompleteAggregateResponseTests(HybridBatchTests):
    """Regression: an unclean batch count must be resolved per voucher by read-back, not mark all Unknown."""
    def test_partial_aggregate_response_resolves_each_voucher_by_readback(self):
        class PartialClient(TimedClient):
            def import_data_batch(self, payload):
                vouchers = ET.fromstring(payload).findall(".//VOUCHER")
                self.batch_sizes.append(len(vouchers))
                for voucher in vouchers[:-1]:   # Tally really creates all but the last...
                    number = voucher.findtext("VOUCHERNUMBER") or ""
                    self.written.append({"number": number, "type": voucher.get("VCHTYPE"),
                                         "reference": voucher.findtext("REFERENCE") or "",
                                         "party": voucher.findtext("PARTYLEDGERNAME") or "",
                                         "master_id": f"m-{number}", "alter_id": "1", "guid": f"g-{number}",
                                         "taxable_allocations": []})
                return TallyResponse(created=len(vouchers) - 1, errors=1)   # ...but reports a non-clean count
        client = PartialClient()
        result, _ = self.run_import(client)
        statuses = [r["status"] for r in result["results"]]
        self.assertEqual(statuses.count("Imported"), self.COUNT - 2)
        self.assertEqual(statuses.count("Tally Failed"), 1)   # 58 created + 1 rejected matches the 58 found and 1 missing
        self.assertFalse(any("Unknown" in s for s in statuses))
        self.assertEqual(len(client.written), self.COUNT - 2)   # nothing was sent twice


class UncleanChunkDoesNotStopLaterChunksTests(HybridBatchTests):
    """Regression (Batch #9): one unclean Tally batch response must not leave the later vouchers unprocessed."""
    def test_later_chunks_are_still_sent_in_batches(self):
        class FirstChunkUnclean(TimedClient):
            calls = 0
            def import_data_batch(self, payload):
                FirstChunkUnclean.calls += 1
                if FirstChunkUnclean.calls > 1:
                    return super().import_data_batch(payload)
                vouchers = ET.fromstring(payload).findall(".//VOUCHER")
                self.batch_sizes.append(len(vouchers))
                for voucher in vouchers[:-1]:
                    number = voucher.findtext("VOUCHERNUMBER") or ""
                    self.written.append({"number": number, "type": voucher.get("VCHTYPE"), "reference": voucher.findtext("REFERENCE") or "",
                                         "party": voucher.findtext("PARTYLEDGERNAME") or "", "master_id": f"m-{number}", "alter_id": "1",
                                         "guid": f"g-{number}", "taxable_allocations": []})
                return TallyResponse(created=len(vouchers) - 1, errors=1)
        FirstChunkUnclean.calls = 0
        client = FirstChunkUnclean()
        with override_settings(TALLY_IMPORT_BATCH_SIZE=20):
            result, _ = self.run_import(client)
        statuses = {r["invoice_no"]: r["status"] for r in result["results"]}
        self.assertGreaterEqual(len(client.batch_sizes), 3)                       # later chunks were sent as batches
        self.assertEqual(sum(1 for s in statuses.values() if s == "Imported"), self.COUNT - 2)  # all but the ineligible voucher and the 1 unconfirmed
        self.assertEqual(len(statuses), self.COUNT)                               # no voucher left without a result
        numbers = [w["number"] for w in client.written]
        self.assertEqual(len(numbers), len(set(numbers)))                         # nothing written twice
