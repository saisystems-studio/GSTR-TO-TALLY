from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient


class ThrottleBucketTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)  # never leave an exhausted throttle bucket for other tests

    def test_polling_detect_does_not_exhaust_register_login_bucket(self):
        c = APIClient()
        for _ in range(60):  # 120 calls total: above the old shared 30/min, below the poll limit
            self.assertNotEqual(c.get("/api/nexus/tally/detect/").status_code, 429)
            self.assertNotEqual(c.get("/api/nexus/config/").status_code, 429)
        # the sensitive bucket is still fresh
        self.assertNotEqual(c.post("/api/nexus/login/", {"user_id": "1", "password": "p", "device": {"client_device_id": "d"}}, format="json").status_code, 429)

    def test_auth_bucket_still_limits_login(self):
        c = APIClient()
        codes = [c.post("/api/nexus/login/", {"user_id": "1", "password": "p", "device": {"client_device_id": "d"}}, format="json").status_code for _ in range(35)]
        self.assertIn(429, codes)
