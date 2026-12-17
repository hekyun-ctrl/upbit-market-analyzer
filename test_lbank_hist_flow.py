import unittest
from types import SimpleNamespace
from test_lbank_impulse import setup
from lbank_hist_flow import flow,evidence
from statistics import mean
import lbank_follow as follow
import lbank_telegram_transport as tg


class Hist(unittest.TestCase):
    def test_observed(self):
        self.assertEqual(flow([-16.95,-18.28,-13.60])["sustained"],0)
        self.assertEqual(flow([-18.28,-13.60,-7])["sustained"],1)
        self.assertEqual(flow([5,2,-1])["cross"],-1)
        for v in ([1,1,1],[3,2,2],[3,2,0]):
            self.assertEqual(flow(v)["sustained"],0)
        self.assertFalse(flow([1,2]))
        self.assertFalse(flow([1,float("nan"),2]))

    def test_values(self):
        ema=lambda values,n:mean(values[-n:])
        pivots=lambda *args:[]
        mac=list(range(9))+[5,6,7]
        out=evidence(mac,[[0]*7]*40,ema,pivots)
        self.assertEqual(out["hist"],mac[-1]-ema(mac,9))
        self.assertAlmostEqual(out["delta"],out["hist"]-(mac[-2]-ema(mac[:-1],9)))

    def test_both_sides(self):
        for d in (1,-1):
            for k in ("5m","15m"):
                r=setup(d)
                r["trend"]["frames"]["15m"]["score"]=2*d
                for j in ("5m","15m"):
                    r["frames"][j]["macd"]=dict(hist=d)
                m=r["frames"][k]["macd"]=dict(hist=-d)
                self.assertIsNone(follow.early_turn(r)[0])
                m.update(flow([-3*d,-2*d,-d]))
                self.assertTrue(follow.early_turn(r)[0]["macd_lead"])
                sent=[]
                o=SimpleNamespace(last_move={},last_momentum_notice=0,save_trend_state=lambda:None,
                                  sender=lambda msg:sent.append(msg) or True)
                follow.update(o,r)
                self.assertEqual(len(sent),1)
                self.assertTrue(tg.eligible_entry(sent[0]))
                self.assertIn("조건부 진입 · MACD",tg.brief_entry(sent[0]))
                self.assertEqual(len(tg.brief_entry(sent[0]).splitlines()),5)
                m["div"]=-d
                self.assertIsNone(follow.early_turn(r)[0])
                m["div"]=0
                r["frames"]["1m"]["volume_multiple"]=0.1
                self.assertIsNone(follow.early_turn(r)[0])

    def test_fade(self):
        for d in (-1,1):
            r=setup(d)
            for k in ("5m","15m"):
                r["frames"][k]["macd"]=dict(hist=d,**flow([3*d,2*d,d]))
            s=follow.start(r,d)
            self.assertIn("동반 약화",follow.assess(r,s)[1])
            s["stop"]=r["quote"]
            self.assertEqual(follow.assess(r,s)[0],"end")
