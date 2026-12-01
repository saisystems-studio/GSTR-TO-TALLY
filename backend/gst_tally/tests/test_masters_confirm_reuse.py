"""Confirm & Continue (Step 4 master preparation) must not repeat expensive Tally work needlessly."""
from unittest.mock import patch

from django.core.cache import cache
from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from gst_tally.models import GSTImportBatch

VIEW = "gst_tally.views.prepare_master_results"


class MastersConfirmReuseTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user(username="u", password="x")
        self.batch = GSTImportBatch.objects.create(uploaded_by=self.user, company_gstin="G1")
        self.client_api = APIClient()
        self.client_api.force_authenticate(self.user)
        self.url = f"/api/gst-tally/import-batches/{self.batch.pk}/tally-masters/prepare/"

    def post(self, **body):
        return self.client_api.post(self.url, {"tally_company_name": "A", **body}, format="json")

    def test_repeat_confirm_reuses_a_successful_result_without_calling_tally_again(self):
        with patch(VIEW, return_value={"ready": True, "n": 1}) as prep:
            first, second = self.post(), self.post()
        self.assertEqual(prep.call_count, 1)
        self.assertNotIn("reused", first.json())
        self.assertTrue(second.json()["reused"])

    def test_force_refresh_always_rereads_tally(self):
        with patch(VIEW, return_value={"ready": True}) as prep:
            self.post(); self.post(force=True)
        self.assertEqual(prep.call_count, 2)

    def test_failed_preparation_is_never_cached(self):
        with patch(VIEW, return_value={"ready": False, "message": "Tally not open"}) as prep:
            self.post(); self.post()
        self.assertEqual(prep.call_count, 2)

    def test_changing_company_does_not_reuse_another_companys_result(self):
        with patch(VIEW, return_value={"ready": True}) as prep:
            self.post(); self.client_api.post(self.url, {"tally_company_name": "B"}, format="json")
        self.assertEqual(prep.call_count, 2)

    def test_concurrent_duplicate_request_is_refused_not_rerun(self):
        cache.add(f"gst-masters-lock:{self.batch.pk}", 1, 60)
        with patch(VIEW) as prep:
            response = self.post()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "MASTER_PREPARATION_IN_PROGRESS")
        prep.assert_not_called()

    def test_lock_is_released_after_an_error_so_retry_works(self):
        with patch(VIEW, side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                self.post()
        with patch(VIEW, return_value={"ready": True}) as prep:
            self.assertEqual(self.post().status_code, 200)
        prep.assert_called_once()

    def test_status_get_is_read_only_and_tracks_an_existing_preparation(self):
        cache.add(f"gst-masters-lock:{self.batch.pk}", 1, 60)
        with patch(VIEW) as prep:
            running = self.client_api.get(self.url, {"tally_company_name": "A"}).json()
        prep.assert_not_called()
        self.assertTrue(running["in_progress"]); self.assertFalse(running["ready"])
        cache.delete(f"gst-masters-lock:{self.batch.pk}")
        with patch(VIEW, return_value={"ready": True, "n": 1}):
            self.post()
        with patch(VIEW) as prep:
            done = self.client_api.get(self.url, {"tally_company_name": "A"}).json()
        prep.assert_not_called()
        self.assertTrue(done["ready"]); self.assertFalse(done["in_progress"])
