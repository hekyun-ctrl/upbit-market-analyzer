import unittest
import lbank_follow as f
from test_lbank_stairs import setup


class StairRisk(unittest.TestCase):
    def test_both_sides(self):
        for d in (1,-1):
            p,msg=f.stairs_setup(setup(d),{},None)
            self.assertIsNotNone(p,msg)
            self.assertEqual(d*(p["level"]-p["stop"]),100)
            self.assertLess(d*(p["t1"]-45000),493)
            self.assertGreater(d*(p["t2"]-p["t1"]),0)

    def test_obstacle_preserved(self):
        for d in (1,-1):
            p=dict(trigger=49000,t1=49000+d*140)
            f.stair_risk(p,d,49000-d*10,60)
            self.assertEqual(p["t1"],49000+d*140)

    def test_alert(self):
        p=dict(trigger=49120.6,t1=49462.3)
        f.stair_risk(p,1,49112,56.82488)
        self.assertEqual((p["stop"],p["t1"]),(49040.9,49446.1))
        w=49129.2
        loss=w-p["stop"]+.0007*w+.0008*p["stop"]
        for t,ok in [(p["t1"],True),(p["t1"]-.1,False)]:
            self.assertEqual((t-w-.0007*w-.0008*t)/loss>=1.5,ok)
