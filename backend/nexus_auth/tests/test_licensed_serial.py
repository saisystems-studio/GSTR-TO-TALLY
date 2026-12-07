from django.test import SimpleTestCase

from nexus_auth.views import licensed_serial


class LicensedSerialTests(SimpleTestCase):
    """TallyPrime reports serial 0 in Educational Mode or before activation: never a registration identity."""

    def test_real_serial_is_kept(self):
        self.assertEqual(licensed_serial(" 776776311 "), "776776311")

    def test_educational_or_missing_serial_is_rejected(self):
        for value in ("0", "000", "", None, "abc", "-5"):
            self.assertEqual(licensed_serial(value), "", value)
