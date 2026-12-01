from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase
from django.utils import timezone

from gst_tally import connector


def _agent(**kw):
    base = dict(last_seen_at=timezone.now(), tally_reachable=True, detected_company_gstin="27ABCDE1234F1Z5",
                detected_serial="S1", detected_company_name="Acme Ltd", refresh_from_db=lambda: None)
    base.update(kw)
    return SimpleNamespace(**base)


class VerifyForBatchTests(SimpleTestCase):
    def run_case(self, agent, ready=True, batch_gstin="27ABCDE1234F1Z5", sel=""):
        with mock.patch.object(connector, "find_agent", return_value=agent), \
             mock.patch.object(connector, "verified", return_value=ready), \
             mock.patch.object(connector, "snapshot", return_value={}):
            return connector.verify_for_batch(object(), "fp", SimpleNamespace(company_gstin=batch_gstin, company_details={"selected_tally_company": sel}))

    def test_ready(self):
        a = _agent()
        self.assertEqual(self.run_case(a)[2], "")

    def test_missing_offline_notrunning_unverified_wrong_company(self):
        self.assertEqual(self.run_case(None)[2], "CONNECTOR_NOT_FOUND")
        self.assertEqual(self.run_case(_agent(last_seen_at=timezone.now() - timedelta(seconds=120)))[2], "CONNECTOR_OFFLINE")
        self.assertEqual(self.run_case(_agent(tally_reachable=False))[2], "TALLY_NOT_RUNNING")
        self.assertEqual(self.run_case(_agent(), ready=False)[2], "COMPANY_VERIFICATION_REQUIRED")
        self.assertEqual(self.run_case(_agent(), batch_gstin="29AAAAA0000A1Z5")[2], "WRONG_COMPANY_OPEN")

    def test_gstin_compare_is_normalised(self):
        self.assertEqual(self.run_case(_agent(detected_company_gstin=" 27abcde1234f1z5 "))[2], "")

    def test_company_name_must_match_when_selected(self):
        self.assertEqual(self.run_case(_agent(), sel="acme ltd ")[2], "")
        self.assertEqual(self.run_case(_agent(), sel="Other Co")[2], "WRONG_COMPANY_NAME")
