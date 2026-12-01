"""Voucher and ledger records of two users with one GSTIN never meet; migration 0049 keeps existing data."""
from datetime import timedelta
from importlib import import_module

from django.apps import apps
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from gst_tally.models import GSTImportBatch, GSTInvoice, GSTLedgerMapping, TallyVoucherMapping
from gst_tally.services.import_service import cleanup_expired_processing_rows
from gst_tally.services.ownership import ledger_scope, owned_key, owner_scope
from gst_tally.tally.service import _mapping_key

from . import test_multi_user_upload, test_step6_result_handling as step6

migration = import_module("gst_tally.migrations.0049_user_data_isolation")


class RecordIdentityTests(TestCase):
    def setUp(self):
        self.users = [get_user_model().objects.create_user(n) for n in ("u1", "u2")]
        self.batches = [GSTImportBatch.objects.create(uploaded_by=u, file_name="f", file_type="JSON", company_gstin="33AFHPM6103Q1Z8")
                        for u in self.users]

    def mapping(self, batch, key, **extra):
        invoice = GSTInvoice.objects.create(import_batch=batch, invoice_no="1", invoice_value=1, taxable_value=1)
        return TallyVoucherMapping.objects.create(batch=batch, invoice=invoice, idempotency_key=key, source_invoice_number="1",
                                                  tally_company="Co", import_status="Imported", **extra)

    def test_key_differs_by_user_and_company_and_is_stable(self):
        a, b = self.batches
        keys = {_mapping_key(a, "Co", "k"), _mapping_key(b, "Co", "k"), _mapping_key(a, "Other", "k")}
        self.assertEqual(len(keys), 3)
        self.assertEqual(_mapping_key(a, " CO ", "k"), _mapping_key(a, "Co", "k"))
        a.uploaded_by = None
        self.assertEqual(_mapping_key(a, "Co", "k"), "k")   # historical ownerless data keeps its key

    def test_one_users_record_is_never_overwritten_by_the_other(self):
        for batch in self.batches:
            key = _mapping_key(batch, "Co", "same voucher")
            invoice = GSTInvoice.objects.create(import_batch=batch, invoice_no="1", invoice_value=1, taxable_value=1)
            TallyVoucherMapping.objects.update_or_create(idempotency_key=key, defaults={
                "batch": batch, "invoice": invoice, "tally_company": "Co", "import_status": "Imported"})
        self.assertEqual(set(TallyVoucherMapping.objects.values_list("batch_id", flat=True)), {b.pk for b in self.batches})

    def test_ledger_names_are_per_user_and_company(self):
        for user, name in zip(self.users, ("Ledger A", "Ledger B")):
            ledger_scope.set(owner_scope(user.pk, "Co"))
            GSTLedgerMapping.objects.update_or_create(owner_scope=ledger_scope.get(), gstin="G", mapping_type="BOTH",
                                                      defaults={"tally_ledger_name": name})
        self.assertEqual(GSTLedgerMapping.objects.get(owner_scope=owner_scope(self.users[0].pk, "co"), gstin="G").tally_ledger_name, "Ledger A")

    def test_migration_rekeys_keeps_the_old_key_and_reverses(self):
        row = self.mapping(self.batches[0], "old")
        for _ in range(2):   # running it twice changes nothing more
            migration.rekey_vouchers(apps, None)
        row.refresh_from_db()
        self.assertEqual((row.legacy_idempotency_key, row.idempotency_key), ("old", owned_key(self.users[0].pk, "Co", "old")))
        self.assertEqual(row.idempotency_key, _mapping_key(self.batches[0], "Co", "old"))   # the import finds it again
        migration.restore_keys(apps, None)
        row.refresh_from_db()
        self.assertEqual(row.idempotency_key, "old")

    def test_migration_copies_a_ledger_name_only_for_a_single_user(self):
        self.mapping(self.batches[0], "a", party_gstin="ONE")
        self.mapping(self.batches[0], "b", party_gstin="BOTH")
        self.mapping(self.batches[1], "c", party_gstin="BOTH")
        for gstin in ("ONE", "BOTH"):
            GSTLedgerMapping.objects.create(gstin=gstin, tally_ledger_name=f"L {gstin}")
        migration.copy_ledger_names(apps, None)
        self.assertEqual(list(GSTLedgerMapping.objects.exclude(owner_scope="").values_list("gstin", "owner_scope")),
                         [("ONE", owner_scope(self.users[0].pk, "Co"))])
        self.assertEqual(GSTLedgerMapping.objects.filter(owner_scope="").count(), 2)   # nothing removed


class MixedBatchTests(test_multi_user_upload.MultiUserUploadTests):
    def test_a_batch_with_two_uploads_is_isolated_and_a_fresh_upload_works_at_once(self):
        mixed, clean = self.upload(self.a), self.upload(self.b)
        late = GSTInvoice.objects.create(import_batch_id=mixed, invoice_no="FOREIGN", invoice_value=1, taxable_value=1)
        GSTInvoice.objects.filter(pk=late.pk).update(created_at=timezone.now() + timedelta(minutes=5))
        migration.isolate_mixed_batches(apps, None)
        self.assertIsNotNone(GSTImportBatch.objects.get(pk=mixed).isolated_at)
        self.assertIsNone(GSTImportBatch.objects.get(pk=clean).isolated_at)
        refused = self.a.get(f"/api/gst-tally/batches/{mixed}/preview/")
        self.assertEqual((refused.status_code, refused.json()["code"]), (409, "BATCH_ISOLATED"))
        self.assertEqual(self.a.post(f"/api/gst-tally/import-batches/{mixed}/tally-import/").status_code, 409)
        self.assertEqual(self.a.get("/api/gst-tally/batches/").json(), [])
        fresh = self.upload(self.a)
        self.assertNotEqual(fresh, mixed)
        self.assertEqual(self.a.get(f"/api/gst-tally/batches/{fresh}/preview/").status_code, 200)
        self.assertEqual(self.b.get(f"/api/gst-tally/batches/{mixed}/preview/").status_code, 404)
        # Kept for review: not removed by the 24-hour cleanup.
        GSTImportBatch.objects.filter(pk=mixed).update(expires_at=timezone.now() - timedelta(days=1))
        cleanup_expired_processing_rows()
        self.assertEqual(GSTInvoice.objects.filter(import_batch_id=mixed).count(), 2)


@override_settings(TALLY_DRY_RUN=False, TALLY_ENABLED=True, TALLY_WRITE_FORMAT="XML", GST_LOOKUP_PROVIDER="", TALLY_ODBC_ENABLED=True)
class TwoUsersImportTests(TestCase):
    """The real import service, one GSTIN and company name, two users."""
    run_import = step6.Step6IntegrationTests.run_import

    def setUp(self):
        step6.Step6IntegrationTests.setUp(self)
        self.users = [get_user_model().objects.create_user(n) for n in ("u1", "u2")]
        first = self.batch
        first.uploaded_by = self.users[0]
        first.save()
        second = GSTImportBatch.objects.get(pk=first.pk)
        second.pk, second.uploaded_by = None, self.users[1]
        second.save()
        for invoice in first.invoices.all():
            invoice.pk, invoice.import_batch = None, second
            invoice.save()
        self.batches = [first, second]

    def imported(self, batch, client):
        self.batch = batch
        return [row["status"] for row in self.run_import(client)["results"]]

    def test_separate_tally_installations_each_get_the_voucher_and_an_own_record(self):
        tallies = [step6.ScriptedClient(), step6.ScriptedClient()]
        for batch, tally in zip(self.batches, tallies):
            self.assertEqual(self.imported(batch, tally), ["Imported"])
            self.assertEqual(len(tally.written), 1)
        self.assertEqual(sorted(TallyVoucherMapping.objects.values_list("batch_id", flat=True)), sorted(b.pk for b in self.batches))

    def test_the_same_tally_company_never_gets_the_voucher_twice(self):
        tally = step6.ScriptedClient()
        self.assertEqual(self.imported(self.batches[0], tally), ["Imported"])
        self.assertEqual(self.imported(self.batches[1], tally), ["Already Imported"])
        self.assertEqual(len(tally.written), 1)

    def test_one_user_importing_again_finds_the_own_record(self):
        tally = step6.ScriptedClient()
        self.imported(self.batches[0], tally)
        self.imported(self.batches[0], tally)
        self.assertEqual((len(tally.written), TallyVoucherMapping.objects.count()), (1, 1))
