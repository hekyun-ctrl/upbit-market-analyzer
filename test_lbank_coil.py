import unittest
from copy import deepcopy
import lbank_follow as f

def setup(d):
    frames={}
    votes={}
    for k in ("1m","3m","5m","15m","1h","4h"):
        frames[k]=dict(status="fresh",last_close_epoch=14400,volume_multiple=1.6,
            swing_high=45020,swing_low=44980,macd=dict(hist=2*d,delta=d,sustained=0,div=0))
        votes[k]=dict(ready=True,score=4*d)
    frames["15m"]["macd"]["div"]=-d
    frames["1m"].update(close=45000,atr14=50,volume_multiple=.08,vwap20=45000-70*d,
        obv_change20=8*d,volume_window=[[45000-d*x,v,45000-d*(75-i)]
        for i,(x,v) in enumerate(zip((31,42,46,20,25,0),(.2,2,.3,1,.4,.08)))])
    h=dict(direction=d,pressure_of_7=6,profiles={"7":{"POC":[43000,43050]}},
           support=[],resistance=[],pivots=dict(above=[],below=[]))
    h["resistance" if d==1 else "support"]=[sorted([45000+d*350,45000+d*400])+[2,"contested"]]
    return dict(ready=True,at=14406,quote=45000,frames=frames,history=h,
        trend=dict(ready=True,frames=votes,structural_direction=d,preferred_direction=d,
            timing_direction=d,center_direction=d),depth=dict(bid=44999,ask=45001))


class CoilTest(unittest.TestCase):
    def test_both_sides(self):
        for d in (-1,1):
            r=setup(d)
            copy=deepcopy(r)
            self.assertIsNone(f.clearance_setup(r,{},None,{})[0])
            plan,why=f.clearance_setup(r,{},None,{},coil=True)
            self.assertTrue(plan,why)
            self.assertGreater(d*(plan["trigger"]-45000),20)
            self.assertGreater(d*(plan["t1"]-plan["trigger"]),130)
            self.assertEqual(copy,r)

    def test_exclusions(self):
        for change in (
            lambda r:r.update(signal_conflict=True),
            lambda r:r["frames"]["5m"].update(status="stale"),
            lambda r:r["frames"]["5m"]["macd"].update(div=-1),
            lambda r:r["frames"]["15m"]["macd"].update(delta=-1),
            lambda r:r["frames"]["1m"].update(volume_window=[]),
            lambda r:r["frames"]["1m"].update(obv_change20=-1),
            lambda r:r["frames"]["1m"].update(last_close_epoch=14340),
            lambda r:r["history"].update(pressure_of_7=4),
            lambda r:r["history"].update(resistance=[[45100,45150,3,"contested"]]),
            lambda r:r["history"].update(resistance=[[46000,46050,3,"contested"]]),
            lambda r:r["history"].update(resistance=[[45200,45250,3,"contested"]]),
            lambda r:r["depth"].update(bid=44800)):
            r=setup(1)
            change(r)
            self.assertIsNone(f.clearance_setup(r,{},None,{},coil=True)[0],change.__code__.co_firstlineno)

    def test_cooldown(self):
        r=setup(1)
        p,_=f.clearance_setup(r,{},None,{},coil=True)
        state=dict(break_notice=f.alerts.notice({},14403,p))
        self.assertEqual(f.clearance_setup(r,state,None,{},coil=True)[1],"cooldown")
