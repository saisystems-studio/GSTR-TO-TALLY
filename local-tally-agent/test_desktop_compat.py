import unittest
from gstr2tally_desktop import connector_compatibility as c
P = 'https://saiinfosysmdu.in'


class Compat(unittest.TestCase):
    def test_ok(self): self.assertEqual(c({'protocol': 2, 'server': {'origin': P}}, P), (True, 'ok'))
    def test_none(self): self.assertEqual(c(None, P)[1], 'not-running')
    def test_old(self): self.assertEqual(c({'app': 'x'}, P)[1], 'outdated')
    def test_dev(self): self.assertFalse(c({'protocol': 2, 'server': {'origin': 'http://127.0.0.1:8000'}}, P)[0])
    def test_unknown_origin(self): self.assertFalse(c({'protocol': 2}, P)[0])
    def test_no_expected(self): self.assertFalse(c({'protocol': 2, 'server': {'origin': P}}, '')[0])
