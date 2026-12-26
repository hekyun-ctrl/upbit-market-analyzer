import unittest
from types import SimpleNamespace
from test_lbank_continuous import report
import lbank_follow as follow
from lbank_telegram_transport import eligible_entry


def setup(d):
    r=report(d)
    r["plans"]=[dict(triggered=True,type="C" if d==1 else "B",direction=d,
                     watch=45000-d*50,stop=45000-d*110,nearest_barrier=45000+d*500)]
    tr=r["trend"]
    tr.update(center_direction=-d,timing_direction=d)
    for k in ("1m","3m","5m","15m"):
        tr["frames"][k]["score"]=4*d if k!="15m" else 0
        r["frames"][k].update(macd=dict(hist=d if k!="15m" else -d),
                              volume_multiple=3,vwap20=45000-d*20)
    return r


class TestImpulse(unittest.TestCase):
    def test_live_path(self):
        for d in (1,-1):
            sent=[]
            o=SimpleNamespace(last_move={},last_momentum_notice=0,save_trend_state=lambda:None,
                              sender=lambda text:sent.append(text) or True)
            r=setup(d)
            follow.update(o,r)
            follow.update(o,r)
            self.assertEqual(len(sent),1)
            self.assertTrue(eligible_entry(sent[0]))
            self.assertIn("조건부 진입",sent[0])

    def test_veto(self):
        for key,value in (("volume_multiple",1),("macd",dict(hist=-1)),("status","stale")):
            r=setup(1)
            r["frames"]["3m"][key]=value
            self.assertIsNone(follow.early_turn(r)[0])
        for score in (-1,-2,-4):
            r=setup(1)
            r["trend"]["frames"]["15m"]["score"]=score
            self.assertIsNone(follow.early_turn(r)[0])

    def test_risk_and_reprice(self):
        for d in (-1,1):
            for key,dist in (("nearest_barrier",10),("stop",-400),("nearest_barrier",260)):
                r=setup(d)
                r["plans"][0][key]=45000+d*dist
                s,_=follow.early_turn(r)
                self.assertNotEqual(follow.assess(r,s,early=True)[0],"pass")
            r=setup(d)
            r["plans"][0]["nearest_barrier"]=45000-d*30
            s,_=follow.early_turn(r)
            self.assertEqual(follow.assess(r,s,early=True)[0],"pass")
