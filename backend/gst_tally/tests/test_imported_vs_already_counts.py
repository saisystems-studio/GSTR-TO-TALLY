"""Step 6 classification: IMPORTED = newly created this attempt, ALREADY IMPORTED = verified pre-existing, never merged."""
from types import SimpleNamespace

from django.test import SimpleTestCase

from gst_tally.tally.import_job import _already_imported, serialize_job
from gst_tally.tally.service import import_outcome


class OutcomeSplitTests(SimpleTestCase):
    def out(self, **c):
        base = {"total": 0, "already_imported": 0, "failed": 0, "skipped": 0}
        base.update(c)
        return import_outcome({**base, "eligible": base["total"]})

    def test_46_new(self):
        o = self.out(total=46, imported=46)
        self.assertEqual((o["imported"], o["already_imported"], o["failed"], o["remaining"], o["status"]), (46, 0, 0, 0, "success"))

    def test_35_new_11_existing(self):
        o = self.out(total=46, imported=35, already_imported=11)
        self.assertEqual((o["imported"], o["already_imported"], o["remaining"], o["status"]), (35, 11, 0, "success"))

    def test_30_new_10_existing_6_failed(self):
        o = self.out(total=46, imported=30, already_imported=10, tally_failed=6)
        self.assertEqual((o["imported"], o["already_imported"], o["failed"], o["remaining"], o["status"]), (30, 10, 6, 0, "partial_success"))

    def test_all_existing_is_not_reported_as_new_imports(self):
        o = self.out(total=28, imported=0, already_imported=28)
        self.assertEqual((o["imported"], o["already_imported"]), (0, 28))


def job(imported, result=None, status="RUNNING"):
    return SimpleNamespace(job_id="j", batch_id=1, status=status, pause_requested=False, total=46, processed=imported, imported=imported,
                           failed=0, verification_pending=0, skipped=0, current_invoice="", started_at=None, heartbeat_at=None,
                           completed_at=None, error_message="", error_code="", result=result)


class JobStatusSplitTests(SimpleTestCase):
    def test_live_progress_and_reload_keep_split(self):
        d = serialize_job(job(46, {"live_already_imported": 11}))
        self.assertEqual((d["imported"], d["already_imported"]), (35, 11))
        again = serialize_job(job(46, {"live_already_imported": 11}))  # refresh/reload: same answer, no double counting
        self.assertEqual((again["imported"], again["already_imported"]), (35, 11))

    def test_terminal_uses_final_summary(self):
        d = serialize_job(job(46, {"summary": {"imported": 35, "already_imported": 11}}, status="SUCCESS"))
        self.assertEqual((d["imported"], d["already_imported"]), (35, 11))

    def test_no_new_vouchers_is_never_inflated(self):
        self.assertEqual(_already_imported(job(0, {"live_already_imported": 5})), 0)  # clamped to what was actually accounted for


class ZeroRecordTests(SimpleTestCase):
    def test_zero_records_is_never_success(self):
        from gst_tally.tally.service import _step6_outcome
        c = {"total": 0, "eligible": 0, "imported": 0, "already_imported": 0, "failed": 0, "skipped": 0}
        self.assertEqual(import_outcome(c)["status"], "failed")
        self.assertEqual(_step6_outcome(c), ("Import Failed", "No valid invoice records available for import."))

    def test_all_previously_imported_is_success_but_not_new_imports(self):
        o = import_outcome({"total": 5, "eligible": 5, "imported": 0, "already_imported": 5, "failed": 0, "skipped": 0})
        self.assertEqual((o["imported"], o["already_imported"], o["status"]), (0, 5, "success"))


class BatchFourReconciliationTests(SimpleTestCase):
    """Batch #4: 190 = 122 already + 39 verification-failed + 15 write-accepted-pending + 14 skipped/invalid/review. The four UI cards
    (imported, already, not imported, remaining) summed to 175 because the 15 pending were in none of them."""
    def test_every_record_is_in_exactly_one_bucket(self):
        c = {"total": 190, "eligible": 176, "imported": 0, "already_imported": 122, "verification_failed": 39, "verification_pending": 15,
             "validation_failed": 8, "skipped": 5, "invalid": 1}
        o = import_outcome(c)
        accounted = o["imported"] + o["already_imported"] + o["failed"] + o["validation_failed"] + o["skipped"] + o["pending_verification"]
        self.assertEqual(o["pending_verification"], 15)
        self.assertEqual(accounted, 190)
        self.assertEqual(o["status"], "partial_success")  # never "success" while unresolved records remain
