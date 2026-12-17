import unittest
from types import SimpleNamespace
from test_lbank_transition import fixture
import lbank_follow as f
import lbank_telegram_transport as tg


def setup(d):
    r=fixture(d)
    one=r["frames"]["1m"]
    one.update(volume_multiple=.5,vwap20=45000+d*8,volume_window=[
        [45000+d*c,.5,45000+d*v] for c,v in zip((-40,-5,10,0,-10,0),(-30,-20,-10,0,4,8))])
    return r


class Stairs(unittest.TestCase):
    def test_real_route(self):
        for d in (1,-1):
            r=setup(d)
            messages=[]
            o=SimpleNamespace(last_move={},last_momentum_notice=0,save_trend_state=lambda:None,
                              sender=lambda m:messages.append(m) or True)
            f.update(o,r)
            self.assertEqual(len(messages),1)
            self.assertIn("조건부",tg.brief_entry(messages[0]))
            self.assertGreater(d*(o.last_move["break_notice"]["trigger"]-45000),8)
            f.update(o,r)
            self.assertEqual(len(messages),1)

    def test_guard(self):
        r=setup(1)
        for reason in ("quote_structure_breach","sealed_minute_structure_breach","countertrend_not_confirmed","other"):
            r["trend"].update(guard_reason=reason,center_guard_reason=None)
            self.assertFalse(f.stairs_setup(r,{},None)[0])
        r["trend"].update(guard_reason="opposing_closed_frames",structural_direction=-1,
                          preferred_direction=0,timing_direction=0,center_direction=1)
        self.assertTrue(f.stairs_setup(r,{},None)[0])
        r["signal_conflict"]=True
        self.assertFalse(f.stairs_setup(r,{},None)[0])

    def test_zone_and_risk(self):
        r=setup(1)
        r["history"]["resistance"]=[[45120,45140,1,"thin"]]
        self.assertTrue(f.stairs_setup(r,{},None)[0])
        self.assertTrue(r["history"]["resistance"])
        for kind in ("uncertain","contested"):
            r["history"]["resistance"][0][3]=kind
            self.assertFalse(f.stairs_setup(r,{},None)[0])
        r["history"]["resistance"][0][3]="thin"
        r["frames"]["5m"]["swing_high"]=45130
        self.assertFalse(f.stairs_setup(r,{},None)[0])

    def test_data(self):
        for change in (dict(volume_window=[]),dict(volume_multiple=.01),dict(status="stale"),
                       dict(last_close_epoch=3500),dict(wt=dict(cross=-1,extreme=60))):
            r=setup(1)
            r["frames"]["1m"].update(change)
            self.assertFalse(f.stairs_setup(r,{},None)[0])
