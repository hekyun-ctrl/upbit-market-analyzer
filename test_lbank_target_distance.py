import unittest
import lbank_follow as follow
from test_lbank_continuous import report


class TargetDistance(unittest.TestCase):
    def test_long_and_short(self):
        for d in (1, -1):
            r = report(d)
            r["frames"]["1m"]["atr14"] = 10
            p = dict(d=d, at=r["at"], stop=45000-d*10, t2=None)
            # Quote edge costs 1, then 1.5 of execution allowance.
            for distance, expected in ((199.9, "end"), (200, "wait"),
                                       (202.4, "wait"), (202.5, "pass"), (203, "pass")):
                with self.subTest(direction=d, distance=distance):
                    p["t1"] = 45000+d*distance
                    stage, msg = follow.assess(r,p)
                    self.assertEqual(stage,expected,msg)
                    if stage != "pass":
                        self.assertIn("200달러", msg)
