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


class StructuralBarriers(unittest.TestCase):
    def test_discounts_one_unconfirmed_band_without_editing_history(self):
        for d in (1, -1):
            with self.subTest(direction=d):
                r=setup(d)
                side="resistance" if d==1 else "support"
                first=[*sorted((45000+d*120,45000+d*140)),1,"thin"]
                second=[*sorted((45000+d*400,45000+d*440)),1,"thin"]
                r["history"][side]=[first,second]
                view,weak=f.structural_view(r,d,45000+d*10,participation=True)
                self.assertEqual(weak,first)
                self.assertEqual(view["history"][side],[second])
                self.assertEqual(r["history"][side],[first,second])

    def test_retains_poc_touching_bands_and_pivot_confluence(self):
        for d in (1, -1):
            for protection in ("poc","cluster","pivot","participation"):
                with self.subTest(direction=d, protection=protection):
                    r=setup(d)
                    side,key=("resistance","above") if d==1 else ("support","below")
                    bounds=sorted((45000+d*120,45000+d*140))
                    band=[*bounds,1,"thin"]
                    r["history"][side]=[band]
                    if protection=="poc":
                        r["history"]["profiles"]={"7":{"POC":bounds}}
                    elif protection=="cluster":
                        r["history"][side].append([*sorted((45000+d*145,45000+d*190)),1,"uncertain"])
                    elif protection=="pivot":
                        r["history"]["pivots"][key]=[45000+d*150]
                    view,weak=f.structural_view(r,d,45000+d*10,participation=protection!="participation")
                    self.assertIsNone(weak)
                    self.assertIn(band,view["history"][side])

    def test_fresh_hourly_swing_caps_target_on_both_sides(self):
        for d in (1, -1):
            r=fixture(d,"break")
            swing="swing_high" if d==1 else "swing_low"
            r["frames"]["1h"][swing]=45000+d*120
            trace={}
            plan,reason=f.origin_setup(r,{},None,trace)
            self.assertIsNone(plan,reason)
            self.assertLess(d*(trace["target"]-trace["trigger"]),130)
