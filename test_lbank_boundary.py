import unittest
from lbank_boundary import Boundary


class TestBoundary(unittest.TestCase):
    def test_early(self):
        b=Boundary()
        s=(600,45050,45190,6,(44700,45600),45064)
        self.assertIsNone(b.tick(601,45049,s))
        self.assertIn("지지 이탈",b.tick(602,45038,s))
        self.assertIsNone(b.tick(603,44915,s))
        self.assertIn("무효",b.tick(604,45070,s))
        self.assertIsNone(b.tick(605,45035,s))
        self.assertIn("저항 돌파",b.tick(606,45200,s))

    def test_gap(self):
        b=Boundary()
        self.assertIsNone(b.tick(700,45000,(600,45050,45190,6,(),45064)))
        self.assertIsNone(b.tick(701,45000,None))
