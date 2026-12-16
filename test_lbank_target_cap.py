import unittest
import lbank_follow as f
from test_lbank_continuous import report


class TargetCap(unittest.TestCase):
    def test_dec16_alert_recheck(self):
        r=report(-1)
        r.update(quote=43638.3,depth=dict(bid=43619.9,ask=43620.0))
        r["frames"]["1m"].update(close=43632.2,atr14=51.1,vwap20=43729.5)
        r["frames"]["15m"]["swing_low"]=43640
        r["history"]["pivots"]={"below":[41823.6,40875]}
        s=f.start(r,-1)
        self.assertEqual(s["t1"],43280.6)
        self.assertIsNone(s["t2"])
        self.assertEqual(s["stop"],43780.6)
        self.assertIn("손익비",f.assess(r,s)[1])

    def test_limits_and_nearby(self):
        for d,k in ((-1,"swing_low"),(1,"swing_high")):
            r=report(d)
            r["frames"]["15m"][k]=45000+d*2000
            r["frames"]["1m"]["atr14"]=200
            s=f.start(r,d)
            self.assertEqual(d*(s["t1"]-45000),500)
            self.assertIsNone(s["t2"])
            r["frames"]["5m"][k]=45000+d*180
            self.assertEqual(f.assess(r,s)[0],"end")
            self.assertLess(d*(s["t1"]-45000),180)
    def test_second_real_only(self):
        r=report(1)
        r["frames"]["15m"]["swing_high"]=45600
        r["frames"]["5m"]["swing_high"]=45340
        self.assertEqual(f.start(r,1)["t2"],45593.2)
        r["frames"]["15m"]["swing_high"]=46000
        self.assertIsNone(f.start(r,1)["t2"])
    def test_pending_reprice(self):
        r=report(-1)
        s=dict(d=-1,at=r["at"],stop=45100,t1=43000,t2=41000)
        r["history"]["support"]=[[44800,44850,1,"thin"]]
        self.assertEqual(f.assess(r,s)[0],"end")
        self.assertGreater(s["t1"],44850)
        self.assertEqual(s["t2"],44506.8)
