"""A voucher write whose answer was lost is resolved by read-back, never resent and never reported as failed."""
from unittest.mock import patch

from django.test import SimpleTestCase

from gst_tally.tally import service, voucher_verification as vv
from gst_tally.tally.client import TallyConnectionError
from gst_tally.tally.local_agent_transport import LocalAgentTallyClient


class UncertainWriteTests(SimpleTestCase):
    def client_raising(self, code):
        client = LocalAgentTallyClient(object(), object())
        client.sent = 0

        def send(_payload):
            client.sent += 1
            raise TallyConnectionError(code, "TimeoutError: timed out")
        client.import_data_batch = send
        return client

    def test_lost_answer_goes_to_read_back_and_is_sent_once(self):
        client = self.client_raising("TALLY_AGENT_JOB_FAILED")
        with patch.object(service.time, "sleep"):
            response, uncertain = service._send_voucher_chunk(client, b"x")
        self.assertTrue(uncertain)
        self.assertFalse(response.accepted)
        self.assertEqual(client.sent, 1)

    def test_write_that_never_reached_tally_still_fails_the_run(self):
        with self.assertRaises(TallyConnectionError):
            service._send_voucher_chunk(self.client_raising("TALLY_AGENT_WRITE_NOT_SENT"), b"x")

    def test_continues_only_when_every_voucher_was_found(self):
        ok, pending = {"status": "Imported"}, {"status": service.WRITE_ACCEPTED_PENDING_STATUS}
        service._stop_if_unresolved("timeout", [pending, ok, ok], 2)
        service._stop_if_unresolved("", [pending], 1)
        with self.assertRaises(TallyConnectionError):
            service._stop_if_unresolved("timeout", [ok, pending], 2)

    def test_held_read_accepts_only_a_full_match(self):
        record = {"identifier": "1", "voucher_type": "Purchase", "party": "P", "voucher_number": "1", "reference": "A",
                  "guid": "g", "master_id": "1", "alter_id": "1", "ledger_entries": [{"ledger": "x"}]}
        voucher = {"invoice_number": "A", "voucher_type": "Purchase", "party": {"name": "P"}}
        for matched, fresh in ((True, 0), (False, 1)):
            with patch.object(vv, "_verification_details", return_value={"matched": matched}), \
                 patch.object(vv, "verify_voucher", return_value={"found": False}) as query:
                self.assertEqual(vv.verify_against_read(None, "Co", voucher, {"query_valid": True, "vouchers": [record]})["found"], matched)
                self.assertEqual(query.call_count, fresh)
        with patch.object(vv, "verify_voucher", return_value={"found": False}) as query:
            vv.verify_against_read(None, "Co", voucher, {"query_valid": False, "vouchers": [record]})
            query.assert_called_once()
