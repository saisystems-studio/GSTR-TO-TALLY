import io
import json
import urllib.error
from email.message import Message
from django.test import SimpleTestCase
from unittest.mock import patch

from django.test import override_settings

from nexus_auth.client import NexusError, call


@override_settings(NEXUS_BASE_URL='http://localhost:8001', NEXUS_PRODUCT_ID='gstr2tally', NEXUS_PRODUCT_KEY='test')
class ClientErrorTests(SimpleTestCase):
    def rejection(self, status, body):
        error = urllib.error.HTTPError('http://localhost', status, 'error', Message(), io.BytesIO(json.dumps(body).encode()))
        with patch('nexus_auth.client.urllib.request.build_opener') as opener:
            opener.return_value.open.side_effect = error
            with self.assertRaises(NexusError) as caught:
                call('POST', 'register/', {})
        return caught.exception

    def test_field_validation_preserves_email_reason(self):
        error = self.rejection(400, {'code': 'validation_error', 'email': ['Enter a valid email address.']})
        self.assertEqual(error.errors, {'email': ['Enter a valid email address.']})
        self.assertIn('Enter a valid email address.', error.message)

    def test_detail_error_preserves_reason(self):
        error = self.rejection(429, {'detail': 'Request was throttled.', 'code': 'throttled'})
        self.assertEqual(error.message, 'Request was throttled.')


class EndpointUrlTests(__import__("django.test", fromlist=["SimpleTestCase"]).SimpleTestCase):
    def test_device_transfer_events_url_is_exact(self):
        from django.test import override_settings
        from nexus_auth import client
        with override_settings(NEXUS_BASE_URL="https://saitallyexpert.in/nexus/", NEXUS_PRODUCT_ID="gstr2tally"):
            want = "https://saitallyexpert.in/nexus/api/v1/tally-sl/gstr2tally/events/device-transfer/"
            for raw in ("events/device-transfer/", "events/device-transfer", "/events/device-transfer/"):
                self.assertEqual(client.endpoint_url(raw), want)
        with override_settings(NEXUS_BASE_URL="https://saitallyexpert.in/nexus", NEXUS_PRODUCT_ID="gstr2tally"):
            self.assertEqual(client.endpoint_url("events/device-transfer/"), want)
