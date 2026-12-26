import unittest
from unittest.mock import patch
import lbank_lead_study as m

class Lead(unittest.TestCase):
    def test_windows(self):
        for d in (1,-1):
            p=dict(side=d,checks=dict(trigger=100+d*10),stop=100,target=100+d*30,evaluated_at=2)
            def bar(a,b):
                lo,hi=sorted([100+d*a,100+d*b])
                return dict(low=lo,high=hi)
            bars={t:bar(1,9) for t in range(0,1800,60)}
            bars[420]=bar(2,15)
            self.assertEqual(m.compare(bars,0,p),("untouched",None))
            self.assertEqual(m.compare(bars,0,p,10),("open",7))
            for a,b,expected in [(1,31,"target_first"),(-2,15,"stop_first"),(-2,32,"unknown_order")]:
                bars[480]=bar(a,b)
                self.assertEqual(m.compare(bars,0,p,10),(expected,7))
            bars[420]=bar(-1,11)
            self.assertEqual(m.compare(bars,0,p,10),("unknown_order",7))
            del bars[120]
            self.assertEqual(m.compare(bars,0,p,10),("gap",None))

    def test_cooldown(self):
        with patch.object(m,"evaluate",return_value=(1,"candidate",{"side":1})):
            data=[{"frames":{"1m":{"last_close_epoch":i}}} for i in (0,60,840,900)]
            self.assertEqual([t for t,p in m.replay(data)],[0,900])

    def test_incomplete(self):
        self.assertIsNone(m.evaluate({})[2])
