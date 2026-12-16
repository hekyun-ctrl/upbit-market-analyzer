import unittest
from types import SimpleNamespace
from unittest.mock import patch
import lbank_follow as f
import lbank_telegram_transport as tg
from test_lbank_continuous import report


def fixture(d):
    r=report(d)
    r["history"]["pivots"]={"above" if d==1 else "below":[45000+d*gap for gap in (900,700,500)]}
    return r


class Third(unittest.TestCase):
    def test_both_sides(self):
        for d in (-1,1):
            r=fixture(d)
            sent=[]
            o=SimpleNamespace(last_move={},last_momentum_notice=0,save_trend_state=lambda:None,
                              sender=lambda m:sent.append(tg.brief_entry(m)) or True)
            f.update(o,r)
            s=o.last_move[f.KEY]
            self.assertEqual(len(sent[0].splitlines()),5)
            self.assertIn(f'3차 {s["t3"]:,.1f}',sent[0])
            self.assertLess(d*s["t1"],d*s["t2"])
            self.assertLess(d*s["t2"],d*s["t3"])
            with patch.object(tg,"ENTRY_ONLY",True):
                for n in (1,2,3):
                    r["at"]+=60
                    r["quote"]=s["t"+str(n)]
                    f.update(o,r)
                    self.assertEqual(f.KEY in o.last_move,n<3)
                self.assertEqual(len(sent),1)

    def test_far_or_missing(self):
        for levels in ([45500,45700,46100],[45500,45900]):
            r=report(1)
            r["history"]["pivots"]={"above":levels}
            self.assertIsNone(f.start(r,1)["t3"])

    def test_first_still_controls(self):
        r=fixture(-1)
        r["frames"]["5m"]["swing_low"]=44900
        s=f.start(r,-1)
        self.assertTrue(s["t3"])
        self.assertEqual(f.assess(r,s)[0],"end")

    def test_conditional(self):
        r=fixture(1)
        s=f.start(r,1)
        s.update(early=True,t2=None,t3=None)
        stage,msg=f.assess(r,s,early=True)
        self.assertEqual(stage,"pass")
        self.assertIn("3차",msg)
