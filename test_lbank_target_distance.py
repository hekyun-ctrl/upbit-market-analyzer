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
            for distance, expected in ((129.9, "end"), (130, "wait"),
                                       (132.4, "wait"), (132.5, "wait"), (199.9, "pass"), (202.5, "pass"), (203, "pass")):
                with self.subTest(direction=d, distance=distance):
                    p["t1"] = 45000+d*distance
                    stage, msg = follow.assess(r,p)
                    self.assertEqual(stage,expected,msg)
                    if distance == 132.5:
                        self.assertIn("손익비", msg)
                    elif stage != "pass":
                        self.assertIn("130달러", msg)
