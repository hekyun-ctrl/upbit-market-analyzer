import unittest
from copy import deepcopy
from types import SimpleNamespace
import lbank_follow as f
import lbank_telegram_transport as transport

def fixture(d=1):
    frames={}
    votes={}
    for k in ("1m","3m","5m","15m","1h","4h"):
        frames[k]=dict(status="fresh",last_close_epoch=14400,
            swing_high=45500,swing_low=44500,macd=dict(hist=3*d,delta=d,sustained=0,div=0))
        votes[k]=dict(ready=True,score=(-4 if k=="4h" else 4)*d)
    frames["1m"].update(swing_high=45010,swing_low=44990,close=45000,atr14=60,
        volume_multiple=2,vwap20=45000-100*d,obv_change20=5*d,
        volume_window=[[45000-25*i*d,2,45000-(100+10*i)*d] for i in range(5,-1,-1)])
    h=dict(direction=d,pressure_of_7=6,profiles={"7":{"POC":[43000,43050]}},
           support=[],resistance=[],pivots=dict(above=[],below=[]))
    h["resistance" if d==1 else "support"]=[
        sorted([45000+d*a,45000+d*b])+[n,label] for a,b,n,label in
        ((5,20,2,'contested'),(20,40,2,'contested'),(130,180,1,'thin'),(410,460,2,'contested'))]
    return dict(ready=True,at=14406,quote=45000,frames=frames,history=h,
        trend=dict(ready=True,frames=votes,structural_direction=d,preferred_direction=d,
            timing_direction=d,center_direction=0,center_guard_reason='center_unconfirmed'),
        depth=dict(bid=44999,ask=45001))

class Clearance(unittest.TestCase):
    def test_directions_and_unchanged(self):
        for d in [1,-1]:
            r=fixture(d)
            saved=deepcopy(r)
            trace={}
            plan,why=f.clearance_setup(r,{},None,trace)
            self.assertTrue(plan,why)
            self.assertEqual(r,saved)
            self.assertIn("thin",trace)
            self.assertEqual(plan["trigger"],45000+49*d)
            self.assertGreater(d*(plan["t1"]-plan["trigger"]),200)
            self.assertLess(d*(plan["t1"]-45000),410)

    def test_steady(self):
        r=fixture()
        one=r["frames"]["1m"]
        one["volume_multiple"]=one["volume_window"][-1][1]=1
        r["history"]["resistance"].pop(2)
        trace={}
        self.assertTrue(f.clearance_setup(r,{},1,trace)[0])
        self.assertEqual(trace["mode"],"steady")

    def test_protection(self):
        for mutate in [
            lambda r:r["history"]["resistance"][2].__setitem__(3,"contested"),
            lambda r:r["history"]["pivots"]["above"].append(45151),
            lambda r:r["history"]["profiles"]["7"].update(POC=[45130,45180]),
            lambda r:r["frames"]["4h"].update(swing_high=45150),
            lambda r:r["frames"]["5m"]["macd"].update(div=-1),
            lambda r:r["trend"].update(center_direction=-1),
            lambda r:r["trend"].update(guard_reason="countertrend_not_confirmed"),
            lambda r:r.update(signal_conflict=True),
            lambda r:r["depth"].update(ask=45090),
            lambda r:r.update(at=14440),
            lambda r:r["frames"]["1h"].update(last_close_epoch=10800),
            lambda r:r["history"].update(pressure_of_7=4),
            lambda r:r["history"]["resistance"].pop(),
            lambda r:r["history"]["resistance"].__setitem__(3,[45265,45315,2,"contested"])]:
            r=fixture()
            mutate(r)
            self.assertIsNone(f.clearance_setup(r,{},None,{})[0],mutate.__code__.co_firstlineno)
    def test_pipeline(self):
        for d in [1,-1]:
            msgs=[]
            o=SimpleNamespace(last_move={},last_momentum_notice=0,save_trend_state=lambda:None,
                              sender=lambda m:msgs.append(m) or True)
            # The nearest obstacle is beyond the legacy trigger padding.
            r=fixture(d)
            r["history"]["resistance" if d==1 else "support"].pop(2)
            r["frames"]["1m"].update(swing_high=45001,swing_low=44999)
            zones=r["history"]["resistance" if d==1 else "support"]
            for i,(a,b) in enumerate(((25,30),(30,40))):
                zones[i]=sorted([45000+d*a,45000+d*b])+[2,"contested"]
            for _ in range(2):
                review=dict(ctx=None,checks={},decision="no_setup",side=0)
                f._evaluate(o,r,[],review)
                if not _:self.assertEqual(review["checks"]["clearance"]["result"],"pass")
            self.assertEqual(len(msgs),1)
            self.assertTrue(transport.eligible_entry(msgs[0]))
            self.assertIn("미도달",transport.entry_text(msgs[0]))
