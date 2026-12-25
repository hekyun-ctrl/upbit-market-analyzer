import unittest
from test_lbank_stairs import setup
import lbank_follow as f


def fixture(d,path):
    r=setup(d)
    one=r["frames"]["1m"]
    seq=[-110,-90,-81,-70,-30,0] if path!="steps" else [10,-100,-70,-40,-20,0]
    one["volume_window"]=[[45000+d*x,1,45000+d*(i*3-23)] for i,x in enumerate(seq)]
    one.update(volume_multiple=1,vwap20=45000-d*8)
    if path=="turn":
        r["trend"]["frames"]["5m"]["score"]=-d
        r["trend"]["frames"]["3m"]["score"]=-d
    return r


class Origin(unittest.TestCase):
    def test_routes(self):
        for d in (1,-1):
            for path in ("turn","break","steps"):
                trace={}
                plan,msg=f.origin_setup(fixture(d,path),{},None,trace)
                self.assertIn(path,trace["paths"])
                self.assertIsNotNone(plan,msg)
                self.assertGreater(d*(plan["trigger"]-45000),0)

    def test_fails_closed(self):
        for d in (1,-1):
            for mutation in ("conflict","late","stale","book"):
                r=fixture(d,"turn")
                if mutation=="conflict":r["signal_conflict"]=True
                if mutation=="late":r["at"]+=60
                if mutation=="stale":r["frames"]["5m"]["status"]="stale"
                if mutation=="book":r["depth"]={}
                self.assertIsNone(f.origin_setup(r,{},None,{})[0])
